const test = require("node:test");
const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { createBlobWriteHandler } = require("./blob_write_handler.cjs");

function response() {
  return {
    headers: {}, statusCode: 0, body: "",
    setHeader(name, value) { this.headers[name] = value; },
    end(value) { this.body = value || ""; },
  };
}

function request({ method = "POST", path = "edge-latam/historico_partidos.json", etag, auth = "Bearer test-cron", body = Buffer.from('{"partidos":[]}') } = {}) {
  const headers = {
    authorization: auth,
    "x-edge-blob-path": path,
    "x-edge-blob-body-sha256": createHash("sha256").update(body).digest("hex"),
  };
  headers["x-edge-correlation-id"] = "a".repeat(32);
  if (etag !== undefined) {
    headers["x-edge-blob-etag"] = etag;
    headers["x-edge-blob-etag-sha256"] = createHash("sha256").update(etag, "utf8").digest("hex");
  }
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

test("Error genérico del proveedor no se clasifica como conflicto ETag", async () => {
  const handler = createBlobWriteHandler({ env, put: async () => { throw new Error("temporary provider failure"); } });
  const res = response();
  await handler(request({ etag: '"v1"' }), res);
  assert.equal(res.statusCode, 502);
  assert.equal(JSON.parse(res.body).code, "BLOB_WRITE_PROVIDER_FAILED");
});

test("el ETag opaco se entrega idéntico al SDK sin usar If-Match en el puente", async () => {
  const opaque = 'W/"opaque-v1, exact"';
  let options;
  const req = request({ etag: opaque });
  assert.equal(req.headers["if-match"], undefined);
  const handler = createBlobWriteHandler({ env, put: async (_path, _body, value) => { options = value; } });
  const res = response();
  await handler(req, res);
  assert.equal(res.statusCode, 200);
  assert.equal(options.ifMatch, opaque);
});

test("huella ETag incorrecta se rechaza antes del SDK", async () => {
  let calls = 0;
  const req = request({ etag: '"v1"' });
  req.headers["x-edge-blob-etag-sha256"] = "0".repeat(64);
  const handler = createBlobWriteHandler({ env, put: async () => { calls += 1; } });
  const res = response();
  await handler(req, res);
  assert.equal(res.statusCode, 400);
  assert.equal(JSON.parse(res.body).code, "BLOB_WRITE_ETAG_TRANSPORT_MISMATCH");
  assert.equal(calls, 0);
});

test("el encabezado HTTP If-Match heredado se rechaza en el puente", async () => {
  let calls = 0;
  const req = request();
  req.headers["if-match"] = '"v1"';
  const handler = createBlobWriteHandler({ env, put: async () => { calls += 1; } });
  const res = response();
  await handler(req, res);
  assert.equal(res.statusCode, 400);
  assert.equal(JSON.parse(res.body).code, "BLOB_WRITE_LEGACY_ETAG_HEADER_REJECTED");
  assert.equal(calls, 0);
});

test("el cuerpo alterado en tránsito se rechaza antes de Blob", async () => {
  let calls = 0;
  const req = request();
  req.body = Buffer.from('{"partidos":[{"fixture_id":1}]}');
  const handler = createBlobWriteHandler({ env, put: async () => { calls += 1; } });
  const res = response();
  await handler(req, res);
  assert.equal(res.statusCode, 400);
  assert.equal(JSON.parse(res.body).code, "BLOB_WRITE_BODY_TRANSPORT_MISMATCH");
  assert.equal(calls, 0);
});
