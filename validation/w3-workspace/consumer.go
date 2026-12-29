package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"
	"time"

	"github.com/agentscope-ai/agentscope-go/v2/pkg/agentscope/workspace"
)

type operation struct {
	Op     string
	Script string
	Path   string
	Bytes  []byte `json:"bytes_base64"`
}

func replay() (err error) {
	var fixture struct {
		CWD        string
		Sequences  map[string][]string
		Operations map[string]operation
	}
	raw, err := os.ReadFile("case.json")
	if err != nil {
		return err
	}
	if err := json.Unmarshal(raw, &fixture); err != nil {
		return err
	}
	w, err := workspace.NewOpenSandboxWorkspace(workspace.OpenSandboxConfig{
		BaseURL: "http://" + os.Getenv("CONTROL"), SandboxID: "fixture", APIKey: "test-only",
		WorkDir: fixture.CWD, CommandTimeout: 15 * time.Second,
	})
	if err != nil {
		return err
	}
	defer func() { err = errors.Join(err, w.Close()) }()
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()

	results := map[string]any{}
	for _, id := range fixture.Sequences["direct"] {
		input := fixture.Operations[id]
		switch input.Op {
		case "exec":
			out, err := w.Execute(ctx, input.Script)
			if err != nil {
				if !strings.Contains(err.Error(), "without a terminal event") {
					return err
				}
				results[id] = map[string]string{"error": "missing_terminal"}
				return json.NewEncoder(os.Stdout).Encode(results)
			}
			results[id] = map[string]any{"exit": out.ExitCode, "stdout": out.Stdout, "stderr": out.Stderr}
		case "upload":
			if err := w.WriteFile(ctx, input.Path, input.Bytes); err != nil {
				return err
			}
		case "download":
			data, err := w.ReadFile(ctx, input.Path)
			if err != nil {
				return err
			}
			results[id] = map[string]string{"sha256": fmt.Sprintf("%x", sha256.Sum256(data))}
		case "delete":
			return json.NewEncoder(os.Stdout).Encode(results)
		default:
			return fmt.Errorf("unknown operation %q", input.Op)
		}
	}
	return errors.New("sequence missing delete")
}

func main() {
	if err := replay(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
