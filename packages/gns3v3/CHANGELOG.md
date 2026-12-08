# Changelog

## 0.1.0

First release: the GNS3 API client of gns3-mcp 0.61, published on its own.

- `AsyncGNS3Client` (httpx) and blocking `GNS3Client` with the same methods
- JWT login on first use; one new login and retry when the server answers 401
- `request()`, `call()` and `stream()` for any `/v3` endpoint
- exceptions with GNS3's message: `GNS3APIError` (also an `httpx.HTTPStatusError`),
  `GNS3AuthError`, `GNS3PermissionError`, `GNS3NotFoundError`, `GNS3ConflictError`
- version gate for GNS3 3.1 features: `server_version()`, `supports()`, `require()`,
  `FEATURES`, `GNS3UnsupportedError`
- timeouts say which limit ran out (`ExplainTimeouts`)
