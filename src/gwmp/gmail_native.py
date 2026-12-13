"""Gmail tools that call the Gmail REST API directly (not the hosted MCP server).

Sending is native because the hosted `send_message` may ask a human for approval through MCP
elicitation, which a headless agent behind a gateway cannot answer, and because this is where the
RTL, Subject and attachment rules are applied.

Attachment rule: every requested attachment is resolved *before* anything is sent. Any failure
(fetch error, bad base64, unknown form, over the size limit) raises AttachmentError and the message
is not sent. Nothing is skipped silently.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import html as htmllib
import mimetypes
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote, urlparse

import httpx

from . import rtl
from .config import Profile
from .mime import Attachment, build_message

MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024  # total, raw bytes
_GOOGLE_EXPORT = {
    "application/vnd.google-apps.document": ("application/pdf", ".pdf"),
    "application/vnd.google-apps.spreadsheet": ("application/pdf", ".pdf"),
    "application/vnd.google-apps.presentation": ("application/pdf", ".pdf"),
    "application/vnd.google-apps.drawing": ("image/png", ".png"),
}


class AttachmentError(ValueError):
    """An attachment could not be resolved. The send is aborted."""


def _guess_mime(filename: str, given: str | None) -> str:
    return given or mimetypes.guess_type(filename)[0] or "application/octet-stream"


def _filename_from_response(url: str, resp: httpx.Response) -> str | None:
    cd = resp.headers.get("content-disposition", "")
    m = re.search(r"filename\*=(?:UTF-8'')?([^;]+)", cd, re.I) or re.search(r'filename="?([^";]+)"?', cd, re.I)
    if m:
        return unquote(m.group(1).strip())
    name = unquote(urlparse(url).path.rsplit("/", 1)[-1])
    return name or None


async def _fetch_url(url: str, budget: int, client: httpx.AsyncClient) -> tuple[bytes, httpx.Response]:
    if urlparse(url).scheme not in ("http", "https"):
        raise AttachmentError(f"attachment url must be http(s): {url!r}")
    try:
        async with client.stream("GET", url, follow_redirects=True, timeout=60.0) as resp:
            if resp.status_code >= 400:
                raise AttachmentError(f"fetching {url} failed: HTTP {resp.status_code}")
            buf = bytearray()
            async for chunk in resp.aiter_bytes():
                buf += chunk
                if len(buf) > budget:
                    raise AttachmentError(f"attachments exceed {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB in total "
                                          f"(at {url})")
            return bytes(buf), resp
    except httpx.HTTPError as e:
        raise AttachmentError(f"fetching {url} failed: {type(e).__name__}: {e}") from e


def _fetch_drive(drive_service: Any, file_id: str) -> tuple[bytes, str, str]:
    from googleapiclient.errors import HttpError

    try:
        meta = drive_service.files().get(fileId=file_id, fields="name,mimeType,size",
                                         supportsAllDrives=True).execute()
        mt = meta.get("mimeType", "")
        name = meta.get("name") or file_id
        if mt in _GOOGLE_EXPORT:
            export_mt, ext = _GOOGLE_EXPORT[mt]
            data = drive_service.files().export(fileId=file_id, mimeType=export_mt).execute()
            return data, (name if name.endswith(ext) else name + ext), export_mt
        if mt.startswith("application/vnd.google-apps."):
            raise AttachmentError(f"Drive file {file_id} ({name}) is a {mt} and cannot be attached")
        data = drive_service.files().get_media(fileId=file_id, supportsAllDrives=True).execute()
        return data, name, mt or _guess_mime(name, None)
    except HttpError as e:
        raise AttachmentError(f"Drive file {file_id}: {e}") from e


async def resolve_attachments(
    specs: list[dict[str, Any]] | None,
    drive_service_factory: Callable[[], Any] | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> list[Attachment]:
    """Resolve every attachment spec or raise AttachmentError. Forms: url, content (base64), drive_file_id."""
    if not specs:
        return []
    out: list[Attachment] = []
    total = 0
    own_client = http_client is None
    client = http_client or httpx.AsyncClient()
    try:
        for i, spec in enumerate(specs):
            label = f"attachment {i + 1}"
            if not isinstance(spec, dict):
                raise AttachmentError(f"{label}: expected an object, got {type(spec).__name__}")
            filename = spec.get("filename")
            mime_type = spec.get("mime_type")
            content = spec.get("content", spec.get("content_base64"))
            forms = [k for k in ("url", "drive_file_id") if spec.get(k)] + (["content"] if content else [])
            if len(forms) != 1:
                extra = " (`path` is not supported: the server cannot read the caller's files)" if "path" in spec \
                    else ""
                raise AttachmentError(f"{label}: give exactly one of url, content (base64) or drive_file_id; "
                                      f"got {forms or list(spec)}{extra}")
            if content:
                if not filename:
                    raise AttachmentError(f"{label}: `filename` is required with `content`")
                try:
                    data = base64.b64decode(re.sub(r"\s+", "", content), validate=True)
                except (binascii.Error, ValueError) as e:
                    try:
                        data = base64.urlsafe_b64decode(re.sub(r"\s+", "", content))
                    except (binascii.Error, ValueError):
                        raise AttachmentError(f"{label} ({filename}): content is not valid base64: {e}") from e
                mt = _guess_mime(filename, mime_type)
            elif spec.get("url"):
                url = spec["url"]
                data, resp = await _fetch_url(url, MAX_ATTACHMENT_BYTES - total, client)
                filename = filename or _filename_from_response(url, resp) or f"attachment-{i + 1}"
                ctype = resp.headers.get("content-type", "").split(";")[0].strip() or None
                mt = mime_type or (ctype if ctype and ctype != "application/octet-stream" else None)
                mt = _guess_mime(filename, mt)
            else:
                if drive_service_factory is None:
                    raise AttachmentError(f"{label}: Drive attachments need Drive access for this profile")
                data, name, mt0 = await asyncio.to_thread(_fetch_drive, drive_service_factory(),
                                                          spec["drive_file_id"])
                filename = filename or name
                mt = mime_type or mt0
            if not data:
                raise AttachmentError(f"{label} ({filename}): empty")
            total += len(data)
            if total > MAX_ATTACHMENT_BYTES:
                raise AttachmentError(f"attachments exceed {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB in total "
                                      f"(at {label}, {filename})")
            out.append(Attachment(filename=filename, mime_type=mt, data=data))
    finally:
        if own_client:
            await client.aclose()
    return out


def _strip_tags(s: str) -> str:
    s = re.sub(r"<br\s*/?>|</p>|</div>", "\n", s, flags=re.I)
    return htmllib.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def _gmail_signature(gmail: Any, email: str) -> str | None:
    resp = gmail.users().settings().sendAs().list(userId="me").execute()
    entries = resp.get("sendAs", [])
    chosen = next((e for e in entries if e.get("sendAsEmail", "").lower() == email.lower()), None) \
        or next((e for e in entries if e.get("isDefault")), None)
    sig = (chosen or {}).get("signature") or ""
    return sig.strip() or None


def compose_body(
    profile: Profile,
    body: str,
    body_format: str,
    signature_html: str | None,
) -> rtl.Body:
    """Apply the RTL rule, then append the signature (HTML part and plain part)."""
    b = rtl.prepare_body(body, body_format, rtl_auto=profile.defaults.rtl_auto)
    if not signature_html:
        return b
    html_part = b.html
    if html_part is None:  # plain, non-RTL body: build an HTML part so the signature keeps its formatting
        html_part = htmllib.escape(b.plain or "", quote=False).replace("\n", "<br>\n")
    html_part = f'{html_part}<br><br><div class="gmail_signature">{signature_html}</div>'
    plain_part = None if b.plain is None else f"{b.plain}\n\n-- \n{_strip_tags(signature_html)}"
    return rtl.Body(plain=plain_part, html=html_part, rtl_applied=b.rtl_applied, lang=b.lang)


async def send_gmail_message(
    *,
    profile: Profile,
    gmail_service: Any,
    drive_service_factory: Callable[[], Any] | None,
    to: str | list[str],
    subject: str,
    body: str,
    body_format: str = "plain",
    cc: str | list[str] | None = None,
    bcc: str | list[str] | None = None,
    thread_id: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
    include_signature: bool | None = None,
    from_name: str | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    if not to:
        raise ValueError("`to` is required")
    # 1. Attachments first: any failure aborts before anything is sent.
    resolved = await resolve_attachments(attachments, drive_service_factory, http_client)

    # 2. Signature: explicit profile signature wins over the Gmail send-as signature.
    notes: list[str] = []
    want_sig = profile.defaults.include_signature if include_signature is None else include_signature
    sig: str | None = None
    if want_sig:
        if profile.defaults.signature:
            sig = profile.defaults.signature
        else:
            try:
                sig = await asyncio.to_thread(_gmail_signature, gmail_service, profile.email)
            except Exception as e:  # signature is cosmetic: report, don't abort
                notes.append(f"signature not added: could not read Gmail send-as signature ({e})")
            if sig is None and not notes:
                notes.append("signature not added: no Gmail signature is set for this address")

    b = compose_body(profile, body, body_format, sig)

    raw = build_message(
        to=to, subject=subject, plain=b.plain, html=b.html, from_email=profile.email,
        from_name=from_name or profile.defaults.from_name, cc=cc, bcc=bcc,
        in_reply_to=in_reply_to, references=references, attachments=resolved,
    )
    payload: dict[str, Any] = {"raw": base64.urlsafe_b64encode(raw).decode("ascii")}
    if thread_id:
        payload["threadId"] = thread_id
    sent = await asyncio.to_thread(lambda: gmail_service.users().messages().send(userId="me", body=payload).execute())
    return {
        "profile": profile.name,
        "message_id": sent.get("id"),
        "thread_id": sent.get("threadId"),
        "rtl_applied": b.rtl_applied,
        "lang": b.lang,
        "attachments": [{"filename": a.filename, "mime_type": a.mime_type, "bytes": len(a.data)} for a in resolved],
        "signature_added": sig is not None and bool(want_sig),
        "notes": notes,
    }
