"""Account router: (user, account) -> Profile -> refreshed Google credentials.

Each account's credentials are cached in memory and refreshed on demand. A refreshed OAuth token is
written back to the account's token file (atomically) so a restart does not need a new consent.
Credentials are never shared between accounts: the cache key is `user/account` (`Profile.key`),
each account reads only its own token file, and config loading refuses two accounts sharing one.
Callers resolve the user first (`identity.resolve_user`) and then the account within that user
(`config.resolve_account`); this module never looks an account up across users.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

from .config import Config, ConfigError, OAuthAuth, Profile, User, load_config, resolve_account


class AuthError(RuntimeError):
    """A profile's credentials are missing, unreadable or could not be refreshed."""


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _ref(profile: Profile) -> str:
    return profile.name if profile.user in ("", "default") else profile.key


def load_oauth_credentials(profile: Profile) -> Credentials:
    auth = profile.auth
    assert isinstance(auth, OAuthAuth)
    if not auth.token.is_file():
        raise AuthError(
            f"Profile {profile.name!r}: no token at {auth.token}. Run `gwmp auth {_ref(profile)}` to authorise."
        )
    try:
        info = json.loads(auth.token.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise AuthError(f"Profile {profile.name!r}: cannot read token {auth.token}: {e}") from e
    # Fill client id/secret from the client secret file if the token omits them.
    if not info.get("client_id") and auth.client_secret.is_file():
        cs = json.loads(auth.client_secret.read_text(encoding="utf-8"))
        c = cs.get("installed") or cs.get("web") or {}
        info.setdefault("client_id", c.get("client_id"))
        info.setdefault("client_secret", c.get("client_secret"))
        info.setdefault("token_uri", c.get("token_uri", "https://oauth2.googleapis.com/token"))
    try:
        return Credentials.from_authorized_user_info(info, scopes=profile.scopes)
    except ValueError as e:
        raise AuthError(f"Profile {profile.name!r}: token file {auth.token} is incomplete: {e}") from e


class Router:
    def __init__(self, config: Config):
        self.config = config
        self._creds: dict[str, Credentials] = {}
        self._locks: dict[str, threading.Lock] = {a.key: threading.Lock() for a in config.all_accounts()}

    @classmethod
    def from_config(cls, directory: Path | None = None) -> Router:
        return cls(load_config(directory))

    @property
    def profiles(self) -> dict[str, Profile]:
        """Single-user view (CLI, v1.00 callers). Multi-user code must go through `account()`."""
        if len(self.config.users) != 1:
            raise ConfigError("Several users are configured; name the account as <user>/<account>.")
        return next(iter(self.config.users.values())).accounts

    def account(self, user: User, name: str | None) -> Profile:
        return resolve_account(user, name)

    def profile(self, ref: str | None) -> Profile:
        """CLI lookup: `<user>/<account>`, or an account name when only one user is configured."""
        if ref and "/" in ref:
            uname, _, aname = ref.partition("/")
            user = self.config.users.get(uname)
            if user is None:
                raise ConfigError(f"Unknown user {uname!r}. Valid users: {', '.join(sorted(self.config.users))}")
            return resolve_account(user, aname)
        if len(self.config.users) != 1:
            raise ConfigError("Several users are configured; name the account as <user>/<account>.")
        return resolve_account(next(iter(self.config.users.values())), ref)

    def credentials(self, prof: Profile) -> Credentials:
        """Valid (refreshed if needed) credentials for a resolved account. Blocking."""
        key = prof.key
        if self._locks.get(key) is None:
            raise ConfigError(f"Account {key!r} is not configured")
        with self._locks[key]:
            creds = self._creds.get(key)
            if creds is None:
                if prof.auth.type == "service_account":
                    raise NotImplementedError(
                        f"Profile {prof.name!r}: service-account auth is planned for phase 4 (docs/DESIGN.md)."
                    )
                creds = load_oauth_credentials(prof)
                self._creds[key] = creds
            if not creds.valid:
                if not creds.refresh_token:
                    raise AuthError(f"Profile {prof.name!r}: token expired and has no refresh token.")
                try:
                    creds.refresh(Request())
                except Exception as e:  # google.auth.exceptions.RefreshError and transport errors
                    self._creds.pop(key, None)
                    raise AuthError(
                        f"Profile {prof.name!r}: token refresh failed ({e}). Re-run `gwmp auth {key}`."
                    ) from e
                assert isinstance(prof.auth, OAuthAuth)
                _write_atomic(prof.auth.token, creds.to_json())
        return creds

    def access_token(self, prof: Profile) -> str:
        return self.credentials(prof).token


__all__ = ["AuthError", "ConfigError", "Router", "load_oauth_credentials"]
