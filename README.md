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

**Status:** design stage. See [docs/DESIGN.md](docs/DESIGN.md).

## Configuration (planned)

Profiles live outside the repo, in `$GWMP_CONFIG_DIR/profiles.yaml` (default `~/.config/google-workspace-multi-profile-mcp/`). See [profiles.example.yaml](profiles.example.yaml).

## Licence

MIT
