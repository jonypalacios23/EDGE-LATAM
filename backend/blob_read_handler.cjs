const { timingSafeEqual } = require("node:crypto");

const { createHash } = require("node:crypto");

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

function createBlobReadHandler({ get, head, env = process.env }) {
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
    const requestId = typeof req.headers["x-edge-correlation-id"] === "string"
      && /^[a-f0-9]{32}$/.test(req.headers["x-edge-correlation-id"])
      ? req.headers["x-edge-correlation-id"] : "missing";

    let stage = "head_before";
    try {
      if (typeof head !== "function" || typeof get !== "function") {
        return json(res, 503, { code: "BLOB_READ_SDK_METHOD_UNAVAILABLE" });
      }
      const before = await head(pathname, { access: "private" });
      if (!before) return json(res, 404, { code: "BLOB_READ_NOT_FOUND" });
      if (!validHead(before, pathname)) return json(res, 502, { code: "BLOB_READ_HEAD_INVALID" });

      stage = "get_origin_no_cache";
      const result = await get(pathname, { access: "private", useCache: false });
      if (!result) return json(res, 409, { code: "BLOB_READ_CONCURRENT_CHANGE" });
      if (result.statusCode !== 200 || !result.stream || !result.blob) {
        return json(res, 502, { code: "BLOB_READ_RESPONSE_INVALID" });
      }
      if (result.blob.pathname !== pathname || !sameHost(before.url, result.blob.url)) {
        return json(res, 502, { code: "BLOB_READ_OBJECT_IDENTITY_MISMATCH" });
      }
      if (!sameUploadTime(before.uploadedAt, result.blob.uploadedAt)) {
        return json(res, 409, { code: "BLOB_READ_CONCURRENT_CHANGE" });
      }
      const body = await readStream(result.stream);

      stage = "head_after";
      const after = await head(pathname, { access: "private" });
      if (!after || !validHead(after, pathname)) {
        return json(res, 409, { code: "BLOB_READ_CONCURRENT_CHANGE" });
      }
      const sameVersion = before.etag === after.etag
        && before.size === after.size
        && sameHost(before.url, after.url)
        && sameUploadTime(before.uploadedAt, after.uploadedAt);
      if (!sameVersion) return json(res, 409, { code: "BLOB_READ_CONCURRENT_CHANGE" });
      // This is a consistency check, not an atomic snapshot primitive. The
      // subsequent put(ifMatch=before.etag) remains the authoritative CAS.
      // HEAD is authoritative for both the condition token and object length.
      // GET metadata.size is deliberately ignored: the provider has returned 0
      // there for non-empty objects, while the actual streamed body is valid.
      if (before.size !== body.length) {
        return json(res, 502, { code: "BLOB_READ_SIZE_METADATA_MISMATCH" });
      }

      const etag = before.etag;
      const getEtag = typeof result.blob.etag === "string" ? result.blob.etag : null;
      const etagFingerprint = createHash("sha256").update(etag, "utf8").digest("hex");
      const getEtagFingerprint = getEtag ? createHash("sha256").update(getEtag, "utf8").digest("hex") : null;
      const bodyFingerprint = createHash("sha256").update(body).digest("hex");
      res.statusCode = 200;
      res.setHeader("Content-Type", "application/octet-stream");
      res.setHeader("Cache-Control", "no-store, no-transform");
      res.setHeader("Content-Encoding", "identity");
      res.setHeader("Content-Length", String(body.length));
      res.setHeader("X-Edge-Blob-HEAD-Size", String(before.size));
      // A custom internal header avoids HTTP intermediary handling of the
      // standard ETag response validator. The opaque SDK value is preserved.
      res.setHeader("X-Edge-Blob-ETag", etag);
      res.setHeader("X-Edge-Blob-ETag-SHA256", etagFingerprint);
      res.setHeader("X-Edge-Blob-Body-SHA256", bodyFingerprint);
      console.info(JSON.stringify({
        event: "blob_read_succeeded",
        dependency: "vercel_blob",
        code: "BLOB_READ_ORIGIN_OK",
        stage: "node_sdk_head_get_head",
        correlation_id: requestId,
        etag_sha256: etagFingerprint,
        etag_source: "stable_head_before_after_get",
        get_etag_sha256: getEtagFingerprint,
        get_metadata_size: Number.isInteger(result.blob.size) ? result.blob.size : null,
        body_bytes: body.length,
        body_sha256: bodyFingerprint,
      }));
      res.end(body);
      return undefined;
    } catch (error) {
      if (error?.code === "BODY_TOO_LARGE") return json(res, 413, { code: "BLOB_READ_TOO_LARGE" });
      if (error?.name === "BlobNotFoundError") {
        return json(res, stage === "head_before" ? 404 : 409, {
          code: stage === "head_before" ? "BLOB_READ_NOT_FOUND" : "BLOB_READ_CONCURRENT_CHANGE",
        });
      }
      console.error(JSON.stringify({
        event: "blob_read_failed",
        dependency: "vercel_blob",
        code: "BLOB_READ_PROVIDER_FAILED",
        stage,
        correlation_id: requestId,
        provider_error_type: typeof error?.name === "string" ? error.name : "Error",
        provider_status: Number.isInteger(error?.status) ? error.status : Number.isInteger(error?.statusCode) ? error.statusCode : null,
      }));
      return json(res, 502, { code: "BLOB_READ_PROVIDER_FAILED" });
    }
  };
}

function validHead(result, pathname) {
  return result.pathname === pathname
    && typeof result.etag === "string" && result.etag.length > 0 && !/[\r\n]/.test(result.etag)
    && Number.isSafeInteger(result.size) && result.size >= 0
    && typeof result.url === "string";
}

function sameHost(left, right) {
  try { return new URL(left).hostname.toLowerCase() === new URL(right).hostname.toLowerCase(); }
  catch { return false; }
}

function sameUploadTime(left, right) {
  const a = left instanceof Date ? left.getTime() : Date.parse(left);
  const b = right instanceof Date ? right.getTime() : Date.parse(right);
  return !Number.isFinite(a) || !Number.isFinite(b) || a === b;
}

module.exports = { ALLOWED_PATHS, MAX_BODY_BYTES, createBlobReadHandler };
