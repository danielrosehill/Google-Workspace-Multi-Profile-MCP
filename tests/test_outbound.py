"""The RTL catch-all guard (outbound.finalise_outbound) and the single choke point (gmail_native.submit)."""

import ast
import base64
from email import message_from_bytes, policy
from email.header import decode_header, make_header
from pathlib import Path

import pytest
from fakes import FakeGmail, make_msg

import gwmp
from gwmp import gmail_native, outbound, rtl
from gwmp.config import load_profiles
from gwmp.mime import Attachment, build_message
from gwmp.outbound import OutboundRTLError, finalise_outbound, problems

HEB_SUBJECT = "תביעה: רכב של ירושלים"


def _raw(plain=None, html=None, attachments=None, subject=HEB_SUBJECT):
    return build_message(to="x@example.org", subject=subject, plain=plain, html=html, from_email="me@example.org",
                         attachments=attachments)


def _parse(raw):
    return message_from_bytes(raw, policy=policy.default)


def _subject(raw):
    return str(make_header(decode_header(message_from_bytes(raw)["Subject"])))


def test_clean_message_passes_byte_identical():
    raw = _raw(plain="שלום", html='<div dir="rtl">שלום</div>')
    fin = finalise_outbound(raw)
    assert fin.raw == raw and fin.repairs == []


def test_ltr_message_passes():
    raw = _raw(plain="Hello", subject="Hi")
    assert finalise_outbound(raw).raw == raw


def test_plain_only_rtl_gets_html_alternative():
    raw = _raw(plain="שלום 77-702-13")
    fin = finalise_outbound(raw)
    assert fin.repairs and "text/plain" in fin.repairs[0]
    msg = _parse(fin.raw)
    html = msg.get_body(("html",)).get_content()
    assert 'dir="rtl"' in html and '<span dir="ltr">77-702-13</span>' in html
    assert msg.get_body(("plain",)).get_content().strip() == "שלום 77-702-13"
    assert _subject(fin.raw) == HEB_SUBJECT  # Subject fix re-applied after re-serialising
    assert problems(msg) == []


def test_plain_only_rtl_with_attachment():
    raw = _raw(plain="שלום", attachments=[Attachment("a.pdf", "application/pdf", b"PDF")])
    fin = finalise_outbound(raw)
    msg = _parse(fin.raw)
    assert 'dir="rtl"' in msg.get_body(("html",)).get_content()
    atts = list(msg.iter_attachments())
    assert [a.get_filename() for a in atts] == ["a.pdf"] and atts[0].get_content() == b"PDF"


def test_html_without_dir_is_wrapped():
    fin = finalise_outbound(_raw(html="<p>שלום</p>"))
    assert fin.repairs == ["text/html: wrapped body in dir=rtl"]
    assert _parse(fin.raw).get_body(("html",)).get_content().startswith('<div dir="rtl"')


def test_rtl_inside_explicit_ltr_is_isolated():
    html = '<div dir="ltr">Regards, <b>דניאל</b></div>'
    fin = finalise_outbound(_raw(html=html))
    out = _parse(fin.raw).get_body(("html",)).get_content()
    assert '<span dir="rtl" lang="he">דניאל</span>' in out and problems(_parse(fin.raw)) == []


def test_inner_only_rtl_still_caught():
    # v1.00 gap: dir="rtl" on one element counted as "already RTL" for the whole body.
    html = '<div><p dir="rtl">שלום</p><p>עוד שורה</p></div>'
    assert problems(_parse(_raw(html=html)))
    fin = finalise_outbound(_raw(html=html))
    assert problems(_parse(fin.raw)) == []


def test_forwarded_message_part_is_not_touched():
    inner = build_message(to="a@b.c", subject="x", plain="שלום", html=None, from_email="a@b.c")
    raw = _raw(plain="see below", subject="Fwd")
    msg = _parse(raw)
    msg.add_attachment(_parse(inner))
    raw2 = msg.as_bytes(policy=policy.SMTP)
    assert finalise_outbound(raw2).raw == raw2


def test_unfixable_is_refused(monkeypatch):
    monkeypatch.setattr(rtl, "fix_html", lambda body, lang=None: (body, []))
    with pytest.raises(OutboundRTLError, match="Refusing to send"):
        finalise_outbound(_raw(html="<p>שלום</p>"))


def test_opt_out_disables_guard(caplog):
    raw = _raw(plain="שלום")
    assert finalise_outbound(raw, rtl_auto=False).raw == raw
    assert "rtl_auto is off" in caplog.text


# ---------------------------------------------------------------- choke point

_OUTBOUND_METHODS = {"send", "create", "update", "insert", "import_"}
_OUTBOUND_RESOURCES = {"messages", "drafts"}


def _outbound_calls(tree):
    """(function name, line) of every `<x>.messages()/drafts().<send|create|update|insert|import_>(...)` call."""
    found = []

    class V(ast.NodeVisitor):
        stack: list[str] = []

        def visit_FunctionDef(self, node):  # noqa: N802
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef  # noqa: N815

        def visit_Call(self, node):  # noqa: N802
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr in _OUTBOUND_METHODS and isinstance(f.value, ast.Call) \
                    and isinstance(f.value.func, ast.Attribute) and f.value.func.attr in _OUTBOUND_RESOURCES:
                found.append((self.stack[-1] if self.stack else "<module>", node.lineno))
            self.generic_visit(node)

    V().visit(tree)
    return found


def test_only_submit_talks_to_outbound_endpoints():
    pkg = Path(gwmp.__file__).parent
    offenders = []
    total = 0
    for py in pkg.glob("*.py"):
        for fn, line in _outbound_calls(ast.parse(py.read_text(encoding="utf-8"))):
            total += 1
            if not (py.name == "gmail_native.py" and fn == "submit"):
                offenders.append(f"{py.name}:{line} in {fn}")
    assert total == 3  # send, drafts.create, drafts.update — all in submit
    assert offenders == []


@pytest.fixture
def profile(one_profile):
    return load_profiles(one_profile)["personal"]


async def test_every_outbound_tool_goes_through_the_guard(profile, monkeypatch):
    seen = []
    real = outbound.finalise_outbound

    def spy(raw, *, rtl_auto=True):
        seen.append(raw)
        return real(raw, rtl_auto=rtl_auto)

    monkeypatch.setattr(outbound, "finalise_outbound", spy)
    orig = make_msg("o1", headers={"From": "a@x.org", "To": "me@example.org", "Subject": "hi",
                                   "Message-ID": "<o1@x>", "Date": "Mon, 1 Dec 2026 10:00:00 +0000"}, text="hello")
    draft = {"id": "d7", "message": {**make_msg("dm", headers={"To": "a@x.org", "Subject": "s"}, text="old"),
                                     "id": "dm"}}
    gmail = FakeGmail(messages={"o1": orig}, threads={"t1": {"messages": [orig]}}, drafts={"d7": draft})
    common = {"profile": profile, "gmail_service": gmail, "drive_service_factory": None}
    await gmail_native.send_gmail_message(**common, to="a@x.org", subject="s", body="שלום")
    await gmail_native.send_gmail_message(**common, thread_id="t1", body="תודה", quote_original=True,
                                          reply_all=True)
    await gmail_native.send_gmail_message(**common, to="b@x.org", forward_message_id="o1", body="FYI")
    await gmail_native.draft_gmail_message(**common, subject="s", body="טיוטה")
    await gmail_native.update_gmail_draft(**common, draft_id="d7", body="טיוטה חדשה")
    assert len(seen) == 5
    sent = [base64.urlsafe_b64decode(m["raw"]) for m in gmail.sent + gmail.drafted]
    for raw in sent:
        assert problems(_parse(raw)) == []
