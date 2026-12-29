describe.each(["internal", "http"] as const)("lifecycle: %s", (failure) => {
  it.each([false, true])("observe cleanup on creation or replacement (%s)", async (replace) => {
    const source = process.env.SOURCE;
    const { client, state } = await fixture(failure);
    state.fail = false;
    const previous = replace ? await client.createSession("fixture") : undefined;
    const target = replace ? "session-2" : "session-1";
    state.fail = true;
    const before = performance.now();
    const attempting = client.createSession("fixture");
    if (source === "main") {
      const accepted = await attempting;
      expect(accepted.tools).toEqual([]);
      expect(client.getSession("fixture")).toBe(accepted);
      if (previous) expect(state.terminated).toEqual(["session-1"]);
    } else {
      await expect(attempting).rejects.toMatchObject(
        failure === "internal" ? { code: -32603 } : { status: 503 }
      );
      expect(client.getSession("fixture")).toBe(previous ?? null);
      if (previous) {
        await expect(previous.callTool("ping", {})).resolves.toMatchObject({
          content: [{ type: "text", text: "pong" }]
        });
      }
    }
    const settledMs = performance.now() - before;
    const marked = () => ({ terminated: state.terminated.includes(target), closed: state.closed.includes(target) });
    const atReturn = marked();
    state.fail = false;
    const recovered = await client.createSession("fixture");
    await expect(recovered.callTool("ping", {})).resolves.toMatchObject({ content: [{ type: "text", text: "pong" }] });
    await client.close();
    const afterClose = performance.now();
    await new Promise(resolve => setTimeout(resolve, 2500));
    expect(client.activeSessions).toEqual([]);
    const released = source !== "own";
    console.log("OBSERVE", JSON.stringify({
      source, failure, replace, target, settledMs, atReturn, closedForMs: performance.now() - afterClose,
      afterRetryAndClose: marked(), opened: state.opened, deleted: state.terminated, closed: state.closed,
      retryCall: "pong"
    }));
    expect(atReturn.terminated).toBe(source === "all");
    expect(marked()).toEqual({ terminated: released, closed: released });
    const expected = state.opened.filter(id => released || id !== target).sort();
    expect([...state.terminated].sort()).toEqual(expected);
    expect([...state.closed].sort()).toEqual(expected);
  });
});
