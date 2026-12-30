package main

import (
	"flag"
	"log"
	"log/slog"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/alibaba/opensandbox/e2b-shim/pkg/adapter"
	"github.com/alibaba/opensandbox/e2b-shim/pkg/config"
	"github.com/alibaba/opensandbox/e2b-shim/pkg/envdinit"
	"github.com/alibaba/opensandbox/e2b-shim/pkg/native"
	"github.com/alibaba/opensandbox/e2b-shim/pkg/router"
)

func serve(address string, h http.Handler) {
	mux := http.NewServeMux()
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusOK) })
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		op := "other"
		switch {
		case r.Method == "POST" && r.URL.Path == "/compat/e2b/v2/sandboxes":
			op = "create"
		case r.Method == "DELETE" && strings.HasPrefix(r.URL.Path, "/compat/e2b/sandboxes/"):
			op = "delete"
		case r.Method == "POST" && r.URL.Path == "/filesystem.Filesystem/Stat":
			op = "stat"
		case r.Method == "POST" && r.URL.Path == "/files":
			op = "upload"
		case r.Method == "GET" && r.URL.Path == "/files":
			op = "download"
		case r.Method == "POST" && r.URL.Path == "/process.Process/Start":
			op = "command"
		}
		log.Printf("T6_CALL %s %d", op, time.Now().UnixNano())
		h.ServeHTTP(w, r)
		log.Printf("T6_DONE %s %d", op, time.Now().UnixNano())
	})
	s := &http.Server{Addr: address, Handler: mux, ReadHeaderTimeout: 5 * time.Second}
	log.Fatal(s.ListenAndServe())
}

func main() {
	ready := flag.Duration("ready", 0, "override the adapter readiness timeout for this test")
	path := flag.String("config", "", "path to the integration configuration")
	flag.Parse()
	cfg, err := config.Load(config.Source{Path: *path})
	if err != nil {
		log.Fatal(err)
	}
	n, err := native.NewClient(native.ClientConfig{BaseURL: cfg.NativeAPIURL, APIKey: cfg.NativeAPIKey})
	if err != nil {
		log.Fatal(err)
	}
	logger := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	r, err := router.New(router.Options{Config: cfg, Native: n, Logger: logger})
	if err != nil {
		log.Fatal(err)
	}
	a, err := adapter.New(adapter.Options{
		Config: cfg, Native: n, ReadinessTimeout: *ready, Admission: r, Initializer: envdinit.New(nil), Logger: logger,
	})
	if err != nil {
		log.Fatal(err)
	}
	go serve("127.0.0.1:24982", r)
	serve("127.0.0.1:24981", a)
}
