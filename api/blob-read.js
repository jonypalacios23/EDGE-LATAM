const { createBlobReadHandler } = require("../backend/blob_read_handler.cjs");

const handler = createBlobReadHandler({
  // Import only after environment/auth/path checks, so unauthorized requests
  // cannot initialize the provider SDK.
  get: async (...args) => {
    const sdk = await import("@vercel/blob");
    return sdk.get(...args);
  },
});

module.exports = handler;
