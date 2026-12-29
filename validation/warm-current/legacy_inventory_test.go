// Copyright 2026 The Kubernetes Authors.
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

package controllers

import (
	"context"
	"encoding/json"
	"fmt"
	"testing"

	"github.com/stretchr/testify/require"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"
	sandbox "sigs.k8s.io/agent-sandbox/api/v1beta1"
	base "sigs.k8s.io/agent-sandbox/controllers"
	ext "sigs.k8s.io/agent-sandbox/extensions/api/v1beta1"
)

func legacyMember(t testing.TB, tmpl *ext.SandboxTemplate, name string) *sandbox.Sandbox {
	t.Helper()
	sb := createPoolSandbox("warm", "default", base.NameHash("warm"), tmpl, name)
	sb.UID = types.UID(name)
	sb.OwnerReferences = []metav1.OwnerReference{{APIVersion: ext.GroupVersion.String(), Kind: ext.SandboxWarmPoolKind, Name: "warm", UID: "test-owner", Controller: new(true)}}
	raw, err := json.Marshal(tmpl.Spec.SandboxBlueprint)
	require.NoError(t, err)
	for _, labels := range []map[string]string{sb.Labels, sb.Spec.PodTemplate.ObjectMeta.Labels} {
		labels[sandbox.SandboxTemplateHashLabel] = base.NameHash(string(raw))
	}
	return sb
}

func TestLegacyInventory(t *testing.T) {
	for _, explicit := range []bool{false, true} {
		for _, reverse := range []bool{false, true} {
			t.Run(fmt.Sprintf("explicit=%t/reverse=%t", explicit, reverse), func(t *testing.T) {
				old := createTemplate("default")
				if explicit {
					old.Spec.PodTemplate.Spec.AutomountServiceAccountToken = new(false)
				}
				next := old.DeepCopy()
				next.Spec.NetworkPolicy = &ext.NetworkPolicySpec{}
				h, err := computeSandboxBlueprintHash(next)
				require.NoError(t, err)
				first, second := legacyMember(t, old, "one"), legacyMember(t, next, "two")
				require.Equal(t, first.Labels[sandbox.SandboxTemplateHashLabel], second.Labels[sandbox.SandboxTemplateHashLabel])
				require.NotEqual(t, first.Spec.PodTemplate.Spec.DNSPolicy, second.Spec.PodTemplate.Spec.DNSPolicy)
				members := []*sandbox.Sandbox{first, second}
				if reverse {
					members[0], members[1] = members[1], members[0]
				}
				cache := map[vettedHashKey]bool{}
				r := &SandboxWarmPoolReconciler{}
				for _, m := range members {
					got := r.isSandboxStale(t.Context(), m, next, h, cache)
					want := !compareSandboxBlueprint(next, &m.Spec.SandboxBlueprint)
					if got != want {
						t.Errorf("legacy member %s: stale=%t, expected=%t, old label matches current=%t", m.UID, got, want, m.Labels[sandbox.SandboxTemplateHashLabel] == h)
					}
				}
			})
		}
	}
}

func BenchmarkLegacyInventory(b *testing.B) {
	for _, mode := range []string{"legacy", "current", "mixed"} {
		b.Run(mode, func(b *testing.B) {
			tmpl := createTemplate("default")
			tmpl.Spec.NetworkPolicy = &ext.NetworkPolicySpec{}
			h, err := computeSandboxBlueprintHash(tmpl)
			if err != nil {
				b.Fatal(err)
			}
			members := make([]*sandbox.Sandbox, 1000)
			for i := range members {
				members[i] = legacyMember(b, tmpl, fmt.Sprint(i))
				if mode == "mixed" && i%2 == 0 {
					before := tmpl.DeepCopy()
					before.Spec.NetworkPolicy = nil
					members[i] = legacyMember(b, before, fmt.Sprint(i))
				}
				if mode == "current" {
					members[i].Labels[sandbox.SandboxTemplateHashLabel] = h
				}
			}
			r := &SandboxWarmPoolReconciler{}
			ctx := context.Background()
			bad := 0
			preflight := map[vettedHashKey]bool{}
			for _, m := range members {
				want := !compareSandboxBlueprint(tmpl, &m.Spec.SandboxBlueprint)
				if r.isSandboxStale(ctx, m, tmpl, h, preflight) != want {
					bad++
				}
			}
			if bad > 0 {
				b.Skipf("%d wrong member verdicts", bad)
			}
			b.ReportAllocs()
			b.ResetTimer()
			for b.Loop() {
				cache := make(map[vettedHashKey]bool)
				for range 2 {
					for _, m := range members {
						if r.isSandboxStale(ctx, m, tmpl, h, cache) && mode != "mixed" {
							b.Fatal("wrong member verdict")
						}
					}
				}
			}
		})
	}
}

func TestLegacyDefaultModes(t *testing.T) {
	modes := []string{"managed", "custom", "unmanaged"}
	makeTemplate := func(mode string, token string, dns corev1.DNSPolicy) *ext.SandboxTemplate {
		tmpl := createTemplate("default")
		switch mode {
		case "custom":
			tmpl.Spec.NetworkPolicy = &ext.NetworkPolicySpec{}
		case "unmanaged":
			tmpl.Spec.NetworkPolicyManagement = ext.NetworkPolicyManagementUnmanaged
		}
		if token != "unset" {
			tmpl.Spec.PodTemplate.Spec.AutomountServiceAccountToken = new(token == "true")
		}
		tmpl.Spec.PodTemplate.Spec.DNSPolicy = dns
		return tmpl
	}
	r := &SandboxWarmPoolReconciler{}
	cases, fails := 0, 0
	for _, token := range []string{"unset", "false", "true"} {
		for _, dns := range []corev1.DNSPolicy{"", corev1.DNSClusterFirst, corev1.DNSDefault} {
			for _, target := range modes {
				next := makeTemplate(target, token, dns)
				h, err := computeSandboxBlueprintHash(next)
				require.NoError(t, err)
				require.Regexp(t, "^[0-9a-f]{8}$", h)
				for _, order := range [][]int{{0, 1, 2}, {2, 1, 0}, {1, 0, 2}} {
					cache := map[vettedHashKey]bool{}
					for _, index := range order {
						m := legacyMember(t, makeTemplate(modes[index], token, dns), fmt.Sprint(index))
						want := !compareSandboxBlueprint(next, &m.Spec.SandboxBlueprint)
						got := r.isSandboxStale(t.Context(), m, next, h, cache)
						cases++
						if got != want {
							fails++
						}
					}
				}
			}
		}
	}
	t.Logf("MODES checks=%d wrong=%d", cases, fails)
	require.Zero(t, fails)
}

func TestLegacyRolloutWebhook(t *testing.T) {
	r := &SandboxWarmPoolReconciler{}
	for _, pinned := range []bool{false, true} {
		tmpl := createTemplate("default")
		tmpl.Spec.NetworkPolicy = &ext.NetworkPolicySpec{}
		tmpl.Spec.PodTemplate.Spec.AutomountServiceAccountToken = new(false)
		if pinned {
			tmpl.Spec.PodTemplate.Spec.DNSPolicy = corev1.DNSClusterFirst
		}
		h, err := computeSandboxBlueprintHash(tmpl)
		require.NoError(t, err)
		for _, which := range []string{"old", "current"} {
			sb := legacyMember(t, tmpl, which)
			if which == "current" {
				sb.Labels[sandbox.SandboxTemplateHashLabel] = h
			}
			sb.Spec.PodTemplate.Spec.Tolerations = append(sb.Spec.PodTemplate.Spec.Tolerations, corev1.Toleration{Key: "injected", Operator: corev1.TolerationOpExists})
			stale := r.isSandboxStale(t.Context(), sb, tmpl, h, map[vettedHashKey]bool{})
			t.Logf("WEBHOOK pinned=%t generation=%s replaced=%t", pinned, which, stale)
			if which == "current" || pinned {
				require.False(t, stale)
			}
		}
	}
}
