"""Live acceptance check for phase 2 (Gmail native set). Sends to the profile's own address only.

    GWMP_CONFIG_DIR=... uv run python scripts/live_check_phase2.py --profile personal

Every step goes through an in-process MCP client (the real tool path); results are read back with the
Gmail API (format=raw) and re-checked with the RTL guard's own `problems()`:

1. send: Hebrew plain body, include_signature=true, one small attachment -> dir=rtl, Gmail signature marker,
   signature text in the plain part, guard-clean.
2. reply in that thread with quote_original -> In-Reply-To = message 1's Message-ID, gmail_quote, guard-clean.
3. forward message 1 to self -> "Forwarded message" block, the attachment carried over, guard-clean.
4. draft create (HTML body with dir="rtl" on one inner element only: the v1.00 gap) -> guard-clean, marker;
   draft update -> new body, marker, attachment kept; then the test draft is deleted.
5. get_gmail_message_content, get_gmail_messages_content_batch (metadata), get_gmail_attachment_content
   (bytes match), delete_gmail_messages_by_query dry run (count only, nothing deleted).
Prints one JSON object; exit code 0 only if every check passed.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import time
from email import message_from_bytes, policy
from pathlib import Path

from mcp import Client

from gwmp.gmail_compose import SIGNATURE_MARKER
from gwmp.outbound import problems
from gwmp.server import App, create_server

TAG = time.strftime("%Y%m%d%H%M%S")
SUBJECT = f"בדיקת שלב 2: חתימה ותשובה {TAG}"
BODY = "שלום,\nבדיקת חתימה, תשובה והעברה.\nמספר הרכב 77-702-13.\nתודה."
ATTACHMENT = b"phase 2 attachment check\n"


def _is_error(result) -> bool:
    return bool(getattr(result, "is_error", getattr(result, "isError", False)))


def _payload(result) -> dict:
    sc = getattr(result, "structured_content", getattr(result, "structuredContent", None))
    if sc:
        return sc.get("result", sc) if isinstance(sc, dict) else sc
    text = "".join(getattr(c, "text", "") for c in result.content)
    try:
        return json.loads(text)
    except ValueError:
        return {"text": text}


def _raw(gmail, message_id: str):
    raw_b64 = gmail.users().messages().get(userId="me", id=message_id, format="raw").execute()["raw"]
    return message_from_bytes(base64.urlsafe_b64decode(raw_b64), policy=policy.default)


def _html(msg) -> str:
    p = msg.get_body(("html",))
    return p.get_content() if p else ""


def _plain(msg) -> str:
    p = msg.get_body(("plain",))
    return p.get_content().replace("\r\n", "\n") if p else ""


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    args = ap.parse_args()

    app = App()
    prof = app.router.profile(args.profile)
    gmail = app.service(prof.name, "gmail", "v1")
    report: dict = {"profile": prof.name, "tag": TAG, "steps": {}, "checks": {}}
    checks = report["checks"]
    server = create_server(app)

    async def call(name: str, arguments: dict) -> dict:
        res = await client.call_tool(name, {"profile": prof.name, **arguments})
        out = _payload(res)
        report["steps"][name + (f"#{len(report['steps'])}")] = out
        if _is_error(res):
            raise RuntimeError(f"{name} failed: {out}")
        return out

    try:
        async with Client(server) as client:
            # 1. send
            s1 = await call("send_gmail_message", {
                "to": prof.email, "subject": SUBJECT, "body": BODY, "include_signature": True,
                "attachments": [{"content": base64.b64encode(ATTACHMENT).decode(), "filename": "check.txt"}]})
            m1 = _raw(gmail, s1["message_id"])
            h1 = _html(m1)
            checks["send_dir_rtl"] = h1.startswith('<div dir="rtl"')
            checks["send_signature_marker"] = SIGNATURE_MARKER in h1
            checks["send_signature_added"] = bool(s1.get("signature_added"))
            plain1 = _plain(m1)
            checks["send_plain_has_signature_text"] = plain1.startswith(BODY) and len(plain1.strip()) > len(BODY)
            checks["send_guard_clean"] = problems(m1) == []
            msgid1 = m1["Message-ID"]

            # 2. reply with quote
            s2 = await call("send_gmail_message", {
                "thread_id": s1["thread_id"], "to": prof.email, "body": "Reply check: English reply, Hebrew quote.",
                "quote_original": True, "include_signature": True})
            m2 = _raw(gmail, s2["message_id"])
            checks["reply_same_thread"] = s2["thread_id"] == s1["thread_id"]
            checks["reply_in_reply_to"] = (m2["In-Reply-To"] or "").strip() == msgid1.strip()
            checks["reply_subject_re"] = str(m2["Subject"]).startswith("Re: ")
            checks["reply_quote_block"] = 'class="gmail_quote"' in _html(m2)
            checks["reply_body_not_rtl"] = not _html(m2).startswith('<div dir="rtl"')
            checks["reply_guard_clean"] = problems(m2) == []

            # 3. forward
            s3 = await call("send_gmail_message", {"to": prof.email, "forward_message_id": s1["message_id"],
                                                   "body": "Forward check."})
            m3 = _raw(gmail, s3["message_id"])
            checks["forward_block"] = "Forwarded message" in _html(m3)
            checks["forward_attachment"] = [a.get_content() if isinstance(a.get_content(), bytes)
                                            else a.get_content().encode() for a in m3.iter_attachments()] \
                == [ATTACHMENT]
            checks["forward_guard_clean"] = problems(m3) == []

            # 4. draft create + update
            d = await call("draft_gmail_message", {
                "subject": f"טיוטת בדיקה {TAG}", "to": prof.email, "body_format": "html",
                "body": '<div><p dir="rtl">שורה ראשונה</p><p>שורה שנייה בלי כיוון</p></div>',
                "attachments": [{"content": base64.b64encode(ATTACHMENT).decode(), "filename": "draft.txt"}]})
            md = _raw(gmail, d["message_id"])
            checks["draft_guard_clean"] = problems(md) == []
            checks["draft_signature_marker"] = SIGNATURE_MARKER in _html(md)
            u = await call("update_gmail_draft", {"draft_id": d["draft_id"], "body": "גוף מעודכן לטיוטה"})
            mu = _raw(gmail, u["message_id"])
            checks["draft_update_body"] = "גוף מעודכן לטיוטה" in _plain(mu)
            checks["draft_update_marker"] = SIGNATURE_MARKER in _html(mu)
            checks["draft_update_kept_attachment"] = [a.get_filename() for a in mu.iter_attachments()] == ["draft.txt"]
            checks["draft_update_guard_clean"] = problems(mu) == []
            gmail.users().drafts().delete(userId="me", id=d["draft_id"]).execute()  # our own test draft

            # 5. reading, attachment link, delete dry run
            c = await call("get_gmail_message_content", {"message_id": s1["message_id"]})
            checks["content_subject"] = c.get("subject") == SUBJECT
            checks["content_attachment_listed"] = [a["filename"] for a in c.get("attachments", [])] == ["check.txt"]
            b = await call("get_gmail_messages_content_batch", {"message_ids": [s1["message_id"], s2["message_id"]],
                                                                "format": "metadata"})
            checks["batch_metadata"] = b.get("count") == 2 and all("labels" in m and "snippet" in m
                                                                   for m in b["messages"])
            a = await call("get_gmail_attachment_content", {"message_id": s1["message_id"], "attachment_index": 0})
            data = Path(a["path"]).read_bytes() if a.get("path") else None
            checks["attachment_saved"] = data == ATTACHMENT if data is not None else bool(a.get("download_url"))
            q = await call("delete_gmail_messages_by_query", {"query": f'subject:"{TAG}"', "confirm": False})
            checks["delete_dry_run_counts_only"] = q.get("dry_run") is True and q.get("matched", 0) >= 3
    except Exception as e:
        report["error"] = f"{type(e).__name__}: {e}"

    ok = "error" not in report and all(checks.values())
    print(json.dumps(report, ensure_ascii=False, indent=1, default=str))
    return 0 if ok else 1


if __name__ == "__main__":
    os.environ.setdefault("GWMP_FILES_DIR", str(Path(os.environ.get("GWMP_CONFIG_DIR", ".")) / "files"))
    raise SystemExit(asyncio.run(main()))
