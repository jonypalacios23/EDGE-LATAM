const test = require("node:test");
const assert = require("node:assert/strict");
const { MockAgent, getGlobalDispatcher, setGlobalDispatcher } = require("undici");
const { createBlobReadHandler } = require("./blob_read_handler.cjs");

const sdkPromise = import("@vercel/blob");

function response() {
  return { headers: {}, statusCode: 0, body: null,
    setHeader(name, value) { this.headers[name] = value; }, end(body) { this.body = body; } };
}

test("SDK @vercel/blob instalado realiza lectura privada origin con cache=0", async () => {
  const sdk = await sdkPromise;
  const prior = getGlobalDispatcher();
  const agent = new MockAgent();
  agent.disableNetConnect();
  setGlobalDispatcher(agent);
  const oldToken = process.env.BLOB_READ_WRITE_TOKEN;
  process.env.BLOB_READ_WRITE_TOKEN = "vercel_blob_rw_store_test";
  let providerError;
  const pool = agent.get("https://store.private.blob.vercel-storage.com");
  pool.intercept({ method: "GET", path: /\/edge-latam\/historico_partidos\.json\?cache=0/ })
    .reply(200, Buffer.from('{"partidos":[]}'), {
      headers: {
        etag: '"fresh-origin-etag"',
        "content-type": "application/json",
        "content-length": "15",
        "last-modified": "Tue, 29 Dec 2026 12:00:00 GMT",
      },
    });
  try {
    const handler = createBlobReadHandler({
      env: { VERCEL: "1", VERCEL_ENV: "production", CRON_SECRET: "test-secret" },
      get: async (...args) => {
        try { return await sdk.get(...args); }
        catch (error) { providerError = error; throw error; }
      },
    });
    const res = response();
    await handler({ method: "POST", headers: {
      authorization: "Bearer test-secret",
      "x-edge-blob-path": "edge-latam/historico_partidos.json",
      "x-edge-correlation-id": "c".repeat(32),
    } }, res);
    assert.equal(res.statusCode, 200, providerError ? `${providerError.name}: ${providerError.message}` : `SDK read failed; code=${res.body}`);
    assert.equal(res.headers["X-Edge-Blob-ETag"], '"fresh-origin-etag"');
    assert.equal(res.headers["X-Edge-Blob-ETag-SHA256"], require("node:crypto").createHash("sha256").update('"fresh-origin-etag"').digest("hex"));
    assert.equal(res.headers["X-Edge-Blob-Body-SHA256"], require("node:crypto").createHash("sha256").update(Buffer.from('{"partidos":[]}')).digest("hex"));
    assert.equal(res.headers["Content-Encoding"], "identity");
    assert.equal(res.body.toString(), '{"partidos":[]}');
    agent.assertNoPendingInterceptors();
  } finally {
    await agent.close();
    setGlobalDispatcher(prior);
    if (oldToken === undefined) delete process.env.BLOB_READ_WRITE_TOKEN;
    else process.env.BLOB_READ_WRITE_TOKEN = oldToken;
  }
});
