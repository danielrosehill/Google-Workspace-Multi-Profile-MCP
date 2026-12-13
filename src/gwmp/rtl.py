"""Right-to-left auto-wrap for Hebrew, Arabic, Farsi and Urdu email bodies.

Rules (docs/DESIGN.md, "RTL auto-wrap"):
- A body that contains RTL letters is sent as HTML wrapped in
  `<div dir="rtl" lang=".." style="direction:rtl;text-align:right">`.
- Plain text is HTML-escaped with newlines turned into `<br>`; the original text stays as the
  `text/plain` alternative.
- HTML that already carries `dir="rtl"` is left alone.
- Runs of Latin letters and digits with separators (plates `77-702-13`, policy `3027052193/26`,
  emails, URLs, English phrases) are isolated in `<span dir="ltr">` so the bidi algorithm does not
  reorder their parts. `dir` on any HTML element implies `unicode-bidi: isolate`; a span is used
  rather than `<bdi>` because more mail clients honour it.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

RTL_RE = re.compile("[֐-׿؀-ۿݐ-ݿࢠ-ࣿיִ-﷿ﹰ-﻿]")
_HEBREW_RE = re.compile("[֐-׿יִ-ﭏ]")
_URDU_ONLY = set("ٹڈڑںےۓہھ")
_FARSI_ONLY = set("پچژگکی")

_RTL_ATTR_RE = re.compile(r"""\bdir\s*=\s*["']?rtl\b""", re.I)
_BODY_OPEN_RE = re.compile(r"<body\b[^>]*>", re.I)
_BODY_CLOSE_RE = re.compile(r"</body\s*>", re.I)
_TAG_RE = re.compile(r"(<!--.*?-->|<[^>]*>)", re.S)
_RAW_TEXT_TAGS = ("script", "style", "head", "title")

# One LTR token: starts and ends with a Latin letter or digit, may contain separators.
_TOK = r"[A-Za-z0-9](?:[A-Za-z0-9._%+\-/@:#?=~]*[A-Za-z0-9/])?"
# Tokens joined by spaces stay one run, so "Car Insurance Ltd" is not reversed word by word.
LTR_RUN_RE = re.compile(rf"{_TOK}(?:[ \t]+{_TOK})*")


def has_rtl(text: str | None) -> bool:
    return bool(text) and RTL_RE.search(text) is not None


def detect_lang(text: str) -> str:
    """Best-effort language tag for the `lang` attribute: he, fa, ur or ar."""
    if _HEBREW_RE.search(text):
        heb = len(_HEBREW_RE.findall(text))
        arabic = len(RTL_RE.findall(text)) - heb
        if heb >= arabic:
            return "he"
    chars = set(text)
    if chars & _URDU_ONLY:
        return "ur"
    if chars & _FARSI_ONLY:
        return "fa"
    return "ar"


def _needs_isolation(run: str) -> bool:
    # A bare digit string renders correctly in RTL text; anything with letters or separators may not.
    return not run.isdigit()


def _isolate_raw(text: str) -> str:
    """Escape plain text and isolate its LTR runs."""
    out: list[str] = []
    pos = 0
    for m in LTR_RUN_RE.finditer(text):
        out.append(html.escape(text[pos : m.start()], quote=False))
        run = html.escape(m.group(), quote=False)
        out.append(f'<span dir="ltr">{run}</span>' if _needs_isolation(m.group()) else run)
        pos = m.end()
    out.append(html.escape(text[pos:], quote=False))
    return "".join(out)


def _isolate_escaped(text: str) -> str:
    """Isolate LTR runs in an already-escaped HTML text node (entities are left untouched)."""

    def sub(m: re.Match[str]) -> str:
        run = m.group()
        return f'<span dir="ltr">{run}</span>' if _needs_isolation(run) else run

    # Split out entities so their names are never wrapped.
    parts = re.split(r"(&#?\w+;)", text)
    return "".join(p if p.startswith("&") and p.endswith(";") else LTR_RUN_RE.sub(sub, p) for p in parts)


def isolate_ltr_in_html(fragment: str) -> str:
    """Isolate LTR runs in the text nodes of an HTML fragment, skipping tags, comments and raw text."""
    out: list[str] = []
    skip: str | None = None
    for part in _TAG_RE.split(fragment):
        if not part:
            continue
        if part.startswith("<"):
            out.append(part)
            m = re.match(r"<\s*(/)?\s*([a-zA-Z0-9]+)", part)
            if m:
                closing, tag = m.group(1), m.group(2).lower()
                if skip is None and not closing and tag in _RAW_TEXT_TAGS:
                    skip = tag
                elif skip == tag and closing:
                    skip = None
            continue
        out.append(part if skip else _isolate_escaped(part))
    return "".join(out)


def plain_to_html(text: str) -> str:
    """Escape plain text, isolate LTR runs and turn newlines into <br>."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "<br>\n".join(_isolate_raw(line) for line in text.split("\n"))


def _wrap(inner: str, lang: str) -> str:
    return f'<div dir="rtl" lang="{lang}" style="direction:rtl;text-align:right">{inner}</div>'


@dataclass
class Body:
    plain: str | None
    html: str | None
    rtl_applied: bool = False
    lang: str | None = None


def prepare_body(body: str, body_format: str = "plain", rtl_auto: bool = True) -> Body:
    """Turn a tool-call body into the text/plain and text/html parts to send.

    plain + no RTL -> plain only. plain + RTL -> plain alternative + wrapped HTML.
    html -> html (wrapped when it has RTL letters and no dir="rtl"); no plain part is invented.
    """
    fmt = (body_format or "plain").lower()
    if fmt not in ("plain", "html"):
        raise ValueError(f"body_format must be 'plain' or 'html', not {body_format!r}")
    if fmt == "plain":
        if not (rtl_auto and has_rtl(body)):
            return Body(plain=body, html=None)
        lang = detect_lang(body)
        return Body(plain=body, html=_wrap(plain_to_html(body), lang), rtl_applied=True, lang=lang)

    if not (rtl_auto and has_rtl(html.unescape(body))) or _RTL_ATTR_RE.search(body):
        return Body(plain=None, html=body)
    lang = detect_lang(html.unescape(body))
    open_m = _BODY_OPEN_RE.search(body)
    close_m = _BODY_CLOSE_RE.search(body)
    if open_m and close_m and close_m.start() >= open_m.end():
        inner = body[open_m.end() : close_m.start()]
        wrapped = body[: open_m.end()] + _wrap(isolate_ltr_in_html(inner), lang) + body[close_m.start() :]
    else:
        wrapped = _wrap(isolate_ltr_in_html(body), lang)
    return Body(plain=None, html=wrapped, rtl_applied=True, lang=lang)
