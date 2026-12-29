package opensandbox

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"
)

func TestLiveBackgroundReceipt(t *testing.T) {
	endpoint := "http://127.0.0.1:44772"
	for _, path := range []string{"/code", "/command"} {
		for _, drop := range []bool{false, true} {
			for _, interrupt := range []bool{false, true} {
				t.Run(fmt.Sprintf("%s/drop=%t/interrupt=%t", path, drop, interrupt), func(t *testing.T) {
					ctx, cancel := context.WithTimeout(context.Background(), 12*time.Second)
					defer cancel()
					dir := t.TempDir()
					marker, release := filepath.Join(dir, "launch"), filepath.Join(dir, "release")
					var requests int32
					proxy := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
						if r.URL.Path != path || r.Method != "POST" {
							t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
							w.WriteHeader(400)
							return
						}
						atomic.AddInt32(&requests, 1)
						req, err := http.NewRequestWithContext(r.Context(), "POST", endpoint+path, r.Body)
						if err != nil {
							t.Error(err)
							w.WriteHeader(500)
							return
						}
						req.Header = r.Header.Clone()
						resp, err := http.DefaultClient.Do(req)
						if err != nil {
							t.Error(err)
							w.WriteHeader(502)
							return
						}
						defer resp.Body.Close()
						b, err := io.ReadAll(resp.Body)
						if err != nil || resp.StatusCode != 200 {
							t.Errorf("execd %d err=%v", resp.StatusCode, err)
							w.WriteHeader(502)
							return
						}
						pos := bytes.Index(b, []byte("execution_complete"))
						if pos < 0 || !bytes.Contains(b[:pos], []byte("init")) {
							t.Errorf("unexpected stream %.250s", b)
							w.WriteHeader(502)
							return
						}
						if drop {
							b = b[:bytes.LastIndexByte(b[:pos], '\n')+1]
						}
						w.Header().Set("Content-Type", resp.Header.Get("Content-Type"))
						_, _ = w.Write(b)
					}))
					defer proxy.Close()
					ci := newTestCodeInterpreter(t, proxy.URL)
					code := fmt.Sprintf("echo run >> %s; for i in $(seq 1 80); do test -e %s && exit 7; sleep .1; done; exit 8", marker, release)
					var x *Execution
					var err, errorWanted error
					if path == "/code" {
						x, err = ci.Execute(ctx, "background-command", code, nil)
						if drop {
							errorWanted = ErrIncompleteCode
						}
					} else {
						x, err = ci.Sandbox.RunCommandWithOpts(ctx, RunCommandRequest{Background: true, Command: code}, nil)
						if drop {
							errorWanted = ErrIncompleteCommand
						}
					}
					if !errors.Is(err, errorWanted) || x == nil || x.ID == "" || x.ExitCode != nil || x.Error != nil || (x.Complete == nil) != drop {
						t.Fatalf("startup got %+v err=%v, want %v", x, err, errorWanted)
					}
					service := NewExecdClient(endpoint, "tok")
					current, e := service.GetCommandStatus(ctx, x.ID)
					if e != nil || !current.Running || current.ExitCode != nil {
						t.Fatalf("status before release %+v %v", current, e)
					}
					if interrupt {
						deadline := time.Now().Add(2 * time.Second)
						for {
							data, readErr := os.ReadFile(marker)
							if readErr == nil && string(data) == "run\n" {
								break
							}
							if time.Now().After(deadline) {
								t.Fatal("command did not start before interrupt")
							}
							time.Sleep(10 * time.Millisecond)
						}
						if path == "/code" {
							e = service.InterruptCode(ctx, x.ID)
						} else {
							e = service.InterruptCommand(ctx, x.ID)
						}
						if e != nil {
							t.Fatal(e)
						}
					} else if e = os.WriteFile(release, []byte("go"), 0600); e != nil {
						t.Fatal(e)
					}
					for n := 0; n < 100; n++ {
						current, e = service.GetCommandStatus(ctx, x.ID)
						if e != nil {
							t.Fatal(e)
						}
						if !current.Running {
							break
						}
						time.Sleep(40 * time.Millisecond)
					}
					if current.Running || current.ExitCode == nil || (!interrupt && *current.ExitCode != 7) || (interrupt && (*current.ExitCode == 0 || *current.ExitCode == 7 || *current.ExitCode == 8)) {
						t.Fatalf("exit %+v err=%v", current, e)
					}
					b, err := os.ReadFile(marker)
					if err != nil || string(b) != "run\n" || atomic.LoadInt32(&requests) != 1 {
						t.Fatalf("submissions %d launches %q err=%v", requests, b, err)
					}
					t.Logf("LIVE path=%s drop=%t ack=%t running=true startup_exit=nil result=%v submissions=1 interrupt=%t actual_exit=%d", path, drop, x.Complete != nil, errorWanted, interrupt, *current.ExitCode)
				})
			}
		}
	}
}
