import base64
from email import message_from_bytes, policy
from email.header import decode_header, make_header

import httpx
import pytest

from gwmp import gmail_native
from gwmp.config import load_profiles
from gwmp.gmail_native import AttachmentError, send_gmail_message


class FakeGmail:
    """Minimal stand-in for googleapiclient's Gmail service; records sends."""

    def __init__(self, signature=""):
        self.sent = []
        self.signature = signature

    def users(self):
        return self

    def messages(self):
        return self

    def settings(self):
        return self

    def sendAs(self):  # noqa: N802
        return self

    def list(self, userId):  # noqa: N803
        return _Exec({"sendAs": [{"sendAsEmail": "me@example.org", "isDefault": True, "signature": self.signature}]})

    def send(self, userId, body):  # noqa: N803
        self.sent.append(body)
        return _Exec({"id": "m1", "threadId": "t1"})


class _Exec:
    def __init__(self, v):
        self.v = v

    def execute(self):
        return self.v


@pytest.fixture
def profile(one_profile):
    return load_profiles(one_profile)["personal"]


def _client(status=200, content=b"PDFDATA", headers=None):
    def handler(request):
        return httpx.Response(status, content=content, headers=headers or {"content-type": "application/pdf"})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    "attachments,match",
    [
        ([{"content": "not base64!!", "filename": "a.txt"}], "not valid base64"),
        ([{"content": "aGVsbG8="}], "filename"),
        ([{"path": "/tmp/x.pdf"}], "path"),
        ([{"url": "https://example.org/a.pdf", "content": "aGk=", "filename": "a"}], "exactly one"),
        ([{"url": "https://example.org/missing.pdf"}], "HTTP 404"),
        ([{"drive_file_id": "abc"}], "Drive access"),
    ],
)
async def test_attachment_failure_aborts_send(profile, attachments, match):
    gmail = FakeGmail()
    async with _client(status=404) as client:
        with pytest.raises(AttachmentError, match=match):
            await send_gmail_message(profile=profile, gmail_service=gmail, drive_service_factory=None,
                                     to="x@example.org", subject="s", body="b", attachments=attachments,
                                     http_client=client)
    assert gmail.sent == []


async def test_attachment_over_limit_aborts(profile, monkeypatch):
    monkeypatch.setattr(gmail_native, "MAX_ATTACHMENT_BYTES", 10)
    gmail = FakeGmail()
    async with _client(content=b"x" * 11) as client:
        with pytest.raises(AttachmentError, match="exceed"):
            await send_gmail_message(profile=profile, gmail_service=gmail, drive_service_factory=None,
                                     to="x@example.org", subject="s", body="b",
                                     attachments=[{"url": "https://example.org/big.bin"}], http_client=client)
    assert gmail.sent == []


async def test_hebrew_send_end_to_end(profile):
    gmail = FakeGmail(signature="<b>Daniel</b>")
    body = "שלום,\nרכב 77-702-13, פוליסה 3027052193/26."
    subject = "תביעה: רכב של ירושלים מספר 77-702-13"
    async with _client(content=b"PDFDATA") as client:
        res = await send_gmail_message(
            profile=profile, gmail_service=gmail, drive_service_factory=None, to="me@example.org",
            subject=subject, body=body,
            attachments=[{"url": "https://example.org/files/claim.pdf"},
                         {"content": base64.b64encode(b"hi").decode(), "filename": "n.txt"}],
            http_client=client,
        )
    assert res["message_id"] == "m1" and res["rtl_applied"] and res["signature_added"]
    assert [a["filename"] for a in res["attachments"]] == ["claim.pdf", "n.txt"]
    raw = base64.urlsafe_b64decode(gmail.sent[0]["raw"])
    msg = message_from_bytes(raw, policy=policy.default)
    assert str(make_header(decode_header(message_from_bytes(raw)["Subject"]))) == subject
    html = msg.get_body(("html",)).get_content()
    plain = msg.get_body(("plain",)).get_content().replace("\r\n", "\n")
    assert 'dir="rtl"' in html and '<span dir="ltr">77-702-13</span>' in html
    assert "<b>Daniel</b>" in html and plain.startswith(body) and "Daniel" in plain
    assert len(list(msg.iter_attachments())) == 2
