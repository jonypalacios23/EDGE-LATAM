const { createHash, timingSafeEqual } = require("node:crypto");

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
    if (req.headers["if-match"] !== undefined) {
      return send(res, 400, { code: "BLOB_WRITE_LEGACY_ETAG_HEADER_REJECTED" });
    }
    const requestId = typeof req.headers["x-edge-correlation-id"] === "string"
      && /^[a-f0-9]{32}$/.test(req.headers["x-edge-correlation-id"])
      ? req.headers["x-edge-correlation-id"] : "missing";
    const etag = req.headers["x-edge-blob-etag"];
    const declaredFingerprint = req.headers["x-edge-blob-etag-sha256"];
    if (etag !== undefined && (typeof etag !== "string" || !etag || /[\r\n]/.test(etag))) {
      return send(res, 400, { code: "BLOB_WRITE_ETAG_INVALID" });
    }
    const etagFingerprint = etag === undefined ? undefined : createHash("sha256").update(etag, "utf8").digest("hex");
    if ((etag === undefined && declaredFingerprint !== undefined)
      || (etag !== undefined && declaredFingerprint !== etagFingerprint)) {
      console.error(JSON.stringify({
        event: "blob_write_rejected",
        dependency: "vercel_blob",
        code: "BLOB_WRITE_ETAG_TRANSPORT_MISMATCH",
        stage: "node_bridge_etag_verify",
        correlation_id: requestId,
        received_etag_sha256: etagFingerprint || null,
        declared_etag_sha256: typeof declaredFingerprint === "string" ? declaredFingerprint : null,
      }));
      return send(res, 400, { code: "BLOB_WRITE_ETAG_TRANSPORT_MISMATCH", correlation_id: requestId });
    }
    let body;
    try {
      body = await readBody(req);
    } catch (error) {
      if (error && error.code === "BODY_TOO_LARGE") return send(res, 413, { code: "BLOB_WRITE_BODY_TOO_LARGE" });
      return send(res, 400, { code: "BLOB_WRITE_BODY_INVALID" });
    }
    if (body.length > MAX_BODY_BYTES) return send(res, 413, { code: "BLOB_WRITE_BODY_TOO_LARGE" });
    const declaredBodyFingerprint = req.headers["x-edge-blob-body-sha256"];
    const bodyFingerprint = createHash("sha256").update(body).digest("hex");
    if (typeof declaredBodyFingerprint !== "string" || declaredBodyFingerprint !== bodyFingerprint) {
      console.error(JSON.stringify({
        event: "blob_write_rejected",
        dependency: "vercel_blob",
        code: "BLOB_WRITE_BODY_TRANSPORT_MISMATCH",
        stage: "node_bridge_body_verify",
        correlation_id: requestId,
        received_body_sha256: bodyFingerprint,
        declared_body_sha256: typeof declaredBodyFingerprint === "string" ? declaredBodyFingerprint : null,
        body_bytes: body.length,
      }));
      return send(res, 400, { code: "BLOB_WRITE_BODY_TRANSPORT_MISMATCH", correlation_id: requestId });
    }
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
      console.info(JSON.stringify({
        event: "blob_write_succeeded",
        dependency: "vercel_blob",
        code: "BLOB_WRITE_OK",
        stage: "node_sdk_put",
        correlation_id: requestId,
        etag_sha256: etagFingerprint || null,
        body_bytes: body.length,
        body_sha256: bodyFingerprint,
      }));
      return send(res, 200, { ok: true });
    } catch (error) {
      const preconditionFailed = BlobPreconditionFailedError && error instanceof BlobPreconditionFailedError;
      const status = error && (error.status || error.statusCode);
      if (preconditionFailed || status === 409 || status === 412 || /already.?exists/i.test(error?.name || "")) {
        console.warn(JSON.stringify({
          event: "blob_write_conflict",
          dependency: "vercel_blob",
          code: "BLOB_WRITE_ETAG_CONFLICT",
          stage: "node_sdk_put",
          correlation_id: requestId,
          etag_sha256: etagFingerprint || null,
          body_bytes: body.length,
          body_sha256: bodyFingerprint,
          provider_status: Number.isInteger(status) ? status : null,
          provider_error_type: typeof error?.name === "string" ? error.name : "Error",
        }));
        return send(res, 412, { code: "BLOB_WRITE_ETAG_CONFLICT", correlation_id: requestId });
      }
      console.error(JSON.stringify({
        event: "blob_write_failed",
        dependency: "vercel_blob",
        code: "BLOB_WRITE_PROVIDER_FAILED",
        stage: "node_sdk_put",
        correlation_id: requestId,
        etag_sha256: etagFingerprint || null,
        body_bytes: body.length,
        body_sha256: bodyFingerprint,
        provider_status: Number.isInteger(status) ? status : null,
        provider_error_type: typeof error?.name === "string" ? error.name : "Error",
      }));
      return send(res, 502, { code: "BLOB_WRITE_PROVIDER_FAILED" });
    }
  };
}

module.exports = { ALLOWED_PATHS, MAX_BODY_BYTES, createBlobWriteHandler };
