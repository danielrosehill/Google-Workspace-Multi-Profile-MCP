# Notes for agents

- **The design is in `docs/DESIGN.md`.** Follow its phases in order and test small before scaling.
- **Release tier: medium** (`v1.00`, `v1.01`, …).
- **Never build, typecheck or run heavy jobs on the author's laptop.** CI (GitHub Actions) runs the tests and builds the image to GHCR. Small pure-Python unit tests are run there, not locally.
- **No personal data in the code.** The author's accounts, emails, client IDs and deployment details live only in the user-data config directory and the private deployment repo.
- **Tool names stay compatible with `taylorwilsdon/google_workspace_mcp`** for the tools listed in DESIGN.md, so existing skills keep working.
- **Never auto-accept Google MCP elicitation prompts.**
- **Never skip a requested attachment silently.**

- **Sprints:** definitions live in `private/sprints/` (gitignored, may contain author-specific details). "Launch sprint NN" means read `private/sprints/sprint-NN-*.md` and `docs/DESIGN.md`, then do it.
