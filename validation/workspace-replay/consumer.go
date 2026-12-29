package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"
	"time"

	"github.com/agentscope-ai/agentscope-go/v2/pkg/agentscope/workspace"
)

type cases struct {
	CWD      string `json:"cwd"`
	Commands []struct {
		Input string `json:"input"`
	} `json:"commands"`
	File struct {
		Path  string `json:"path"`
		Bytes []byte `json:"bytes_base64"`
	} `json:"file"`
}

func run() (err error) {
	var c cases
	data, err := os.ReadFile("fixture.json")
	if err != nil || json.Unmarshal(data, &c) != nil || len(c.Commands) != 2 {
		return errors.New("fixture input")
	}
	w, err := workspace.NewOpenSandboxWorkspace(workspace.OpenSandboxConfig{
		BaseURL: "http://" + os.Getenv("CONTROL"), SandboxID: "fixture", APIKey: "test-only",
		WorkDir: c.CWD, CommandTimeout: 15 * time.Second,
	})
	if err != nil {
		return err
	}
	defer func() { err = errors.Join(err, w.Close()) }()
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	var answers []any
	for _, cmd := range c.Commands {
		out, e := w.Execute(ctx, cmd.Input)
		if e != nil {
			if !strings.Contains(e.Error(), "without a terminal event") {
				return e
			}
			answers = append(answers, map[string]string{"error": "missing_terminal"})
			continue
		}
		answers = append(answers, map[string]any{"code": out.ExitCode, "stdout": out.Stdout, "stderr": out.Stderr})
	}
	result := map[string]any{"commands": answers}
	err = w.WriteFile(ctx, c.File.Path, c.File.Bytes)
	if err != nil {
		if !strings.Contains(err.Error(), "unexpected status 400") {
			return err
		}
		result["upload_error"] = "HTTP_400"
	} else {
		blob, e := w.ReadFile(ctx, c.File.Path)
		if e != nil {
			return e
		}
		result["bytes_base64"] = blob
	}
	return json.NewEncoder(os.Stdout).Encode(result)
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
