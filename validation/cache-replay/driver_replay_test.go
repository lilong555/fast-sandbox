package firecracker

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"fast-sandbox/internal/artifacts"
	runtimecontract "fast-sandbox/internal/runtime/contract"
	agentpull "fast-sandbox/internal/runtime/firecracker/agent"
	"github.com/stretchr/testify/require"
)

func TestReplayDeliveryAfterGC(t *testing.T) {
	type config struct {
		wait          time.Duration
		count         int
		delay, budget time.Duration
		sameIndex     bool
	}
	cases := []config{
		{0, 1, 3 * time.Millisecond, 500 * time.Millisecond, false},
		{0, 2, 3 * time.Millisecond, 500 * time.Millisecond, true},
		{0, 2, 3 * time.Millisecond, 500 * time.Millisecond, false},
		{time.Millisecond, 2, 3 * time.Millisecond, 500 * time.Millisecond, false},
		{12 * time.Millisecond, 2, 3 * time.Millisecond, 500 * time.Millisecond, false},
		{0, 4, 3 * time.Millisecond, 500 * time.Millisecond, false},
		{0, 2, 0, 500 * time.Millisecond, false},
	}
	if os.Getenv("LONG_REPLAY") == "1" {
		cases = append(cases, config{0, 2, 3 * time.Millisecond, 5 * time.Second, false})
	}
	for _, c := range cases {
		t.Run(fmt.Sprintf("pins%d-lag%d-delay%d-budget%d-stable%t", c.count, c.wait.Milliseconds(), c.delay.Milliseconds(), c.budget.Milliseconds(), c.sameIndex), func(t *testing.T) {
			store := &fakeS3Store{objects: make(map[string][]byte)}
			publishE2EFixture(t, store, e2eImage)
			var indexes, artifactsRead atomic.Int64
			store.server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if strings.Contains(r.URL.Path, "/index/") {
					indexes.Add(1)
					if c.delay > 0 {
						time.Sleep(c.delay)
					}
				} else {
					artifactsRead.Add(1)
				}
				store.ServeHTTP(w, r)
			}))
			t.Cleanup(store.server.Close)
			root := t.TempDir()
			socket := startE2EAgent(t, root, store)
			clients := make([]*firecrackerBackendServices, c.count)
			for i := range clients {
				services := newFirecrackerBackendServices(BackendConfig{AgentSocket: socket, FastletNamespace: "tenant-a", FastletPodUID: fmt.Sprintf("pod-%d", i), ImageDeliveryAttemptTimeout: c.budget}, firecrackerConfigForTest(t, root), "")
				require.NoError(t, services.PullImage(t.Context(), e2eImage))
				clients[i] = services
			}
			require.Equal(t, int64(1), indexes.Load())
			original, ok, err := agentpull.CachedManifestDigest(root, e2eImage)
			require.NoError(t, err)
			require.True(t, ok)
			gone, err := garbageCollectImages(root, 1, nil)
			require.NoError(t, err)
			require.Equal(t, []string{imageKey(e2eImage)}, gone)
			require.NoFileExists(t, cachedManifestPath(root, e2eImage))
			indexKey := "index/" + imageKey(e2eImage) + ".json"
			store.mu.Lock()
			before := store.objects[indexKey]
			store.mu.Unlock()
			if !c.sameIndex {
				store.mu.Lock()
				indexPayload := store.objects[indexKey]
				store.mu.Unlock()
				var index map[string]string
				require.NoError(t, json.Unmarshal(indexPayload, &index))
				manifestKey := strings.TrimPrefix(index["manifestRef"], "s3://"+e2eBucket+"/"+e2ePrefix+"/")
				store.mu.Lock()
				manifestPayload := store.objects[manifestKey]
				store.mu.Unlock()
				document, err := artifacts.DecodeVMManifest(manifestPayload)
				require.NoError(t, err)
				document.Machine.VCPUCount++
				republished, err := artifacts.MarshalVMManifest(document)
				require.NoError(t, err)
				digest := hexSHA256Bytes(republished)
				index["artifactDigest"] = digest
				index["manifestRef"] = "s3://" + e2eBucket + "/" + e2ePrefix + "/" + digest[:16] + "/manifest.json"
				indexPayload, err = json.Marshal(index)
				require.NoError(t, err)
				store.mu.Lock()
				for _, name := range []string{"rootfs.ext4", "vmstate.snap", "memory.snap"} {
					store.objects[path.Join(digest[:16], name)] = store.objects[path.Join(path.Dir(manifestKey), name)]
				}
				store.objects[path.Join(digest[:16], "manifest.json")] = republished
				store.objects[indexKey] = indexPayload
				store.mu.Unlock()

			}
			indexes.Store(0)
			artifactsRead.Store(0)
			started := time.Now()
			for i, s := range clients {
				if i > 0 {
					time.Sleep(c.wait)
				}
				status, err := s.DeliverImage(t.Context(), e2eImage)
				require.NoError(t, err)
				require.Contains(t, []runtimecontract.ImageDeliveryStatus{runtimecontract.ImageDelivering, runtimecontract.ImageDelivered}, status)
			}
			var conflicts, expired, delivered int
			for _, s := range clients {
				s.mu.Lock()
				entry := s.imageDeliveries[imageKey(e2eImage)]
				s.mu.Unlock()
				if entry != nil {
					require.Eventually(t, func() bool { entry.mu.Lock(); defer entry.mu.Unlock(); return !entry.inFlight }, c.budget+3*time.Second, time.Millisecond)
				}
				status, err := s.DeliverImage(t.Context(), e2eImage)
				switch {
				case errors.Is(err, runtimecontract.ErrInvalidConfig):
					conflicts++
				case errors.Is(err, context.DeadlineExceeded):
					expired++
				case err == nil && status == runtimecontract.ImageDelivered:
					delivered++
				default:
					t.Fatalf("unexpected %v %v", status, err)
				}
			}
			took := time.Since(started)
			time.Sleep(30 * time.Millisecond)
			gets := indexes.Load()
			reads := artifactsRead.Load()
			time.Sleep(30 * time.Millisecond)
			require.Equal(t, gets, indexes.Load(), "traffic must stop after cancellation")
			require.Equal(t, reads, artifactsRead.Load())
			if c.sameIndex {
				require.Equal(t, c.count, delivered)
			} else {
				require.Equal(t, c.count, conflicts+expired)
				require.Zero(t, reads)
				require.NoFileExists(t, cachedManifestPath(root, e2eImage))
			}
			store.mu.Lock()
			store.objects[indexKey] = before
			store.mu.Unlock()
			ctx, cancel := context.WithTimeout(t.Context(), time.Second)
			defer cancel()
			require.NoError(t, clients[0].PullImage(ctx, e2eImage))
			restored, ok, err := agentpull.CachedManifestDigest(root, e2eImage)
			require.NoError(t, err)
			require.True(t, ok)
			require.Equal(t, original, restored)
			fmt.Printf("PIN_DELIVERY clients=%d lag_ms=%d delay_ms=%d deadline_ms=%d stable=%t gets=%d artifacts=%d conflicts=%d expired=%d delivered=%d elapsed_ms=%d quiet=true restored=true\n", c.count, c.wait.Milliseconds(), c.delay.Milliseconds(), c.budget.Milliseconds(), c.sameIndex, gets, reads, conflicts, expired, delivered, took.Milliseconds())
			if os.Getenv("OBSERVE_ONLY") != "1" && !c.sameIndex {
				require.Equal(t, c.count, conflicts)
				require.LessOrEqual(t, gets, int64(c.count))
			}
		})
	}
}
