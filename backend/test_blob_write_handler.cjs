const test = require("node:test");
const assert = require("node:assert/strict");
const { createBlobWriteHandler } = require("./blob_write_handler.cjs");

function response() {
  return {
    headers: {}, statusCode: 0, body: "",
    setHeader(name, value) { this.headers[name] = value; },
    end(value) { this.body = value || ""; },
  };
}

function request({ method = "POST", path = "edge-latam/historico_partidos.json", etag, auth = "Bearer test-cron", body = Buffer.from('{"partidos":[]}') } = {}) {
  const headers = { authorization: auth, "x-edge-blob-path": path };
  if (etag !== undefined) headers["if-match"] = etag;
  return { method, headers, body };
}

const env = { VERCEL: "1", VERCEL_ENV: "production", CRON_SECRET: "test-cron" };

test("ETag existente llama al SDK oficial con ifMatch y solo el blob privado autorizado", async () => {
  let call;
  const handler = createBlobWriteHandler({
    env,
    put: async (...args) => { call = args; },
  });
  const res = response();
  await handler(request({ etag: '"v1"' }), res);
  assert.equal(res.statusCode, 200);
  assert.equal(call[0], "edge-latam/historico_partidos.json");
  assert.equal(call[1].toString(), '{"partidos":[]}');
  assert.equal(call[2].access, "private");
  assert.equal(call[2].allowOverwrite, true);
  assert.equal(call[2].ifMatch, '"v1"');
});

test("ausencia de ETag se mantiene create-only", async () => {
  let options;
  const handler = createBlobWriteHandler({ env, put: async (_path, _body, value) => { options = value; } });
  const res = response();
  await handler(request(), res);
  assert.equal(res.statusCode, 200);
  assert.equal(options.allowOverwrite, false);
  assert.equal(Object.hasOwn(options, "ifMatch"), false);
});

test("Preview, autenticación inválida y rutas no permitidas no llaman al SDK", async () => {
  let calls = 0;
  const handler = createBlobWriteHandler({ env, put: async () => { calls += 1; } });
  for (const [req, environment, expected] of [
    [request(), { ...env, VERCEL_ENV: "preview" }, 404],
    [request({ auth: "Bearer wrong" }), env, 403],
    [request({ path: "edge-latam/other.json" }), env, 400],
  ]) {
    const res = response();
    await createBlobWriteHandler({ env: environment, put: async () => { calls += 1; } })(req, res);
    assert.equal(res.statusCode, expected);
  }
  assert.equal(calls, 0);
});

test("fallo de precondición del SDK se conserva como HTTP 412", async () => {
  class BlobPreconditionFailedError extends Error {}
  const handler = createBlobWriteHandler({
    env,
    BlobPreconditionFailedError,
    put: async () => { throw new BlobPreconditionFailedError("etag mismatch"); },
  });
  const res = response();
  await handler(request({ etag: '"old"' }), res);
  assert.equal(res.statusCode, 412);
  assert.equal(JSON.parse(res.body).code, "BLOB_WRITE_ETAG_CONFLICT");
});
