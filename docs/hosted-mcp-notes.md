# Hosted Google MCP: observed behaviour

These are notes from calling Google's hosted Workspace MCP servers from this project. They record what we confirmed, with the date and how. Anything not confirmed is marked as assumed.

## Gmail: `https://gmailmcp.googleapis.com/mcp/v1`

### Confirmed on 2026-12-13

- **`tools/list` needs no auth.** A plain JSON-RPC POST with `Accept: application/json, text/event-stream` returns HTTP 200 with 30 tools.
- **`search_threads` takes** `query`, `pageSize` (1–50, default 20), `pageToken`, `includeTrash` and `view`.
  - `view` is one of `THREAD_VIEW_MINIMAL` (the default), `THREAD_VIEW_METADATA_ONLY`, `THREAD_VIEW_IDS_ONLY` or `THREAD_VIEW_SUMMARY`.
  - It returns `threads[]`. Each thread has `id` and up to 5 `messages`, and each message has `id`, `subject`, `snippet`, `sender`, `date` and `labelIds`.
- **A bad or missing bearer token on `tools/call`** returns **HTTP 401**. The body is a JSON-RPC *result* with `isError: true` and the text "Request had invalid authentication credentials…". Tested with `Authorization: Bearer bogus`.
- **The MCP Python SDK 2.x (`mcp` 2.3.0) hides the HTTP status.** It surfaces only `MCPError(-32603, "Server returned an error response")`. To report the real status and body, `gwmp.hosted.call_tool` keeps every non-2xx response through an `httpx2` response event hook.

### GCP prerequisites (per OAuth client's project)

- **`gmailmcp.googleapis.com` must be enabled.** Having `gmail.googleapis.com` enabled is not enough. Check with `gcloud services list --enabled --project <number> | grep mcp`. On 2026-12-13 the author's project had the Gmail and Drive APIs but no MCP API.
- **The OAuth client must be flagged "Use this client for an AI-powered agent".** `gcloud` doesn't show this flag. Check it in the Cloud Console under **Google Auth Platform → Clients → (client)**.

### Still to confirm

- Whether a valid token on a client without the AI-agent flag gets a 403, and what that error body says.
- Whether the hosted `send_message` elicits for OAuth user tokens. This is not needed, because sending is native.
