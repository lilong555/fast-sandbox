//go:build linux && firecracker

package firecracker

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	agentprotocol "fast-sandbox/internal/runtime/firecracker/agent/protocol"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/stretchr/testify/require"

	apiv1alpha2 "fast-sandbox/api/v1alpha2"
	"fast-sandbox/internal/artifacts"

	fastletsandbox "fast-sandbox/internal/fastlet/sandbox"
	fastletapi "fast-sandbox/internal/protocol/fastlet"
	"fast-sandbox/internal/registryconfig"

	agentpull "fast-sandbox/internal/runtime/firecracker/agent"
	agentserver "fast-sandbox/internal/runtime/firecracker/agent/server"
	agentstate "fast-sandbox/internal/runtime/firecracker/agent/state"
)

type pinObserver struct {
	*agentserver.Service
	calls chan string
}

func (obs *pinObserver) PinImage(ctx context.Context, req agentprotocol.PinImageRequest) (agentprotocol.PinImageResponse, error) {
	obs.calls <- req.RequestID
	return obs.Service.PinImage(ctx, req)
}
func TestNativeWarmPullAndCreate(t *testing.T) {
	rootfs := os.Getenv("FC_PUBLISHING_GUEST_ROOTFS")
	if rootfs == "" {
		t.Skip("requires the native-publishing-guest ext4 fixture and Linux/KVM")
	}
	t.Setenv("FC_ROOTFS", rootfs)
	t.Setenv("FC_IMAGE_REF", "e2e:native-publishing-guest")
	t.Setenv("FAST_SANDBOX_OCI_ENABLED", "false")
	stateRoot := os.Getenv("FC_STATE_ROOT")
	require.NotEmpty(t, stateRoot)
	require.NoError(t, os.MkdirAll(stateRoot, 0o750))
	stateRoot, err := os.MkdirTemp(stateRoot, "publishing-")
	require.NoError(t, err)
	t.Setenv("FC_STATE_ROOT", stateRoot)
	t.Cleanup(func() {
		if t.Failed() {
			t.Logf("retained runtime evidence: %s", stateRoot)
			return
		}
		require.NoError(t, os.RemoveAll(stateRoot))
	})
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Minute)
	defer cancel()

	objects := t.TempDir()
	gate := make(chan struct{})
	var release sync.Once
	var puts, finishedPuts, gets, indexes, stopped atomic.Int64
	blocked := make(chan struct{}, 1)
	store := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		name := filepath.Join(objects, filepath.Clean("/"+r.URL.Path))
		switch r.Method {
		case http.MethodPut:
			puts.Add(1)
			defer finishedPuts.Add(1)
			if err := os.MkdirAll(filepath.Dir(name), 0o700); err != nil {
				http.Error(w, err.Error(), http.StatusInternalServerError)
				return
			}
			file, err := os.CreateTemp(filepath.Dir(name), ".upload-*")
			if err != nil {
				http.Error(w, err.Error(), http.StatusInternalServerError)
				return
			}
			defer os.Remove(file.Name())
			_, copyErr := io.Copy(file, r.Body)
			closeErr := file.Close()
			if copyErr != nil || closeErr != nil {
				http.Error(w, "upload failed", http.StatusInternalServerError)
				return
			}
			if err := os.Rename(file.Name(), name); err != nil {
				http.Error(w, err.Error(), http.StatusInternalServerError)
			}
		case http.MethodGet:
			gets.Add(1)
			if strings.Contains(r.URL.Path, "/index/") {
				n := indexes.Add(1)
				if n == 1 {
					http.NotFound(w, r)
					return
				}
				if n == 2 {
					blocked <- struct{}{}
					select {
					case <-gate:
					case <-r.Context().Done():
						stopped.Add(1)
						return
					}
				}
			}
			http.ServeFile(w, r, name)
		default:
			w.WriteHeader(http.StatusMethodNotAllowed)
		}
	}))
	defer store.Close()
	defer release.Do(func() { close(gate) })
	pull, err := agentpull.NewClient("s3://publishing/objects", registryconfig.Credential{
		Host: "publishing", Username: "reader", Password: "test", WriteUsername: "writer", WritePassword: "test",
	}, agentpull.WithEndpoint(store.URL))
	require.NoError(t, err)
	journal, err := agentstate.New(filepath.Join(t.TempDir(), "agent"))
	require.NoError(t, err)
	defer journal.Close()
	observed := &pinObserver{Service: agentserver.NewService(pull, journal, stateRoot), calls: make(chan string, 20)}
	server := agentserver.New(observed, testAgentSocketPath(t))
	serverCtx, stopServer := context.WithCancel(ctx)
	serverDone := make(chan error, 1)
	go func() { serverDone <- server.Serve(serverCtx) }()
	defer func() { stopServer(); <-serverDone }()
	require.Eventually(t, func() bool { _, err := os.Stat(server.SocketPath()); return err == nil }, 5*time.Second, 10*time.Millisecond)
	t.Setenv("FC_AGENT_SOCKET", server.SocketPath())

	env := newE2EEnvironment(t, 2, false)
	defer env.teardown()

	const target = "e2e:warm-shared"
	sourceDir := filepath.Join(stateRoot, imageCacheDir, imageKey(env.imageRef))
	require.NoError(t, os.Link(filepath.Join(sourceDir, rootfsImageName), filepath.Join(sourceDir, "rootfs.ext4")))
	require.NoError(t, artifacts.WriteSHA256SUMS(sourceDir, []string{"rootfs.ext4", vmstateSnapshotName, memorySnapshotName, "manifest.json"}, nil))
	_, err = pull.PublishImage(ctx, "", target, sourceDir)
	require.NoError(t, err)
	ready, err := agentpull.ImageReady(stateRoot, target)
	require.NoError(t, err)
	require.False(t, ready)
	manager, err := fastletsandbox.NewSandboxManagerWithBackend(env.backend.Backend, env.backend.Probe, fastletsandbox.SandboxManagerConfig{Capacity: 2, FastletPodUID: env.podUID, RuntimeName: apiv1alpha2.RuntimeFirecracker})
	require.NoError(t, err)
	defer manager.Close()
	runCtx, stop := context.WithCancel(ctx)
	done := make(chan struct{})
	go func() { defer close(done); manager.RunWarmImageLoop(runCtx) }()
	defer func() { release.Do(func() { close(gate) }); stop(); <-done }()
	set := func(seq int64, images []string) {
		t.Helper()
		_, e := manager.SyncWarmImages(&fastletapi.SyncWarmImagesRequest{PoolGeneration: seq, Images: images, Revision: fastletapi.WarmImagesRevision(images), FastletPodUID: env.podUID, ExpectedCacheEpoch: manager.CacheEpoch()})
		require.NoError(t, e)
	}
	pin := func() string {
		t.Helper()
		select {
		case k := <-observed.calls:
			return k
		case <-time.After(18 * time.Second):
			t.Fatal("pin request timeout")
			return ""
		}
	}
	set(1, []string{target})
	id := pin()
	require.Eventually(t, func() bool { s := manager.WarmImageStates(); return len(s) == 1 && s[0].State == "Failed" }, 9*time.Second, 20*time.Millisecond)
	failedAt := time.Now()
	require.Equal(t, id, pin())
	select {
	case <-blocked:
	case <-time.After(5 * time.Second):
		t.Fatal("missing retry")
	}
	delay := time.Since(failedAt)
	require.Greater(t, delay, 9*time.Second)
	spec := env.spec(1)
	spec.Desired.Image = target
	spec.Identity.RouteGeneration = 1
	env.created[0] = spec.Identity
	request := &fastletapi.CreateSandboxRequest{RequestID: "cold-request", Identity: spec.Identity, Sandbox: spec.Desired, SpecGeneration: 1}
	_, err = manager.CreateSandbox(ctx, request)
	require.NoError(t, err)
	require.Equal(t, id, pin())
	set(2, []string{})
	require.Empty(t, manager.WarmImageStates())
	time.Sleep(350 * time.Millisecond)
	set(3, []string{target})
	time.Sleep(350 * time.Millisecond)
	require.Equal(t, int64(0), stopped.Load())
	require.Empty(t, observed.calls)
	require.Equal(t, int64(2), indexes.Load())
	release.Do(func() { close(gate) })
	require.Eventually(t, func() bool { s := manager.WarmImageStates(); return len(s) == 1 && s[0].State == "Cached" }, 55*time.Second, 50*time.Millisecond)
	require.Eventually(t, func() bool {
		v, e := loadState(filepath.Join(stateRoot, sandboxStateDir, spec.Identity.SandboxUID))
		return e == nil && v.Allocation.Network.IP != ""
	}, 40*time.Second, 50*time.Millisecond)
	state, err := loadState(filepath.Join(stateRoot, sandboxStateDir, spec.Identity.SandboxUID))
	require.NoError(t, err)
	endpoint := "http://" + state.Allocation.Network.IP + ":44772/state"
	client := &http.Client{Timeout: 5 * time.Second, Transport: &http.Transport{Proxy: nil}}
	defer client.CloseIdleConnections()
	markerBytes := make([]byte, 32)
	_, err = rand.Read(markerBytes)
	require.NoError(t, err)
	marker := hex.EncodeToString(markerBytes)
	require.Eventually(t, func() bool {
		response, err := client.Post(endpoint, "text/plain", strings.NewReader(marker))
		if err != nil {
			return false
		}
		defer response.Body.Close()
		return response.StatusCode == http.StatusOK
	}, 15*time.Second, 50*time.Millisecond)
	readGuest := func(address string) map[string]string {
		t.Helper()
		response, err := client.Get(address)
		require.NoError(t, err)
		defer response.Body.Close()
		require.Equal(t, http.StatusOK, response.StatusCode)
		var result map[string]string
		require.NoError(t, json.NewDecoder(response.Body).Decode(&result))
		return result
	}
	before := readGuest(endpoint)
	require.Equal(t, marker, before["memory"])
	require.Equal(t, marker, before["disk"])
	require.NotEmpty(t, before["bootID"])

	require.Equal(t, int64(2), indexes.Load())
	require.EqualValues(t, 1, journal.Snapshot().PinCount)
	set(4, []string{})
	require.Empty(t, manager.WarmImageStates())
	require.Equal(t, before, readGuest(endpoint))
	_, err = manager.DeleteSandbox(&fastletapi.DeleteSandboxRequest{RequestID: "cleanup", Identity: spec.Identity})
	require.NoError(t, err)
	require.Eventually(t, func() bool {
		_, err := os.Stat(filepath.Join(stateRoot, sandboxStateDir, spec.Identity.SandboxUID))
		return os.IsNotExist(err)
	}, 15*time.Second, 100*time.Millisecond)
	t.Logf("verified shared delivery retry=%s index_gets=%d aborted=%d agent_pins_after_clear=%d guest_memory_disk=true cleaned=true", delay, indexes.Load(), stopped.Load(), journal.Snapshot().PinCount)
}
