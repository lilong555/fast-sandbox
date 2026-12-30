// SPDX-License-Identifier: Apache-2.0
package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

const concurrency = 64
const batch = 1024
const blocks = 3
const workerSlots = 16
const serviceCost = 25 * time.Millisecond

type answer struct {
	ID  string `json:"sandbox_id"`
	Ret struct {
		Code int `json:"ret_code"`
	} `json:"ret"`
}
type replica struct {
	url    string
	cmd    *exec.Cmd
	input  io.WriteCloser
	output *bytes.Buffer
}
type cell struct{ masters, nodes int }
type result struct {
	Dialect, Mode                                                string
	Masters, Nodes, Block, N, Concurrency, Calls, Accepted, Busy int
	Mean, P50, P95, P99, Rate                                    float64
}

var dispatches atomic.Uint64
var clients = &http.Client{Transport: &http.Transport{MaxIdleConns: 256, MaxIdleConnsPerHost: 128}, Timeout: 15 * time.Second}

func ensure(b bool, msg any) {
	if !b {
		panic(msg)
	}
}
func check(err error) {
	if err != nil {
		panic(err)
	}
}
func start(endpoints []string, index, masters int) replica {
	dir := os.Getenv("RUNNER_TEMP")
	out := &bytes.Buffer{}
	file := filepath.Join(dir, fmt.Sprintf("replica%d", index))
	_ = os.Remove(file)
	cmd := exec.Command(filepath.Join(dir, "master.test"), "-test.run=^TestCreateReplica$", "-test.timeout=15m")
	cmd.Env = append(os.Environ(), "REPLICA_TEST=local-only", fmt.Sprintf("START_ID=%d", index),
		"ENDPOINTS="+strings.Join(endpoints, ","), "PORT_FILE="+file, fmt.Sprintf("CONNECTIONS=%d", 64/masters))
	cmd.Stdout = out
	cmd.Stderr = out
	in, err := cmd.StdinPipe()
	check(err)
	check(cmd.Start())
	for i := 0; i < 100; i++ {
		if b, err := os.ReadFile(file); err == nil && strings.HasPrefix(string(b), "http://127.0.0.1:") {
			return replica{string(b), cmd, in, out}
		}
		time.Sleep(60 * time.Millisecond)
	}
	_ = in.Close()
	_ = cmd.Wait()
	panic(fmt.Sprint("replica launch failed ", out.String()))
}
func (r replica) stop() {
	check(r.input.Close())
	if err := r.cmd.Wait(); err != nil {
		panic(r.output.String())
	}
}
func run(servers []replica, c cell, block int, mode string, prior []string, record bool) []string {
	n := batch
	if !record {
		n = 128
	}
	if mode == "same" {
		n = concurrency
	}
	latencies := make([]int64, n)
	ids := make([]string, n)
	codes := make([]int, n)
	var cursor atomic.Int32
	var wg sync.WaitGroup
	begin := make(chan struct{})
	for caller := 0; caller < concurrency; caller++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			<-begin
			for {
				i := int(cursor.Add(1)) - 1
				if i >= n {
					return
				}
				master := i % len(servers)
				if mode == "replay" {
					master = (master + 1) % len(servers)
				}
				path := "/cube/sandbox"
				if mode != "plain" {
					path += "/idempotent"
				}
				body := fmt.Sprintf("{\"requestID\":\"%s-%d-%d\",\"annotations\":{\"cube.master.appsnapshot.template.id\":\"sample\"}}", mode, block, i)
				req, err := http.NewRequest(http.MethodPost, servers[master].url+path, strings.NewReader(body))
				check(err)
				req.Header.Set("Content-Type", "application/json")
				if mode != "plain" {
					key := fmt.Sprintf("probe-%d-%d-%d-%d", c.masters, c.nodes, block, i)
					if mode == "same" {
						key = fmt.Sprintf("cohort-%d-%d-%d", c.masters, c.nodes, block)
					}
					req.Header.Set("Idempotency-Key", key)
					req.Header.Set("X-Cube-Idempotency-Scope", "anonymous")
					req.Header.Set("X-Cube-Idempotency-Path", "/sandboxes")
				}
				t0 := time.Now()
				resp, err := clients.Do(req)
				check(err)
				raw, err := io.ReadAll(resp.Body)
				check(err)
				check(resp.Body.Close())
				latencies[i] = time.Since(t0).Nanoseconds()
				var a answer
				check(json.Unmarshal(raw, &a))
				ensure(resp.StatusCode == 200 && (a.Ret.Code == 200 || mode == "same" && a.Ret.Code == 130651), fmt.Sprintf("%s returned %d %d at %d: %.190s", mode, resp.StatusCode, a.Ret.Code, i, raw))
				if a.Ret.Code == 200 {
					ensure(a.ID != "", "empty ID")
				}
				if mode == "replay" {
					ensure(a.ID == prior[i], "mismatched replay")
				}
				ids[i], codes[i] = a.ID, a.Ret.Code
			}
		}()
	}
	before := dispatches.Load()
	t0 := time.Now()
	close(begin)
	wg.Wait()
	elapsed := time.Since(t0)
	unique := map[string]int{}
	busy := 0
	for i, id := range ids {
		if codes[i] == 130651 {
			busy++
			continue
		}
		unique[id]++
	}
	count := int(dispatches.Load() - before)
	expected := n
	if mode == "same" {
		expected = 1
	}
	ensure(len(unique) == expected, fmt.Sprint(mode, len(unique), expected))
	if mode == "replay" {
		expected = 0
	}
	ensure(count == expected, fmt.Sprint(mode, count, expected))
	if !record {
		return ids
	}
	file := fmt.Sprintf("%d-%d-%d-%s.json", c.masters, c.nodes, block, mode)
	b, err := json.Marshal(latencies)
	check(err)
	check(os.WriteFile(filepath.Join(os.Getenv("RUNNER_TEMP"), "data", file), b, 0600))
	sort.Slice(latencies, func(i, j int) bool { return latencies[i] < latencies[j] })
	pct := func(p int) float64 { return float64(latencies[(n*p+99)/100-1]) / 1e6 }
	sum := int64(0)
	for _, v := range latencies {
		sum += v
	}
	v := result{os.Getenv("DIALECT"), mode, c.masters, c.nodes, block, n, concurrency, count, n - busy, busy, float64(sum) / float64(n) / 1e6, pct(50), pct(95), pct(99), float64(n) / elapsed.Seconds()}
	b, err = json.Marshal(v)
	check(err)
	fmt.Println("LOAD_RESULT", string(b))
	return ids
}
func measure(c cell) {
	var urls []string
	for i := 0; i < c.nodes; i++ {
		slots := make(chan struct{}, workerSlots)
		worker := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			slots <- struct{}{}
			defer func() { <-slots }()
			body, err := io.ReadAll(r.Body)
			check(err)
			ensure(len(body) == 32, "worker expected one ID")
			dispatches.Add(1)
			time.Sleep(serviceCost)
			_, err = w.Write(body)
			check(err)
		}))
		defer worker.Close()
		urls = append(urls, worker.URL)
	}
	var servers []replica
	for i := 0; i < c.masters; i++ {
		server := start(urls, i, c.masters)
		defer server.stop()
		servers = append(servers, server)
	}
	defer clients.CloseIdleConnections()
	run(servers, c, 0, "plain", nil, false)
	run(servers, c, 0, "unique", nil, false)
	for i := 1; i <= blocks; i++ {
		var prior []string
		if (i+c.nodes+c.masters)%2 == 0 {
			run(servers, c, i, "plain", nil, true)
			prior = run(servers, c, i, "unique", nil, true)
		} else {
			prior = run(servers, c, i, "unique", nil, true)
			run(servers, c, i, "plain", nil, true)
		}
		run(servers, c, i, "replay", prior, true)
		run(servers, c, i, "same", nil, true)
	}
}
func main() {
	ensure(os.Getenv("RUNNER_ENVIRONMENT") == "github-hosted" && os.Getenv("GITHUB_REPOSITORY") == "lilong555/fast-sandbox", "runner")
	fmt.Println("FIXTURE 64 clients; 16 slots/endpoint; 25ms synthetic service time; 64 DB slots across replica processes")
	matrix := []cell{{1, 1}, {4, 4}, {2, 1}, {2, 4}, {4, 1}, {1, 4}}
	if os.Getenv("DIALECT") == "postgres" {
		for i, j := 0, len(matrix)-1; i < j; i, j = i+1, j-1 {
			matrix[i], matrix[j] = matrix[j], matrix[i]
		}
	}
	for _, c := range matrix {
		measure(c)
	}
	fmt.Println("REPLICAS_STOPPED")
}
