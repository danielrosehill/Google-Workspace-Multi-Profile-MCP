"""Who is calling: map a request to one configured user. The first isolation boundary.

Modes (config `identity:`):

- `single`: one user; every call is that user. The default for a one-user config.
- `bearer`: the HTTP `Authorization: Bearer <token>` header decides the user (the config holds only
  the token's SHA-256). Requests without a valid token are refused at the HTTP layer (`BearerGate`)
  and again per tool call. A `user` argument, if sent, must name the same user. The default for a
  multi-user config.
- `declared`: the caller names the user with the `user` argument. For trusted networks only (for
  example a private gateway whose agents already know whom they act for); anyone who can reach
  the server can claim any user.

A valid bearer token always wins, whatever the mode. On stdio there is no HTTP request: the user is
`$GWMP_USER`, else the declared `user`, else the only user.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from typing import Any

from .config import Config, ConfigError, User


class IdentityError(PermissionError):
    """The caller could not be mapped to a user, or tried to act as another user."""


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> tuple[str, str]:
    """A fresh bearer token and the SHA-256 line to put in the config."""
    t = "gwmp_" + secrets.token_urlsafe(32)
    return t, token_hash(t)


def bearer_from_headers(headers: Any) -> str | None:
    if headers is None:
        return None
    v = headers.get("authorization") or headers.get("Authorization") or ""
    scheme, _, tok = v.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return tok.strip() or None


def user_for_token(cfg: Config, token: str) -> User | None:
    digest = token_hash(token)
    # The index lookup is a dict hit on a hash of a secret; compare_digest guards the final check.
    u = cfg.user_for_token_hash(digest)
    if u and any(hmac.compare_digest(digest, h) for h in u.bearer_token_sha256):
        return u
    return None


def resolve_user(cfg: Config, *, headers: Any = None, declared: str | None = None, http: bool = False) -> User:
    """Return the calling user. `headers` is the HTTP request's headers (None on stdio)."""
    declared = (declared or "").strip() or None
    token = bearer_from_headers(headers)

    if token is not None:
        u = user_for_token(cfg, token)
        if u is None:
            raise IdentityError("Invalid bearer token.")
        if declared and declared.lower() != u.name:
            raise IdentityError("The `user` argument does not match the caller's token.")
        return u

    if http and cfg.identity == "bearer":
        raise IdentityError("This server needs `Authorization: Bearer <token>`.")

    if not http:
        env = os.environ.get("GWMP_USER", "").strip() or None
        if env and declared and declared.lower() != env.lower():
            raise IdentityError("The `user` argument does not match GWMP_USER for this stdio server.")
        declared = env or declared

    if cfg.identity == "single":
        only = next(iter(cfg.users.values()))
        if declared and declared.lower() != only.name and not cfg.legacy:
            raise IdentityError(f"Unknown user {declared!r}.")
        return only

    # declared mode (or bearer mode on stdio, where the operator is local)
    if not declared:
        if len(cfg.users) == 1:
            return next(iter(cfg.users.values()))
        raise ConfigError("`user` is required: this server serves several users.")
    u = cfg.users.get(declared.lower())
    if u is None:
        if cfg.identity == "declared":
            raise ConfigError(f"Unknown user {declared!r}. Valid users: {', '.join(sorted(cfg.users))}")
        raise IdentityError(f"Unknown user {declared!r}.")
    return u


class BearerGate:
    """ASGI middleware for `identity: bearer`: refuse MCP requests without a valid token (401).

    `/files/...` download links stay open: their random id is the credential, as before. Tools still
    resolve the user on every call (`resolve_user`), so this is a second, coarser check.
    """

    OPEN_PREFIXES = ("/files/", "/health")

    def __init__(self, app: Any, cfg: Config):
        self.app, self.cfg = app, cfg

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and not scope.get("path", "").startswith(self.OPEN_PREFIXES):
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
            token = bearer_from_headers(headers)
            if token is None or user_for_token(self.cfg, token) is None:
                body = b'{"error":"unauthorized"}'
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"www-authenticate", b'Bearer realm="gwmp"'),
                                        (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)
