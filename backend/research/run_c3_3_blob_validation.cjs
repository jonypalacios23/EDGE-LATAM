const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const crypto = require('node:crypto');
const http = require('node:http');
const { spawn } = require('node:child_process');
const repo = path.resolve(__dirname, '..', '..');
const sdk = require(`${repo}/node_modules/@vercel/blob`);
const readModule = require(`${repo}/backend/blob_read_handler.cjs`);
const writeModule = require(`${repo}/backend/blob_write_handler.cjs`);
const { createBlobReadHandler } = readModule;
const { createBlobWriteHandler } = writeModule;

const storeId = 'store_n13RWa2ppXD8bmqD';
const storeHostname = 'n13rwa2ppxd8bmqd.private.blob.vercel-storage.com';
const pathname = 'edge-latam-c3-3-tests/3c85b8bc-6bb2-4bb6-8099-1d90cf973ccd.json';
const envPath = path.join(os.homedir(), '.config/edge-latam/blob-testing.env');
const envText = fs.readFileSync(envPath, 'utf8');
const match = envText.match(/^\s*EDGE_TEST_BLOB_TOKEN\s*=\s*(.*?)\s*$/m);
if (!match) throw new Error('TEST_TOKEN_MISSING');
let token = match[1];
if ((token.startsWith('"') && token.endsWith('"')) || (token.startsWith("'") && token.endsWith("'"))) token = token.slice(1, -1);
const storeSegment = token.split('_')[3] || '';
const tokenStoreId = storeSegment.startsWith('store_') ? storeSegment : `store_${storeSegment}`;
if (tokenStoreId !== storeId) throw new Error('TEST_STORE_ID_MISMATCH');
if (process.env.BLOB_READ_WRITE_TOKEN || process.env.VERCEL_OIDC_TOKEN || process.env.BLOB_STORE_ID) {
  throw new Error('AMBIENT_BLOB_CREDENTIALS_PRESENT_UNSET_BEFORE_TEST');
}

const localSecret = crypto.randomBytes(32).toString('hex');
const etagSecrets = new Set();
const ownedContentHashes = new Set();
const providerErrors = [];
let server = null;
let cleanupStatus = 'not_attempted';
let stage = 'preflight';

function sha(value) { return crypto.createHash('sha256').update(value).digest('hex'); }
function etagReport(value) {
  if (typeof value !== 'string' || value.length === 0) return { present: false };
  etagSecrets.add(value);
  return {
    present: true,
    length: value.length,
    quoted: value.startsWith('"') && value.endsWith('"'),
    weak_prefix: value.startsWith('W/'),
    sha256: sha(Buffer.from(value, 'utf8')),
  };
}
function safeCode(value) {
  return typeof value === 'string' && /^[a-zA-Z0-9_.-]{1,120}$/.test(value) ? value : null;
}
function safeMessage(value) {
  if (typeof value !== 'string') return null;
  let out = value;
  for (const secret of [token, storeId, pathname, ...etagSecrets]) if (secret) out = out.split(secret).join('[redacted]');
  out = out.replace(/Bearer\s+\S+/gi, 'Bearer [redacted]');
  out = out.slice(0, 600);
  return out;
}
const realFetch = global.fetch;
global.fetch = async (...args) => {
  const response = await realFetch(...args);
  if (!response.ok) {
    let payload = null;
    try { payload = await response.clone().json(); } catch {}
    const providerError = payload && typeof payload.error === 'object' ? payload.error : {};
    providerErrors.push({
      http_status: response.status,
      provider_code: safeCode(providerError.code),
      provider_message: safeMessage(providerError.message),
    });
  }
  return response;
};

async function bytesFrom(stream) {
  const chunks = [];
  const reader = stream.getReader();
  try { while (true) { const { done, value } = await reader.read(); if (done) break; chunks.push(Buffer.from(value)); } }
  finally { reader.releaseLock(); }
  return Buffer.concat(chunks);
}
function hostOf(url) {
  try { return new URL(url).hostname.toLowerCase(); } catch { return ''; }
}
function dateMillis(value) {
  if (!value) return null;
  const n = new Date(value).getTime();
  return Number.isFinite(n) ? n : null;
}
function verifyIdentity(head, got, body) {
  if (head.pathname !== pathname || got.blob?.pathname !== pathname) throw new Error('OBJECT_PATH_MISMATCH');
  if (hostOf(head.url) !== storeHostname || hostOf(got.blob?.url) !== storeHostname) throw new Error('OBJECT_STORE_HOST_MISMATCH');
  if (head.size !== body.length) throw new Error('OBJECT_HEAD_SIZE_MISMATCH');
  if (Number.isSafeInteger(got.blob?.size) && got.blob.size > 0 && got.blob.size !== body.length) throw new Error('OBJECT_GET_SIZE_MISMATCH');
  if (body.length < 2_000_000 || body.length > 4 * 1024 * 1024) throw new Error('OBJECT_SIZE_OUTSIDE_EXPECTED_RANGE');
  if (typeof head.etag !== 'string' || !head.etag || typeof got.blob?.etag !== 'string' || !got.blob.etag) throw new Error('OBJECT_ETAG_MISSING');
  const document = JSON.parse(body.toString('utf8'));
  const idMatches = document.test_id === pathname || document.test_id === path.basename(pathname, '.json');
  if (document.synthetic !== true || !idMatches || typeof document.padding !== 'string' || document.padding.length < 2_000_000) {
    throw new Error('OBJECT_SYNTHETIC_IDENTITY_MISMATCH');
  }
  return document;
}
async function readSnapshot() {
  const head = await sdk.head(pathname, { access: 'private', token });
  const got = await sdk.get(pathname, { access: 'private', token, useCache: false });
  if (!got || got.statusCode !== 200) throw new Error('OBJECT_GET_FAILED');
  const body = await bytesFrom(got.stream);
  const headAfter = await sdk.head(pathname, { access: 'private', token });
  if (head.etag !== headAfter.etag || head.size !== headAfter.size || dateMillis(head.uploadedAt) !== dateMillis(headAfter.uploadedAt)) {
    throw new Error('OBJECT_CHANGED_DURING_HEAD_GET_HEAD');
  }
  const getUploaded = dateMillis(got.blob?.uploadedAt);
  if (getUploaded !== null && getUploaded !== dateMillis(head.uploadedAt)) throw new Error('GET_HEAD_VERSION_MISMATCH');
  if (head.size !== body.length) throw new Error('HEAD_SIZE_DOES_NOT_MATCH_BODY_BYTES');
  const document = verifyIdentity(head, got, body);
  return { head, headAfter, getBlob: got.blob, body, document, bodyHash: sha(body) };
}
async function getCurrent() {
  const got = await sdk.get(pathname, { access: 'private', token, useCache: false });
  if (!got || got.statusCode !== 200 || !got.blob?.etag) throw new Error('OBJECT_GET_FAILED');
  const bytes = await bytesFrom(got.stream);
  return { etag: got.blob.etag, blob: got.blob, bytes, bodyHash: sha(bytes) };
}
function errorSummary(error) {
  return {
    type: error?.name || 'Error',
    constructor: error?.constructor?.name || null,
    code: safeCode(error?.code),
    status: Number.isInteger(error?.status) ? error.status : null,
    statusCode: Number.isInteger(error?.statusCode) ? error.statusCode : null,
    message: safeMessage(error?.message),
    sdk_precondition_class: error instanceof sdk.BlobPreconditionFailedError,
  };
}
async function conditionalPut(body, etag) {
  if (typeof etag !== 'string' || !etag) throw new Error('CONDITIONAL_ETAG_MISSING');
  return sdk.put(pathname, body, {
    access: 'private', token, addRandomSuffix: false, allowOverwrite: true,
    ifMatch: etag, contentType: 'application/json; charset=utf-8',
  });
}
async function confirmNoChange(expectedHash) {
  const snapshot = await readSnapshot();
  if (snapshot.bodyHash !== expectedHash) throw new Error('CONTENT_CHANGED_AFTER_REJECTED_CONDITIONAL_WRITE');
  return snapshot;
}
function makeHandlers() {
  const secureEnv = { VERCEL: '1', VERCEL_ENV: 'production', CRON_SECRET: localSecret };
  return {
    read: createBlobReadHandler({
      get: (p, options) => sdk.get(p, { ...options, token }),
      head: (p, options) => sdk.head(p, { ...options, token }),
      env: secureEnv,
    }),
    write: createBlobWriteHandler({
      put: (p, body, options) => sdk.put(p, body, { ...options, token, addRandomSuffix: false }),
      BlobPreconditionFailedError: sdk.BlobPreconditionFailedError,
      env: secureEnv,
    }),
  };
}
function startLocalBridge() {
  const handlers = makeHandlers();
  readModule.ALLOWED_PATHS.add(pathname);
  writeModule.ALLOWED_PATHS.add(pathname);
  server = http.createServer((req, res) => {
    if (req.url === '/api/blob-read') return handlers.read(req, res);
    if (req.url === '/api/blob-write') return handlers.write(req, res);
    res.writeHead(404).end();
  });
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => resolve(server.address().port));
  });
}
async function stopLocalBridge() {
  if (!server) return;
  const s = server;
  server = null;
  await new Promise(resolve => s.close(resolve));
}
function runPythonBridge(port) {
  const py = String.raw`
import hashlib, json, sys
import historico_storage as hs
port, pathname, secret = int(sys.argv[1]), sys.argv[2], sys.argv[3]
hs.BLOB_PATH = pathname
hs.ALLOWED_BLOB_PATHS.add(pathname)
hs.INTERNAL_BLOB_BRIDGE_URL = f"http://127.0.0.1:{port}/api/blob-write"
hs.INTERNAL_BLOB_READ_BRIDGE_URL = f"http://127.0.0.1:{port}/api/blob-read"
try:
    body, etag = hs.read_blob_consistently(pathname, request_id="7" * 32)
    assert body is not None and etag
    last_known_hash = hashlib.sha256(body).hexdigest()
    doc = json.loads(body)
    doc["c3_3_python_node_probe"] = "verified"
    updated = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    updated_hash = hashlib.sha256(updated).hexdigest()
    ok = hs.write_blob_conditionally(pathname, updated, etag, request_id="8" * 32)
    if not ok:
        print(json.dumps({"bridge_update": False, "rejected_as_etag_conflict": True, "etag_before": etag, "last_known_sha256": last_known_hash}))
        raise SystemExit(12)
    last_known_hash = updated_hash
    body2, etag2 = hs.read_blob_consistently(pathname, request_id="8" * 32)
    assert body2 == updated and etag2 and etag2 != etag
    stale_ok = hs.write_blob_conditionally(pathname, body, etag, request_id="9" * 32)
    if stale_ok:
        print(json.dumps({"bridge_update": True, "stale_etag_rejected": False, "updated_bytes": len(updated), "updated_sha256": updated_hash, "etag_before": etag, "etag_after": etag2, "last_known_sha256": last_known_hash}))
        raise SystemExit(13)
    body3, etag3 = hs.read_blob_consistently(pathname, request_id="9" * 32)
    assert body3 == updated and etag3 == etag2
    import api_quota
    api_quota.QUOTA_BLOB_PATH = pathname
    quota_payload, quota_etag = api_quota._read_blob(hs, None)
    assert quota_payload["c3_3_python_node_probe"] == "verified" and quota_etag == etag2
    quota_state = {"date_utc": "2026-12-29", "daily_reserved": 1, "minute_epoch": 1,
                   "minute_reserved": 1, "process_counts": {"c3_3_test": 1}, "alerts_sent": []}
    quota_bytes = json.dumps(quota_state, ensure_ascii=False, sort_keys=True).encode("utf-8")
    quota_hash = hashlib.sha256(quota_bytes).hexdigest()
    assert api_quota._write_blob(None, quota_state, quota_etag) is True
    last_known_hash = quota_hash
    quota_readback, quota_etag_after = api_quota._read_blob(hs, None)
    assert quota_readback == quota_state and quota_etag_after and quota_etag_after != quota_etag
    print(json.dumps({"bridge_update": True, "stale_etag_rejected": True, "content_preserved": True,
                      "updated_bytes": len(updated), "updated_sha256": updated_hash,
                      "quota_write_verified": True, "quota_bytes": len(quota_bytes),
                      "quota_sha256": quota_hash, "last_known_sha256": last_known_hash,
                      "etag_before": etag, "etag_after": etag2, "quota_etag_after": quota_etag_after}))
except SystemExit:
    raise
except Exception as exc:
    print(json.dumps({"bridge_update": False, "exception_type": type(exc).__name__, "storage_code": getattr(exc, "code", None),
                      "last_known_sha256": locals().get("last_known_hash")}))
    raise SystemExit(14)
`;
  return new Promise((resolve, reject) => {
    const env = { ...process.env, VERCEL: '1', VERCEL_ENV: 'production', CRON_SECRET: localSecret };
    for (const key of ['BLOB_READ_WRITE_TOKEN', 'VERCEL_OIDC_TOKEN', 'BLOB_STORE_ID', 'API_FOOTBALL_KEY', 'EDGE_ADMIN_TOKEN']) delete env[key];
    const child = spawn('python3', ['-c', py, String(port), pathname, localSecret], {
      cwd: `${repo}/backend`, env, stdio: ['ignore', 'pipe', 'pipe'],
    });
    let stdout = ''; let stderr = '';
    child.stdout.on('data', x => { stdout += x.toString(); });
    child.stderr.on('data', x => { stderr += x.toString(); });
    child.on('error', reject);
    child.on('close', code => {
      const lines = stdout.trim().split(/\r?\n/).filter(Boolean);
      let result = null;
      try { result = JSON.parse(lines[lines.length - 1]); } catch {}
      if (!result) return reject(Object.assign(new Error('PYTHON_BRIDGE_RESULT_INVALID'), { safeCode: `PYTHON_EXIT_${code}`, stderrPresent: !!stderr }));
      for (const key of ['etag_before', 'etag_after', 'quota_etag_after']) {
        if (typeof result[key] === 'string') result[key] = etagReport(result[key]);
      }
      resolve({ exit_code: code, stderr_present: !!stderr, ...result });
    });
  });
}

(async () => {
  const report = { store_id_match: true, object_path: pathname };
  let initialHash = null;
  let ownedHashes = new Set();
  try {
    stage = 'verify_head_get_identity_and_integrity';
    const initial = await readSnapshot();
    initialHash = initial.bodyHash;
    ownedHashes.add(initialHash);
    const getEtag = initial.getBlob.etag;
    const headEtag = initial.head.etag;
    report.identity = { head_host: hostOf(initial.head.url), get_host: hostOf(initial.getBlob.url), store_host_match: hostOf(initial.head.url) === storeHostname && hostOf(initial.getBlob.url) === storeHostname, pathname_match: true, synthetic_json_match: true };
    report.integrity_before = { bytes: initial.body.length, sha256: initial.bodyHash, head_size_matches_get: initial.head.size === initial.body.length, get_metadata_size_matches_body: initial.getBlob.size === initial.body.length };
    report.etags_before = { head: etagReport(headEtag), get: etagReport(getEtag), exact_match: headEtag === getEtag };

    const directPayload = Buffer.from(JSON.stringify({ ...initial.document, c3_3_direct_probe: 'conditional-write-verified' }), 'utf8');
    const directPayloadHash = sha(directPayload);
    ownedHashes.add(directPayloadHash);

    stage = 'sdk_conditional_put_using_get_etag';
    let getPut = null;
    let getPutError = null;
    try { getPut = await conditionalPut(directPayload, getEtag); }
    catch (error) { getPutError = errorSummary(error); }
    report.conditional_using_get_etag = { succeeded: !!getPut, error: getPutError, provider_errors: [...providerErrors] };
    let latest = null;
    if (getPut) {
      if (!getPut.etag) throw new Error('PUT_ETAG_MISSING');
      const afterHead = await sdk.head(pathname, { access: 'private', token });
      const afterGet = await getCurrent();
      verifyIdentity(afterHead, afterGet, afterGet.bytes);
      if (sha(afterGet.bytes) !== directPayloadHash) throw new Error('GET_ETAG_WRITE_CONTENT_MISMATCH');
      report.etags_after_put_using_get = {
        put: etagReport(getPut.etag), head: etagReport(afterHead.etag), get: etagReport(afterGet.etag),
        put_equals_head: getPut.etag === afterHead.etag,
        put_equals_get: getPut.etag === afterGet.etag,
        head_equals_get: afterHead.etag === afterGet.etag,
      };
      latest = afterGet;
      let staleError = null;
      let staleRejected = false;
      try { await conditionalPut(initial.body, getEtag); }
      catch (error) { staleError = errorSummary(error); staleRejected = error instanceof sdk.BlobPreconditionFailedError; }
      const afterStale = await confirmNoChange(latest.bodyHash);
      report.direct_stale_etag = { rejected: staleRejected, error: staleError, content_unchanged: true };
      latest = afterStale;
      if (!staleRejected) throw new Error('STALE_GET_ETAG_NOT_REJECTED');
    } else {
      latest = await confirmNoChange(initialHash);
      report.content_unchanged_after_get_etag_failure = latest.bodyHash === initialHash;
      stage = 'sdk_conditional_put_using_head_etag';
      let headPut = null;
      let headPutError = null;
      try { headPut = await conditionalPut(directPayload, latest.head.etag); }
      catch (error) { headPutError = errorSummary(error); }
      report.conditional_using_head_etag = { succeeded: !!headPut, error: headPutError, provider_errors: [...providerErrors] };
      if (headPut) {
        if (!headPut.etag) throw new Error('HEAD_PUT_ETAG_MISSING');
        const postHead = await sdk.head(pathname, { access: 'private', token });
        const postGet = await getCurrent();
        verifyIdentity(postHead, postGet, postGet.bytes);
        if (sha(postGet.bytes) !== directPayloadHash) throw new Error('HEAD_ETAG_WRITE_CONTENT_MISMATCH');
        report.etags_after_put_using_head = {
          put: etagReport(headPut.etag), head: etagReport(postHead.etag), get: etagReport(postGet.etag),
          put_equals_head: headPut.etag === postHead.etag,
          put_equals_get: headPut.etag === postGet.etag,
          head_equals_get: postHead.etag === postGet.etag,
        };
        let staleError = null;
        let staleRejected = false;
        try { await conditionalPut(initial.body, latest.head.etag); }
        catch (error) { staleError = errorSummary(error); staleRejected = error instanceof sdk.BlobPreconditionFailedError; }
        const afterStale = await confirmNoChange(directPayloadHash);
        report.direct_stale_etag = { rejected: staleRejected, error: staleError, content_unchanged: true };
        latest = afterStale;
        if (!staleRejected) throw new Error('STALE_HEAD_ETAG_NOT_REJECTED');
      } else {
        latest = await confirmNoChange(initialHash);
      }
    }

    stage = 'python_node_head_etag_bridge';
    const bridgePort = await startLocalBridge();
    let bridgeResult = null;
    try { bridgeResult = await runPythonBridge(bridgePort); }
    catch (error) { bridgeResult = { failed: true, error_type: error?.name || 'Error', error_code: safeCode(error?.code), safe_code: safeCode(error?.safeCode) }; }
    await stopLocalBridge();
    report.python_node_head_etag_bridge = bridgeResult;
    if (typeof bridgeResult?.last_known_sha256 === 'string') ownedHashes.add(bridgeResult.last_known_sha256);
    if (bridgeResult?.bridge_update) {
      ownedHashes.add(bridgeResult.updated_sha256);
      ownedHashes.add(bridgeResult.quota_sha256);
      const afterBridge = await readSnapshot();
      if (JSON.parse(afterBridge.body.toString('utf8')).daily_reserved !== 1) throw new Error('PYTHON_NODE_QUOTA_PERSISTENCE_NOT_VISIBLE');
      latest = afterBridge;
    }
    report.provider_errors_final = providerErrors;
    report.bridge_success = Boolean(report.python_node_head_etag_bridge?.bridge_update && report.python_node_head_etag_bridge?.quota_write_verified);
  } catch (error) {
    report.failed = true;
    report.failed_stage = stage;
    report.failure_type = error?.name || 'Error';
    report.failure_code = safeCode(error?.code) || safeCode(error?.safeCode);
    report.failure_message = safeMessage(error?.message);
    report.provider_errors_final = providerErrors;
  } finally {
    await stopLocalBridge();
    try {
      stage = 'conditional_cleanup';
      const final = await readSnapshot();
      if (!ownedHashes.has(final.bodyHash)) throw new Error('CLEANUP_REFUSED_UNRECOGNIZED_CONTENT');
      await sdk.del(pathname, { token, ifMatch: final.head.etag });
      try {
        await sdk.head(pathname, { access: 'private', token });
        throw new Error('CLEANUP_NOT_VERIFIED');
      } catch (verifyError) {
        if (verifyError?.name !== 'BlobNotFoundError') throw verifyError;
        cleanupStatus = 'deleted_and_verified';
      }
    } catch (error) {
      cleanupStatus = `failed:${safeCode(error?.code) || error?.name || 'Error'}${safeCode(error?.safeCode) ? `:${error.safeCode}` : ''}`;
    }
    report.cleanup = cleanupStatus;
    report.object_path = pathname;
    report.store_id_match = true;
    console.log(JSON.stringify(report));
  }
})().catch(error => {
  console.log(JSON.stringify({ failed: true, stage, error_type: error?.name || 'Error', error_code: safeCode(error?.code), cleanup: cleanupStatus }));
  process.exitCode = 1;
});
