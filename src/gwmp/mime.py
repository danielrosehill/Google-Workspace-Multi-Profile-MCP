"""MIME message building, including the non-ASCII Subject fix.

Subject fix (ported from danielrosehill/Google-Workspace-MCP-Gateway commit 4f25abad, 2026-11-19):
the stdlib folds a long non-ASCII Subject into several RFC 2047 encoded words and can put a space as
the first character of the next word. Gmail drops that space when it decodes, so "של ירושלים"
arrived as "שלירושלים". We re-encode the Subject so no encoded word starts or ends with whitespace;
the split lands inside a word instead. Remove when CPython folds differently (the test
`test_stdlib_fold_loses_the_space_without_the_patch` will start failing).
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formataddr, formatdate, make_msgid

_SUBJECT_RE = re.compile(rb"^Subject:.*?\r\n(?![ \t])", re.S | re.M)


def encoded_subject(subject: str, max_bytes: int = 39) -> str:
    """RFC 2047 base64 words of at most `max_bytes` UTF-8 bytes, none with edge whitespace."""
    chunks: list[str] = []
    cur = ""
    for ch in subject:
        if cur and len((cur + ch).encode("utf-8")) > max_bytes:
            k = len(cur)
            # move the split left until neither side of it is whitespace
            while k > 1 and (cur[k - 1].isspace() or (cur + ch)[k].isspace()):
                k -= 1
            chunks.append(cur[:k])
            cur = cur[k:]
        cur += ch
    if cur:
        chunks.append(cur)
    words = ["=?utf-8?b?" + base64.b64encode(c.encode("utf-8")).decode("ascii") + "?=" for c in chunks]
    return "\r\n ".join(words)


def resubject_no_edge_spaces(raw: bytes, subject: str) -> bytes:
    """Replace the Subject header in a serialised message with `encoded_subject(subject)`."""
    if not subject or subject.isascii():
        return raw
    head, sep, rest = raw.partition(b"\r\n\r\n")
    new_head, n = _SUBJECT_RE.subn(
        lambda _m: b"Subject: " + encoded_subject(subject).encode("ascii") + b"\r\n", head + b"\r\n", count=1
    )
    return (new_head[:-2] + sep + rest) if n else raw


@dataclass
class Attachment:
    filename: str
    mime_type: str
    data: bytes


def _addr_list(v: str | list[str] | None) -> str | None:
    if not v:
        return None
    if isinstance(v, str):
        return v
    return ", ".join(a for a in v if a)


def build_message(
    *,
    to: str | list[str],
    subject: str,
    plain: str | None,
    html: str | None,
    from_email: str,
    from_name: str | None = None,
    cc: str | list[str] | None = None,
    bcc: str | list[str] | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
    attachments: list[Attachment] | None = None,
) -> bytes:
    """Serialise a message (CRLF, SMTP policy) ready for Gmail `users.messages.send`."""
    if plain is None and html is None:
        raise ValueError("message needs a plain or an HTML body")
    m = EmailMessage(policy=SMTP)
    m["From"] = formataddr((from_name, from_email)) if from_name else from_email
    m["To"] = _addr_list(to)
    if c := _addr_list(cc):
        m["Cc"] = c
    if b := _addr_list(bcc):
        m["Bcc"] = b
    m["Subject"] = subject
    m["Date"] = formatdate(localtime=False)
    m["Message-ID"] = make_msgid(domain=from_email.rsplit("@", 1)[-1])
    if in_reply_to:
        m["In-Reply-To"] = in_reply_to
        m["References"] = references or in_reply_to
    elif references:
        m["References"] = references

    if plain is not None:
        m.set_content(plain, charset="utf-8")
        if html is not None:
            m.add_alternative(html, subtype="html", charset="utf-8")
    else:
        m.set_content(html, subtype="html", charset="utf-8")

    for a in attachments or []:
        maintype, _, subtype = a.mime_type.partition("/")
        m.add_attachment(a.data, maintype=maintype or "application", subtype=subtype or "octet-stream",
                         filename=a.filename)

    return resubject_no_edge_spaces(m.as_bytes(policy=SMTP), subject)
