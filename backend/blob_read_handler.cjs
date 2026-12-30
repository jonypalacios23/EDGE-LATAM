const { timingSafeEqual } = require("node:crypto");

const ALLOWED_PATHS = new Set([
  "edge-latam/api_quota_state.json",
  "edge-latam/historico_partidos.json",
]);
const MAX_BODY_BYTES = 4 * 1024 * 1024;

function json(res, status, payload) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json; charset=utf-8");
  res.setHeader("Cache-Control", "no-store");
  res.end(JSON.stringify(payload));
}

function authorized(req, secret) {
  const supplied = req.headers.authorization || "";
  const expected = `Bearer ${secret}`;
  const left = Buffer.from(supplied);
  const right = Buffer.from(expected);
  return left.length === right.length && timingSafeEqual(left, right);
}

async function readStream(stream) {
  const reader = stream.getReader();
  const chunks = [];
  let length = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      const chunk = Buffer.from(value);
      length += chunk.length;
      if (length > MAX_BODY_BYTES) throw Object.assign(new Error("too_large"), { code: "BODY_TOO_LARGE" });
      chunks.push(chunk);
    }
  } finally {
    reader.releaseLock();
  }
  return Buffer.concat(chunks, length);
}

function createBlobReadHandler({ get, env = process.env }) {
  return async function blobReadHandler(req, res) {
    // Fail closed before invoking the SDK in Preview, local, or unauthorized calls.
    if (env.VERCEL !== "1" || env.VERCEL_ENV !== "production") {
      return json(res, 404, { code: "BLOB_READ_NOT_AVAILABLE" });
    }
    const secret = env.CRON_SECRET;
    if (!secret || !authorized(req, secret)) {
      return json(res, 403, { code: "BLOB_READ_AUTH_REQUIRED" });
    }
    if (req.method !== "POST") {
      res.setHeader("Allow", "POST");
      return json(res, 405, { code: "BLOB_READ_METHOD_NOT_ALLOWED" });
    }
    const pathname = req.headers["x-edge-blob-path"];
    if (!ALLOWED_PATHS.has(pathname)) return json(res, 400, { code: "BLOB_READ_PATH_NOT_ALLOWED" });

    try {
      const result = await get(pathname, { access: "private", useCache: false });
      if (!result) return json(res, 404, { code: "BLOB_READ_NOT_FOUND" });
      if (result.statusCode !== 200 || !result.stream || !result.blob?.etag) {
        return json(res, 502, { code: "BLOB_READ_RESPONSE_INVALID" });
      }
      const body = await readStream(result.stream);
      res.statusCode = 200;
      res.setHeader("Content-Type", "application/octet-stream");
      res.setHeader("Cache-Control", "no-store");
      res.setHeader("ETag", result.blob.etag);
      res.end(body);
      return undefined;
    } catch (error) {
      if (error?.code === "BODY_TOO_LARGE") return json(res, 413, { code: "BLOB_READ_TOO_LARGE" });
      if (error?.name === "BlobNotFoundError") return json(res, 404, { code: "BLOB_READ_NOT_FOUND" });
      return json(res, 502, { code: "BLOB_READ_PROVIDER_FAILED" });
    }
  };
}

module.exports = { ALLOWED_PATHS, MAX_BODY_BYTES, createBlobReadHandler };
