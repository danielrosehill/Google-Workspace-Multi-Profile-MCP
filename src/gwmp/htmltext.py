"""HTML <-> text helpers for outgoing mail.

Ported from taylorwilsdon/google_workspace_mcp (MIT, (c) 2025 Taylor Wilsdon) as carried in the fork
danielrosehill/Google-Workspace-MCP-Gateway, `gmail/gmail_helpers.py` (`_HTMLBlockTextExtractor`,
`html_to_text_preserving_breaks`, `html_newlines_to_br`), so the signature and plain-text alternative
behave exactly as they did on the previous server.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

_BLOCK_TAGS = frozenset(
    "address article aside blockquote dd div dl dt fieldset figcaption figure footer form h1 h2 h3 h4 h5 h6 "
    "header hr li main nav ol p pre section table tbody tfoot thead tr ul".split()
)


class _BlockTextExtractor(HTMLParser):
    """Text from HTML with block boundaries and <br> kept as line breaks (signatures are line-by-line)."""

    def __init__(self) -> None:
        super().__init__()
        self._text: list[str] = []
        self._skip = False

    def _br(self, force: bool = False) -> None:
        if self._text and (force or self._text[-1] != "\n"):
            self._text.append("\n")

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip = True
        elif not self._skip:
            if tag == "br":
                self._br(force=True)  # consecutive <br> are intentional empty lines
            elif tag in _BLOCK_TAGS:
                self._br()

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = False
        elif tag in _BLOCK_TAGS and not self._skip:
            self._br()

    def handle_data(self, data):
        if self._skip:
            return
        normalized = re.sub(r"\s+", " ", data)  # source whitespace is not a visible break
        if normalized == " " and (not self._text or self._text[-1] == "\n"):
            return
        self._text.append(normalized)

    def get_text(self) -> str:
        lines = [" ".join(line.split()) for line in "".join(self._text).splitlines()]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def html_to_text_preserving_breaks(html_content: str) -> str:
    """HTML to plain text, keeping block boundaries as line breaks. Falls back to the input on parse errors."""
    try:
        p = _BlockTextExtractor()
        p.feed(html_content)
        p.close()  # flush a trailing incomplete entity
        return p.get_text()
    except Exception:
        return html_content


_NL_BLOCK_TAGS = frozenset(
    "address aside fieldset figure footer header main nav p div br hr ul ol li dl dt dd table thead tbody tfoot "
    "tr td th blockquote pre h1 h2 h3 h4 h5 h6 html head title meta link body center section article".split()
)
_VOID_TAGS = frozenset("area br col embed hr img input link meta wbr".split())
_HTML_TAG_RE = re.compile(r"<\s*(/?)\s*([a-zA-Z][a-zA-Z0-9]*)(?:\"[^\"]*\"|'[^']*'|[^'\">])*>")
_RAW_TEXT_RE = re.compile(r"<\s*(?:pre|style|script|textarea)\b", re.I)
_NEWLINE_RUN_RE = re.compile(r"((?:\r?\n)+)")


def html_newlines_to_br(html_body: str) -> str:
    """Turn bare newlines that separate content in caller-authored HTML into <br>.

    Agents often send body_format="html" with paragraphs separated by "\\n" only; browsers collapse that.
    Newlines next to block tags, just inside inline elements, before indentation or at either end are
    formatting and are left alone, so well-formed HTML comes back byte-identical. Bodies with <pre>,
    <style>, <script> or <textarea> are never touched. Apply only to the caller's body, never to quoted
    or forwarded third-party markup.
    """
    if not html_body or "\n" not in html_body or _RAW_TEXT_RE.search(html_body):
        return html_body
    tokens: list[tuple[bool, str, bool, bool]] = []  # (is_tag, raw, edge_after, edge_before)
    pos = 0
    for m in _HTML_TAG_RE.finditer(html_body):
        if m.start() > pos:
            tokens.append((False, html_body[pos : m.start()], False, False))
        closing, name = bool(m.group(1)), m.group(2).lower()
        block = name in _NL_BLOCK_TAGS
        tokens.append((True, m.group(0), block or (not closing and name not in _VOID_TAGS), block or closing))
        pos = m.end()
    if pos < len(html_body):
        tokens.append((False, html_body[pos:], False, False))

    out: list[str] = []
    for i, (is_tag, text, _, _) in enumerate(tokens):
        if is_tag:
            out.append(text)
            continue
        prev_edge = i == 0 or tokens[i - 1][2]
        next_edge = i + 1 == len(tokens) or tokens[i + 1][3]
        pieces = _NEWLINE_RUN_RE.split(text)
        content = [j for j, p in enumerate(pieces) if p.strip()]
        first = content[0] if content else len(pieces)
        last = content[-1] if content else -1
        rebuilt: list[str] = []
        for j, piece in enumerate(pieces):
            if j % 2 == 0:
                rebuilt.append(piece)
                continue
            indented = bool(pieces[j + 1])
            if (j < first and prev_edge) or (j > last and (next_edge or indented)):
                rebuilt.append(piece)
            else:
                rebuilt.append("<br>" * min(piece.count("\n"), 2) + "\n")
        out.append("".join(rebuilt))
    return "".join(out)
