const test = require("node:test");
const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { createBlobReadHandler } = require("./blob_read_handler.cjs");

function response() {
  return {
    headers: {}, statusCode: 0, body: null,
    setHeader(name, value) { this.headers[name] = value; },
    end(body) { this.body = body; },
  };
}

function request({ method = "POST", auth = "Bearer test-secret", pathname = "edge-latam/historico_partidos.json" } = {}) {
  return { method, headers: { authorization: auth, "x-edge-blob-path": pathname } };
}
const blobUrl = "https://n13rwa2ppxd8bmqd.private.blob.vercel-storage.com/edge-latam/historico_partidos.json";
function head(etag = '"head-v1"', size = Buffer.byteLength('{"partidos":[]}'), uploadedAt = new Date("2026-12-29T12:00:00Z")) {
  return { pathname: "edge-latam/historico_partidos.json", url: blobUrl, etag, size, uploadedAt };
}

test("Preview bloquea lectura antes de llamar al SDK", async () => {
  let calls = 0;
  const handler = createBlobReadHandler({ env: { VERCEL: "1", VERCEL_ENV: "preview", CRON_SECRET: "test-secret" }, get: async () => { calls += 1; }, head: async () => { calls += 1; } });
  const res = response();
  await handler(request(), res);
  assert.equal(res.statusCode, 404);
  assert.equal(calls, 0);
});

test("la falta de autorización bloquea el SDK", async () => {
  let calls = 0;
  const handler = createBlobReadHandler({ env: { VERCEL: "1", VERCEL_ENV: "production", CRON_SECRET: "test-secret" }, get: async () => { calls += 1; }, head: async () => { calls += 1; } });
  const res = response();
  await handler(request({ auth: "" }), res);
  assert.equal(res.statusCode, 403);
  assert.equal(JSON.parse(res.body).code, "BLOB_READ_AUTH_REQUIRED");
  assert.equal(calls, 0);
});

test("HEAD-GET-HEAD usa el ETag HEAD estable y valida bytes, ignorando GET metadata.size=0", async () => {
  const calls = [];
  const stream = new ReadableStream({ start(controller) { controller.enqueue(Buffer.from('{"partidos":[]}')); controller.close(); } });
  const handler = createBlobReadHandler({
    env: { VERCEL: "1", VERCEL_ENV: "production", CRON_SECRET: "test-secret" },
    head: async (...args) => { calls.push(["head", ...args]); return head(); },
    get: async (...args) => { calls.push(["get", ...args]); return { statusCode: 200, stream, blob: { pathname: "edge-latam/historico_partidos.json", url: blobUrl, etag: '"get-different"', size: 0 } }; },
  });
  const res = response();
  await handler(request(), res);
  assert.equal(res.statusCode, 200);
  assert.equal(res.headers["X-Edge-Blob-ETag"], '"head-v1"');
  assert.equal(res.headers["X-Edge-Blob-ETag-SHA256"], createHash("sha256").update('"head-v1"').digest("hex"));
  assert.equal(res.headers["X-Edge-Blob-Body-SHA256"], createHash("sha256").update(Buffer.from('{"partidos":[]}')).digest("hex"));
  assert.equal(res.headers["Content-Encoding"], "identity");
  assert.equal(res.headers["Content-Length"], String(Buffer.byteLength('{"partidos":[]}')));
  assert.equal(res.headers["X-Edge-Blob-HEAD-Size"], String(Buffer.byteLength('{"partidos":[]}')));
  assert.equal(res.headers["Cache-Control"], "no-store, no-transform");
  assert.equal(res.body.toString(), '{"partidos":[]}');
  assert.deepEqual(calls.map(call => call[0]), ["head", "get", "head"]);
  assert.deepEqual(calls[0].slice(1), ["edge-latam/historico_partidos.json", { access: "private" }]);
  assert.deepEqual(calls[1].slice(1), ["edge-latam/historico_partidos.json", { access: "private", useCache: false }]);
  assert.deepEqual(calls[2].slice(1), ["edge-latam/historico_partidos.json", { access: "private" }]);
});

test("cambios de ETag entre HEAD antes y después rechazan el cuerpo", async () => {
  const body = Buffer.from('{"partidos":[]}');
  let reads = 0;
  const handler = createBlobReadHandler({
    env: { VERCEL: "1", VERCEL_ENV: "production", CRON_SECRET: "test-secret" },
    head: async () => head(reads++ === 0 ? '"v1"' : '"v2"'),
    get: async () => ({ statusCode: 200, stream: new ReadableStream({ start(c) { c.enqueue(body); c.close(); } }), blob: { pathname: "edge-latam/historico_partidos.json", url: blobUrl, etag: '"get-v1"', size: 0 } }),
  });
  const res = response();
  await handler(request(), res);
  assert.equal(res.statusCode, 409);
  assert.equal(JSON.parse(res.body).code, "BLOB_READ_CONCURRENT_CHANGE");
});

test("cambios de tamaño durante HEAD-GET-HEAD rechazan el cuerpo", async () => {
  const body = Buffer.from('{"partidos":[]}');
  let reads = 0;
  const handler = createBlobReadHandler({
    env: { VERCEL: "1", VERCEL_ENV: "production", CRON_SECRET: "test-secret" },
    head: async () => head('"v1"', reads++ === 0 ? body.length : body.length + 1),
    get: async () => ({ statusCode: 200, stream: new ReadableStream({ start(c) { c.enqueue(body); c.close(); } }), blob: { pathname: "edge-latam/historico_partidos.json", url: blobUrl, etag: '"get-v1"', size: 0 } }),
  });
  const res = response();
  await handler(request(), res);
  assert.equal(res.statusCode, 409);
  assert.equal(JSON.parse(res.body).code, "BLOB_READ_CONCURRENT_CHANGE");
});

test("metadata temporal de GET discordante se rechaza antes de asociar el ETag HEAD", async () => {
  const body = Buffer.from('{"partidos":[]}');
  const handler = createBlobReadHandler({
    env: { VERCEL: "1", VERCEL_ENV: "production", CRON_SECRET: "test-secret" },
    head: async () => head(),
    get: async () => ({ statusCode: 200, stream: new ReadableStream({ start(c) { c.enqueue(body); c.close(); } }),
      blob: { pathname: "edge-latam/historico_partidos.json", url: blobUrl, etag: '"get-v1"', size: 0, uploadedAt: new Date("2026-12-29T12:00:01Z") } }),
  });
  const res = response();
  await handler(request(), res);
  assert.equal(res.statusCode, 409);
  assert.equal(JSON.parse(res.body).code, "BLOB_READ_CONCURRENT_CHANGE");
});

test("objeto borrado entre HEAD y GET se clasifica como cambio concurrente", async () => {
  const handler = createBlobReadHandler({
    env: { VERCEL: "1", VERCEL_ENV: "production", CRON_SECRET: "test-secret" },
    head: async () => head(),
    get: async () => null,
  });
  const res = response();
  await handler(request(), res);
  assert.equal(res.statusCode, 409);
  assert.equal(JSON.parse(res.body).code, "BLOB_READ_CONCURRENT_CHANGE");
});

test("metadatos de tamaño discordantes se rechazan antes de devolver datos", async () => {
  const stream = new ReadableStream({ start(controller) { controller.enqueue(Buffer.from("body")); controller.close(); } });
  const handler = createBlobReadHandler({
    env: { VERCEL: "1", VERCEL_ENV: "production", CRON_SECRET: "test-secret" },
    head: async () => head('"v1"', 99),
    get: async () => ({ statusCode: 200, stream, blob: { pathname: "edge-latam/historico_partidos.json", url: blobUrl, etag: '"get-v1"', size: 0 } }),
  });
  const res = response();
  await handler(request(), res);
  assert.equal(res.statusCode, 502);
  assert.equal(JSON.parse(res.body).code, "BLOB_READ_SIZE_METADATA_MISMATCH");
});
