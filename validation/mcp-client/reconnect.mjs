import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { PassThrough } from "node:stream";
import { setImmediate, setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import {
  MCPSession,
  StdioConnector,
} from "./repo/libraries/typescript/packages/client/dist/index.js";

assert.equal(process.env.MCP_USE_ANONYMIZED_TELEMETRY, "false");
const directory = mkdtempSync(join(tmpdir(), "mcp-review3023-smoke-"));
const journal = join(directory, "children.txt");
writeFileSync(journal, "");
const pids = () =>
  readFileSync(journal, "utf8").split("\n").filter(Boolean).map(Number);
const alive = (pid) => {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    if (error.code === "ESRCH") return false;
    throw error;
  }
};
async function until(predicate, label) {
  const deadline = Date.now() + 3000;
  while (!predicate()) {
    assert.ok(Date.now() < deadline, label);
    await delay(5);
  }
}

const errlog = new PassThrough();
const connector = new StdioConnector({
  command: process.execPath,
  args: [
    fileURLToPath(
      new URL(
        "./repo/libraries/typescript/packages/client/tests/fixtures/session-close-stdio-server.mjs",
        import.meta.url
      )
    ),
    journal,
  ],
  errlog,
});
const session = new MCPSession(connector);
const result = { node: process.version, cycles: [], status: "running" };
let release;
let initialization;
try {
  await session.initialize();
  const listenerCount = errlog.listenerCount("error");
  for (let cycle = 0; cycle < 30; cycle++) {
    const oldPid = pids().at(-1);
    const oldClient = connector.client;
    const close = oldClient.close.bind(oldClient);
    const gate = new Promise((resolve) => (release = resolve));
    oldClient.close = async () => {
      await gate;
      await close();
    };
    const previous = oldClient.onclose;
    const closed = new Promise((resolve) => {
      oldClient.onclose = () => {
        previous?.();
        resolve();
      };
    });
    const mode = cycle % 2 === 0 ? "idle" : "in-flight";
    if (mode === "idle") process.kill(oldPid, "SIGTERM");
    else await assert.rejects(session.callTool("exit", {}), /Connection closed/);
    await closed;
    assert.equal(connector.client, oldClient);

    let settled = false;
    initialization = Promise.all([session.initialize(), session.initialize()]);
    void initialization.then(
      () => (settled = true),
      () => (settled = true)
    );
    await setImmediate();
    assert.equal(settled, false);
    assert.equal(pids().length, cycle + 1);
    release();
    await initialization;
    initialization = undefined;
    release = undefined;

    const newPid = pids().at(-1);
    assert.notEqual(newPid, oldPid);
    assert.notEqual(connector.client, oldClient);
    assert.equal(pids().length, cycle + 2);
    assert.equal(session.isConnected, true);
    assert.equal(errlog.listenerCount("error"), listenerCount);
    assert.equal(
      (await session.callTool("ping", {})).content[0].text,
      String(newPid)
    );
    await until(() => !alive(oldPid), "Old process did not exit");
    const entry = { cycle, mode, oldPid, newPid, cleanupWaitVerified: true };
    result.cycles.push(entry);
    console.log(JSON.stringify(entry));
  }
  result.status = "passed";
} finally {
  release?.();
  await initialization?.catch(() => {});
  await session.disconnect();
  await until(() => pids().every((pid) => !alive(pid)), "Process cleanup failed");
  assert.equal(errlog.listenerCount("error"), 0);
  result.cleanup = { pids: pids(), allExited: true, errorListeners: 0 };
  assert.equal(result.cleanup.pids.length,31);
  console.log("STDIO_DONE",JSON.stringify(result.cleanup));
  errlog.destroy();
  rmSync(directory, { recursive: true, force: true });
}
