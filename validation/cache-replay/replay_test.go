package server

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"fast-sandbox/internal/registryconfig"
	agentpull "fast-sandbox/internal/runtime/firecracker/agent"
	api "fast-sandbox/internal/runtime/firecracker/agent/protocol"
	agentstate "fast-sandbox/internal/runtime/firecracker/agent/state"
	"github.com/stretchr/testify/require"
)

func TestConcurrentPinnedReplay(t *testing.T) {
	for _, n := range []int{1, 2, 8} {
		for _, delay := range []time.Duration{0, 3 * time.Millisecond} {
			t.Run(fmt.Sprintf("%d-%v", n, delay), func(t *testing.T) {
				dir := t.TempDir()
				require.NoError(t, seedCache(dir, testImage))
				root := filepath.Dir(agentpull.ImageRootfsPath(dir, testImage))
				var calls, unexpected atomic.Int64
				remote := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
					if r.Method != "GET" || !strings.HasPrefix(r.URL.Path, "/store/run/index/") {
						unexpected.Add(1)
						http.NotFound(w, r)
						return
					}
					calls.Add(1)
					if delay > 0 {
						time.Sleep(delay)
					}
					_ = json.NewEncoder(w).Encode(map[string]string{"image": testImage, "manifestRef": "s3://store/run/later/manifest.json", "artifactDigest": strings.Repeat("a", 64), "updatedAt": "2026-08-27T00:00:00Z"})
				}))
				defer remote.Close()
				rc, err := agentpull.NewClient("s3://store/run", registryconfig.Credential{Host: remote.URL, Username: "runner", Password: "loopback"})
				require.NoError(t, err)
				state, err := agentstate.New(dir)
				require.NoError(t, err)
				srv := NewService(rc, state, dir)
				payload := make([][]byte, n)
				for k := range n {
					id := identity(fmt.Sprint("pin-", k))
					id.PodUID = fmt.Sprintf("fastlet-%d", k)
					pin := api.PinImageRequest{Identity: id, Image: testImage}
					response, e := srv.PinImage(t.Context(), pin)
					require.NoError(t, e)
					require.True(t, response.Ready)
					require.NotEqual(t, strings.Repeat("a", 64), response.ManifestDigest)
					payload[k], err = json.Marshal(pin)
					require.NoError(t, err)
				}
				require.Zero(t, calls.Load())
				require.NoError(t, state.Close())
				require.NoError(t, os.RemoveAll(root))
				state, err = agentstate.New(dir)
				require.NoError(t, err)
				defer state.Close()
				socket := testSocketPath(t)
				server := New(NewService(rc, state, dir), socket)
				serverCtx, cancel := context.WithCancel(t.Context())
				done := make(chan struct{})
				go func() { defer close(done); _ = server.Serve(serverCtx) }()
				defer func() { cancel(); <-done }()
				require.Eventually(t, func() bool {
					conn, e := net.DialTimeout("unix", socket, 100*time.Millisecond)
					if e != nil {
						return false
					}
					return conn.Close() == nil
				}, 2*time.Second, time.Millisecond)
				client := &http.Client{Transport: &http.Transport{DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
					return (&net.Dialer{}).DialContext(ctx, "unix", socket)
				}}}
				defer client.CloseIdleConnections()
				var wg sync.WaitGroup
				transportErrors := make(chan error, n)
				statuses := make([]int, n)
				g := make(chan struct{})
				ctx, finish := context.WithTimeout(t.Context(), 350*time.Millisecond)
				defer finish()
				for k := range n {
					wg.Add(1)
					go func() {
						defer wg.Done()
						req, _ := http.NewRequestWithContext(ctx, http.MethodPost, "http://agent"+api.RoutePinImage, bytes.NewReader(payload[k]))
						<-g
						resp, e := client.Do(req)
						if e != nil {
							transportErrors <- e
							return
						}
						defer resp.Body.Close()
						statuses[k] = resp.StatusCode
					}()
				}
				start := time.Now()
				close(g)
				wg.Wait()
				close(transportErrors)
				for e := range transportErrors {
					require.ErrorIs(t, e, context.DeadlineExceeded)
				}
				fmt.Println("REPLAY", n, delay.Milliseconds(), calls.Load(), time.Since(start).Milliseconds(), statuses)
				require.Zero(t, unexpected.Load())
				require.Equal(t, n, state.Snapshot().PinCount)
				require.NoFileExists(t, filepath.Join(root, "manifest.json"))
				for _, status := range statuses {
					require.Equal(t, http.StatusConflict, status)
				}
			})
		}
	}
}
