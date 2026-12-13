"""Live acceptance check for phase 1. Sends to the profile's own address only.

    GWMP_CONFIG_DIR=... uv run python scripts/live_check.py --profile personal [--skip-send] [--skip-search]

1. Calls `send_gmail_message` through an in-process MCP client (the real tool path) with a Hebrew
   plain-text body containing a plate and a policy number, and a Hebrew subject.
2. Reads the sent message back with the Gmail API (format=raw) and checks: dir="rtl" in the HTML
   part, the numbers isolated and intact, the subject decoded with its spaces.
3. Calls `search_gmail_messages` (hosted Gmail MCP) for the message just sent.
Prints one JSON object; exit code 0 only if every executed check passed.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import time
from email import message_from_bytes, policy
from email.header import decode_header, make_header

from mcp import Client

from gwmp.server import App, create_server

SUBJECT = "בדיקת RTL: שמות הרחובות של ירושלים, רכב 77-702-13"
BODY = (
    "שלום,\n"
    "זוהי הודעת בדיקה מהשרת החדש.\n"
    "מספר הרכב 77-702-13 ומספר הפוליסה 3027052193/26.\n"
    "תודה."
)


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


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--skip-send", action="store_true")
    ap.add_argument("--skip-search", action="store_true")
    ap.add_argument("--message-id", help="read back / search for an existing message instead of sending")
    args = ap.parse_args()

    app = App()
    prof = app.router.profile(args.profile)
    report: dict = {"profile": prof.name, "checks": {}}
    ok = True
    server = create_server(app)

    async with Client(server) as client:
        msg_id = args.message_id
        if not args.skip_send and not msg_id:
            res = await client.call_tool("send_gmail_message", {
                "profile": prof.name, "to": prof.email, "subject": SUBJECT, "body": BODY,
                "include_signature": False,
            })
            sent = _payload(res)
            report["send"] = sent
            if _is_error(res):
                report["checks"]["send"] = False
                print(json.dumps(report, ensure_ascii=False, indent=1))
                return 1
            msg_id = sent.get("message_id")

        if msg_id:
            gmail = app.service(prof.name, "gmail", "v1")
            raw_b64 = gmail.users().messages().get(userId="me", id=msg_id, format="raw").execute()["raw"]
            raw = base64.urlsafe_b64decode(raw_b64)
            subj = str(make_header(decode_header(message_from_bytes(raw)["Subject"])))
            msg = message_from_bytes(raw, policy=policy.default)
            html_part = msg.get_body(("html",))
            html = html_part.get_content() if html_part else ""
            plain_part = msg.get_body(("plain",))
            plain = plain_part.get_content().replace("\r\n", "\n") if plain_part else ""
            checks = {
                "subject_exact": subj == SUBJECT,
                "subject_keeps_space": "של ירושלים" in subj,
                "html_dir_rtl": 'dir="rtl"' in html,
                "plate_isolated": '<span dir="ltr">77-702-13</span>' in html,
                "policy_isolated": '<span dir="ltr">3027052193/26</span>' in html,
                "plain_alternative_intact": plain.strip() == BODY.strip(),
            }
            report["message_id"] = msg_id
            report["subject_read_back"] = subj
            report["checks"].update(checks)
            ok &= all(checks.values())

        if not args.skip_search:
            query = "in:sent subject:(שמות הרחובות של ירושלים) newer_than:1d"
            found = False
            for _ in range(6):  # sent mail can take a few seconds to be searchable
                res = await client.call_tool("search_gmail_messages",
                                             {"profile": prof.name, "query": query, "page_size": 5})
                out = _payload(res)
                if _is_error(res):
                    report["search_error"] = out
                    break
                ids = [m.get("message_id") for m in out.get("messages", [])]
                report["search_hits"] = len(ids)
                found = (msg_id in ids) if msg_id else bool(ids)
                if found:
                    break
                time.sleep(5)
            report["checks"]["hosted_search_finds_message"] = found
            ok &= found

    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
