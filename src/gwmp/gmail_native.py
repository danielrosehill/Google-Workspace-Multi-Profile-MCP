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
import mimetypes
import re
from collections.abc import Callable
from dataclasses import dataclass
from email.utils import getaddresses
from typing import Any
from urllib.parse import unquote, urlparse

import httpx

from . import files, gmail_compose, gmail_read, outbound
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




# ---------------------------------------------------------------- send-as identity and signature


class SignatureError(RuntimeError):
    """The send-as settings could not be read for a reason other than missing auth/scope."""


class IdentityError(ValueError):
    """`from_email` is not a verified send-as address of the account."""


def _http_status(e: Exception) -> int | None:
    resp = getattr(e, "resp", None)
    try:
        return int(getattr(resp, "status", None))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _is_quota_error(e: Exception) -> bool:
    text = f"{e} {getattr(e, 'content', b'')!r}".lower()
    return any(k in text for k in ("ratelimitexceeded", "userratelimitexceeded", "quota", "rate limit"))


def is_benign_settings_error(e: Exception) -> bool:
    """401, or 403 that is not a quota/rate limit: the token can't read settings. Means "no signature"."""
    status = _http_status(e)
    return status == 401 or (status == 403 and not _is_quota_error(e))


def send_as_entries(gmail: Any) -> list[dict[str, Any]] | None:
    """The account's send-as entries, or None when settings are unreadable for a benign reason."""
    try:
        return gmail.users().settings().sendAs().list(userId="me").execute().get("sendAs", [])
    except Exception as e:
        if _http_status(e) is not None and is_benign_settings_error(e):
            return None
        raise SignatureError(f"Failed to fetch Gmail send-as signatures: {e}") from e


@dataclass
class Identity:
    email: str
    display_name: str | None
    signature_html: str


def resolve_identity(entries: list[dict[str, Any]] | None, profile_email: str, from_email: str | None) -> Identity:
    """The send-as entry for `from_email` (must be verified), else for the profile's address, else the default."""
    def find(addr: str) -> dict[str, Any] | None:
        a = addr.strip().lower()
        return next((e for e in entries or [] if (e.get("sendAsEmail") or "").strip().lower() == a), None)

    if from_email and from_email.strip().lower() != profile_email.lower():
        if entries is None:
            raise IdentityError(f"cannot verify from_email {from_email!r}: the token cannot read Gmail send-as "
                                "settings (needs gmail.settings.basic or gmail.modify)")
        e = find(from_email)
        if e is None:
            valid = ", ".join(x.get("sendAsEmail", "") for x in entries) or "(none)"
            raise IdentityError(f"{from_email!r} is not a send-as address of this account. Send-as: {valid}")
        if not (e.get("isPrimary") or e.get("verificationStatus") == "accepted"):
            raise IdentityError(f"{from_email!r} is a send-as address but is not verified "
                                f"(status {e.get('verificationStatus')!r})")
        return Identity(e["sendAsEmail"], e.get("displayName") or None, e.get("signature") or "")
    e = find(profile_email) or next((x for x in entries or [] if x.get("isDefault")), None) \
        or next((x for x in entries or [] if x.get("isPrimary")), None)
    return Identity(profile_email, (e or {}).get("displayName") or None, (e or {}).get("signature") or "")


# ---------------------------------------------------------------- the single outbound choke point


async def submit(
    gmail: Any,
    *,
    kind: str,
    raw: bytes,
    rtl_auto: bool,
    thread_id: str | None = None,
    draft_id: str | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Hand a message to Gmail. EVERY native send and draft write goes through here, after the RTL guard.

    kind: "send" (users.messages.send), "draft_create" (users.drafts.create), "draft_update" (users.drafts.update).
    tests/test_outbound.py asserts no other code in the package calls those endpoints.
    """
    fin = outbound.finalise_outbound(raw, rtl_auto=rtl_auto)
    message: dict[str, Any] = {"raw": base64.urlsafe_b64encode(fin.raw).decode("ascii")}
    if thread_id:
        message["threadId"] = thread_id
    users = gmail.users()
    if kind == "send":
        req = users.messages().send(userId="me", body=message)
    elif kind == "draft_create":
        req = users.drafts().create(userId="me", body={"message": message})
    elif kind == "draft_update":
        if not draft_id:
            raise ValueError("draft_update needs a draft_id")
        req = users.drafts().update(userId="me", id=draft_id, body={"id": draft_id, "message": message})
    else:
        raise ValueError(f"unknown outbound kind {kind!r}")
    return await asyncio.to_thread(req.execute), fin.repairs


# ---------------------------------------------------------------- composing a message


def _addr_list(v: str | list[str] | None) -> list[str] | None:
    if v is None:
        return None
    if isinstance(v, str):
        return [a for _, a in getaddresses([v]) if a] or ([v.strip()] if v.strip() else [])
    return [a for a in v if a]


async def _gmail_attachments(gmail: Any, message: dict[str, Any], budget: int) -> list[Attachment]:
    """Download every attachment of a Gmail message (forward / kept draft attachments). Any failure raises."""
    _, _, atts = gmail_read.walk_payload(message.get("payload") or {})
    out: list[Attachment] = []
    total = 0
    for a in atts:
        if not a["attachment_id"]:
            continue
        try:
            got = await asyncio.to_thread(gmail.users().messages().attachments().get(
                userId="me", messageId=message["id"], id=a["attachment_id"]).execute)
        except Exception as e:
            raise AttachmentError(f"original attachment {a['filename']}: {e}") from e
        data = base64.urlsafe_b64decode(got.get("data", "") + "=" * (-len(got.get("data", "")) % 4))
        total += len(data)
        if total > budget:
            raise AttachmentError(f"attachments exceed {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB in total "
                                  f"(at original attachment {a['filename']})")
        out.append(Attachment(filename=a["filename"], mime_type=a["mime_type"] or "application/octet-stream",
                              data=data))
    return out


def _original(msg: dict[str, Any]) -> gmail_compose.Original:
    hdr = gmail_read.headers_of(msg.get("payload") or {})
    text, html, _ = gmail_read.walk_payload(msg.get("payload") or {})
    return gmail_compose.Original(sender=hdr.get("From", "(unknown sender)"), date=hdr.get("Date", ""),
                                  subject=hdr.get("Subject", ""), to=hdr.get("To", ""), text_body=text,
                                  html_body=html)


@dataclass
class Prepared:
    raw: bytes
    thread_id: str | None
    info: dict[str, Any]


async def prepare_message(
    *,
    profile: Profile,
    gmail: Any,
    drive_service_factory: Callable[[], Any] | None,
    to: str | list[str] | None = None,
    subject: str | None = None,
    body: str | None = None,
    body_format: str = "plain",
    cc: str | list[str] | None = None,
    bcc: str | list[str] | None = None,
    thread_id: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
    include_signature: bool | None = None,
    from_name: str | None = None,
    from_email: str | None = None,
    quote_original: bool = False,
    reply_all: bool = False,
    forward_message_id: str | None = None,
    include_forwarded_attachments: bool = True,
    extra_attachments: list[Attachment] | None = None,
    require_to: bool = True,
    derive_reply: bool = True,
    http_client: httpx.AsyncClient | None = None,
) -> Prepared:
    """Everything up to the serialised MIME message: replies, forwards, attachments, identity, signature, RTL."""
    to_l, cc_l, bcc_l = _addr_list(to), _addr_list(cc), _addr_list(bcc)
    notes: list[str] = []
    quote = forward = None

    # 1. Attachments first: any failure aborts before anything else happens.
    resolved = await resolve_attachments(attachments, drive_service_factory, http_client)
    resolved += extra_attachments or []

    if forward_message_id:
        if thread_id or reply_all or quote_original:
            raise ValueError("forward_message_id cannot be combined with thread_id, reply_all or quote_original")
        orig_msg = await asyncio.to_thread(gmail.users().messages().get(
            userId="me", id=forward_message_id, format="full").execute)
        forward = _original(orig_msg)
        subject = gmail_compose.forward_subject(forward.subject, subject)
        if include_forwarded_attachments:
            used = sum(len(a.data) for a in resolved)
            resolved += await _gmail_attachments(gmail, orig_msg, MAX_ATTACHMENT_BYTES - used)
    elif body is None:
        raise ValueError("`body` is required (it is optional only when forwarding via forward_message_id)")

    if reply_all and not thread_id:
        raise ValueError("reply_all requires thread_id: the recipients are derived from the message replied to")
    if thread_id and (quote_original or reply_all or (derive_reply and (not in_reply_to or not references))
                      or subject is None):
        fmt = "full" if quote_original else "metadata"
        kw: dict[str, Any] = {"userId": "me", "id": thread_id, "format": fmt}
        if fmt == "metadata":
            kw["metadataHeaders"] = gmail_read.HEADERS
        thread = await asyncio.to_thread(gmail.users().threads().get(**kw).execute)
        ctx = gmail_read.reply_context(thread, in_reply_to)
        if ctx is None:
            notes.append(f"thread {thread_id} has no message with a Message-ID: sent without reply headers")
        else:
            in_reply_to = in_reply_to or ctx["in_reply_to"] or None
            references = references or ctx["references"] or None
            if subject is None:
                subject = gmail_compose.reply_subject(ctx["headers"].get("Subject", ""))
            if reply_all:
                to_l, cc_l = gmail_read.reply_all_recipients(ctx["headers"], {profile.email, from_email or ""},
                                                             to_l, cc_l)
            if quote_original:
                quote = gmail_compose.Original(sender=ctx["headers"].get("From", "unknown"),
                                               date=ctx["headers"].get("Date", ""),
                                               text_body=ctx["text_body"], html_body=ctx["html_body"])
    if subject is None:
        raise ValueError("`subject` is required (it defaults only for replies with thread_id and forwards)")
    if require_to and not to_l:
        raise ValueError("`to` is required" + (" (could not derive a recipient from the thread)" if reply_all else ""))

    total = sum(len(a.data) for a in resolved)
    if total > MAX_ATTACHMENT_BYTES:
        raise AttachmentError(f"attachments exceed {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB in total")

    # 2. Identity and signature. A profile `defaults.signature` wins over Gmail's send-as signature.
    want_sig = profile.defaults.include_signature if include_signature is None else include_signature
    needs_settings = bool(from_email and from_email.strip().lower() != profile.email.lower()) or \
        (want_sig and not profile.defaults.signature)
    entries = await asyncio.to_thread(send_as_entries, gmail) if needs_settings else []
    ident = resolve_identity(entries, profile.email, from_email)
    sig: str | None = None
    if want_sig:
        if profile.defaults.signature:
            sig = profile.defaults.signature
        elif entries is None:
            notes.append("signature not added: the token cannot read Gmail send-as settings "
                         "(needs gmail.settings.basic or gmail.modify)")
        elif ident.signature_html.strip():
            sig = ident.signature_html
        else:
            notes.append(f"signature not added: no Gmail signature is set for {ident.email}")

    rtl_auto = profile.defaults.rtl_auto
    b = gmail_compose.compose(body or "", body_format, rtl_auto=rtl_auto, signature_html=sig, quote=quote,
                              forward=forward)
    raw = build_message(
        to=to_l or [], subject=subject, plain=b.plain, html=b.html, from_email=ident.email,
        from_name=from_name or profile.defaults.from_name or ident.display_name, cc=cc_l, bcc=bcc_l,
        in_reply_to=in_reply_to, references=references, attachments=resolved,
    )
    info = {
        "profile": profile.name,
        "from": ident.email,
        "to": to_l or [],
        "cc": cc_l or [],
        "subject": subject,
        "rtl_applied": b.rtl_applied,
        "lang": b.lang,
        "attachments": [{"filename": a.filename, "mime_type": a.mime_type, "bytes": len(a.data)} for a in resolved],
        "signature_added": sig is not None,
        "in_reply_to": in_reply_to,
        "forwarded": forward_message_id,
        "notes": notes,
    }
    return Prepared(raw=raw, thread_id=thread_id, info=info)


# ---------------------------------------------------------------- outbound tools


async def send_gmail_message(*, profile: Profile, gmail_service: Any, drive_service_factory: Callable[[], Any] | None,
                             **kw: Any) -> dict[str, Any]:
    """Send a new message, a reply (thread_id) or a forward (forward_message_id)."""
    p = await prepare_message(profile=profile, gmail=gmail_service, drive_service_factory=drive_service_factory, **kw)
    sent, repairs = await submit(gmail_service, kind="send", raw=p.raw, rtl_auto=profile.defaults.rtl_auto,
                                 thread_id=p.thread_id)
    return {**p.info, "message_id": sent.get("id"), "thread_id": sent.get("threadId"), "rtl_guard_repairs": repairs}


async def draft_gmail_message(*, profile: Profile, gmail_service: Any,
                              drive_service_factory: Callable[[], Any] | None, **kw: Any) -> dict[str, Any]:
    """Create a draft: same composition as sending (signature with Gmail's marker, RTL guard), `to` optional."""
    p = await prepare_message(profile=profile, gmail=gmail_service, drive_service_factory=drive_service_factory,
                              require_to=False, **kw)
    d, repairs = await submit(gmail_service, kind="draft_create", raw=p.raw, rtl_auto=profile.defaults.rtl_auto,
                              thread_id=p.thread_id)
    m = d.get("message") or {}
    return {**p.info, "draft_id": d.get("id"), "message_id": m.get("id"), "thread_id": m.get("threadId"),
            "rtl_guard_repairs": repairs}


async def update_gmail_draft(*, profile: Profile, gmail_service: Any, drive_service_factory: Callable[[], Any] | None,
                             draft_id: str, body: str, to: str | list[str] | None = None,
                             cc: str | list[str] | None = None, bcc: str | list[str] | None = None,
                             subject: str | None = None, keep_attachments: bool = True, **kw: Any) -> dict[str, Any]:
    """Replace a draft's content. `body` is the new body (the signature is added again, not duplicated).

    Recipients, subject, thread and reply headers default to the existing draft's. With keep_attachments the
    draft's existing attachments are carried over (in addition to any new `attachments`).
    """
    existing = await asyncio.to_thread(gmail_service.users().drafts().get(userId="me", id=draft_id,
                                                                          format="full").execute)
    msg = existing.get("message") or {}
    hdr = gmail_read.headers_of(msg.get("payload") or {})
    kept = await _gmail_attachments(gmail_service, msg, MAX_ATTACHMENT_BYTES) if keep_attachments else []
    p = await prepare_message(
        profile=profile, gmail=gmail_service, drive_service_factory=drive_service_factory, body=body,
        to=to if to is not None else hdr.get("To"), cc=cc if cc is not None else hdr.get("Cc"),
        bcc=bcc, subject=subject if subject is not None else hdr.get("Subject", ""),
        thread_id=kw.pop("thread_id", None) or msg.get("threadId"),
        in_reply_to=kw.pop("in_reply_to", None) or hdr.get("In-Reply-To"),
        references=kw.pop("references", None) or hdr.get("References"),
        extra_attachments=kept, require_to=False, derive_reply=False, **kw,
    )
    d, repairs = await submit(gmail_service, kind="draft_update", raw=p.raw, rtl_auto=profile.defaults.rtl_auto,
                              thread_id=p.thread_id, draft_id=draft_id)
    m = d.get("message") or {}
    return {**p.info, "draft_id": d.get("id", draft_id), "message_id": m.get("id"), "thread_id": m.get("threadId"),
            "kept_attachments": [a.filename for a in kept], "rtl_guard_repairs": repairs}


# ---------------------------------------------------------------- permanent delete (needs https://mail.google.com/)

GMAIL_FULL_SCOPE = "https://mail.google.com/"
BATCH_DELETE_LIMIT = 1000


def _require_full_scope(profile: Profile) -> None:
    if GMAIL_FULL_SCOPE not in profile.scopes:
        raise PermissionError(f"Profile {profile.name!r}: permanent delete needs the scope {GMAIL_FULL_SCOPE}. "
                              f"Add `mail.google.com` to its scopes in profiles.yaml and re-run "
                              f"`gwmp auth {profile.name}`.")


async def _batch_delete(gmail: Any, ids: list[str]) -> None:
    for i in range(0, len(ids), BATCH_DELETE_LIMIT):
        chunk = ids[i : i + BATCH_DELETE_LIMIT]
        await asyncio.to_thread(gmail.users().messages().batchDelete(userId="me", body={"ids": chunk}).execute)


async def batch_delete_gmail_messages(*, profile: Profile, gmail_service: Any, message_ids: list[str]) -> dict:
    """Permanently delete messages by ID (not trash; cannot be undone)."""
    _require_full_scope(profile)
    ids = list(dict.fromkeys(m.strip() for m in message_ids if m and m.strip()))
    if not ids:
        raise ValueError("message_ids is empty")
    await _batch_delete(gmail_service, ids)
    return {"profile": profile.name, "deleted": len(ids), "message_ids": ids}


async def delete_gmail_messages_by_query(*, profile: Profile, gmail_service: Any, query: str, confirm: bool = False,
                                         max_messages: int = 0, include_spam_trash: bool = True) -> dict:
    """Count (confirm=false, default) or permanently delete (confirm=true) every message matching `query`."""
    if not query or not query.strip():
        raise ValueError("query must not be empty (it would match the whole mailbox)")
    if max_messages < 0:
        raise ValueError("max_messages must be >= 0 (0 means no cap)")
    if confirm:
        _require_full_scope(profile)
    ids: list[str] = []
    token = None
    while True:
        kw: dict[str, Any] = {"userId": "me", "q": query, "maxResults": 500, "includeSpamTrash": include_spam_trash}
        if token:
            kw["pageToken"] = token
        page = await asyncio.to_thread(gmail_service.users().messages().list(**kw).execute)
        ids += [m["id"] for m in page.get("messages", []) or []]
        token = page.get("nextPageToken")
        if not token or (max_messages and len(ids) >= max_messages):
            break
    if max_messages:
        ids = ids[:max_messages]
    if not confirm:
        return {"profile": profile.name, "dry_run": True, "query": query, "matched": len(ids),
                "capped_at": max_messages or None,
                "message": f"{len(ids)} message(s) match. Re-run with confirm=true to permanently delete them."}
    if ids:
        await _batch_delete(gmail_service, ids)
    return {"profile": profile.name, "dry_run": False, "query": query, "deleted": len(ids)}


# ---------------------------------------------------------------- reading


async def get_gmail_message_content(*, gmail_service: Any, message_id: str, body_format: str = "text",
                                    full: bool = False, format: str = "full") -> dict:  # noqa: A002
    if format == "metadata":
        if body_format != "text":
            raise ValueError("format='metadata' returns headers only; body_format must be 'text'")
        if full:
            raise ValueError("format='metadata' cannot be combined with full=true")
        m = await asyncio.to_thread(gmail_service.users().messages().get(
            userId="me", id=message_id, format="metadata", metadataHeaders=gmail_read.HEADERS).execute)
        return gmail_read.message_result(m, metadata=True)
    m = await asyncio.to_thread(gmail_service.users().messages().get(userId="me", id=message_id,
                                                                     format="full").execute)
    raw_mime = None
    if body_format == "raw":
        r = await asyncio.to_thread(gmail_service.users().messages().get(userId="me", id=message_id,
                                                                         format="raw").execute)
        data = r.get("raw", "")
        raw_mime = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")
    return gmail_read.message_result(m, body_format=body_format, full=full, raw_mime=raw_mime)


async def get_gmail_messages_content_batch(*, gmail_service: Any, message_ids: list[str], format: str = "full",  # noqa: A002
                                           body_format: str = "text") -> dict:
    """Several messages. format='metadata' is the triage shape: headers incl. List-Unsubscribe(-Post),
    Auto-Submitted, plus labels and snippet."""
    ids = [m for m in dict.fromkeys(message_ids or []) if m]
    if not ids:
        raise ValueError("No message IDs provided")
    out: list[dict] = []
    errors: list[dict] = []
    for mid in ids:
        try:
            out.append(await get_gmail_message_content(gmail_service=gmail_service, message_id=mid,
                                                       body_format=body_format if format == "full" else "text",
                                                       format=format))
        except Exception as e:
            errors.append({"message_id": mid, "error": str(e)})
    return {"count": len(out), "messages": out, "errors": errors}


async def get_gmail_thread_content(*, gmail_service: Any, thread_id: str, body_format: str = "text") -> dict:
    t = await asyncio.to_thread(gmail_service.users().threads().get(userId="me", id=thread_id, format="full").execute)
    msgs = [gmail_read.message_result(m, body_format="html" if body_format == "html" else "text")
            for m in t.get("messages", []) or []]
    subject = msgs[0].get("subject") if msgs else None
    return {"thread_id": thread_id, "subject": subject, "message_count": len(msgs), "messages": msgs}


async def get_gmail_attachment_content(*, gmail_service: Any, message_id: str, attachment_id: str | None = None,
                                       owner: str | None = None,
                                       attachment_index: int | None = None, return_base64: bool = False) -> dict:
    """Download one attachment to the file store and return a link (or path) that survives restarts.

    Gmail attachment IDs change between fetches, so the attachment is matched by ID first and by
    `attachment_index` (its position in get_gmail_message_content's `attachments`) second.
    """
    m = await asyncio.to_thread(gmail_service.users().messages().get(userId="me", id=message_id,
                                                                     format="full").execute)
    _, _, atts = gmail_read.walk_payload(m.get("payload") or {})
    meta = next((a for a in atts if attachment_id and a["attachment_id"] == attachment_id), None)
    if meta is None and attachment_index is not None:
        if not 0 <= attachment_index < len(atts):
            raise ValueError(f"attachment_index {attachment_index} out of range: the message has {len(atts)}")
        meta = atts[attachment_index]
    if meta is None and not attachment_id:
        raise ValueError("give attachment_id or attachment_index")
    aid = (meta or {}).get("attachment_id") or attachment_id
    got = await asyncio.to_thread(gmail_service.users().messages().attachments().get(
        userId="me", messageId=message_id, id=aid).execute)
    data = got.get("data", "")
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    filename = (meta or {}).get("filename") or "attachment"
    mime_type = (meta or {}).get("mime_type") or _guess_mime(filename, None)
    stored = files.save(raw, filename, mime_type, owner=owner)
    out = {"message_id": message_id, **files.describe(stored)}
    if return_base64:
        out["content_base64"] = base64.b64encode(raw).decode("ascii")
    return out


_EXPORT_FORMATS = {
    "pdf": "application/pdf", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "odt": "application/vnd.oasis.opendocument.text", "ods": "application/vnd.oasis.opendocument.spreadsheet",
    "csv": "text/csv", "txt": "text/plain", "html": "text/html", "md": "text/markdown", "png": "image/png",
    "jpeg": "image/jpeg", "svg": "image/svg+xml", "epub": "application/epub+zip", "rtf": "application/rtf",
}
_DEFAULT_EXPORT = {
    "application/vnd.google-apps.document": "pdf", "application/vnd.google-apps.spreadsheet": "xlsx",
    "application/vnd.google-apps.presentation": "pdf", "application/vnd.google-apps.drawing": "png",
}


def _download_drive(drive: Any, file_id: str, export_format: str | None) -> tuple[bytes, str, str]:
    meta = drive.files().get(fileId=file_id, fields="name,mimeType,size", supportsAllDrives=True).execute()
    name, mt = meta.get("name") or file_id, meta.get("mimeType", "")
    if mt.startswith("application/vnd.google-apps."):
        fmt = (export_format or _DEFAULT_EXPORT.get(mt) or "").lower().lstrip(".")
        if not fmt:
            raise ValueError(f"Drive file {file_id} ({name}) is a {mt}, which cannot be downloaded or exported")
        export_mt = _EXPORT_FORMATS.get(fmt, fmt if "/" in fmt else None)
        if not export_mt:
            raise ValueError(f"unknown export_format {export_format!r}; use one of {', '.join(_EXPORT_FORMATS)}")
        data = drive.files().export(fileId=file_id, mimeType=export_mt).execute()
        ext = "." + fmt if "/" not in fmt else ""
        return data, (name if not ext or name.endswith(ext) else name + ext), export_mt
    if export_format:
        raise ValueError(f"export_format applies only to Google Docs/Sheets/Slides/Drawings, not {mt}")
    data = drive.files().get_media(fileId=file_id, supportsAllDrives=True).execute()
    return data, name, mt or _guess_mime(name, None)


async def get_drive_file_download_url(*, drive_service: Any, file_id: str, export_format: str | None = None,
                                      owner: str | None = None) -> dict:
    """Download (or export) a Drive file to the file store; return a link (or path) that survives restarts."""
    data, name, mt = await asyncio.to_thread(_download_drive, drive_service, file_id, export_format)
    return {"file_id": file_id, **files.describe(files.save(data, name, mt, owner=owner))}
