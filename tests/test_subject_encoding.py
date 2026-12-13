"""Non-ASCII subjects keep their spaces. Ported from Google-Workspace-MCP-Gateway 4f25abad (2026-11-19)."""
import base64
import re
from email import message_from_bytes
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.policy import SMTP

import pytest

from gwmp.mime import build_message
from gwmp.mime import encoded_subject as _encoded_subject
from gwmp.mime import resubject_no_edge_spaces as _resubject_no_edge_spaces

SUBJECTS = [
    "Hebrish: מידע ציבורי לזיהוי דיבור",
    "היכרות: שמות הרחובות של ירושלים בפרויקט זיהוי דיבור (Hebrish)",
    "היכרות: שמות השכונות של ירושלים בפרויקט זיהוי דיבור (Hebrish)",
    "Hebrish: שמות יישובים באנגלית",
    "Réunion à Montréal: l'équipe de données publiques et la ville",
    "plain ascii subject",
]


def gmail_like_decode(header: str) -> str:
    """Decode the way Gmail did on 2026-11-19: each encoded word's leading whitespace is dropped."""
    words = re.findall(r"=\?utf-8\?b\?([^?]*)\?=", header)
    if not words:
        return header
    prefix = header.split("=?", 1)[0]
    return prefix + "".join(base64.b64decode(w).decode("utf-8").lstrip() for w in words)


def build(subject: str) -> bytes:
    m = EmailMessage(policy=SMTP)
    m["Subject"] = subject
    m["To"] = "a@example.org"
    m.set_content("body")
    return _resubject_no_edge_spaces(m.as_bytes(policy=SMTP), subject)


@pytest.mark.parametrize("subject", SUBJECTS)
def test_round_trip_strict(subject):
    raw = build(subject)
    assert str(make_header(decode_header(message_from_bytes(raw)["Subject"]))) == subject
    assert b"To: a@example.org" in raw and raw.endswith(b"body\r\n")


@pytest.mark.parametrize("subject", [s for s in SUBJECTS if not s.isascii()])
def test_no_encoded_word_has_edge_whitespace(subject):
    enc = _encoded_subject(subject)
    for w in re.findall(r"=\?utf-8\?b\?([^?]*)\?=", enc):
        text = base64.b64decode(w).decode("utf-8")
        assert text == text.strip()
        assert len("=?utf-8?b?" + w + "?=") <= 75
    assert gmail_like_decode(enc) == subject


def test_stdlib_fold_loses_the_space_without_the_patch():
    m = EmailMessage(policy=SMTP)
    m["Subject"] = SUBJECTS[0]
    m.set_content("body")
    hdr = m.as_bytes(policy=SMTP).split(b"\r\n\r\n")[0].decode()
    assert gmail_like_decode(hdr.split("Subject: ", 1)[1].split("\r\nContent-Type")[0]) != SUBJECTS[0]


def test_jerusalem_phrase_keeps_its_space_in_built_message():
    subject = "היכרות: שמות הרחובות של ירושלים בפרויקט זיהוי דיבור (Hebrish)"
    raw = build_message(to="a@example.org", subject=subject, plain="x", html=None, from_email="me@example.org")
    hdr = message_from_bytes(raw)["Subject"]
    decoded = str(make_header(decode_header(hdr)))
    assert decoded == subject and "של ירושלים" in decoded
    assert gmail_like_decode(re.sub(r"\r?\n[ \t]", " ", hdr)) == subject
