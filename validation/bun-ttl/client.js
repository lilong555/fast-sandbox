const ca = await Bun.file(Bun.env.TEST_CA).text();
const start = performance.now();
const offsets = Bun.env.OFFSETS.split(",").map(Number);
const codes = [];
for (const [index, offset] of offsets.entries()) {
  await Bun.sleep(Math.max(0, offset - (performance.now() - start)));
  const response = await fetch("https://example.com/" + index, {
    tls: { ca },
    headers: { Authorization: "Bearer $MSB_KEY", Connection: "close" },
    keepalive: false,
    redirect: "error",
    signal: AbortSignal.timeout(6500),
  });
  if ((await response.text()) !== "ok") throw new Error("unexpected test response");
  codes.push(response.status);
  console.log("BUN_STATUS", index, Math.round(performance.now() - start), response.status);
}
if (!codes.every(s => s === 200 || s === 401)) throw new Error("unexpected status");
