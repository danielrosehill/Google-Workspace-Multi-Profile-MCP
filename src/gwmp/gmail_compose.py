"""Composing outgoing bodies: caller body + signature + quoted reply or forwarded original.

Layout and markers follow the previous server (danielrosehill/Google-Workspace-MCP-Gateway,
gmail/gmail_tools.py `_append_signature_to_body`, `_build_quoted_reply_body`, and gmail_helpers.py
`_wrap_signature_html`, `_build_forward_content`), with the RTL rule applied to each block separately:

    [caller body]           RTL-wrapped on its own if it contains RTL letters (rtl.prepare_body)
    <br><br>[signature]     <div data-smartmail="gmail_signature"><div dir="ltr|rtl">…</div></div>
    <br><br>[quote]         <div class="gmail_quote">attribution<blockquote>original</blockquote></div>
    or [forwarded message]  ---------- Forwarded message --------- header block + original

Blocks are siblings, so a Hebrew reply above an English quote does not right-align the quote, and an
English body above a Hebrew signature does not right-align the body. The guard (outbound.py) runs
afterwards on the serialised message and catches anything this misses.
"""

from __future__ import annotations

import html as htmllib
import re
from dataclasses import dataclass

from . import rtl
from .htmltext import html_newlines_to_br, html_to_text_preserving_breaks

SIGNATURE_MARKER = 'data-smartmail="gmail_signature"'
_LATIN_RE = re.compile(r"[A-Za-z]")
_BODY_INNER_RE = re.compile(r"<body\b[^>]*>(.*)</body\s*>", re.I | re.S)
_HEAD_RE = re.compile(r"<head\b.*?</head\s*>", re.I | re.S)


@dataclass
class Original:
    """The message being replied to or forwarded."""

    sender: str
    date: str
    subject: str = ""
    to: str = ""
    text_body: str = ""
    html_body: str = ""


def _dominant_dir(text: str) -> str:
    return "rtl" if len(rtl.RTL_RE.findall(text)) >= max(1, len(_LATIN_RE.findall(text))) else "ltr"


def wrap_signature_html(signature_html: str, rtl_auto: bool = True) -> str:
    """Gmail's signature marker. The inner dir is rtl when the signature is mostly RTL letters (and rtl_auto)."""
    text = html_to_text_preserving_breaks(signature_html)
    if rtl_auto and _dominant_dir(text) == "rtl":
        inner = f'<div dir="rtl" lang="{rtl.detect_lang(text)}">{rtl.isolate_ltr_in_html(signature_html)}</div>'
    else:
        inner = f'<div dir="ltr">{signature_html}</div>'
    return f"<div {SIGNATURE_MARKER}>{inner}</div>"


def signature_text(signature_html: str) -> str:
    return html_to_text_preserving_breaks(signature_html).strip()


def _embeddable(original_html: str) -> str:
    """The original's HTML without <head> (its styles would leak into ours) and outside its <body>."""
    m = _BODY_INNER_RE.search(original_html)
    return _HEAD_RE.sub("", m.group(1) if m else original_html)


def _directed(fragment_html: str, rtl_auto: bool) -> str:
    """An embedded original keeps its own direction; one with bare RTL text gets the RTL wrap."""
    if not rtl_auto:
        return fragment_html
    return rtl.fix_html(fragment_html)[0]


def quote_block(original: Original, rtl_auto: bool = True) -> tuple[str, str]:
    """(html, plain) for a quoted reply."""
    attribution = f"On {original.date}, {original.sender} wrote:" if original.date else f"{original.sender} wrote:"
    orig_html = _embeddable(original.html_body) if original.html_body.strip() else \
        rtl.plain_to_html(original.text_body) if rtl_auto else \
        htmllib.escape(original.text_body).replace("\n", "<br>\n")
    html_part = ('<div class="gmail_quote"><span dir="auto">' + htmllib.escape(attribution) + "</span><br>"
                 '<blockquote style="margin:0 0 0 .8ex;border-left:1px solid #ccc;padding-left:1ex">'
                 + _directed(orig_html, rtl_auto) + "</blockquote></div>")
    orig_text = original.text_body or html_to_text_preserving_breaks(original.html_body)
    plain = attribution + "\n" + "\n".join(f"> {line}" for line in orig_text.splitlines())
    return html_part, plain


def forward_block(original: Original, rtl_auto: bool = True) -> tuple[str, str]:
    """(html, plain) for a forwarded message, as the previous server laid it out."""
    head = [("From", original.sender), ("Date", original.date), ("Subject", original.subject), ("To", original.to)]
    head_text = "---------- Forwarded message ---------\n" + "\n".join(f"{k}: {v}" for k, v in head)
    head_html = ('<div style="color: #777;" dir="auto">---------- Forwarded message ---------<br/>'
                 + "<br/>".join(f"{k}: {htmllib.escape(v)}" for k, v in head) + "</div>")
    body_html = _embeddable(original.html_body) if original.html_body.strip() else \
        rtl.plain_to_html(original.text_body)
    html_part = ('<div style="border-left: 1px solid #ccc; padding-left: 10px; margin-left: 10px;">'
                 f"{head_html}<br/>{_directed(body_html, rtl_auto)}</div>")
    orig_text = original.text_body or html_to_text_preserving_breaks(original.html_body)
    return html_part, f"{head_text}\n\n{orig_text}"


def forward_subject(original_subject: str, override: str | None) -> str:
    if override:
        return override
    s = original_subject or "(no subject)"
    return s if s.lower().lstrip().startswith(("fwd:", "fw:")) else f"Fwd: {s}"


def reply_subject(original_subject: str) -> str:
    s = original_subject or ""
    return s if s.lower().lstrip().startswith("re:") else f"Re: {s}".rstrip()


def compose(
    body: str,
    body_format: str,
    *,
    rtl_auto: bool = True,
    signature_html: str | None = None,
    quote: Original | None = None,
    forward: Original | None = None,
) -> rtl.Body:
    """Caller body (RTL rule) + signature + quote/forward. Returns the text/plain and text/html parts.

    A plain body keeps a text/plain alternative. An HTML body gets no invented plain part unless the
    caller's body was plain. When anything is appended, an HTML part is always built so the signature
    and quote keep their markup and direction.
    """
    fmt = (body_format or "plain").lower()
    if fmt == "html":
        body = html_newlines_to_br(body)  # caller-authored HTML only, never the quoted original
    b = rtl.prepare_body(body or "", fmt, rtl_auto=rtl_auto)
    sig = (signature_html or "").strip()
    tail_html: list[str] = []
    tail_plain: list[str] = []
    if sig:
        tail_html.append(wrap_signature_html(sig, rtl_auto))
        if st := signature_text(sig):
            tail_plain.append(st)
    for orig, block in ((quote, quote_block), (forward, forward_block)):
        if orig is not None:
            h, p = block(orig, rtl_auto)
            tail_html.append(h)
            tail_plain.append(p)
    if not tail_html:
        return b

    html_part = b.html
    if html_part is None:  # plain, non-RTL body
        html_part = htmllib.escape(b.plain or "", quote=False).replace("\n", "<br>\n")
    has_body = bool((body or "").strip())
    html_part = (html_part + "<br><br>" if has_body else "") + "<br><br>".join(tail_html)
    plain_part = None
    if b.plain is not None:
        plain_part = ((b.plain + "\n\n") if has_body else "") + "\n\n".join(tail_plain)
    lang = b.lang or (rtl.detect_lang(html_part) if rtl_auto and rtl.has_rtl(html_part) else None)
    return rtl.Body(plain=plain_part, html=html_part, rtl_applied=b.rtl_applied, lang=lang)
