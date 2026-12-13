# Google Workspace Multi-Profile MCP

One MCP server, many Google accounts. Every tool takes a `profile` argument, so agents use the same tools for a personal account, a business account, or anything else you configure.

- **Built on Google's official hosted Workspace MCP servers** (`*mcp.googleapis.com`) for search, reading, Drive, Calendar, Docs, Sheets and Tasks.
- **Adds direct-API tools** where the hosted servers fall short:
  - sending, replying and drafting without approval prompts that a headless agent can't answer;
  - **automatic right-to-left formatting** for Hebrew, Arabic, Farsi and Urdu bodies;
  - correct non-ASCII subject lines;
  - attachments by URL or content (a missing attachment fails loudly);
  - batch and permanent delete;
  - bulk-mail metadata;
  - attachment links that survive a restart.

**Status:** v1.00, phase 1 (skeleton): `list_profiles`, `search_gmail_messages` (hosted) and `send_gmail_message` (native). See [docs/DESIGN.md](docs/DESIGN.md).

## Configuration

Profiles live outside the repo, in `$GWMP_CONFIG_DIR/profiles.yaml` (default `~/.config/google-workspace-multi-profile-mcp/`). See [profiles.example.yaml](profiles.example.yaml). Relative paths are resolved against that directory. With one profile, `profile` may be omitted from tool calls; with two or more it is required.

Each OAuth profile needs a Google OAuth client (type *Desktop app*) from a GCP project with the Gmail API enabled. To use the hosted tools (search), the client must also be flagged **"Use this client for an AI-powered agent"** and the project must have the product's MCP API (e.g. `gmailmcp.googleapis.com`) enabled. See [docs/hosted-mcp-notes.md](docs/hosted-mcp-notes.md).

## Usage

```bash
# Authorise a profile once. Prints a consent URL; open it in your browser, then paste back the
# http://localhost:8000/oauth2callback?... URL the browser lands on (it is fine that it fails to load).
gwmp auth personal

# Headless host: two steps; --start saves PKCE state, --finish takes the redirected URL
gwmp auth personal --start
gwmp auth personal --finish 'http://localhost:8000/oauth2callback?state=...&code=...'

# Confirm every token refreshes and belongs to the configured account
gwmp check

# Run the server: stdio (default) or Streamable HTTP on :8000/mcp
gwmp serve
gwmp serve --transport http --host 0.0.0.0 --port 8000
```

Live acceptance check (sends one test email to the profile's own address):

```bash
uv run python scripts/live_check.py --profile personal
```

Docker (image built by CI on tags):

```bash
docker run -v $PWD/config:/config -p 8000:8000 ghcr.io/danielrosehill/google-workspace-multi-profile-mcp:latest
docker run -it -v $PWD/config:/config ghcr.io/danielrosehill/google-workspace-multi-profile-mcp:latest auth personal
```

### Tools (phase 1)

| Tool | Route | Notes |
|---|---|---|
| `list_profiles` | local | name, email, auth type, scopes; no secrets |
| `search_gmail_messages(query, profile, page_size, page_token)` | hosted `search_threads` | returns threads plus a flat `messages` list |
| `send_gmail_message(to, subject, body, profile, body_format, cc, bcc, thread_id, in_reply_to, references, attachments, include_signature, from_name)` | Gmail API | RTL auto-wrap, safe non-ASCII subjects, attachments by `url` / `content` (base64) / `drive_file_id`; any attachment failure aborts the send |

`user_google_email` is accepted in place of `profile` for compatibility with `taylorwilsdon/google_workspace_mcp`.

### Right-to-left bodies

A body containing Hebrew, Arabic, Farsi or Urdu letters is sent as HTML wrapped in `<div dir="rtl" lang=".." style="direction:rtl;text-align:right">`, with the original plain text kept as the `text/plain` part. Runs of Latin letters and digits with separators (plate numbers, policy numbers, emails, URLs) are wrapped in `<span dir="ltr">` so they are not reordered. HTML that already has `dir="rtl"` is left alone. Turn it off per profile with `defaults.rtl_auto: false`.

## Licence

MIT
