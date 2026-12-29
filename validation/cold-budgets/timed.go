package main

import (
	"flag"
	"log"
	"log/slog"
	"net/http"
	"os"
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
	mux.Handle("/", h)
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
