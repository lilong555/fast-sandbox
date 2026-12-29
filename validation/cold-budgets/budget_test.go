package adapter_test

import (
	"context"
	"encoding/json"
	"github.com/alibaba/opensandbox/e2b-shim/internal/fakenative"
	"github.com/alibaba/opensandbox/e2b-shim/pkg/adapter"
	"github.com/alibaba/opensandbox/e2b-shim/pkg/native"
	"net/http"
	"testing"
	"time"
)

func TestReadinessBudgetBreakdown(t *testing.T) {
	for _, tc := range []struct {
		label                      string
		runningAfter, initDuration time.Duration
		reason                     string
	}{
		{"still-pending", 900 * time.Millisecond, 0, "sandbox_readiness_failed"},
		{"slow-init", 0, 900 * time.Millisecond, "envd_init_failed"},
		{"late-running", 460 * time.Millisecond, 350 * time.Millisecond, "envd_init_failed"},
		{"healthy", 80 * time.Millisecond, 80 * time.Millisecond, ""},
	} {
		t.Run(tc.label, func(t *testing.T) {
			started := time.Now()
			h := newHarness(t, harnessOpts{
				readinessTimeout:      650 * time.Millisecond,
				readinessPollInterval: 10 * time.Millisecond,
				observe: func(_ int, s *native.Sandbox) *native.Sandbox {
					if time.Since(started) < tc.runningAfter {
						s.Status.State = native.StatePending
					}
					return s
				},
			})
			h.fakeNative.SetTemplate(fakenative.TemplateSpec{ID: "native-tpl-base", Ready: true, InitialState: native.StateRunning})
			h.init.fn = func(ctx context.Context, req adapter.EnvdInitRequest) (*adapter.EnvdInitResult, error) {
				select {
				case <-ctx.Done():
					return nil, ctx.Err()
				case <-time.After(tc.initDuration):
					return &adapter.EnvdInitResult{EnvdVersion: req.ExpectedEnvdVersion}, nil
				}
			}
			resp, raw := h.do(t, http.MethodPost, "/compat/e2b/v2/sandboxes", testAdapterAPIKey, `{"templateID":"tpl-base"}`)
			if tc.reason != "" {
				assertAPIError(t, resp, raw, 503, tc.reason, true)
			} else if resp.StatusCode != 201 {
				t.Fatalf("create failed: %d", resp.StatusCode)
			}
			var row struct {
				Stages    map[string]int64 `json:"stages_ms"`
				ErrorCode string           `json:"error_code"`
				Deletion  string           `json:"native_delete"`
			}
			if err := json.Unmarshal([]byte(h.logs.String()), &row); err != nil {
				t.Fatal(err)
			}
			t.Logf("status=%d error=%s stages_ms=%v deletion=%s", resp.StatusCode, row.ErrorCode, row.Stages, row.Deletion)
			if row.ErrorCode != tc.reason || len(row.Stages) < 3 {
				t.FailNow()
			}
			if tc.reason == "" {
				d, _ := h.do(t, http.MethodDelete, "/compat/e2b/sandboxes/sbx-1", testAdapterAPIKey, "")
				if d.StatusCode != 204 {
					t.Fatalf("delete %d", d.StatusCode)
				}
			} else if row.Deletion != "accepted" {
				t.Fatal(row.Deletion)
			}
			st := h.fakeNative.Stats()
			if st.Create != 1 || st.Delete != 1 || st.ActiveSandboxes != 0 {
				t.Fatal("unexpected lifecycle", st)
			}
		})
	}
}
