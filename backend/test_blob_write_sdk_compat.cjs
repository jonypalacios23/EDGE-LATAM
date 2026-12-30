const test = require("node:test");
const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const { MockAgent, getGlobalDispatcher, setGlobalDispatcher } = require("undici");
const { createBlobWriteHandler } = require("../backend/blob_write_handler.cjs");

const sdkPackage = JSON.parse(
  fs.readFileSync(path.join(__dirname, "../node_modules/@vercel/blob/package.json"), "utf8"),
);
const sdkPromise = import("@vercel/blob");

function response() {
  return {
    headers: {},
    statusCode: 0,
    body: "",
    setHeader(name, value) { this.headers[name] = value; },
    end(value) { this.body = value || ""; },
  };
}

function request({ auth = "Bearer compatibility-test-secret", etag } = {}) {
  const body = Buffer.from('{"partidos":[]}');
  const headers = {
    authorization: auth,
    "x-edge-blob-path": "edge-latam/historico_partidos.json",
    "x-edge-blob-body-sha256": createHash("sha256").update(body).digest("hex"),
  };
  headers["x-edge-correlation-id"] = "b".repeat(32);
  if (etag !== undefined) {
    headers["x-edge-blob-etag"] = etag;
    headers["x-edge-blob-etag-sha256"] = createHash("sha256").update(etag, "utf8").digest("hex");
  }
  return { method: "POST", headers, body };
}

async function withBlobTransport(statusCode, body, run) {
  const sdk = await sdkPromise;
  const priorDispatcher = getGlobalDispatcher();
  const oldValues = {
    BLOB_READ_WRITE_TOKEN: process.env.BLOB_READ_WRITE_TOKEN,
    VERCEL_BLOB_RETRIES: process.env.VERCEL_BLOB_RETRIES,
    VERCEL_BLOB_API_URL: process.env.VERCEL_BLOB_API_URL,
  };
  const agent = new MockAgent();
  const calls = [];
  agent.disableNetConnect();
  setGlobalDispatcher(agent);
  process.env.BLOB_READ_WRITE_TOKEN = "vercel_blob_rw_store_test";
  process.env.VERCEL_BLOB_RETRIES = "0";
  delete process.env.VERCEL_BLOB_API_URL;
  agent.get("https://vercel.com")
    .intercept({ method: "PUT", path: /^\/api\/blob\/\?/ })
    .reply((options) => {
      calls.push(options);
      return { statusCode, data: body };
    });

  try {
    await run({ sdk, calls });
    agent.assertNoPendingInterceptors();
  } finally {
    await agent.close();
    setGlobalDispatcher(priorDispatcher);
    for (const [name, value] of Object.entries(oldValues)) {
      if (value === undefined) delete process.env[name];
      else process.env[name] = value;
    }
  }
}

function successBody(etag = '"etag-new"') {
  return {
    url: "https://store.private.blob.vercel-storage.com/edge-latam/historico_partidos.json",
    downloadUrl: "https://store.private.blob.vercel-storage.com/edge-latam/historico_partidos.json?download=1",
    pathname: "edge-latam/historico_partidos.json",
    contentType: "application/json; charset=utf-8",
    contentDisposition: "inline",
    etag,
  };
}

const productionEnv = {
  VERCEL: "1",
  VERCEL_ENV: "production",
  CRON_SECRET: "compatibility-test-secret",
};

test("manifiesto, lockfile y SDK instalado coinciden en la versión exacta 2.4.0", async () => {
  const manifest = JSON.parse(fs.readFileSync(path.join(__dirname, "../package.json"), "utf8"));
  const lock = JSON.parse(fs.readFileSync(path.join(__dirname, "../package-lock.json"), "utf8"));
  const sdk = await sdkPromise;
  assert.equal(manifest.dependencies["@vercel/blob"], "2.4.0");
  assert.equal(lock.packages[""].dependencies["@vercel/blob"], "2.4.0");
  assert.equal(lock.packages["node_modules/@vercel/blob"].version, "2.4.0");
  assert.equal(sdkPackage.version, "2.4.0");
  assert.equal(typeof sdk.put, "function");
  assert.equal(typeof sdk.BlobPreconditionFailedError, "function");
});

test("el SDK real envía la escritura condicional ETag y el puente autoriza la ruta privada", async () => {
  await withBlobTransport(200, successBody(), async ({ sdk, calls }) => {
    const handler = createBlobWriteHandler({
      env: productionEnv,
      put: sdk.put,
      BlobPreconditionFailedError: sdk.BlobPreconditionFailedError,
    });
    const res = response();
    await handler(request({ etag: '"etag-old"' }), res);
    assert.equal(res.statusCode, 200);
    assert.equal(JSON.parse(res.body).ok, true);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].headers["x-if-match"], '"etag-old"');
    assert.equal(calls[0].headers["x-allow-overwrite"], "1");
    assert.equal(calls[0].headers["x-vercel-blob-access"], "private");
    assert.equal(calls[0].headers.authorization.startsWith("Bearer "), true);
  });
});

test("el SDK real conserva create-only cuando no hay ETag", async () => {
  await withBlobTransport(200, successBody(), async ({ sdk, calls }) => {
    const handler = createBlobWriteHandler({
      env: productionEnv,
      put: sdk.put,
      BlobPreconditionFailedError: sdk.BlobPreconditionFailedError,
    });
    const res = response();
    await handler(request(), res);
    assert.equal(res.statusCode, 200);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].headers["x-allow-overwrite"], "0");
    assert.equal(Object.hasOwn(calls[0].headers, "x-if-match"), false);
  });
});

for (const statusCode of [409, 412]) {
  test(`el SDK real traduce conflicto HTTP ${statusCode} y el puente lo conserva como conflicto`, async () => {
    await withBlobTransport(statusCode, { error: { code: "precondition_failed", message: "ETag mismatch" } }, async ({ sdk, calls }) => {
      const handler = createBlobWriteHandler({
        env: productionEnv,
        put: sdk.put,
        BlobPreconditionFailedError: sdk.BlobPreconditionFailedError,
      });
      const res = response();
      await handler(request({ etag: '"etag-stale"' }), res);
      assert.equal(res.statusCode, 412);
      assert.equal(JSON.parse(res.body).code, "BLOB_WRITE_ETAG_CONFLICT");
      assert.equal(calls.length, 1);
    });
  });
}

test("la ruta Node está empaquetada de forma independiente y rechaza antes de invocar el SDK sin autorización", async () => {
  const config = JSON.parse(fs.readFileSync(path.join(__dirname, "../vercel.json"), "utf8"));
  const apiDirectory = path.join(__dirname, "../api");
  const adapter = fs.readFileSync(path.join(apiDirectory, "blob-write.js"), "utf8");
  const apiFiles = fs.readdirSync(apiDirectory).sort();
  assert.deepEqual(apiFiles, ["blob-read.js", "blob-write.js", "index.py"]);
  assert.equal(fs.existsSync(path.join(apiDirectory, "blob-write-sdk-compat.test.cjs")), false);
  assert.equal(fs.existsSync(path.join(__dirname, "test_blob_write_sdk_compat.cjs")), true);
  assert.equal(config.rewrites.some((rule) => rule.destination === "/api/index.py"), true);
  assert.match(adapter, /import\("@vercel\/blob"\)/);

  let sdkCalls = 0;
  const handler = createBlobWriteHandler({
    env: productionEnv,
    put: async () => { sdkCalls += 1; },
  });
  const res = response();
  await handler(request({ auth: "" }), res);
  assert.equal(res.statusCode, 403);
  assert.equal(JSON.parse(res.body).code, "BLOB_WRITE_AUTH_REQUIRED");
  assert.equal(sdkCalls, 0);
});
