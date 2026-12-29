import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { describe, expect, it, onTestFinished, vi } from "vitest";
import { BrowserMCPClient } from "../../../src/core/browser.js";

type Failure = "internal" | "http";

async function fixture(failure: Failure) {
  const state = { fail: true, opened: [] as string[], closed: [] as string[], terminated: [] as string[] };
  const sessions = new Map<string, { opened: Promise<void>; markOpened: () => void }>();
  const owned: { client?: BrowserMCPClient } = {};

  async function handle(request: IncomingMessage, response: ServerResponse) {
    const id = request.headers["mcp-session-id"] as string;
    if (request.method === "GET") {
      response.writeHead(200, { "content-type": "text/event-stream" });
      response.flushHeaders();
      state.opened.push(id);
      response.once("close", () => state.closed.push(id));
      sessions.get(id)!.markOpened();
      return;
    }
    if (request.method === "DELETE") {
      state.terminated.push(id);
      response.writeHead(200).end();
      return;
    }
    const chunks: Buffer[] = [];
    for await (const chunk of request) chunks.push(Buffer.from(chunk));
    const message = JSON.parse(Buffer.concat(chunks).toString("utf8"));
    if (message.id === undefined) {
      response.writeHead(202).end();
      return;
    }
    const reply = (payload: object) => {
      response.writeHead(200, { "content-type": "application/json" });
      response.end(JSON.stringify({ jsonrpc: "2.0", id: message.id, ...payload }));
    };
    if (message.method === "initialize") {
      const sessionId = `session-${sessions.size + 1}`;
      let markOpened!: () => void;
      const opened = new Promise<void>((resolve) => { markOpened = resolve; });
      sessions.set(sessionId, { opened, markOpened });
      response.setHeader("mcp-session-id", sessionId);
      reply({ result: {
        protocolVersion: "2025-11-25", capabilities: { tools: {} },
        serverInfo: { name: "cleanup-combination", version: "1.0.0" },
      } });
    } else if (message.method === "tools/list") {
      // Ensure an actual stream exists before exercising cleanup.
      await sessions.get(id)!.opened;
      if (state.fail && failure === "http") {
        response.writeHead(503).end("Tool registry unavailable");
      } else if (state.fail) {
        reply({ error: { code: -32603, message: "Tool registry unavailable", data: { operation: "tools/list" } } });
      } else {
        reply({ result: { tools: [{ name: "ping", inputSchema: { type: "object", properties: {} } }] } });
      }
    } else if (message.method === "tools/call") {
      reply({ result: { content: [{ type: "text", text: "pong" }] } });
    } else {
      reply({ error: { code: -32601, message: "Method not found" } });
    }
  }

  const server = createServer((request, response) => {
    void handle(request, response).catch((error: Error) => response.destroy(error));
  });
  onTestFinished(async () => {
    try { await owned.client?.close(); }
    finally {
      server.closeAllConnections();
      if (server.listening) await new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
    }
  });
  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("No fixture port");
  const client = new BrowserMCPClient({ mcpServers: { fixture: {
    url: `http://127.0.0.1:${address.port}/mcp`, protocolNegotiation: "legacy", oauth: false,
    reconnectionOptions: { maxRetries: 0 }, defaultRequestOptions: { timeout: 5000 },
  } } });
  owned.client = client;
  return { client, state };
}

describe.each([
  ["internal", { code: -32603, data: { operation: "tools/list" } }],
  ["http", { status: 503 }],
] as const)("discovery errors with #2804 and #3023: %s", (failure, error) => {
  it("terminates the failed session and its real stream, then permits recovery", async () => {
    const { client, state } = await fixture(failure);
    await expect(client.createSession("fixture")).rejects.toMatchObject(error);
    expect(client.activeSessions).toEqual([]);
    expect(state.opened).toEqual(["session-1"]);
    expect(state.terminated).toEqual(["session-1"]);
    await vi.waitFor(() => expect(state.closed).toEqual(["session-1"]));

    state.fail = false;
    const recovered = await client.createSession("fixture");
    await expect(recovered.callTool("ping", {})).resolves.toMatchObject({ content: [{ type: "text", text: "pong" }] });
    await client.close();
    expect(state.terminated).toEqual(["session-1", "session-2"]);
    await vi.waitFor(() => expect(state.closed).toEqual(["session-1", "session-2"]));
  });

  it("terminates only the failed replacement and preserves the active tool session", async () => {
    const { client, state } = await fixture(failure);
    state.fail = false;
    const previous = await client.createSession("fixture");
    state.fail = true;
    await expect(client.createSession("fixture")).rejects.toMatchObject(error);
    expect(client.getSession("fixture")).toBe(previous);
    expect(client.activeSessions).toEqual(["fixture"]);
    expect(state.opened).toEqual(["session-1", "session-2"]);
    expect(state.terminated).toEqual(["session-2"]);
    await vi.waitFor(() => expect(state.closed).toEqual(["session-2"]));
    await expect(previous.callTool("ping", {})).resolves.toMatchObject({ content: [{ type: "text", text: "pong" }] });
    await client.close();
    expect(state.terminated).toEqual(["session-2", "session-1"]);
    await vi.waitFor(() => expect(state.closed).toEqual(["session-2", "session-1"]));
  });
});
