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

test("Preview bloquea lectura antes de llamar al SDK", async () => {
  let calls = 0;
  const handler = createBlobReadHandler({ env: { VERCEL: "1", VERCEL_ENV: "preview", CRON_SECRET: "test-secret" }, get: async () => { calls += 1; } });
  const res = response();
  await handler(request(), res);
  assert.equal(res.statusCode, 404);
  assert.equal(calls, 0);
});

test("la falta de autorización bloquea el SDK", async () => {
  let calls = 0;
  const handler = createBlobReadHandler({ env: { VERCEL: "1", VERCEL_ENV: "production", CRON_SECRET: "test-secret" }, get: async () => { calls += 1; } });
  const res = response();
  await handler(request({ auth: "" }), res);
  assert.equal(res.statusCode, 403);
  assert.equal(JSON.parse(res.body).code, "BLOB_READ_AUTH_REQUIRED");
  assert.equal(calls, 0);
});

test("solo permite paths allowlisted y GET privado sin caché", async () => {
  const calls = [];
  const stream = new ReadableStream({ start(controller) { controller.enqueue(Buffer.from('{"partidos":[]}')); controller.close(); } });
  const handler = createBlobReadHandler({
    env: { VERCEL: "1", VERCEL_ENV: "production", CRON_SECRET: "test-secret" },
    get: async (...args) => { calls.push(args); return { statusCode: 200, stream, blob: { etag: '"current"' } }; },
  });
  const res = response();
  await handler(request(), res);
  assert.equal(res.statusCode, 200);
  assert.equal(res.headers["X-Edge-Blob-ETag"], '"current"');
  assert.equal(res.headers["X-Edge-Blob-ETag-SHA256"], createHash("sha256").update('"current"').digest("hex"));
  assert.equal(res.headers["X-Edge-Blob-Body-SHA256"], createHash("sha256").update(Buffer.from('{"partidos":[]}')).digest("hex"));
  assert.equal(res.headers["Content-Encoding"], "identity");
  assert.equal(res.headers["Content-Length"], String(Buffer.byteLength('{"partidos":[]}')));
  assert.equal(res.headers["Cache-Control"], "no-store, no-transform");
  assert.equal(res.body.toString(), '{"partidos":[]}');
  assert.deepEqual(calls[0], ["edge-latam/historico_partidos.json", { access: "private", useCache: false }]);
});

test("Blob ausente usa código tipado sin transformar otros fallos en ausencia", async () => {
  const handler = createBlobReadHandler({
    env: { VERCEL: "1", VERCEL_ENV: "production", CRON_SECRET: "test-secret" },
    get: async () => null,
  });
  const res = response();
  await handler(request(), res);
  assert.equal(res.statusCode, 404);
  assert.equal(JSON.parse(res.body).code, "BLOB_READ_NOT_FOUND");
});

test("metadatos de tamaño discordantes se rechazan antes de devolver datos", async () => {
  const stream = new ReadableStream({ start(controller) { controller.enqueue(Buffer.from("body")); controller.close(); } });
  const handler = createBlobReadHandler({
    env: { VERCEL: "1", VERCEL_ENV: "production", CRON_SECRET: "test-secret" },
    get: async () => ({ statusCode: 200, stream, blob: { etag: '"v1"', size: 99 } }),
  });
  const res = response();
  await handler(request(), res);
  assert.equal(res.statusCode, 502);
  assert.equal(JSON.parse(res.body).code, "BLOB_READ_SIZE_METADATA_MISMATCH");
});
