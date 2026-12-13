"""The RTL catch-all guard: the last step before any message leaves the server.

Every native path that hands a message to Gmail (send, reply, forward, draft create, draft update) goes
through `gmail_native.submit`, which calls `finalise_outbound` on the final serialised MIME bytes. The
guard re-parses the message, whatever tool or body format produced it, and checks every body part
(attachments and attached messages are not body parts):

- a text/html part with RTL letters must have dir="rtl" (or "auto") in effect for every RTL text node;
- a text/plain part with RTL letters must have a text/html alternative (an RTL body never goes out
  as plain text only, since mail clients then render it left-to-right).

On a failure it repairs the parts (`rtl.fix_html`, or adds a wrapped HTML alternative), re-serialises,
re-applies the Subject fix and checks again. If the result still fails, it raises OutboundRTLError and
nothing is sent. With the profile opt-out `rtl_auto: false` the guard is off too and only logs a warning.
A repair means composition missed a case, so it is logged and reported back to the caller.
"""

from __future__ import annotations

import html
import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import SMTP

from . import rtl
from .mime import resubject_no_edge_spaces

log = logging.getLogger("gwmp.outbound")


class OutboundRTLError(ValueError):
    """An RTL body could not be made right-to-left. The message was not sent."""


@dataclass
class Finalised:
    raw: bytes
    repairs: list[str] = field(default_factory=list)


Parts = Iterator[tuple[EmailMessage, EmailMessage | None]]


def _body_parts(part: EmailMessage, parent: EmailMessage | None = None) -> Parts:
    ctype = part.get_content_type()
    if ctype.startswith("message/"):
        return  # an attached (forwarded) message is not ours to rewrite
    if part.is_multipart():
        for sub in part.iter_parts():
            yield from _body_parts(sub, part)
    elif part.get_content_maintype() == "text" and part.get_content_subtype() in ("plain", "html") \
            and part.get_content_disposition() != "attachment" and not part.get_filename():
        yield part, parent


def _has_html_sibling(parent: EmailMessage | None) -> bool:
    return parent is not None and parent.get_content_type() == "multipart/alternative" and any(
        p.get_content_type() == "text/html" for p in parent.iter_parts()
    )


def problems(msg: EmailMessage) -> list[str]:
    """What is wrong with a parsed message's body parts, RTL-wise. Empty means it may go out."""
    out: list[str] = []
    for part, parent in _body_parts(msg):
        text = part.get_content()
        if part.get_content_subtype() == "html":
            for v in rtl.rtl_violations(text):
                out.append(f"text/html: RTL text without dir=rtl ({'under dir=ltr' if v.under else 'no dir'}): "
                           f"{v.text!r}")
        elif rtl.has_rtl(text) and not _has_html_sibling(parent):
            out.append("text/plain: RTL body with no text/html alternative")
    return out


def _parse(raw: bytes) -> EmailMessage:
    return BytesParser(policy=SMTP).parsebytes(raw)  # type: ignore[return-value]


def finalise_outbound(raw: bytes, *, rtl_auto: bool = True) -> Finalised:
    """Check, and if needed repair, the final serialised message. Raises OutboundRTLError if it can't be fixed."""
    msg = _parse(raw)
    if not rtl_auto:
        if any(rtl.has_rtl(html.unescape(p.get_content())) for p, _ in _body_parts(msg)):
            log.warning("rtl_auto is off for this profile: RTL body sent without the RTL guard")
        return Finalised(raw)
    found = problems(msg)
    if not found:
        return Finalised(raw)

    log.warning("RTL guard repairing an outbound message: %s", "; ".join(found))
    all_text = " ".join(html.unescape(p.get_content()) for p, _ in _body_parts(msg))
    lang = rtl.detect_lang(all_text)
    repairs: list[str] = []
    for part, parent in list(_body_parts(msg)):
        text = part.get_content()
        if part.get_content_subtype() == "html":
            fixed, actions = rtl.fix_html(text, lang)
            if actions:
                part.set_content(fixed, subtype="html", charset="utf-8")
                repairs += [f"text/html: {a}" for a in actions]
        elif rtl.has_rtl(text) and not _has_html_sibling(parent):
            part.add_alternative(rtl.plain_to_rtl_html(text, lang), subtype="html", charset="utf-8")
            repairs.append("text/plain: added a dir=rtl text/html alternative")

    new_raw = resubject_no_edge_spaces(msg.as_bytes(policy=SMTP), str(msg.get("Subject", "")))
    left = problems(_parse(new_raw))
    if left:
        raise OutboundRTLError("Refusing to send: the message has right-to-left text that could not be made "
                               "right-to-left: " + "; ".join(left))
    return Finalised(new_raw, repairs)
