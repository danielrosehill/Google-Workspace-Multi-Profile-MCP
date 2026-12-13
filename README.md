# Google Workspace Multi-Profile MCP

One MCP server, many people, many Google accounts. Each **user** (a person) has one or more **accounts** (Google accounts, also called profiles), and every tool takes a `profile` argument naming one of the caller's accounts by name, alias ("work") or email. Agents use the same tools for a personal account, a business account, or anything else you configure, and one user can never see or act on another user's accounts.

- **Built on Google's official hosted Workspace MCP servers** (`*mcp.googleapis.com`) for search, reading, Drive, Calendar, Docs, Sheets and Tasks.
- **Adds direct-API tools** where the hosted servers fall short:
  - sending, replying and drafting without approval prompts that a headless agent can't answer;
  - **automatic right-to-left formatting** for Hebrew, Arabic, Farsi and Urdu bodies;
  - correct non-ASCII subject lines;
  - attachments by URL or content (a missing attachment fails loudly);
  - batch and permanent delete;
  - bulk-mail metadata;
  - attachment links that survive a restart.

**Status:** v1.01 shipped the Gmail native set: send, reply, forward, draft create/update, message/thread/batch reading, permanent delete and restart-proof download links, plus hosted search. Phase 3 is in progress. Done so far: users → accounts with per-user bearer tokens, account aliases, and the Gmail label, filter and batch-thread tools. Still to come: the Drive, Calendar, Docs, Sheets, Tasks and People mirrors. See [docs/DESIGN.md](docs/DESIGN.md) and the [parity table](docs/parity.md).

## Configuration

Config lives outside the repo, in `$GWMP_CONFIG_DIR/profiles.yaml` (default `~/.config/google-workspace-multi-profile-mcp/`). Relative paths are resolved against that directory. There are two formats:

- **One person:** a top-level `profiles:` map. See [profiles.example.yaml](profiles.example.yaml). No auth on the MCP endpoint, so serve it locally or behind your own gateway.
- **Several people:** a top-level `users:` map, each user with `accounts:`, optional `aliases:` (`work: business`) and `default_account`. See [users.example.yaml](users.example.yaml). `identity:` sets how a call is attributed to a user:
  - `bearer` is the default for several users. The `Authorization: Bearer` token decides the user. Run `gwmp token <user>` to create one; the config stores only its SHA-256.
  - `declared` takes the caller's `user` argument. Use it on trusted networks only.
  - `single` means one user and no auth.

  Per-user isolation:
  - `list_profiles` and account lookup only ever see the caller's own accounts.
  - Each account has its own token file, and sharing one is refused at load time.
  - Download links are stored and served per user (`/files/<user>/<id>`).

With one account, or a `default_account`, `profile` may be omitted from tool calls.

Each OAuth profile needs a Google OAuth client (type *Desktop app*) from a GCP project with the Gmail API enabled. To use the hosted tools (search), the client must also be flagged **"Use this client for an AI-powered agent"** and the project must have the product's MCP API (e.g. `gmailmcp.googleapis.com`) enabled. See [docs/hosted-mcp-notes.md](docs/hosted-mcp-notes.md).

## Usage

```bash
# Authorise an account once (multi-user configs: gwmp auth <user>/<account>). Prints a consent URL; open it in your browser, then paste back the
# http://localhost:8000/oauth2callback?... URL the browser lands on (it is fine that it fails to load).
gwmp auth personal

# Headless host: two steps; --start saves PKCE state, --finish takes the redirected URL
gwmp auth personal --start
gwmp auth personal --finish 'http://localhost:8000/oauth2callback?state=...&code=...'

# Confirm every token refreshes and belongs to the configured account
gwmp check

# Multi-user (identity: bearer): create a user's MCP token; put the printed hash in the config
gwmp token alex

# Run the server: stdio (default) or Streamable HTTP on :8000/mcp
gwmp serve
gwmp serve --transport http --host 0.0.0.0 --port 8000
```

Live acceptance checks (send only to the profile's own address):

```bash
uv run python scripts/live_check.py --profile personal          # phase 1: one Hebrew send, read-back, hosted search
uv run python scripts/live_check_phase2.py --profile personal   # phase 2: 3 sends (send, reply, forward) + one draft it deletes again
PYTHONPATH=scripts uv run python scripts/live_check_phase3.py --profile personal   # labels, filters, threads; sends nothing, cleans up
```

Docker (image built by CI on tags):

```bash
docker run -v $PWD/config:/config -p 8000:8000 ghcr.io/danielrosehill/google-workspace-multi-profile-mcp:latest
docker run -it -v $PWD/config:/config ghcr.io/danielrosehill/google-workspace-multi-profile-mcp:latest auth personal
```

### Tools

Every tool also takes `profile` (an account name, alias or email; optional with one account or a default) or, for compatibility with `taylorwilsdon/google_workspace_mcp`, `user_google_email`, plus `user` (only used in `declared` identity mode). Results are JSON.

| Tool | Route | Notes |
|---|---|---|
| `list_profiles` | local | the caller's accounts: name, email, aliases, auth type, scopes, default; no secrets |
| `search_gmail_messages(query, page_size, page_token)` | hosted `search_threads` | threads plus a flat `messages` list |
| `send_gmail_message(to, subject, body, body_format, cc, bcc, thread_id, in_reply_to, references, attachments, include_signature, from_name, from_email, quote_original, reply_all, forward_message_id, include_forwarded_attachments)` | Gmail API | new mail, replies (`thread_id`: reply headers, `Re:` subject, `reply_all` recipients and `quote_original` derived from the thread) and forwards (`forward_message_id`: `Fwd:` subject, original attachments) |
| `draft_gmail_message(...)` | Gmail API | same parameters as sending except `reply_all` is optional too; `to` optional |
| `update_gmail_draft(draft_id, body, subject, to, cc, bcc, body_format, attachments, keep_attachments, include_signature, from_name, from_email)` | Gmail API | replaces the body; recipients, subject, thread and reply headers default to the draft's; existing attachments kept by default |
| `get_gmail_message_content(message_id, body_format, full, format)` | Gmail API | headers (incl. `List-Unsubscribe`, `List-Unsubscribe-Post`, `Auto-Submitted`), body (20,000 chars unless `full`), labels, attachments with a stable `index`. `message_id` is Gmail's ID; the RFC header is `message_id_header` |
| `get_gmail_messages_content_batch(message_ids, format, body_format)` | Gmail API | `format="metadata"`: headers, labels and snippet, for bulk-mail triage. Failing IDs go to `errors` |
| `get_gmail_thread_content(thread_id, body_format)` | Gmail API | every message in the thread |
| `get_gmail_attachment_content(message_id, attachment_id, attachment_index, return_base64)` | Gmail API | saves to the file store; returns `download_url` (or `path`). Matches by ID, then by index (Gmail attachment IDs change) |
| `get_drive_file_download_url(file_id, export_format)` | Drive API | same store; Google Docs/Sheets/Slides/Drawings are exported (default pdf, xlsx for Sheets, png for Drawings) |
| `batch_delete_gmail_messages(message_ids)` | Gmail API | **permanent**; needs scope `mail.google.com` |
| `delete_gmail_messages_by_query(query, confirm, max_messages, include_spam_trash)` | Gmail API | counts only unless `confirm=true`; empty query refused; deleting needs `mail.google.com` |
| `list_gmail_labels(prefix, compact, include_system)` | Gmail API | id, name, type, visibility, color |
| `manage_gmail_label(action, name, label_id, label_list_visibility, message_list_visibility, background_color, text_color, clear_color)` | Gmail API | create / update (omitted fields kept) / delete; colors checked against Gmail's palette |
| `modify_gmail_message_labels(message_id, add_label_ids, remove_label_ids)` | Gmail API | archive = remove `INBOX`, trash = add `TRASH` |
| `batch_modify_gmail_message_labels(message_ids, add_label_ids, remove_label_ids, verify)` | Gmail API | message IDs; `verify` reads back and reports `changed` / `unchanged` / `not_found` |
| `list_gmail_filters()` | Gmail API | criteria and action, with label names resolved |
| `manage_gmail_filter(action, criteria, filter_action, filter_id, dry_run, max_messages)` | Gmail API | create / delete / update (recreated: new first, then old deleted; ID changes) / apply to existing mail (`dry_run` first; needs `gmail.modify`) |
| `get_gmail_threads_content_batch(thread_ids, body_format)` | Gmail API | up to 100 threads; failing IDs go to `errors` |

### Outgoing mail

- **Signatures** follow the previous server: the send-as identity matching `from_email` (which must be a verified send-as alias), else the profile's address; wrapped in Gmail's marker `<div data-smartmail="gmail_signature">`, drafts included; the plain-text alternative keeps the signature's line breaks. A profile `defaults.signature` overrides Gmail's. If a signature is wanted and the send-as settings fail for any reason other than missing auth/scope (401, or 403 that is not a quota error), the send fails instead of going out unsigned.
- **Attachments** (`url`, base64 `content`, or `drive_file_id`; forwarded and kept-draft attachments too) are all fetched before anything is sent. Any failure aborts. 25 MB total.
- **Download links** (`get_gmail_attachment_content`, `get_drive_file_download_url`) are files on disk with a JSON sidecar, so they survive restarts: `$GWMP_FILES_DIR` (default `<config dir>/files`, put it on a persistent volume), lifetime `$GWMP_FILES_TTL` seconds (default 86400), served at `$GWMP_PUBLIC_URL/files/<id>` when `GWMP_PUBLIC_URL` is set, otherwise returned as a server path.

### Right-to-left bodies

A body containing Hebrew, Arabic, Farsi or Urdu letters is sent as HTML wrapped in `<div dir="rtl" lang=".." style="direction:rtl;text-align:right">`, with the original plain text kept as the `text/plain` part. Runs of Latin letters and digits with separators (plate numbers, policy numbers, emails, URLs) are wrapped in `<span dir="ltr">` so they are not reordered. HTML in which every RTL text node already has `dir="rtl"` (or `auto`) in effect is left alone. The signature, quoted reply and forwarded original each get their own direction, so a Hebrew reply does not right-align an English quote.

**The RTL guard.** Every send and draft write passes one final check (`outbound.finalise_outbound`, called only from `gmail_native.submit`, which is the only code that talks to the send/draft endpoints; a test enforces both). It re-parses the finished MIME message. Any text/html part with RTL text that has no `dir="rtl"` in effect is fixed, and so is an RTL body sent as text/plain only. If the result still fails, the send is refused. Repairs are reported in `rtl_guard_repairs`. Turn RTL handling off per profile with `defaults.rtl_auto: false`. That disables the guard too, and it logs a warning.

## Licence

MIT
