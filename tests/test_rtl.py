import re

from gwmp.rtl import detect_lang, fix_html, has_rtl, prepare_body, rtl_violations

HEB = "שלום,\nמספר הרכב 77-702-13 ומספר הפוליסה 3027052193/26.\nפרטים: claims@example.org או https://example.org/a?b=1"


def test_detection():
    assert has_rtl("שלום") and has_rtl("مرحبا") and not has_rtl("hello 123")
    assert detect_lang("שלום") == "he"
    assert detect_lang("مرحبا") == "ar"
    assert detect_lang("این یک پیام است") == "fa"
    assert detect_lang("یہ ایک پیغام ہے") == "ur"


def test_plain_ltr_is_untouched():
    b = prepare_body("Hello\nworld", "plain")
    assert b.plain == "Hello\nworld" and b.html is None and not b.rtl_applied


def test_plain_hebrew_becomes_wrapped_html_and_keeps_plain():
    b = prepare_body(HEB, "plain")
    assert b.rtl_applied and b.lang == "he" and b.plain == HEB
    assert b.html.startswith('<div dir="rtl" lang="he" style="direction:rtl;text-align:right">')
    assert b.html.endswith("</div>")
    assert b.html.count("<br>") == 2
    for run in ["77-702-13", "3027052193/26", "claims@example.org", "https://example.org/a?b=1"]:
        assert f'<span dir="ltr">{run}</span>' in b.html, run


def test_plain_is_escaped():
    b = prepare_body("שלום <b>x</b> & y", "plain")
    assert "<b>" not in b.html and "&lt;" in b.html and "&amp;" in b.html


def test_english_phrase_is_one_run():
    b = prepare_body("פנייה ל-Car Insurance Ltd היום", "plain")
    assert '<span dir="ltr">Car Insurance Ltd</span>' in b.html


def test_bare_digits_not_wrapped():
    b = prepare_body("יש 3 קבצים", "plain")
    assert "<span" not in b.html


def test_html_without_dir_is_wrapped_and_runs_isolated():
    src = '<p>מספר <a href="https://x.org/77-1">פוליסה</a> 3027052193/26 &amp; עוד</p>'
    b = prepare_body(src, "html")
    assert b.rtl_applied and b.plain is None
    assert b.html.startswith('<div dir="rtl" lang="he"')
    assert 'href="https://x.org/77-1"' in b.html  # attributes untouched
    assert '<span dir="ltr">3027052193/26</span>' in b.html
    assert "&amp;" in b.html and "<span dir=\"ltr\">amp" not in b.html


def test_html_document_wraps_inside_body_and_skips_style():
    src = "<html><head><style>p{a:b-1}</style></head><body><p>שלום ABC-1</p></body></html>"
    b = prepare_body(src, "html")
    assert re.search(r'<body><div dir="rtl"[^>]*><p>שלום <span dir="ltr">ABC-1</span></p></div></body>', b.html)
    assert "<style>p{a:b-1}</style>" in b.html


def test_already_rtl_html_is_left_alone():
    for src in ['<div dir="rtl">שלום 77-702-13</div>', "<p DIR='RTL'>שלום</p>", "<p dir=rtl>שלום</p>"]:
        b = prepare_body(src, "html")
        assert b.html == src and not b.rtl_applied


def test_opt_out():
    b = prepare_body(HEB, "plain", rtl_auto=False)
    assert b.html is None and b.plain == HEB and not b.rtl_applied


def test_inner_rtl_element_does_not_exempt_the_rest():
    src = '<div><p dir="rtl">שלום</p><p>עוד</p></div>'
    b = prepare_body(src, "html")
    assert b.rtl_applied and b.html.startswith('<div dir="rtl"')


def test_rtl_only_inside_rtl_element_is_left_alone():
    src = '<p>Hello</p><p dir="rtl">שלום</p>'
    assert prepare_body(src, "html").html == src


def test_violations_and_fix():
    assert rtl_violations('<div dir="rtl"><span dir="ltr">ABC</span> שלום</div>') == []
    assert rtl_violations('<div dir="auto">שלום</div>') == []
    v = rtl_violations('<div dir="ltr">שלום</div><br><p>x</p>')
    assert len(v) == 1 and v[0].under == "ltr"
    assert rtl_violations("<style>.x{content:'שלום'}</style><p>x</p>") == []
    fixed, actions = fix_html('<div dir="ltr">Name: <b>דניאל</b></div>')
    assert fixed == '<div dir="ltr">Name: <b><span dir="rtl" lang="he">דניאל</span></b></div>'
    assert actions == ["isolated 1 RTL text node(s) under dir=ltr"]
