"""Body composition: signature parity with the previous server, quotes, forwards, and per-block direction."""

from gwmp import rtl
from gwmp.gmail_compose import (
    SIGNATURE_MARKER,
    Original,
    compose,
    forward_subject,
    reply_subject,
    wrap_signature_html,
)
from gwmp.htmltext import html_newlines_to_br, html_to_text_preserving_breaks

SIG = "<div>-Daniel</div><div>Daniel Rosehill</div><div>+1 555 0100</div>"
HEB_SIG = "<div>בברכה,</div><div>דניאל</div><div>050-1234567</div>"


def test_signature_text_keeps_lines():
    assert html_to_text_preserving_breaks(SIG) == "-Daniel\nDaniel Rosehill\n+1 555 0100"
    assert html_to_text_preserving_breaks("a<br><br>b &amp") == "a\n\nb &"


def test_newlines_to_br_only_between_content():
    assert html_newlines_to_br("one\ntwo") == "one<br>\ntwo"
    well_formed = "<p>a</p>\n<p>b</p>"
    assert html_newlines_to_br(well_formed) == well_formed
    assert html_newlines_to_br("<pre>a\nb</pre>") == "<pre>a\nb</pre>"


def test_signature_marker_and_direction():
    assert wrap_signature_html(SIG) == f'<div {SIGNATURE_MARKER}><div dir="ltr">{SIG}</div></div>'
    h = wrap_signature_html(HEB_SIG)
    assert h.startswith(f'<div {SIGNATURE_MARKER}><div dir="rtl" lang="he">')
    assert '<span dir="ltr">050-1234567</span>' in h
    assert wrap_signature_html(HEB_SIG, rtl_auto=False).startswith(f'<div {SIGNATURE_MARKER}><div dir="ltr">')


def test_plain_ltr_body_with_signature():
    b = compose("Hello\nthere", "plain", signature_html=SIG)
    assert b.plain == "Hello\nthere\n\n-Daniel\nDaniel Rosehill\n+1 555 0100"
    assert b.html.startswith("Hello<br>\nthere<br><br>") and SIGNATURE_MARKER in b.html


def test_hebrew_body_ltr_signature_are_siblings():
    b = compose("שלום", "plain", signature_html=SIG)
    assert b.html.startswith('<div dir="rtl" lang="he"')
    assert b.html.index("</div><br><br><div " + SIGNATURE_MARKER) > 0
    assert rtl.rtl_violations(b.html) == []


def test_ltr_body_hebrew_signature_is_rtl():
    # v1.00 gap: a non-RTL body plus a Hebrew-only signature went out unwrapped.
    b = compose("Hello", "plain", signature_html=HEB_SIG)
    assert rtl.rtl_violations(b.html) == []
    assert not b.html.startswith("<div dir=\"rtl\"")  # the English body is not right-aligned


def test_mixed_signature_minority_hebrew_isolated_by_guard_rule():
    sig = "<div>Daniel Rosehill (דניאל)</div><div>Jerusalem</div>"
    h = wrap_signature_html(sig)
    assert 'dir="ltr"' in h
    fixed, actions = rtl.fix_html(h)
    assert rtl.rtl_violations(fixed) == [] and actions


def test_html_body_signature():
    b = compose("<p>Hi</p>", "html", signature_html=SIG)
    assert b.plain is None and b.html == f"<p>Hi</p><br><br><div {SIGNATURE_MARKER}><div dir=\"ltr\">{SIG}</div></div>"


def test_quote_block_hebrew_reply_english_original():
    orig = Original(sender="Bob <bob@x.org>", date="Mon, 1 Dec 2026", text_body="line one\nline two")
    b = compose("תודה", "plain", signature_html=SIG, quote=orig)
    assert b.plain.endswith("On Mon, 1 Dec 2026, Bob <bob@x.org> wrote:\n> line one\n> line two")
    assert '<div class="gmail_quote">' in b.html and "<blockquote" in b.html
    assert rtl.rtl_violations(b.html) == []
    q = b.html[b.html.index('<div class="gmail_quote">'):]
    assert 'dir="rtl"' not in q  # the English quote keeps LTR


def test_quote_hebrew_original_html_without_dir_gets_rtl():
    orig = Original(sender="a@x.org", date="", html_body="<html><head><style>p{}</style></head>"
                                                           "<body><p>שלום רב</p></body></html>")
    b = compose("Thanks", "plain", quote=orig)
    assert "<style>" not in b.html and rtl.rtl_violations(b.html) == []
    assert "a@x.org wrote:" in b.html


def test_forward_layout():
    orig = Original(sender="a@x.org", date="D", subject="Report", to="me@x.org", text_body="body text")
    b = compose("FYI", "plain", forward=orig)
    assert "---------- Forwarded message ---------\nFrom: a@x.org\nDate: D\nSubject: Report\nTo: me@x.org" in b.plain
    assert b.plain.startswith("FYI\n\n") and b.plain.endswith("body text")
    assert "Forwarded message" in b.html and "border-left: 1px solid #ccc" in b.html


def test_subjects():
    assert forward_subject("Report", None) == "Fwd: Report"
    assert forward_subject("FW: Report", None) == "FW: Report"
    assert forward_subject("Report", "Custom") == "Custom"
    assert reply_subject("Hello") == "Re: Hello" and reply_subject("RE: Hello") == "RE: Hello"
