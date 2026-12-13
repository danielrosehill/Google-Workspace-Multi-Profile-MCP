# Design

Status: **design approved 2026-12-13. Phase 1 (skeleton) done 2026-12-13, released as v1.00:** unit tests in CI, and a live send, read-back and hosted search passed (`scripts/live_check.py`, `docs/hosted-mcp-notes.md`). This document is written for whoever opens the repo next, human or agent.

## Goal

One MCP server serves any number of Google accounts. Every tool takes a `profile` argument, such as `personal`, `business` or `family`. The tool set is the same for every account, and adding an account means adding config, not deploying another server.

## Background: why a new server (findings of 2026-12-13)

### Google's official hosted MCP servers

Google now runs official hosted MCP servers for Workspace. The guide is https://developers.google.com/workspace/guides/configure-mcp-servers and the tool list is https://developers.google.com/workspace/guides/mcp-server-tools.

**Endpoints and auth**

- Each product has its own endpoint, `https://<product>mcp.googleapis.com/mcp/v1`.
- GA products: Gmail, Drive, Docs, Sheets, Slides, Calendar, Chat and Tasks. People is at `https://people.googleapis.com/mcp/v1`.
- The only transport is Streamable HTTP.
- Auth is 3-legged user OAuth, or a service account with domain-wide delegation. The OAuth client must be flagged "Use this client for an AI-powered agent".
- `tools/list` needs no authentication.

**Gmail tools, confirmed on 2026-12-13 by calling `tools/list` on `https://gmailmcp.googleapis.com/mcp/v1`**

- There are 30 tools.
- `send_message`, `reply` and `create_draft` accept `body`, `htmlBody`, `attachments` (25 MB total), `replyToMessageId` / `replyThreadId` and `includeSignature`.
- There is no permanent or batch delete, no batch get, no separate attachment download, and search works on threads only.

**Limitations that shape this design**

- **No multiple accounts.** One connection uses one token.
- **Sensitive actions such as sending may ask the human for approval** through MCP form elicitation. The `/mcp/v1self` variant, meant for clients without elicitation, drops `send_message`, `reply` and `forward`. An agent behind a gateway can't answer that prompt.
  - This is per Google's docs and was not tested.
  - **Do not auto-accept elicitation.** It is Google's human-in-the-loop control.

### The community server we used before

The previous deployment ran `taylorwilsdon/google_workspace_mcp` (MIT; v2.1.1, while upstream was at v2.10.1 on 2026-12-11). It was run as a private fork, `danielrosehill/Google-Workspace-MCP-Gateway`, with three local patches. Two accounts ran as two profiles or instances, each exposed to agents as its own separately prefixed tool set.

### The older public multi-workspace fork

`danielrosehill/google-workspace-mcp` is a TypeScript fork of dguido's server. It was rejected as a base because it is in a different language, has a smaller tool surface and uses different tool names. Its idea of a per-call `workspace` argument, with a per-URL default, is reused here as `profile`.

## Architecture

```
agent ── MCP ──> this server ── profile router ──┬─> Google hosted MCP (*mcp.googleapis.com), with the profile's token
                                                 └─> Google REST APIs directly (google-api-python-client), with the profile's creds
```

- **Language:** Python 3.12+, FastMCP, managed with `uv`.
- **Profile router:** loads `profiles.yaml` from a user-data directory, which is never in the repo.
  - The directory is `$GWMP_CONFIG_DIR`, defaulting to `~/.config/google-workspace-multi-profile-mcp/`.
  - Each profile has `email`, an `auth` block (`oauth` with client secret and token path, or `service_account` with key path and subject), `scopes`, and `defaults` (`from_name`, `signature`, `rtl_auto`).
  - If exactly one profile is configured, `profile` may be omitted. With two or more it is required, and an unknown or missing profile is an error that lists the valid names.
- **Delegated tools (hosted MCP):**
  - These are the read, search, Drive, Calendar, Docs, Sheets, Tasks and People-read tools.
  - The server acts as an MCP client to the Google endpoint with the profile's access token, and re-exposes each tool with `profile` added.
  - Tool schemas are mirrored from `tools/list` at startup and cached.
- **Native tools (direct API):** used where the hosted servers fall short, or where we need control.
  - **Gmail send, reply, forward and draft.** This avoids the elicitation dead end and is where body and header processing happens:
    - **RTL auto-wrap.** If the body contains Hebrew, Arabic, Farsi or Urdu letters and the HTML has no `dir="rtl"`, convert it to HTML and wrap it in `<div dir="rtl" lang="..." style="direction:rtl;text-align:right">`. Plain text is converted to escaped HTML with line breaks, and a plain-text alternative is always kept. Keep runs of Latin letters and digits intact with `<bdi>`/`dir="ltr"` spans where needed. Each profile can switch this off with `rtl_auto: false`.
    - **RTL guard (catch-all, added 2026-12-13).** Every outbound path goes through one final check: send, reply, forward, and draft create and update. After the MIME message is built, the check re-parses it. Any RTL body that has no `dir="rtl"` in effect, or that went out as text/plain only, is re-wrapped and rebuilt. If it can't be fixed, the send is refused. An unwrapped RTL body never leaves the server, whichever tool or body format the caller used.
    - **Signatures are first-class.** The server matches the previous server's behaviour:
      - It uses the send-as identity that matches `from_email`, else the default.
      - The signature is wrapped in Gmail's signature marker (`<div data-smartmail="gmail_signature">`), and drafts get one too.
      - The plain-text alternative keeps the signature's line breaks.
      - If a signature was explicitly requested and can't be fetched, that's an error. "No signature configured" is not.
      - A profile `defaults.signature` overrides Gmail's.
    - **Non-ASCII subjects:** RFC 2047 encoded words must never start or end with whitespace. The bug was found 2026-11-19: Hebrew subjects lost their spaces in Gmail. Port the test from the old fork, `tests/gmail/test_subject_encoding.py`.
    - **Attachments** by `url`, by `content` (base64) or as Drive file IDs. A missing or unreadable attachment is an **error**, never silently skipped. The old server dropped `path` attachments silently.
    - `from_name` and signature defaults come from the profile.
  - **Gmail batch get with metadata:** includes `List-Unsubscribe`, `List-Unsubscribe-Post`, `Auto-Submitted`, labels and snippet. Used for bulk-mail triage.
  - **Gmail permanent delete:** `batch_delete_gmail_messages`, and `delete_gmail_messages_by_query` with `confirm=false` (count only) by default, `max_messages`, and empty queries refused. Needs the `https://mail.google.com/` scope.
  - **Attachment and Drive download** returns a link that **survives restarts**. Files go to a disk or S3-compatible store with a TTL. The old server kept links in memory and they 404'd after a restart.
  - **Drive upload from URL or content**, including shared drives.
  - **People write** (create and update contacts), if needed.
- **Tool names** stay compatible with the old server (`send_gmail_message`, `search_gmail_messages`, `get_gmail_messages_content_batch`, `search_drive_files`, `get_drive_file_download_url`, …) so existing skills keep working. Google's native names are exposed as well.

## Deployment (the author's install, kept out of the code)

- Runs as one container on the home server behind the MCP gateway, registered **once**, replacing the per-account upstreams.
- The profiles file and tokens live in the deployment's `./data`. Secrets come from 1Password, and from Infisical where the runtime needs them.
- Built by GitHub Actions to GHCR. **Nothing is built on the author's laptop.**

## Phases (test small, then scale)

1. **Skeleton.** Profile loader, router, a `list_profiles` tool, and one delegated read tool (`search_threads` → `search_gmail_messages`) plus native `send_gmail_message` with RTL and subject fixes. Unit tests run in CI. Live test on one profile: send a Hebrew email to self and check `dir="rtl"` in the sent HTML.
2. **Gmail native set.** Reply, forward and draft; batch metadata; delete tools; persistent attachment links.
3. **Delegated surface.** Mirror Drive, Calendar, Docs, Sheets, Tasks and People, then add Drive upload.
4. **Second profile and service-account mode.** Add the business account and verify isolation: a call on profile A can never act as B.
5. **Cutover.** Register with the gateway, run alongside the old upstreams, switch skills over, then retire the old fork.

## Open questions

- Does `send_message` on the hosted Gmail server actually elicit for OAuth user tokens? This only matters if we ever want to delegate sending. The plan sends natively anyway.
- Should there be a per-profile tool allowlist, for example read-only profiles?
