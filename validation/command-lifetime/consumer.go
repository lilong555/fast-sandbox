package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"sync"
	"time"

	"github.com/agentscope-ai/agentscope-go/v2/pkg/agentscope/workspace"
)

// Observe the first command on the direct data connection without delaying reads.
type tap struct {
	next       http.RoundTripper
	once       sync.Once
	init       chan time.Time
	mu         sync.Mutex
	execution  string
	interrupts int
	confirmed  int
}

type response struct {
	io.ReadCloser
	stream *tap
	seen   []byte
}

func (t *tap) RoundTrip(r *http.Request) (*http.Response, error) {
	resp, err := t.next.RoundTrip(r)
	if r.Method == http.MethodDelete && strings.HasSuffix(r.URL.Path, "/command") {
		t.mu.Lock()
		t.interrupts++
		if err == nil && t.execution != "" && r.URL.Query().Get("id") == t.execution && resp.StatusCode >= 200 && resp.StatusCode < 300 {
			t.confirmed++
		}
		t.mu.Unlock()
	}
	if err == nil && r.Method == "POST" && strings.HasSuffix(r.URL.Path, "/command") {
		t.once.Do(func() { resp.Body = &response{ReadCloser: resp.Body, stream: t} })
	}
	return resp, err
}

func (r *response) Read(p []byte) (int, error) {
	n, err := r.ReadCloser.Read(p)
	if len(r.seen)+n < 8192 {
		r.seen = append(r.seen, p[:n]...)
		for {
			i := bytes.IndexByte(r.seen, '\n')
			if i < 0 {
				break
			}
			var ev struct{ Type, Text string }
			if json.Unmarshal(r.seen[:i], &ev) == nil && ev.Type == "init" && ev.Text != "" {
				r.stream.mu.Lock()
				if r.stream.execution == "" {
					r.stream.execution = ev.Text
				}
				r.stream.mu.Unlock()
				select {
				case r.stream.init <- time.Now():
				default:
				}
			}
			r.seen = r.seen[i+1:]
		}
	}
	return n, err
}

func observe(path string) error {
	res, err := (&http.Client{Timeout: 88 * time.Second}).Get("http://" + os.Getenv("CONTROL") + "/" + path)
	if err != nil {
		return errors.New("observer")
	}
	defer res.Body.Close()
	if res.StatusCode != 200 {
		return errors.New("observer_" + path)
	}
	return nil
}

func run() (err error) {
	t := &tap{next: http.DefaultTransport, init: make(chan time.Time, 1)}
	http.DefaultTransport = t
	limit := 8 * time.Second
	if os.Getenv("TTL") == "60" {
		limit = 0
	}
	ws, err := workspace.NewOpenSandboxWorkspace(workspace.OpenSandboxConfig{
		BaseURL: "http://" + os.Getenv("CONTROL"), APIKey: os.Getenv("CASE_KEY"), Image: os.Getenv("IMAGE"),
		WorkDir: "/tmp", Lease: 5 * time.Minute, CommandTimeout: limit,
	})
	if err != nil {
		return errors.New("create")
	}
	defer func() {
		if e := ws.Close(); e != nil {
			err = errors.Join(err, errors.New("delete"))
		}
	}()
	if err = observe("_ready"); err != nil {
		return err
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	start := time.Now()
	finish := make(chan error, 1)
	go func() {
		res, e := ws.Execute(ctx, os.Getenv("SCRIPT"))
		if e == nil && res.ExitCode != 0 {
			e = errors.New("exit_nonzero")
		}
		finish <- e
	}()
	var first time.Time
	select {
	case first = <-t.init:
	case <-time.After(5 * time.Second):
		return errors.New("init_timeout")
	}
	parallel := make(chan error, 1)
	go func() {
		r, e := ws.Execute(context.Background(), "printf running > /tmp/peer; sleep 2; printf peer-ok")
		if e != nil || r.ExitCode != 0 || r.Stdout != "peer-ok" {
			parallel <- errors.New("parallel")
			return
		}
		parallel <- nil
	}()
	if err = observe("_started"); err != nil {
		return err
	}
	cancelled := os.Getenv("MODE") != "normal"
	requested := time.Now()
	if cancelled {
		cancel()
	}
	var e error
	select {
	case e = <-finish:
	case <-time.After(12 * time.Second):
		return errors.New("command_timeout")
	}
	done := time.Now()
	if cancelled && !errors.Is(e, context.Canceled) {
		return errors.New("unexpected_cancel_result")
	}
	if !cancelled && e != nil {
		return errors.New("unexpected_normal_result")
	}
	if err = observe("_sample"); err != nil {
		return err
	}
	if err := <-parallel; err != nil {
		return err
	}
	data, err := ws.ReadFile(context.Background(), "/tmp/effect")
	if err != nil {
		return errors.New("file_read")
	}
	out, err := ws.Execute(context.Background(), "printf ready")
	if err != nil || out.ExitCode != 0 || out.Stdout != "ready" {
		return errors.New("follow_up")
	}
	t.mu.Lock()
	defer t.mu.Unlock()
	return json.NewEncoder(os.Stdout).Encode(map[string]any{
		"parallel": true, "interrupts": t.interrupts, "confirmed": t.confirmed,
		"init_ms": first.Sub(start).Milliseconds(), "signal_ms": requested.Sub(start).Milliseconds(),
		"return_ms": done.Sub(requested).Milliseconds(), "cancelled": errors.Is(e, context.Canceled),
		"effect": string(data), "follow_up": true,
	})
}

func main() {
	if e := run(); e != nil {
		fmt.Fprintf(os.Stderr, "STAGE %s\n", e)
		os.Exit(1)
	}
}
