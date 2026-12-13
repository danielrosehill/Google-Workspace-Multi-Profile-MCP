"""MCP server entry point and CLI.

    gwmp [serve] [--transport stdio|http] [--host 0.0.0.0] [--port 8000]
    gwmp auth <profile>          # one-time OAuth consent; writes the profile's token file
    gwmp check [<profile>]       # load config, refresh each token, print the account (no secrets)

Every tool takes `profile`. With one profile configured it may be omitted. For compatibility with
taylorwilsdon/google_workspace_mcp, `user_google_email` is accepted as an alternative selector.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from typing import Annotated, Any, Literal

from googleapiclient.discovery import build
from mcp.server.mcpserver import MCPServer
from pydantic import Field

from . import __version__, files, gmail_native, hosted
from .config import ConfigError, OAuthAuth
from .router import AuthError, Router, _write_atomic

INSTRUCTIONS = (
    "One server for several Google accounts. Every tool takes `profile` (see `list_profiles`). "
    "Sending and drafts are native: Hebrew/Arabic/Farsi/Urdu text always goes out right-to-left (a final guard "
    "refuses anything it cannot fix), signatures use Gmail's signature marker, and any attachment that cannot "
    "be fetched aborts the send. Download tools return links that survive server restarts."
)

ProfileArg = Annotated[str | None, Field(description="Profile name from list_profiles. Optional with one profile.")]
EmailArg = Annotated[str | None, Field(description="Compatibility alias: select the profile by its email.")]
Addr = Annotated[str | list[str] | None, Field(description="Address(es): a list, or one comma-separated string.")]
ATTACH_DESC = (
    "Each item is one of {url, filename?, mime_type?}, {content (base64), filename, mime_type?} or "
    "{drive_file_id, filename?, mime_type?}. Any failure aborts; 25 MB total."
)


class App:
    def __init__(self, router: Router | None = None):
        self._router = router

    @property
    def router(self) -> Router:
        if self._router is None:
            self._router = Router.from_config()
        return self._router

    def pick(self, profile: str | None, user_google_email: str | None) -> str | None:
        if profile or not user_google_email:
            return profile
        for name, p in self.router.profiles.items():
            if p.email.lower() == user_google_email.lower():
                return name
        valid = ", ".join(f"{n} ({p.email})" for n, p in sorted(self.router.profiles.items()))
        raise ConfigError(f"No profile has email {user_google_email!r}. Valid profiles: {valid}")

    def service(self, profile: str | None, api: str, version: str) -> Any:
        _, creds = self.router.credentials(profile)
        return build(api, version, credentials=creds, cache_discovery=False)


def create_server(app: App | None = None) -> MCPServer:
    app = app or App()
    mcp = MCPServer("google-workspace-multi-profile", instructions=INSTRUCTIONS, version=__version__)

    @mcp.tool()
    def list_profiles() -> list[dict[str, Any]]:
        """List configured Google account profiles: name, email, auth type, scopes. No secrets."""
        return [
            {"profile": n, "email": p.email, "auth": p.auth.type, "scopes": p.scopes,
             "rtl_auto": p.defaults.rtl_auto}
            for n, p in app.router.profiles.items()
        ]

    @mcp.tool()
    async def search_gmail_messages(
        query: Annotated[str, Field(description="Gmail search syntax, e.g. 'from:x@y.com newer_than:7d'.")],
        profile: ProfileArg = None,
        page_size: Annotated[int, Field(ge=1, le=50)] = 10,
        page_token: str | None = None,
        user_google_email: EmailArg = None,
    ) -> dict[str, Any]:
        """Search Gmail (threads, via Google's hosted Gmail MCP `search_threads`).

        Returns the hosted response (threads with up to 5 messages each) plus a flat `messages` list
        of {message_id, thread_id, subject, sender, date, snippet}.
        """
        name = app.pick(profile, user_google_email)
        prof, token = await asyncio.to_thread(app.router.access_token, name)
        res = await hosted.call_tool(
            "gmail", "search_threads",
            {"query": query, "pageSize": page_size, "pageToken": page_token, "view": "THREAD_VIEW_MINIMAL"},
            token,
        )
        threads = (res or {}).get("threads", []) if isinstance(res, dict) else []
        flat = [
            {"message_id": m.get("id"), "thread_id": t.get("id"), "subject": m.get("subject"),
             "sender": m.get("sender"), "date": m.get("date"), "snippet": m.get("snippet")}
            for t in threads for m in t.get("messages", [])
        ]
        return {"profile": prof.name, "query": query, "messages": flat, "threads": threads,
                "next_page_token": res.get("nextPageToken") if isinstance(res, dict) else None}

    async def _gmail(profile: str | None, user_google_email: str | None):
        name = app.pick(profile, user_google_email)
        prof, _ = await asyncio.to_thread(app.router.credentials, name)
        gmail = await asyncio.to_thread(app.service, name, "gmail", "v1")
        return name, prof, gmail

    @mcp.tool()
    async def send_gmail_message(
        to: Addr = None,
        subject: Annotated[str | None, Field(description="Required, except for replies (defaults to 'Re: …') and "
                                                          "forwards (defaults to 'Fwd: …').")] = None,
        body: Annotated[str | None, Field(description="Required, except when forwarding (then it is a note).")] = None,
        profile: ProfileArg = None,
        body_format: Literal["plain", "html"] = "plain",
        cc: Addr = None,
        bcc: Addr = None,
        thread_id: Annotated[str | None, Field(description="Reply in this thread; In-Reply-To/References are "
                                                            "derived from it when omitted.")] = None,
        in_reply_to: Annotated[str | None, Field(description="Message-ID header being replied to.")] = None,
        references: str | None = None,
        attachments: Annotated[list[dict[str, Any]] | None, Field(description=ATTACH_DESC)] = None,
        include_signature: Annotated[bool | None, Field(description="Default from the profile.")] = None,
        from_name: str | None = None,
        from_email: Annotated[str | None, Field(description="Verified send-as alias to send from.")] = None,
        quote_original: Annotated[bool, Field(description="With thread_id: quote the message replied to.")] = False,
        reply_all: Annotated[bool, Field(description="With thread_id: derive To/Cc from the message.")] = False,
        forward_message_id: Annotated[str | None, Field(description="Forward this message to `to`.")] = None,
        include_forwarded_attachments: bool = True,
        user_google_email: EmailArg = None,
    ) -> dict[str, Any]:
        """Send an email, a reply (thread_id) or a forward (forward_message_id) via the Gmail API.

        Right-to-left bodies (Hebrew, Arabic, Farsi, Urdu) are sent as RTL HTML whatever the format, and a
        final guard refuses to send an RTL body it cannot make right-to-left.
        """
        name, prof, gmail = await _gmail(profile, user_google_email)
        return await gmail_native.send_gmail_message(
            profile=prof, gmail_service=gmail, drive_service_factory=lambda: app.service(name, "drive", "v3"),
            to=to, subject=subject, body=body, body_format=body_format, cc=cc, bcc=bcc, thread_id=thread_id,
            in_reply_to=in_reply_to, references=references, attachments=attachments,
            include_signature=include_signature, from_name=from_name, from_email=from_email,
            quote_original=quote_original, reply_all=reply_all, forward_message_id=forward_message_id,
            include_forwarded_attachments=include_forwarded_attachments,
        )

    @mcp.tool()
    async def draft_gmail_message(
        subject: str | None = None,
        body: str | None = None,
        to: Addr = None,
        profile: ProfileArg = None,
        body_format: Literal["plain", "html"] = "plain",
        cc: Addr = None,
        bcc: Addr = None,
        thread_id: str | None = None,
        in_reply_to: str | None = None,
        references: str | None = None,
        attachments: Annotated[list[dict[str, Any]] | None, Field(description=ATTACH_DESC)] = None,
        include_signature: Annotated[bool | None, Field(description="Default from the profile.")] = None,
        from_name: str | None = None,
        from_email: str | None = None,
        quote_original: bool = False,
        reply_all: bool = False,
        forward_message_id: str | None = None,
        include_forwarded_attachments: bool = True,
        user_google_email: EmailArg = None,
    ) -> dict[str, Any]:
        """Create a Gmail draft (new, reply or forward), composed exactly like send_gmail_message: signature with
        Gmail's signature marker, RTL handling and the RTL guard. `to` is optional."""
        name, prof, gmail = await _gmail(profile, user_google_email)
        return await gmail_native.draft_gmail_message(
            profile=prof, gmail_service=gmail, drive_service_factory=lambda: app.service(name, "drive", "v3"),
            to=to, subject=subject, body=body, body_format=body_format, cc=cc, bcc=bcc, thread_id=thread_id,
            in_reply_to=in_reply_to, references=references, attachments=attachments,
            include_signature=include_signature, from_name=from_name, from_email=from_email,
            quote_original=quote_original, reply_all=reply_all, forward_message_id=forward_message_id,
            include_forwarded_attachments=include_forwarded_attachments,
        )

    @mcp.tool()
    async def update_gmail_draft(
        draft_id: str,
        body: str,
        profile: ProfileArg = None,
        subject: Annotated[str | None, Field(description="Default: the draft's current subject.")] = None,
        to: Annotated[str | list[str] | None, Field(description="Default: the draft's current To.")] = None,
        cc: Annotated[str | list[str] | None, Field(description="Default: the draft's current Cc.")] = None,
        bcc: Addr = None,
        body_format: Literal["plain", "html"] = "plain",
        attachments: Annotated[list[dict[str, Any]] | None, Field(description="New attachments. " + ATTACH_DESC)]
        = None,
        keep_attachments: Annotated[bool, Field(description="Carry over the draft's existing attachments.")] = True,
        include_signature: Annotated[bool | None, Field(description="Default from the profile.")] = None,
        from_name: str | None = None,
        from_email: str | None = None,
        user_google_email: EmailArg = None,
    ) -> dict[str, Any]:
        """Replace a draft's body (and optionally recipients/subject). Thread and reply headers are kept. Pass the
        new body without a signature: it is added again with Gmail's marker. RTL handling and guard apply."""
        name, prof, gmail = await _gmail(profile, user_google_email)
        return await gmail_native.update_gmail_draft(
            profile=prof, gmail_service=gmail, drive_service_factory=lambda: app.service(name, "drive", "v3"),
            draft_id=draft_id, body=body, to=to, cc=cc, bcc=bcc, subject=subject, keep_attachments=keep_attachments,
            body_format=body_format, attachments=attachments, include_signature=include_signature,
            from_name=from_name, from_email=from_email,
        )

    @mcp.tool()
    async def get_gmail_message_content(
        message_id: str,
        profile: ProfileArg = None,
        body_format: Literal["text", "html", "raw"] = "text",
        full: Annotated[bool, Field(description="Do not truncate the body at 20,000 characters.")] = False,
        format: Annotated[Literal["full", "metadata"], Field(description="metadata: headers, labels and snippet "
                                                                          "only.")] = "full",  # noqa: A002
        user_google_email: EmailArg = None,
    ) -> dict[str, Any]:
        """One message: headers (incl. List-Unsubscribe, List-Unsubscribe-Post, Auto-Submitted), body, labels and
        attachments (use get_gmail_attachment_content with attachment_index to download)."""
        _, prof, gmail = await _gmail(profile, user_google_email)
        res = await gmail_native.get_gmail_message_content(gmail_service=gmail, message_id=message_id,
                                                           body_format=body_format, full=full, format=format)
        return {"profile": prof.name, **res}

    @mcp.tool()
    async def get_gmail_messages_content_batch(
        message_ids: list[str],
        profile: ProfileArg = None,
        format: Annotated[Literal["full", "metadata"], Field(description=(  # noqa: A002
            "metadata: the triage shape — headers incl. List-Unsubscribe, List-Unsubscribe-Post, "
            "Auto-Submitted, plus labels and snippet."))] = "full",
        body_format: Literal["text", "html", "raw"] = "text",
        user_google_email: EmailArg = None,
    ) -> dict[str, Any]:
        """Several messages by ID. A failing ID is reported in `errors`; the others are still returned."""
        _, prof, gmail = await _gmail(profile, user_google_email)
        res = await gmail_native.get_gmail_messages_content_batch(gmail_service=gmail, message_ids=message_ids,
                                                                  format=format, body_format=body_format)
        return {"profile": prof.name, **res}

    @mcp.tool()
    async def get_gmail_thread_content(
        thread_id: str,
        profile: ProfileArg = None,
        body_format: Literal["text", "html"] = "text",
        user_google_email: EmailArg = None,
    ) -> dict[str, Any]:
        """Every message in a thread, with headers and bodies."""
        _, prof, gmail = await _gmail(profile, user_google_email)
        res = await gmail_native.get_gmail_thread_content(gmail_service=gmail, thread_id=thread_id,
                                                          body_format=body_format)
        return {"profile": prof.name, **res}

    @mcp.tool()
    async def get_gmail_attachment_content(
        message_id: str,
        attachment_id: str | None = None,
        profile: ProfileArg = None,
        attachment_index: Annotated[int | None, Field(description=(
            "Position in the message's `attachments`; used when attachment_id has changed (Gmail IDs do)."))]
        = None,
        return_base64: bool = False,
        user_google_email: EmailArg = None,
    ) -> dict[str, Any]:
        """Download an attachment. Returns a download URL (or a server path) that survives server restarts."""
        _, prof, gmail = await _gmail(profile, user_google_email)
        res = await gmail_native.get_gmail_attachment_content(
            gmail_service=gmail, message_id=message_id, attachment_id=attachment_id,
            attachment_index=attachment_index, return_base64=return_base64)
        return {"profile": prof.name, **res}

    @mcp.tool()
    async def get_drive_file_download_url(
        file_id: str,
        profile: ProfileArg = None,
        export_format: Annotated[str | None, Field(description=(
            "For Google Docs/Sheets/Slides/Drawings: pdf, docx, xlsx, pptx, odt, ods, csv, txt, html, md, png, …"
            " Default: pdf (xlsx for Sheets, png for Drawings)."))] = None,
        user_google_email: EmailArg = None,
    ) -> dict[str, Any]:
        """Download or export a Drive file. Returns a download URL (or a server path) that survives restarts."""
        name = app.pick(profile, user_google_email)
        prof, _ = await asyncio.to_thread(app.router.credentials, name)
        drive = await asyncio.to_thread(app.service, name, "drive", "v3")
        res = await gmail_native.get_drive_file_download_url(drive_service=drive, file_id=file_id,
                                                             export_format=export_format)
        return {"profile": prof.name, **res}

    @mcp.tool()
    async def batch_delete_gmail_messages(
        message_ids: list[str],
        profile: ProfileArg = None,
        user_google_email: EmailArg = None,
    ) -> dict[str, Any]:
        """PERMANENTLY delete messages by ID (not trash; cannot be undone). Needs the mail.google.com scope."""
        _, prof, gmail = await _gmail(profile, user_google_email)
        return await gmail_native.batch_delete_gmail_messages(profile=prof, gmail_service=gmail,
                                                              message_ids=message_ids)

    @mcp.tool()
    async def delete_gmail_messages_by_query(
        query: Annotated[str, Field(description="Gmail search syntax. Empty is refused.")],
        profile: ProfileArg = None,
        confirm: Annotated[bool, Field(description="false (default): only count. true: PERMANENTLY delete.")]
        = False,
        max_messages: Annotated[int, Field(ge=0, description="Cap on messages matched; 0 = no cap.")] = 0,
        include_spam_trash: bool = True,
        user_google_email: EmailArg = None,
    ) -> dict[str, Any]:
        """Count, or with confirm=true PERMANENTLY delete, every message matching a query."""
        _, prof, gmail = await _gmail(profile, user_google_email)
        return await gmail_native.delete_gmail_messages_by_query(
            profile=prof, gmail_service=gmail, query=query, confirm=confirm, max_messages=max_messages,
            include_spam_trash=include_spam_trash)

    @mcp.custom_route("/files/{file_id}", methods=["GET"])
    async def serve_file(request):  # noqa: ANN001
        from starlette.responses import FileResponse, JSONResponse

        f = files.get(request.path_params["file_id"])
        if f is None:
            return JSONResponse({"error": "file not found or expired"}, status_code=404)
        return FileResponse(f.path, media_type=f.mime_type, filename=f.filename)

    return mcp


# ---------------------------------------------------------------- CLI


def _cmd_auth(profile_name: str, port: int, step: str | None, response: str | None) -> int:
    """Installed-app OAuth flow. The author consents in their own browser; no password is ever entered here.

    The redirect goes to http://localhost:<port>/oauth2callback. On a headless host the browser lands on a
    page that fails to load; that is expected: copy its full URL.

    Interactive:      gwmp auth <profile>              (prints URL, then asks for the redirected URL)
    Two-step (agents): gwmp auth <profile> --start     (prints URL, saves PKCE state next to the token)
                      gwmp auth <profile> --finish URL (exchanges the code, writes the token)
    """
    from google_auth_oauthlib.flow import InstalledAppFlow

    os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")  # the localhost redirect is http
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")  # Google may return a superset (openid)
    router = Router.from_config()
    prof = router.profile(profile_name)
    if not isinstance(prof.auth, OAuthAuth):
        print(f"Profile {prof.name!r} is not an OAuth profile.", file=sys.stderr)
        return 2
    pending = prof.auth.token.with_name(f".pending-{prof.name}.json")
    redirect = f"http://localhost:{port}/oauth2callback"

    if step == "finish":
        if not pending.is_file():
            print(f"No pending auth for {prof.name!r}; run `gwmp auth {prof.name} --start` first.", file=sys.stderr)
            return 2
        st = json.loads(pending.read_text(encoding="utf-8"))
        flow = InstalledAppFlow.from_client_secrets_file(str(prof.auth.client_secret), scopes=prof.scopes,
                                                         state=st["state"], code_verifier=st["code_verifier"])
        flow.redirect_uri = st["redirect_uri"]
        redirected = response or ""
    else:
        flow = InstalledAppFlow.from_client_secrets_file(str(prof.auth.client_secret), scopes=prof.scopes,
                                                         autogenerate_code_verifier=True)
        flow.redirect_uri = redirect
        url, state = flow.authorization_url(access_type="offline", prompt="consent", login_hint=prof.email)
        print(f"Authorise profile {prof.name!r} ({prof.email}). Open this URL and consent:\n\n{url}\n")
        if step == "start":
            _write_atomic(pending, json.dumps({"state": state, "code_verifier": flow.code_verifier,
                                               "redirect_uri": redirect}))
            print(f"Then run: gwmp auth {prof.name} --finish '<redirected URL>'")
            return 0
        redirected = input("Paste the full URL the browser was redirected to: ").strip()

    flow.fetch_token(authorization_response=redirected)
    _write_atomic(prof.auth.token, flow.credentials.to_json())
    pending.unlink(missing_ok=True)
    print(f"Token written to {prof.auth.token}")
    return 0


def _cmd_check(profile_name: str | None) -> int:
    router = Router.from_config()
    names = [profile_name] if profile_name else list(router.profiles)
    rc = 0
    for n in names:
        try:
            prof, creds = router.credentials(n)
            gmail = build("gmail", "v1", credentials=creds, cache_discovery=False)
            addr = gmail.users().getProfile(userId="me").execute().get("emailAddress")
            ok = addr and addr.lower() == prof.email.lower()
            print(json.dumps({"profile": n, "configured": prof.email, "token_account": addr, "match": bool(ok)}))
            rc |= 0 if ok else 1
        except Exception as e:
            print(json.dumps({"profile": n, "error": str(e)}))
            rc = 1
    return rc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="gwmp", description="Google Workspace Multi-Profile MCP")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="run the MCP server (default)")
    for p in (ap, s):
        p.add_argument("--transport", choices=["stdio", "http"], default="stdio")
        p.add_argument("--host", default="127.0.0.1")
        p.add_argument("--port", type=int, default=8000)
    a = sub.add_parser("auth", help="authorise an OAuth profile")
    a.add_argument("profile")
    a.add_argument("--port", type=int, default=8000, help="redirect port (default 8000)")
    g = a.add_mutually_exclusive_group()
    g.add_argument("--start", action="store_true", help="print the consent URL and save state, then exit")
    g.add_argument("--finish", metavar="URL", help="complete a --start with the redirected URL")
    c = sub.add_parser("check", help="refresh tokens and confirm each profile's account")
    c.add_argument("profile", nargs="?")
    args = ap.parse_args(argv)

    try:
        if args.cmd == "auth":
            step = "start" if args.start else ("finish" if args.finish else None)
            return _cmd_auth(args.profile, args.port, step, args.finish)
        if args.cmd == "check":
            return _cmd_check(args.profile)
    except (ConfigError, AuthError) as e:
        print(str(e), file=sys.stderr)
        return 2

    server = create_server()
    if args.transport == "http":
        server.run("streamable-http", host=args.host, port=args.port)
    else:
        server.run("stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
