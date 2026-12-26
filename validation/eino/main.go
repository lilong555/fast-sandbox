package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log"
	"os"
	"os/signal"
	"strings"
	"time"

	"github.com/cloudwego/eino/components/tool"
	"github.com/cloudwego/eino/components/tool/utils"
	"github.com/cloudwego/eino/compose"
	"github.com/cloudwego/eino/schema"
	cube "github.com/tencentcloud/CubeSandbox/sdk/go"
)

var timeout = flag.Duration("timeout", 10*time.Second, "command deadline")
var fail = flag.Bool("fail", false, "send a malformed quantity")

type Orders struct {
	CSV string `json:"csv" jsonschema:"required"`
}

const aggregate = `python3 - <<'PY'
import collections, csv, io, json, os
totals = collections.Counter()
for item, quantity in csv.reader(io.StringIO(os.environ["ORDERS"])):
    totals[item] += int(quantity)
print(json.dumps(totals, sort_keys=True))
PY`

func summarize(ctx context.Context, in Orders) (output string, err error) {
	client := cube.NewClient(cube.NewConfigFromEnv())
	defer client.Close()
	sb, err := client.Create(ctx, cube.CreateOptions{
		Timeout:             cube.DurationPtr(time.Minute),
		AllowInternetAccess: new(bool),
	})
	if err != nil {
		return "", err
	}
	defer func() {
		cleanup, cancel := context.WithTimeout(context.WithoutCancel(ctx), 10*time.Second)
		defer cancel()
		if e := sb.Kill(cleanup); e != nil {
			err = errors.Join(err, fmt.Errorf("kill %s: %w", sb.SandboxID, e))
		}
	}()
	log.Printf("sandbox=%s", sb.SandboxID)

	cmd, cancel := context.WithTimeout(ctx, *timeout)
	defer cancel()
	result, err := sb.Commands().Run(cmd, aggregate, cube.CommandOptions{
		Envs: map[string]string{"ORDERS": in.CSV},
	})
	if err != nil {
		return "", err
	}
	if result.ExitCode != 0 {
		return "", fmt.Errorf("exit %d: %s", result.ExitCode, result.Stderr)
	}
	return strings.TrimSpace(result.Stdout), nil
}

func main() {
	flag.Parse()
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	t, err := utils.InferTool("summarize", "Sum quantities by item from item,quantity CSV rows without a header", summarize)
	if err != nil {
		log.Fatal(err)
	}
	node, err := compose.NewToolNode(ctx, &compose.ToolsNodeConfig{Tools: []tool.BaseTool{t}})
	if err != nil {
		log.Fatal(err)
	}

	args := `{"csv":"tea,2\ncoffee,3\ntea,5"}`
	if *fail {
		args = `{"csv":"tea,invalid"}`
	}
	msg := schema.AssistantMessage("", []schema.ToolCall{{
		ID: "orders-1", Type: "function",
		Function: schema.FunctionCall{Name: "summarize", Arguments: args},
	}})
	replies, err := node.Invoke(ctx, msg)
	if err != nil {
		log.Fatal(err)
	}
	fmt.Println(replies[0].ToolCallID, replies[0].Content)
}
