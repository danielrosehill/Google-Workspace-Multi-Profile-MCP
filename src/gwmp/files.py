"""Download links that survive a restart.

Attachments and Drive files fetched for the caller are written to disk with a JSON sidecar (filename,
MIME type, expiry), so a link handed out before a restart still works after it. The previous server
kept the index in memory and its links 404'd after every restart.

- Directory: `$GWMP_FILES_DIR`, else `<config dir>/files`. Put it on a persistent volume.
- Lifetime: `$GWMP_FILES_TTL` seconds, default 86400 (24 h). Expired files are swept on each save.
- URL: `$GWMP_PUBLIC_URL` + `/files/<id>` when set (HTTP transport); otherwise the tool returns the
  local path. The id is 32 random bytes (urlsafe) and is the only credential, as before.
- Multi-user configs: each user's files live in `<dir>/<user>/` and their links are
  `/files/<user>/<id>`. A link only resolves inside its own user's directory, and a user's tools
  only ever hand out links they saved themselves. Single-user (`profiles:`) configs keep the flat
  layout and `/files/<id>`.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from .config import config_dir

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
_OWNER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


@dataclass
class StoredFile:
    file_id: str
    path: Path
    filename: str
    mime_type: str
    size: int
    expires_at: float
    owner: str | None = None


def files_dir(owner: str | None = None, create: bool = True) -> Path:
    d = Path(os.environ.get("GWMP_FILES_DIR") or config_dir() / "files")
    if owner is not None:
        if not _OWNER_RE.match(owner):
            raise ValueError(f"invalid file owner {owner!r}")
        d = d / owner
    if create:
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


def ttl() -> int:
    return int(os.environ.get("GWMP_FILES_TTL", "86400"))


def public_url(file_id: str, owner: str | None = None) -> str | None:
    base = os.environ.get("GWMP_PUBLIC_URL", "").rstrip("/")
    if not base:
        return None
    return f"{base}/files/{owner}/{file_id}" if owner else f"{base}/files/{file_id}"


def sweep(now: float | None = None) -> int:
    now = now or time.time()
    n = 0
    for meta in [*files_dir().glob("*.json"), *files_dir().glob("*/*.json")]:
        try:
            exp = json.loads(meta.read_text(encoding="utf-8")).get("expires_at", 0)
        except (OSError, ValueError):
            exp = 0
        if exp < now:
            meta.with_suffix(".bin").unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
            n += 1
    return n


def save(data: bytes, filename: str, mime_type: str, owner: str | None = None) -> StoredFile:
    sweep()
    d = files_dir(owner)
    fid = secrets.token_urlsafe(32)
    path = d / f"{fid}.bin"
    path.write_bytes(data)
    os.chmod(path, 0o600)
    exp = time.time() + ttl()
    meta = {"filename": filename, "mime_type": mime_type, "size": len(data), "expires_at": exp}
    (d / f"{fid}.json").write_text(json.dumps(meta), encoding="utf-8")
    return StoredFile(fid, path, filename, mime_type, len(data), exp, owner)


def get(file_id: str, owner: str | None = None) -> StoredFile | None:
    if not _ID_RE.match(file_id or ""):
        return None
    if owner is not None and not _OWNER_RE.match(owner):
        return None
    d = files_dir(owner, create=False)
    meta_p, path = d / f"{file_id}.json", d / f"{file_id}.bin"
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if meta.get("expires_at", 0) < time.time() or not path.is_file():
        return None
    return StoredFile(file_id, path, meta["filename"], meta["mime_type"], meta["size"], meta["expires_at"], owner)


def describe(f: StoredFile) -> dict:
    url = public_url(f.file_id, f.owner)
    out = {"filename": f.filename, "mime_type": f.mime_type, "bytes": f.size,
           "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(f.expires_at))}
    if url:
        out["download_url"] = url
    else:
        out["path"] = str(f.path)
    return out
