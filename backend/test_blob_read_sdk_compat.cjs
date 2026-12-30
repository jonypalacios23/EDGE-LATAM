const test = require("node:test");
const assert = require("node:assert/strict");
const { MockAgent, getGlobalDispatcher, setGlobalDispatcher } = require("undici");
const { createBlobReadHandler } = require("./blob_read_handler.cjs");

const sdkPromise = import("@vercel/blob");
const body = Buffer.from('{"partidos":[]}');
const pathname = "edge-latam/historico_partidos.json";
const blobUrl = `https://store.private.blob.vercel-storage.com/${pathname}`;

function response() {
  return { headers: {}, statusCode: 0, body: null,
    setHeader(name, value) { this.headers[name] = value; }, end(data) { this.body = data; } };
}

test("SDK real: HEAD-GET-HEAD no-cache conserva ETag HEAD y acepta GET metadata.size=0", async () => {
  const sdk = await sdkPromise;
  const prior = getGlobalDispatcher();
  const agent = new MockAgent();
  agent.disableNetConnect();
  setGlobalDispatcher(agent);
  const oldToken = process.env.BLOB_READ_WRITE_TOKEN;
  const apiPool = agent.get("https://vercel.com");
  const objectPool = agent.get("https://store.private.blob.vercel-storage.com");
  const headPayload = JSON.stringify({
    url: blobUrl,
    downloadUrl: blobUrl,
    pathname,
    size: body.length,
    contentType: "application/json",
    contentDisposition: "inline",
    cacheControl: "private, max-age=60",
    uploadedAt: "2026-12-29T12:00:00.000Z",
    etag: '"head-write-etag"',
  });
  const headPath = /^\/api\/blob\?url=edge-latam%2Fhistorico_partidos\.json$/;
  apiPool.intercept({ method: "GET", path: headPath }).reply(200, headPayload, { headers: { "content-type": "application/json" } });
  apiPool.intercept({ method: "GET", path: headPath }).reply(200, headPayload, { headers: { "content-type": "application/json" } });
  objectPool.intercept({ method: "GET", path: /^\/edge-latam\/historico_partidos\.json\?cache=0$/ })
    .reply(200, body, { headers: { etag: '"get-read-etag"', "content-type": "application/json", "content-length": String(body.length), "last-modified": "Tue, 29 Dec 2026 12:00:00 GMT" } });

  try {
    process.env.BLOB_READ_WRITE_TOKEN = "vercel_blob_rw_store_test";
    let getOptions;
    const handler = createBlobReadHandler({
      env: { VERCEL: "1", VERCEL_ENV: "production", CRON_SECRET: "test-secret" },
      head: (...args) => sdk.head(...args),
      get: async (...args) => {
        getOptions = args[1];
        const result = await sdk.get(...args);
        return { ...result, blob: { ...result.blob, size: 0 } };
      },
    });
    const res = response();
    await handler({ method: "POST", headers: {
      authorization: "Bearer test-secret",
      "x-edge-blob-path": pathname,
      "x-edge-correlation-id": "c".repeat(32),
    } }, res);
    assert.equal(res.statusCode, 200, String(res.body));
    assert.equal(getOptions.useCache, false);
    assert.equal(res.headers["X-Edge-Blob-ETag"], '"head-write-etag"');
    assert.equal(res.headers["X-Edge-Blob-Body-SHA256"], require("node:crypto").createHash("sha256").update(body).digest("hex"));
    assert.equal(res.headers["Content-Length"], String(body.length));
    assert.equal(res.headers["X-Edge-Blob-HEAD-Size"], String(body.length));
    assert.deepEqual(res.body, body);
    agent.assertNoPendingInterceptors();
  } finally {
    await agent.close();
    setGlobalDispatcher(prior);
    if (oldToken === undefined) delete process.env.BLOB_READ_WRITE_TOKEN;
    else process.env.BLOB_READ_WRITE_TOKEN = oldToken;
  }
});
