package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/agentscope-ai/agentscope-go/v2/pkg/agentscope/workspace"
)

type commandResult struct {
	Code   int    `json:"code"`
	Stdout string `json:"stdout"`
	Stderr string `json:"stderr"`
}

type sample struct {
	Witness struct {
		Path string `json:"path"`
	} `json:"witness"`
	CWD      string `json:"cwd"`
	Commands []struct {
		Input  string        `json:"input"`
		Expect commandResult `json:"expect"`
	} `json:"commands"`
	File struct {
		Path  string `json:"path"`
		Bytes []byte `json:"bytes_base64"`
	} `json:"file"`
}

type observation struct {
	Upload   string `json:"upload_error,omitempty"`
	Commands []any  `json:"commands"`
	Witness  string `json:"witness"`
	File     []byte `json:"bytes_base64"`
}

func run() (err error) {
	var s sample
	raw, err := os.ReadFile("case.json")
	if err != nil || json.Unmarshal(raw, &s) != nil || len(s.Commands) != 2 || len(s.File.Bytes) == 0 {
		return errors.New("input")
	}
	host := os.Getenv("CONTROL")
	ws, err := workspace.NewOpenSandboxWorkspace(workspace.OpenSandboxConfig{
		BaseURL: "http://" + host, APIKey: os.Getenv("CASE_KEY"), Image: os.Getenv("IMAGE"),
		WorkDir: s.CWD, Lease: 5 * time.Minute, CommandTimeout: 15 * time.Second,
	})
	if err != nil {
		return errors.New("create")
	}
	defer func() {
		if e := ws.Close(); e != nil {
			err = errors.Join(err, errors.New("delete"))
		}
	}()
	// A separate observer checks the live resource before exchanging test data.
	res, err := (&http.Client{Timeout: 35 * time.Second}).Get("http://" + host + "/_ready")
	if err != nil {
		return errors.New("observer")
	}
	res.Body.Close()
	if res.StatusCode != 200 {
		return errors.New("not_ready")
	}
	ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
	defer cancel()
	var out observation
	for i, c := range s.Commands {
		r, e := ws.Execute(ctx, c.Input)
		if e != nil {
			if e.Error() == "opensandbox: command stream ended without a terminal event" {
				out.Commands = append(out.Commands, map[string]string{"error": "missing_terminal"})
				continue
			}
			return fmt.Errorf("execute_%d", i)
		}
		got := commandResult{r.ExitCode, r.Stdout, r.Stderr}
		out.Commands = append(out.Commands, got)
	}
	b, e := ws.ReadFile(ctx, s.Witness.Path)
	if e != nil {
		return errors.New("read_witness")
	}
	out.Witness = string(b)
	if e := ws.WriteFile(ctx, s.File.Path, s.File.Bytes); e != nil {
		if !strings.HasPrefix(e.Error(), "httpx: unexpected status 400:") {
			return errors.New("write")
		}
		out.Upload = "HTTP_400"
		return json.NewEncoder(os.Stdout).Encode(out)
	}
	out.File, err = ws.ReadFile(ctx, s.File.Path)
	if err != nil {
		return errors.New("read")
	}
	return json.NewEncoder(os.Stdout).Encode(out)
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintf(os.Stderr, "STAGE %v\n", err)
		os.Exit(1)
	}
}
