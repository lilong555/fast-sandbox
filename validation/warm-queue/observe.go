package controllers

import (
	"fmt"
	"os"
	"time"

	"sigs.k8s.io/agent-sandbox/extensions/controllers/queue"
)

func timedPop(q queue.SandboxQueue, name string, choose func([]queue.SandboxKey) (queue.SandboxKey, bool), claim string) (queue.SandboxKey, bool) {
	var steps, n int
	var selection time.Duration
	start := time.Now()
	picked, ok := q.GetWithStrategy(name, func(items []queue.SandboxKey) (queue.SandboxKey, bool) {
		if steps == 0 {
			n = len(items)
		}
		steps++
		t := time.Now()
		k, found := choose(items)
		selection += time.Since(t)
		return k, found
	})
	total := time.Since(start)
	fmt.Fprintf(os.Stderr, "QMEASURE %s %s %d %d %d %d %t\n", name, claim, n, steps, selection.Nanoseconds(), total.Nanoseconds(), ok)
	return picked, ok
}
