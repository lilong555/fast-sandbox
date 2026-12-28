//go:build linux && firecracker

package firecracker

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/http"
	"os/exec"
	"syscall"

	"os"
	"path/filepath"
	"strings"
	"sync"

	"testing"
	"time"

	"github.com/stretchr/testify/require"

	apiv1alpha2 "fast-sandbox/api/v1alpha2"
	"fast-sandbox/internal/artifacts"
	fastletsandbox "fast-sandbox/internal/fastlet/sandbox"
	"fast-sandbox/internal/observability/observabilitytest"
	fastletapi "fast-sandbox/internal/protocol/fastlet"
	"fast-sandbox/internal/registryconfig"

	agentpull "fast-sandbox/internal/runtime/firecracker/agent"
	agentserver "fast-sandbox/internal/runtime/firecracker/agent/server"
	agentstate "fast-sandbox/internal/runtime/firecracker/agent/state"
)

type roundTransport struct {
	mu      sync.Mutex
	start   time.Time
	entries []map[string]any
}

func (r *roundTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	start := time.Now()
	resp, err := http.DefaultTransport.RoundTrip(req)
	status := 0
	n := req.ContentLength
	if resp != nil {
		status = resp.StatusCode
		if req.Method == "GET" {
			n = resp.ContentLength
		}
	}
	r.mu.Lock()
	r.entries = append(r.entries, map[string]any{"method": req.Method, "file": filepath.Base(req.URL.Path), "size": n, "status": status, "start_ms": start.Sub(r.start).Microseconds() / 1000, "elapsed_ms": float64(time.Since(start).Microseconds()) / 1000})
	r.mu.Unlock()
	return resp, err
}
func TestRoundTripS3(t *testing.T) {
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
	ctx, cancel := context.WithTimeout(t.Context(), 8*time.Minute)
	defer cancel()

	user, password := os.Getenv("AWS_ACCESS_KEY_ID"), os.Getenv("AWS_SECRET_ACCESS_KEY")
	transport := &roundTransport{start: time.Now()}
	pull, err := agentpull.NewClient("s3://publishing/objects", registryconfig.Credential{
		Host: "publishing", Username: user, Password: password, WriteUsername: user, WritePassword: password,
	}, agentpull.WithEndpoint("http://127.0.0.1:19000"), agentpull.WithHTTPClient(&http.Client{Transport: transport, Timeout: 3 * time.Minute}))
	require.NoError(t, err)
	journal, err := agentstate.New(filepath.Join(t.TempDir(), "agent"))
	require.NoError(t, err)
	defer journal.Close()
	server := agentserver.New(agentserver.NewService(pull, journal, stateRoot), testAgentSocketPath(t))
	serverCtx, stopServer := context.WithCancel(ctx)
	serverDone := make(chan error, 1)
	go func() { serverDone <- server.Serve(serverCtx) }()
	defer func() { stopServer(); <-serverDone }()
	require.Eventually(t, func() bool { _, err := os.Stat(server.SocketPath()); return err == nil }, 5*time.Second, 10*time.Millisecond)
	t.Setenv("FC_AGENT_SOCKET", server.SocketPath())

	env := newE2EEnvironment(t, 2, false)
	defer env.teardown()

	recorder := observabilitytest.Install(t)
	backend := env.backend.Backend
	cfg := fastletsandbox.SandboxManagerConfig{Capacity: 2, FastletPodUID: env.podUID, RuntimeName: apiv1alpha2.RuntimeFirecracker}
	manager, err := fastletsandbox.NewSandboxManagerWithBackend(backend, env.backend.Probe, cfg)
	require.NoError(t, err)
	defer func() { _ = manager.Close() }()
	spec := env.spec(1)
	spec.Identity.RouteGeneration = 1
	env.created[0] = spec.Identity
	request := &fastletapi.CreateSandboxRequest{RequestID: "publishing-source", Identity: spec.Identity, Sandbox: spec.Desired, SpecGeneration: 1}
	_, err = manager.CreateSandbox(ctx, request)
	require.NoError(t, err)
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

	for n := 1; n <= 2; n++ {
		transport.mu.Lock()
		transport.entries = nil
		transport.mu.Unlock()
		unique := fmt.Sprintf("publishing-checkpoint-%d", n)
		snapshot := &fastletapi.CreateSnapshotRequest{RequestID: unique, Identity: fastletapi.SnapshotIdentity{
			SnapshotUID: unique, Name: unique, Namespace: "e2e", Sandbox: request.Identity,
		}, Snapshot: fastletapi.SnapshotSpec{Kind: fastletapi.SnapshotKindCheckpoint, Mode: fastletapi.SnapshotModeFull}}

		cold := os.Getenv("COLD") == "1"
		start := time.Now()
		transport.start = start
		ms := func(t time.Duration) float64 { return float64(t.Microseconds()) / 1000 }
		row := map[string]any{"version": os.Getenv("VARIANT"), "cold": cold, "trial": os.Getenv("TRIAL")}
		accepted, err := manager.CreateSnapshot(ctx, snapshot)
		require.NoError(t, err)
		result := *accepted.Snapshot
		row["local_ms"] = ms(time.Since(start))
		require.True(t, result.LocalConsumable)
		require.Contains(t, []fastletapi.SnapshotPhase{fastletapi.SnapshotPhasePublishing, fastletapi.SnapshotPhaseSucceeded}, result.Phase)
		t.Logf("checkpoint %s local=%v phase=%v", result.SnapshotID, result.LocalConsumable, result.Phase)
		cache := filepath.Dir(cachedManifestPath(stateRoot, artifacts.CheckpointReference(result.ArtifactDigest)))
		publishDir := filepath.Join(stateRoot, snapshotStagingDir, env.podUID, result.SnapshotID)
		released, err := manager.DeleteSandboxContext(ctx, &fastletapi.DeleteSandboxRequest{Identity: request.Identity, ReleasePaused: true, WaitMillis: 15000})
		require.NoError(t, err)
		require.True(t, released.RuntimeReleased)
		require.Zero(t, released.Admission.Used)
		row["release_ms"] = ms(time.Since(start))
		require.Eventually(t, func() bool {
			status, err := manager.InspectSnapshot(&fastletapi.InspectSnapshotRequest{Identity: snapshot.Identity})
			return err == nil && status.Snapshot.Phase == fastletapi.SnapshotPhaseSucceeded
		}, 3*time.Minute, 10*time.Millisecond)
		row["durable_ms"] = ms(time.Since(start))
		logical, blocks := int64(0), int64(0)
		for _, path := range []string{rootfsImageName, vmstateSnapshotName, memorySnapshotName, "manifest.json"} {
			info, e := os.Stat(filepath.Join(cache, path))
			require.NoError(t, e)
			logical += info.Size()
			blocks += info.Sys().(*syscall.Stat_t).Blocks * 512
			if path == rootfsImageName {
				row["rootfs"] = info.Size()
			}
		}
		row["logical"] = logical
		row["allocated"] = blocks
		dest := fmt.Sprintf("/fc/input/%d", n)
		require.NoError(t, os.MkdirAll(dest, 0755))
		for _, name := range []string{rootfsImageName, vmstateSnapshotName, memorySnapshotName, "manifest.json"} {
			dst := name
			if name == rootfsImageName {
				dst = "rootfs.ext4"
			}
			v, e := exec.Command("cp", "--reflink=always", filepath.Join(cache, name), filepath.Join(dest, dst)).CombinedOutput()
			require.NoError(t, e, "%s", v)
		}
		fmt.Printf("EXPORT %d %s\n", n, result.ManifestRef)
		_, err = manager.DeleteSnapshot(ctx, &fastletapi.DeleteSnapshotRequest{Identity: snapshot.Identity})
		require.NoError(t, err)
		require.NoDirExists(t, publishDir)
		if cold {
			require.NoError(t, os.RemoveAll(cache))
		}
		restore := *request
		restore.Identity.InstanceGeneration++
		restore.Identity.AssignmentAttempt++
		restore.Identity.RouteGeneration++
		restore.Identity.RuntimeInstanceID += "-restored"
		restore.RequestID += "-restored"
		restore.SpecGeneration++
		restore.Sandbox.Restore = &fastletapi.RestoreSpec{ManifestRef: result.ManifestRef, ArtifactDigest: result.ArtifactDigest}

		restore.Sandbox.LocalOnly = false
		started := time.Now()
		response, e := manager.CreateSandbox(ctx, &restore)
		require.NoError(t, e)
		t.Logf("restore disposition %s", response.Disposition)
		env.created = append(env.created, restore.Identity)
		row["restore_ack_ms"] = ms(time.Since(started))
		var ip string
		require.Eventually(t, func() bool {
			st, e := loadState(filepath.Join(stateRoot, sandboxStateDir, restore.Identity.SandboxUID))
			if e != nil || st.Allocation.Network.IP == "" {
				return false
			}
			ip = st.Allocation.Network.IP
			return true
		}, 2*time.Minute, 10*time.Millisecond)
		row["ip_ms"] = ms(time.Since(started))
		after := readGuest("http://" + ip + ":44772/state")
		row["first_ms"] = ms(time.Since(started))
		require.Equal(t, before, after)
		if n == 1 {
			endpoint = "http://" + ip + ":44772/state"
			marker = "changed-" + marker
			response, e := client.Post(endpoint, "text/plain", strings.NewReader(marker))
			require.NoError(t, e)
			require.Equal(t, http.StatusOK, response.StatusCode)
			response.Body.Close()
			before = readGuest(endpoint)
			require.Equal(t, marker, before["memory"])
			require.Equal(t, marker, before["disk"])
			require.Equal(t, after["bootID"], before["bootID"])
			request = &restore
			continue
		}
		fin, err := manager.DeleteSandboxContext(ctx, &fastletapi.DeleteSandboxRequest{Identity: restore.Identity, WaitMillis: 15000})
		require.NoError(t, err)
		require.True(t, fin.RuntimeReleased)
		require.Zero(t, fin.Admission.Used)
		require.NoDirExists(t, filepath.Join(stateRoot, sandboxStateDir, restore.Identity.SandboxUID))
		transport.mu.Lock()
		entries := append([]map[string]any{}, transport.entries...)
		transport.mu.Unlock()
		gets := int64(0)
		puts := int64(0)
		for _, ent := range entries {
			require.Equal(t, 200, ent["status"], "%v", ent)
			if ent["method"] == "GET" {
				gets += ent["size"].(int64)
			} else {
				puts += ent["size"].(int64)
			}
		}
		row["get_bytes"] = gets
		row["put_bytes"] = puts
		row["transfers"] = entries
		if cold {
			require.GreaterOrEqual(t, gets, logical)
		} else {
			require.Zero(t, gets)
		}
		require.GreaterOrEqual(t, puts, logical)
		spans := map[string]float64{}
		for _, s := range recorder.Ended() {
			if s.StartTime().Before(start) {
				continue
			}
			name := s.Name()
			if strings.Contains(name, "snapshot") || strings.Contains(name, "publish") || strings.Contains(name, "dump") || strings.Contains(name, "restore") || strings.Contains(name, "checkpoint") || strings.Contains(name, "capture") {
				spans[name] += ms(s.EndTime().Sub(s.StartTime()))
			}
		}
		row["spans"] = spans
		row["trace_count"] = len(recorder.Ended())
		row["guest_bytes"] = int64(384 << 20)
		row["release_to_durable_ms"] = row["durable_ms"].(float64) - row["release_ms"].(float64)
		require.GreaterOrEqual(t, len(entries), 5)
		row["first_to_last_put_ms"] = float64(entries[4]["start_ms"].(int64)-entries[0]["start_ms"].(int64)) + entries[4]["elapsed_ms"].(float64)
		require.Equal(t, "manifest.json", entries[4]["file"])
		require.Equal(t, "PUT", entries[4]["method"])
		require.Equal(t, int64(3<<30), row["rootfs"])
		row["marker_ok"] = true
		output, e := json.Marshal(row)
		require.NoError(t, e)
		fmt.Printf("KVM_ROW %s\n", output)
	}
}
