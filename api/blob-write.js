const { createBlobWriteHandler } = require("../backend/blob_write_handler.cjs");

let handler;

module.exports = async function blobWrite(req, res) {
  try {
    if (!handler) {
      const sdk = await import("@vercel/blob");
      handler = createBlobWriteHandler({
        put: sdk.put,
        BlobPreconditionFailedError: sdk.BlobPreconditionFailedError,
      });
    }
    return handler(req, res);
  } catch {
    res.statusCode = 502;
    res.setHeader("Content-Type", "application/json; charset=utf-8");
    res.setHeader("Cache-Control", "no-store");
    res.end(JSON.stringify({ code: "BLOB_WRITE_ADAPTER_UNAVAILABLE" }));
  }
};
