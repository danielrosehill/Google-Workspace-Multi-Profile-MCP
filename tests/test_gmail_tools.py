"""Native Gmail tools against a fake Gmail service: identity, signature errors, replies, forwards, drafts,
reading, permanent delete and restart-proof download links."""

import base64
import time
from email import message_from_bytes, policy

import pytest
from fakes import FakeGmail, FakeHttpError, make_msg

from gwmp import files, gmail_native
from gwmp.config import load_profiles
from gwmp.gmail_compose import SIGNATURE_MARKER
from gwmp.gmail_native import IdentityError, SignatureError, resolve_identity


@pytest.fixture
def profile(one_profile):
    return load_profiles(one_profile)["personal"]


def _sent(raw_b64):
    return message_from_bytes(base64.urlsafe_b64decode(raw_b64), policy=policy.default)


def _common(profile, gmail):
    return {"profile": profile, "gmail_service": gmail, "drive_service_factory": None}


ORIG = make_msg("o1", thread="t1", headers={
    "From": "Bob <bob@x.org>", "To": "me@example.org, carol@x.org", "Cc": "dave@x.org", "Subject": "Plans",
    "Message-ID": "<o1@x.org>", "References": "<o0@x.org>", "Date": "Mon, 1 Dec 2026 10:00:00 +0000"},
    text="original text", attachments=[("plan.pdf", "application/pdf", "att-1", 3)])


# ---------------------------------------------------------------- identity and signature


ENTRIES = [
    {"sendAsEmail": "me@example.org", "isPrimary": True, "isDefault": True, "signature": "<b>Me</b>",
     "displayName": "Me Myself", "verificationStatus": "accepted"},
    {"sendAsEmail": "alias@example.org", "signature": "<i>Alias</i>", "verificationStatus": "accepted"},
    {"sendAsEmail": "pending@example.org", "verificationStatus": "pending"},
]


def test_resolve_identity():
    i = resolve_identity(ENTRIES, "me@example.org", None)
    assert (i.email, i.signature_html, i.display_name) == ("me@example.org", "<b>Me</b>", "Me Myself")
    assert resolve_identity(ENTRIES, "me@example.org", "ALIAS@example.org").signature_html == "<i>Alias</i>"
    with pytest.raises(IdentityError, match="not verified"):
        resolve_identity(ENTRIES, "me@example.org", "pending@example.org")
    with pytest.raises(IdentityError, match="not a send-as address"):
        resolve_identity(ENTRIES, "me@example.org", "other@example.org")
    with pytest.raises(IdentityError, match="cannot verify"):
        resolve_identity(None, "me@example.org", "alias@example.org")
    assert resolve_identity(None, "me@example.org", "me@example.org").email == "me@example.org"


async def test_send_from_alias_uses_alias_signature(profile):
    gmail = FakeGmail(send_as=ENTRIES)
    res = await gmail_native.send_gmail_message(**_common(profile, gmail), to="a@x.org", subject="s", body="hi",
                                                from_email="alias@example.org")
    m = _sent(gmail.sent[0]["raw"])
    assert res["from"] == "alias@example.org" and "alias@example.org" in m["From"]
    html = m.get_body(("html",)).get_content()
    assert f"<div {SIGNATURE_MARKER}><div dir=\"ltr\"><i>Alias</i></div></div>" in html


async def test_non_benign_signature_error_aborts(profile):
    gmail = FakeGmail(send_as_error=FakeHttpError(500))
    with pytest.raises(SignatureError, match="send-as"):
        await gmail_native.send_gmail_message(**_common(profile, gmail), to="a@x.org", subject="s", body="hi",
                                              include_signature=True)
    assert gmail.sent == []
    quota = FakeGmail(send_as_error=FakeHttpError(403, b"rateLimitExceeded"))
    with pytest.raises(SignatureError):
        await gmail_native.send_gmail_message(**_common(profile, quota), to="a@x.org", subject="s", body="hi")


async def test_benign_signature_error_sends_unsigned(profile):
    gmail = FakeGmail(send_as_error=FakeHttpError(403, b"insufficientPermissions"))
    res = await gmail_native.send_gmail_message(**_common(profile, gmail), to="a@x.org", subject="s", body="hi")
    assert not res["signature_added"] and "cannot read Gmail send-as" in res["notes"][0] and gmail.sent


async def test_no_signature_wanted_skips_settings(profile):
    gmail = FakeGmail(send_as_error=FakeHttpError(500))
    await gmail_native.send_gmail_message(**_common(profile, gmail), to="a@x.org", subject="s", body="hi",
                                          include_signature=False)
    assert gmail.sent and not any(c[0] == "users.settings.sendAs" for c in gmail.calls)


# ---------------------------------------------------------------- replies, forwards, drafts


async def test_reply_derives_headers_subject_and_reply_all(profile):
    gmail = FakeGmail(threads={"t1": {"messages": [ORIG]}})
    res = await gmail_native.send_gmail_message(**_common(profile, gmail), thread_id="t1", body="sounds good",
                                                reply_all=True, include_signature=False)
    m = _sent(gmail.sent[0]["raw"])
    assert gmail.sent[0]["threadId"] == "t1"
    assert m["In-Reply-To"] == "<o1@x.org>" and m["References"] == "<o0@x.org> <o1@x.org>"
    assert m["Subject"] == "Re: Plans"
    assert res["to"] == ["bob@x.org"] and res["cc"] == ["carol@x.org", "dave@x.org"]


async def test_reply_skips_drafts_and_honours_in_reply_to(profile):
    draft = make_msg("dr", headers={"Message-ID": "<dr@x>", "Subject": "Plans"}, labels=("DRAFT",))
    older = make_msg("o0", headers={"Message-ID": "<o0@x.org>", "From": "z@x.org", "Subject": "Plans"})
    gmail = FakeGmail(threads={"t1": {"messages": [older, ORIG, draft]}})
    await gmail_native.send_gmail_message(**_common(profile, gmail), thread_id="t1", to="a@x.org", body="b",
                                          include_signature=False)
    assert _sent(gmail.sent[0]["raw"])["In-Reply-To"] == "<o1@x.org>"
    await gmail_native.send_gmail_message(**_common(profile, gmail), thread_id="t1", to="a@x.org", body="b",
                                          in_reply_to="<o0@x.org>", include_signature=False)
    assert _sent(gmail.sent[1]["raw"])["References"] == "<o0@x.org>"


async def test_forward_with_original_attachments(profile):
    gmail = FakeGmail(messages={"o1": ORIG}, attachments={"att-1": b"PDF"}, signature="<b>Me</b>")
    res = await gmail_native.send_gmail_message(**_common(profile, gmail), to="z@x.org", forward_message_id="o1",
                                                body="FYI")
    m = _sent(gmail.sent[0]["raw"])
    assert m["Subject"] == "Fwd: Plans" and res["attachments"][0]["filename"] == "plan.pdf"
    assert [a.get_content() for a in m.iter_attachments()] == [b"PDF"]
    plain = m.get_body(("plain",)).get_content().replace("\r\n", "\n")
    assert plain.startswith("FYI\n\nMe\n\n---------- Forwarded message ---------")


async def test_forward_attachment_failure_aborts(profile):
    gmail = FakeGmail(messages={"o1": ORIG}, attachments={})
    with pytest.raises(gmail_native.AttachmentError, match="plan.pdf"):
        await gmail_native.send_gmail_message(**_common(profile, gmail), to="z@x.org", forward_message_id="o1")
    assert gmail.sent == []


async def test_argument_errors(profile):
    gmail = FakeGmail()
    with pytest.raises(ValueError, match="body"):
        await gmail_native.send_gmail_message(**_common(profile, gmail), to="a@x.org", subject="s")
    with pytest.raises(ValueError, match="subject"):
        await gmail_native.send_gmail_message(**_common(profile, gmail), to="a@x.org", body="b")
    with pytest.raises(ValueError, match="reply_all requires thread_id"):
        await gmail_native.send_gmail_message(**_common(profile, gmail), body="b", subject="s", reply_all=True)
    with pytest.raises(ValueError, match="`to` is required"):
        await gmail_native.send_gmail_message(**_common(profile, gmail), body="b", subject="s")


async def test_draft_gets_signature_marker_and_rtl(profile):
    gmail = FakeGmail(signature="<div>דניאל</div>")
    res = await gmail_native.draft_gmail_message(**_common(profile, gmail), subject="טיוטה", body="שלום")
    m = _sent(gmail.drafted[0]["raw"])
    html = m.get_body(("html",)).get_content()
    assert res["draft_id"] == "d1" and res["signature_added"]
    assert html.startswith('<div dir="rtl"') and f'<div {SIGNATURE_MARKER}><div dir="rtl" lang="he">' in html


async def test_update_draft_keeps_fields_and_attachments(profile):
    dmsg = make_msg("dm", thread="t5", headers={"To": "a@x.org", "Cc": "b@x.org", "Subject": "Draft",
                                                "In-Reply-To": "<p@x>", "References": "<p@x>"},
                    text="old", attachments=[("a.txt", "text/plain", "att-9", 2)])
    gmail = FakeGmail(drafts={"d7": {"id": "d7", "message": dmsg}}, attachments={"att-9": b"hi"})
    res = await gmail_native.update_gmail_draft(**_common(profile, gmail), draft_id="d7", body="new text",
                                                include_signature=False)
    call = next(c for c in gmail.calls if c[1] == "update")
    assert call[2]["id"] == "d7" and call[2]["body"]["message"]["threadId"] == "t5"
    m = _sent(gmail.drafted[0]["raw"])
    assert m["To"] == "a@x.org" and m["Cc"] == "b@x.org" and m["Subject"] == "Draft" and m["In-Reply-To"] == "<p@x>"
    assert m.get_body(("plain",)).get_content().strip() == "new text"
    assert not any(c[0] == "users.threads" for c in gmail.calls)  # headers come from the draft itself
    assert res["kept_attachments"] == ["a.txt"] and [a.get_content() for a in m.iter_attachments()] == ["hi"]


# ---------------------------------------------------------------- reading


async def test_message_content_and_batch_metadata():
    meta = make_msg("m9", headers={"From": "news@x.org", "Subject": "Deals", "List-Unsubscribe": "<mailto:u@x>",
                                   "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
                                   "Auto-Submitted": "auto-generated"}, labels=("INBOX", "CATEGORY_PROMOTIONS"))
    gmail = FakeGmail(messages={"o1": ORIG, "m9": meta})
    full = await gmail_native.get_gmail_message_content(gmail_service=gmail, message_id="o1")
    assert full["subject"] == "Plans" and full["body"] == "original text"
    assert full["message_id"] == "o1" and full["message_id_header"] == "<o1@x.org>"
    assert full["attachments"][0] == {"index": 0, "filename": "plan.pdf", "mime_type": "application/pdf", "size": 3,
                                      "attachment_id": "att-1", "in_attached_message": False}
    batch = await gmail_native.get_gmail_messages_content_batch(gmail_service=gmail, message_ids=["m9", "nope"],
                                                                format="metadata")
    m = batch["messages"][0]
    assert m["list_unsubscribe_post"] == "List-Unsubscribe=One-Click" and m["auto_submitted"] == "auto-generated"
    assert m["labels"] == ["INBOX", "CATEGORY_PROMOTIONS"] and m["snippet"] == "snippet m9" and "body" not in m
    assert batch["errors"][0]["message_id"] == "nope"
    with pytest.raises(ValueError, match="metadata"):
        await gmail_native.get_gmail_message_content(gmail_service=gmail, message_id="o1", format="metadata",
                                                     body_format="html")


# ---------------------------------------------------------------- permanent delete


async def test_delete_by_query(profile):
    gmail = FakeGmail(list_ids=[f"id{i}" for i in range(1200)])
    with pytest.raises(ValueError, match="empty"):
        await gmail_native.delete_gmail_messages_by_query(profile=profile, gmail_service=gmail, query="  ")
    dry = await gmail_native.delete_gmail_messages_by_query(profile=profile, gmail_service=gmail, query="from:x")
    assert dry["dry_run"] and dry["matched"] == 1200 and gmail.deleted == []
    capped = await gmail_native.delete_gmail_messages_by_query(profile=profile, gmail_service=gmail, query="from:x",
                                                               confirm=True, max_messages=600)
    assert capped["deleted"] == 600 and gmail.deleted == [f"id{i}" for i in range(600)]


async def test_delete_needs_full_scope(two_profiles):
    biz = load_profiles(two_profiles)["business"]  # scopes: gmail.send only
    with pytest.raises(PermissionError, match="mail.google.com"):
        await gmail_native.batch_delete_gmail_messages(profile=biz, gmail_service=FakeGmail(), message_ids=["a"])
    dry = await gmail_native.delete_gmail_messages_by_query(profile=biz, gmail_service=FakeGmail(list_ids=["a"]),
                                                            query="x")
    assert dry["matched"] == 1  # counting needs no delete scope


async def test_batch_delete_dedupes_and_chunks(profile, monkeypatch):
    monkeypatch.setattr(gmail_native, "BATCH_DELETE_LIMIT", 2)
    gmail = FakeGmail()
    res = await gmail_native.batch_delete_gmail_messages(profile=profile, gmail_service=gmail,
                                                         message_ids=["a", "b", "a", "c"])
    assert res["deleted"] == 3 and gmail.deleted == ["a", "b", "c"]
    assert sum(1 for c in gmail.calls if c[1] == "batchDelete") == 2


# ---------------------------------------------------------------- download links that survive a restart


async def test_attachment_link_survives_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("GWMP_FILES_DIR", str(tmp_path / "files"))
    monkeypatch.setenv("GWMP_PUBLIC_URL", "https://mcp.example.org/")
    gmail = FakeGmail(messages={"o1": ORIG}, attachments={"att-1": b"PDF"})
    res = await gmail_native.get_gmail_attachment_content(gmail_service=gmail, message_id="o1",
                                                          attachment_id="stale-id", attachment_index=0)
    assert res["filename"] == "plan.pdf" and res["bytes"] == 3
    fid = res["download_url"].rsplit("/", 1)[1]
    assert res["download_url"] == f"https://mcp.example.org/files/{fid}"
    # "restart": nothing in memory, only the directory
    got = files.get(fid)
    assert got and got.path.read_bytes() == b"PDF" and got.filename == "plan.pdf"
    assert files.get("../../etc/passwd") is None


def test_expired_files_are_swept(tmp_path, monkeypatch):
    monkeypatch.setenv("GWMP_FILES_DIR", str(tmp_path))
    monkeypatch.setenv("GWMP_FILES_TTL", "1")
    f = files.save(b"x", "x.txt", "text/plain")
    assert files.get(f.file_id)
    assert files.sweep(now=time.time() + 5) == 1 and files.get(f.file_id) is None
