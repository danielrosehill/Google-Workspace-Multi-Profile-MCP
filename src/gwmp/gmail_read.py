"""Reading Gmail messages through the REST API: payload parsing, message and thread content, reply context.

Header names and their order follow the previous server's `_format_message_header_lines`
(danielrosehill/Google-Workspace-MCP-Gateway, gmail/gmail_tools.py), including its local patch
fbe900da: List-Unsubscribe-Post, Auto-Submitted, labels and snippet in metadata results.
Results are JSON objects rather than the old formatted text.
"""

from __future__ import annotations

import base64
from email.utils import getaddresses, parseaddr
from typing import Any

from .htmltext import html_to_text_preserving_breaks

HEADERS = ["Subject", "From", "Date", "Reply-To", "Message-ID", "In-Reply-To", "References", "To", "Cc",
           "List-Unsubscribe", "Precedence", "List-Id", "List-Unsubscribe-Post", "Auto-Submitted"]
BODY_LIMIT = 20_000  # characters, as before; `full=True` lifts it


def web_link(message_id: str) -> str:
    return f"https://mail.google.com/mail/u/0/#all/{message_id}"


def headers_of(payload: dict[str, Any]) -> dict[str, str]:
    """Header name -> value for the HEADERS we report (first occurrence, case-insensitive)."""
    wanted = {h.lower(): h for h in HEADERS}
    out: dict[str, str] = {}
    for h in payload.get("headers", []) or []:
        key = wanted.get((h.get("name") or "").lower())
        if key and key not in out:
            out[key] = h.get("value", "")
    return out


def _decode(data: str | None) -> str:
    if not data:
        return ""
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    return raw.decode("utf-8", errors="replace")


def walk_payload(payload: dict[str, Any]) -> tuple[str, str, list[dict[str, Any]]]:
    """(text_body, html_body, attachments). Bodies are the first text/plain and text/html non-attachment parts.

    Attachments: {index, filename, mime_type, size, attachment_id, in_attached_message}. `index` is the
    attachment's position, stable across fetches (Gmail attachment IDs are not).
    """
    text = html = ""
    atts: list[dict[str, Any]] = []

    def visit(part: dict[str, Any], nested: bool) -> None:
        nonlocal text, html
        mt = (part.get("mimeType") or "").lower()
        filename = part.get("filename") or ""
        body = part.get("body") or {}
        if filename or body.get("attachmentId") and not mt.startswith("multipart/"):
            atts.append({"index": len(atts), "filename": filename or f"attachment-{len(atts) + 1}",
                         "mime_type": mt, "size": body.get("size", 0), "attachment_id": body.get("attachmentId"),
                         "in_attached_message": nested})
            return
        if mt == "text/plain" and not text and not nested:
            text = _decode(body.get("data"))
        elif mt == "text/html" and not html and not nested:
            html = _decode(body.get("data"))
        for sub in part.get("parts", []) or []:
            visit(sub, nested or mt == "message/rfc822")

    visit(payload or {}, False)
    return text, html, atts


def _key(header: str) -> str:
    """JSON key for a header. The RFC 822 Message-ID becomes `message_id_header`: `message_id` is Gmail's ID."""
    return "message_id_header" if header == "Message-ID" else header.lower().replace("-", "_")


def _truncate(s: str, full: bool) -> str:
    return s if full or len(s) <= BODY_LIMIT else s[:BODY_LIMIT] + "\n\n[Content truncated...]"


def message_result(msg: dict[str, Any], *, body_format: str = "text", full: bool = False,
                   metadata: bool = False, raw_mime: str | None = None) -> dict[str, Any]:
    """One message as JSON. `metadata` adds labels and snippet and omits the body (the batch triage shape)."""
    mid = msg.get("id")
    payload = msg.get("payload") or {}
    out: dict[str, Any] = {"message_id": mid, "thread_id": msg.get("threadId")}
    hdr = headers_of(payload)
    for h in HEADERS:
        if h in hdr:
            out[_key(h)] = hdr[h]
    if metadata:
        out["labels"] = msg.get("labelIds", [])
        out["snippet"] = msg.get("snippet", "")
        out["web_link"] = web_link(mid)
        return out
    out["web_link"] = web_link(mid)
    text, html, atts = walk_payload(payload)
    if body_format == "raw":
        out["raw_mime"] = _truncate(raw_mime or "", full)
    elif body_format == "html":
        out["body"] = _truncate(html or text, full)
        out["body_format"] = "html" if html else "text"
    else:
        out["body"] = _truncate(text or (html_to_text_preserving_breaks(html) if html else ""), full)
        out["body_format"] = "text"
    out["attachments"] = atts
    out["labels"] = msg.get("labelIds", [])
    return out


def _addrs(value: str) -> list[str]:
    return [a for _, a in getaddresses([value]) if a]


def reply_context(thread: dict[str, Any], in_reply_to: str | None) -> dict[str, Any] | None:
    """Pick the message being replied to in a thread and derive the reply headers.

    The target is the message whose Message-ID equals `in_reply_to`, else the latest message that is not
    a draft or in trash and has a Message-ID. References = the target's References + its Message-ID.
    """
    msgs = thread.get("messages", []) or []
    target = None
    if in_reply_to:
        want = in_reply_to.strip()
        target = next((m for m in msgs if headers_of(m.get("payload") or {}).get("Message-ID", "").strip() == want),
                      None)
    if target is None:
        for m in reversed(msgs):
            labels = set(m.get("labelIds", []) or [])
            if labels & {"DRAFT", "TRASH"}:
                continue
            if headers_of(m.get("payload") or {}).get("Message-ID"):
                target = m
                break
    if target is None:
        return None
    hdr = headers_of(target.get("payload") or {})
    mid = hdr.get("Message-ID", "").strip()
    refs = " ".join(x for x in (hdr.get("References", "").strip(), mid) if x)
    text, html, _ = walk_payload(target.get("payload") or {})
    return {"message": target, "headers": hdr, "in_reply_to": mid, "references": refs,
            "text_body": text, "html_body": html}


def reply_all_recipients(hdr: dict[str, str], own: set[str], to: list[str] | None,
                         cc: list[str] | None) -> tuple[list[str], list[str]]:
    """To = Reply-To or From of the target; Cc = its To and Cc minus yourself and To. Explicit values win."""
    own = {o.lower() for o in own if o}
    if not to:
        to = _addrs(hdr.get("Reply-To") or hdr.get("From", ""))
        if all(a.lower() in own for a in to):  # replying to your own message: go back to its recipients
            to = [a for a in _addrs(hdr.get("To", "")) if a.lower() not in own]
    if cc is None:
        seen = {a.lower() for a in to} | own
        cc = []
        for a in _addrs(hdr.get("To", "")) + _addrs(hdr.get("Cc", "")):
            if a.lower() not in seen:
                seen.add(a.lower())
                cc.append(a)
    return list(to), list(cc)


def sender_name(value: str) -> str:
    name, addr = parseaddr(value)
    return name or addr or value
