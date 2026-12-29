const { timingSafeEqual } = require("node:crypto");

const ALLOWED_PATHS = new Set([
  "edge-latam/api_quota_state.json",
  "edge-latam/historico_partidos.json",
]);
const MAX_BODY_BYTES = 4 * 1024 * 1024;

function send(res, status, payload) {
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

async function readBody(req) {
  if (Buffer.isBuffer(req.body)) return req.body;
  if (req.body instanceof Uint8Array) return Buffer.from(req.body);
  if (typeof req.body === "string") return Buffer.from(req.body);
  const chunks = [];
  let length = 0;
  for await (const chunk of req) {
    const bytes = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
    length += bytes.length;
    if (length > MAX_BODY_BYTES) throw Object.assign(new Error("too_large"), { code: "BODY_TOO_LARGE" });
    chunks.push(bytes);
  }
  return Buffer.concat(chunks, length);
}

function createBlobWriteHandler({ put, BlobPreconditionFailedError, env = process.env }) {
  return async function blobWriteHandler(req, res) {
    // This endpoint is a production-only internal bridge. Preview and local
    // invocations fail closed before loading or calling the Blob SDK.
    if (env.VERCEL !== "1" || env.VERCEL_ENV !== "production") {
      return send(res, 404, { code: "BLOB_WRITE_NOT_AVAILABLE" });
    }
    const secret = env.CRON_SECRET;
    if (!secret || !authorized(req, secret)) {
      return send(res, 403, { code: "BLOB_WRITE_AUTH_REQUIRED" });
    }
    if (req.method !== "POST") {
      res.setHeader("Allow", "POST");
      return send(res, 405, { code: "BLOB_WRITE_METHOD_NOT_ALLOWED" });
    }
    const pathname = req.headers["x-edge-blob-path"];
    if (!ALLOWED_PATHS.has(pathname)) {
      return send(res, 400, { code: "BLOB_WRITE_PATH_NOT_ALLOWED" });
    }
    const etag = req.headers["if-match"];
    if (etag !== undefined && (typeof etag !== "string" || !etag || /[\r\n]/.test(etag))) {
      return send(res, 400, { code: "BLOB_WRITE_ETAG_INVALID" });
    }
    let body;
    try {
      body = await readBody(req);
    } catch (error) {
      if (error && error.code === "BODY_TOO_LARGE") return send(res, 413, { code: "BLOB_WRITE_BODY_TOO_LARGE" });
      return send(res, 400, { code: "BLOB_WRITE_BODY_INVALID" });
    }
    if (body.length > MAX_BODY_BYTES) return send(res, 413, { code: "BLOB_WRITE_BODY_TOO_LARGE" });
    try {
      JSON.parse(body.toString("utf8"));
    } catch {
      return send(res, 400, { code: "BLOB_WRITE_JSON_INVALID" });
    }
    try {
      await put(pathname, body, {
        access: "private",
        contentType: "application/json; charset=utf-8",
        cacheControlMaxAge: 60,
        allowOverwrite: Boolean(etag),
        ...(etag ? { ifMatch: etag } : {}),
      });
      return send(res, 200, { ok: true });
    } catch (error) {
      const preconditionFailed = BlobPreconditionFailedError && error instanceof BlobPreconditionFailedError;
      const status = error && (error.status || error.statusCode);
      if (preconditionFailed || status === 409 || status === 412 || /already.?exists/i.test(error?.name || "")) {
        return send(res, 412, { code: "BLOB_WRITE_ETAG_CONFLICT" });
      }
      return send(res, 502, { code: "BLOB_WRITE_PROVIDER_FAILED" });
    }
  };
}

module.exports = { ALLOWED_PATHS, MAX_BODY_BYTES, createBlobWriteHandler };
