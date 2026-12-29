const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

test("SDK Vercel Blob fijado exporta put y el error de precondición", async (context) => {
  const manifest = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "package.json"), "utf8"));
  assert.equal(manifest.dependencies["@vercel/blob"], "2.9.0");
  assert.equal(manifest.engines.node, ">=20");
  try {
    const sdk = await import("@vercel/blob");
    assert.equal(typeof sdk.put, "function");
    assert.equal(typeof sdk.BlobPreconditionFailedError, "function");
  } catch (error) {
    if (error && error.code === "ERR_MODULE_NOT_FOUND") {
      context.skip("SDK no instalado en este checkout; la compatibilidad de exports se valida tras npm ci");
      return;
    }
    throw error;
  }
});
