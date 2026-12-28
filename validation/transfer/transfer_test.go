package agent

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"sync"
	"syscall"
	"testing"
	"time"

	"fast-sandbox/internal/artifacts"
	"fast-sandbox/internal/registryconfig"
	agentprotocol "fast-sandbox/internal/runtime/firecracker/agent/protocol"
	"github.com/stretchr/testify/require"
)

type obsTransport struct {
	mu                        sync.Mutex
	rt                        http.RoundTripper
	putBytes, getBytes        int64
	puts, gets, heads, failed int
	last                      string
}

func (o *obsTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	r, err := o.rt.RoundTrip(req)
	o.mu.Lock()
	defer o.mu.Unlock()
	if err != nil {
		o.failed++
		return r, err
	}
	if req.Method == "HEAD" {
		o.heads++
		if r.StatusCode != 200 && r.StatusCode != 404 {
			o.failed++
		}
		return r, err
	}
	if r.StatusCode/100 != 2 || req.ContentLength < 0 || r.ContentLength < 0 {
		o.failed++
	}
	if req.Method == "PUT" {
		o.putBytes += req.ContentLength
		o.puts++
		o.last = filepath.Base(req.URL.Path)
	}
	if req.Method == "GET" {
		o.getBytes += r.ContentLength
		o.gets++
	}
	return r, err
}
func TestReportNativeTransfer(t *testing.T) {
	for _, mode := range []string{"legacy", "chunked", "zstd"} {
		t.Run(mode, func(t *testing.T) {
			cfg := TransferConfig{Format: mode}
			if mode == "zstd" {
				cfg.Format = TransferFormatChunked
				cfg.Compression = TransferCompressionZstd
			}
			cred := registryconfig.Credential{Host: "publishing", Username: os.Getenv("AWS_ACCESS_KEY_ID"), Password: os.Getenv("AWS_SECRET_ACCESS_KEY")}
			cred.WriteUsername = cred.Username
			cred.WritePassword = cred.Password
			client, err := NewClient("s3://publishing/"+mode, cred, WithTransfer(cfg), WithEndpoint("http://127.0.0.1:19000"))
			require.NoError(t, err)
			transport := client.s3.http.Transport
			if transport == nil {
				transport = http.DefaultTransport
			}
			ctx, cancel := context.WithTimeout(t.Context(), 8*time.Minute)
			defer cancel()
			for n := 1; n <= 2; n++ {
				src := fmt.Sprintf("/fc/input/%d", n)
				stage := fmt.Sprintf("/fc/stage/%s/%d", mode, n)
				dest := fmt.Sprintf("/fc/output/%s/%d", mode, n)
				require.NoError(t, os.MkdirAll(stage, 0755))
				for _, name := range []string{"rootfs.ext4", "vmstate.snap", "memory.snap", "manifest.json", "SHA256SUMS"} {
					data, e := exec.Command("cp", "--reflink=always", filepath.Join(src, name), filepath.Join(stage, name)).CombinedOutput()
					require.NoError(t, e, "%s", data)
				}
				obs := &obsTransport{rt: transport}
				client.s3.http.Transport = obs
				client.s3.putHTTP.Transport = obs
				ms := func(start time.Time) float64 { return float64(time.Since(start).Microseconds()) / 1000 }
				t0 := time.Now()
				result, e := client.PublishImage(ctx, agentprotocol.PublishKindCheckpoint, "", stage)
				duration := ms(t0)
				require.NoError(t, e)
				require.Equal(t, "manifest.json", obs.last)
				ref := artifacts.CheckpointReference(result.ArtifactDigest)
				t1 := time.Now()
				err = client.PullCheckpoint(ctx, dest, ref, result.ManifestRef, result.ArtifactDigest)
				cold := ms(t1)
				require.NoError(t, err)
				require.Zero(t, obs.failed)
				logical, allocated := int64(0), int64(0)
				cached := imageDir(dest, ref)
				for _, name := range []string{"rootfs.ext4", "vmstate.snap", "memory.snap"} {
					target := name
					if name == "rootfs.ext4" {
						target = "rootfs.img"
					}
					path := filepath.Join(cached, target)
					data, e := exec.Command("cmp", filepath.Join(src, name), path).CombinedOutput()
					require.NoError(t, e, "%s", data)
					info, e := os.Stat(path)
					require.NoError(t, e)
					logical += info.Size()
					allocated += info.Sys().(*syscall.Stat_t).Blocks * 512
				}
				actual, err := os.ReadFile(filepath.Join(cached, "manifest.json"))
				require.NoError(t, err)
				require.Equal(t, result.ArtifactDigest, sha256Hex(actual))
				out := map[string]any{"mode": mode, "round": n, "logical": logical, "restored_allocated": allocated, "put_bytes": obs.putBytes, "get_bytes": obs.getBytes, "puts": obs.puts, "gets": obs.gets, "heads": obs.heads, "publish_ms": duration, "cold_ms": cold, "match": true, "manifest_last": true}
				gets := obs.gets
				t2 := time.Now()
				err = client.PullCheckpoint(ctx, dest, ref, result.ManifestRef, result.ArtifactDigest)
				out["warm_ms"] = ms(t2)
				require.NoError(t, err)
				require.Equal(t, gets, obs.gets)
				row, e := json.Marshal(out)
				require.NoError(t, e)
				fmt.Printf("TRANSFER_ROW %s\n", row)
				require.NoError(t, os.RemoveAll(stage))
				require.NoError(t, os.RemoveAll(dest))
			}
		})
	}
}
