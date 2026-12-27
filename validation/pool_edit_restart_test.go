package controller

import (
	"context"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
	"sigs.k8s.io/controller-runtime/pkg/cache"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/envtest"

	v1 "github.com/alibaba/OpenSandbox/sandbox-k8s/apis/sandbox/v1alpha1"
	"github.com/alibaba/OpenSandbox/sandbox-k8s/internal/utils/fieldindex"
)

func TestEditRestartAndNextRequest(t *testing.T) {
	env := &envtest.Environment{BinaryAssetsDirectory: os.Getenv("KUBEBUILDER_ASSETS"), CRDDirectoryPaths: []string{filepath.Join("..", "..", "config", "crd", "bases")}, ErrorIfCRDPathMissing: true}
	cfg, err := env.Start()
	require.NoError(t, err)
	defer func() { require.NoError(t, env.Stop()) }()
	api, err := client.New(cfg, client.Options{Scheme: testscheme})
	require.NoError(t, err)
	f := newStaleReleaseFixture(t, api)
	start := func() func() {
		ctx, stop := context.WithCancel(context.Background())
		indexed, err := cache.New(cfg, cache.Options{Scheme: testscheme})
		require.NoError(t, err)
		require.NoError(t, fieldindex.RegisterFieldIndexes(indexed))
		done := make(chan error, 1)
		go func() { done <- indexed.Start(ctx) }()
		deadline, cancel := context.WithTimeout(ctx, 15*time.Second)
		defer cancel()
		require.True(t, indexed.WaitForCacheSync(deadline))
		cached, err := client.New(cfg, client.Options{Scheme: testscheme, Cache: &client.CacheOptions{Reader: indexed}})
		require.NoError(t, err)
		f.r.Allocator = NewDefaultAllocator(cached, api)
		return func() { stop(); require.NoError(t, <-done) }
	}
	first := f.create("first")
	stop := start()
	require.Equal(t, first.Name, f.round(first).LatestAllocation[f.podKey.Name])
	first = f.latest(first)
	first.Spec.PoolRef = "target"
	require.NoError(t, api.Update(f.ctx, first))
	stop()
	stop = start()
	defer stop()
	target := f.pool.DeepCopy()
	target.Name = "target"
	reloaded, err := f.r.Allocator.GetPoolAllocation(f.ctx, target)
	require.NoError(t, err)
	require.Empty(t, reloaded)
	for i := 1; i <= 3; i++ {
		result := f.round(f.latest(first))
		t.Logf("after restart %d: reservations=%v idle=%v", i, result.LatestAllocation, result.IdlePods)
	}
	second := f.create("second")
	result := f.round(f.latest(first), second)
	a, err := parseSandboxAllocation(f.latest(first))
	require.NoError(t, err)
	b, err := parseSandboxAllocation(f.latest(second))
	require.NoError(t, err)
	t.Logf("source=%s first=%v second=%v store=%v", f.pool.Name, a.Pods, b.Pods, result.LatestAllocation)
	require.Equal(t, []string{f.podKey.Name}, a.Pods)
	if os.Getenv("EXPECT_OVERLAP") == "yes" {
		require.Equal(t, a.Pods, b.Pods)
		require.Equal(t, second.Name, result.LatestAllocation[f.podKey.Name])
	} else {
		require.Empty(t, b.Pods)
		require.Equal(t, first.Name, result.LatestAllocation[f.podKey.Name])
		require.Empty(t, result.IdlePods)
	}
}
