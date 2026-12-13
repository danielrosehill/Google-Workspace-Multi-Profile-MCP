"""Profile router: profile name -> Profile -> refreshed Google credentials.

Each profile's credentials are cached in memory and refreshed on demand. A refreshed OAuth token is
written back to the profile's token file (atomically) so a restart does not need a new consent.
Credentials are never shared between profiles: the cache key is the profile name, and each profile
reads only its own token file.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

from .config import ConfigError, OAuthAuth, Profile, load_profiles, resolve_profile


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


def load_oauth_credentials(profile: Profile) -> Credentials:
    auth = profile.auth
    assert isinstance(auth, OAuthAuth)
    if not auth.token.is_file():
        raise AuthError(
            f"Profile {profile.name!r}: no token at {auth.token}. Run `gwmp auth {profile.name}` to authorise."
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
    def __init__(self, profiles: dict[str, Profile]):
        self.profiles = profiles
        self._creds: dict[str, Credentials] = {}
        self._locks: dict[str, threading.Lock] = {name: threading.Lock() for name in profiles}

    @classmethod
    def from_config(cls, directory: Path | None = None) -> Router:
        return cls(load_profiles(directory))

    def profile(self, name: str | None) -> Profile:
        return resolve_profile(self.profiles, name)

    def credentials(self, name: str | None) -> tuple[Profile, Credentials]:
        """Return the profile and valid (refreshed if needed) credentials for it. Blocking."""
        prof = self.profile(name)
        with self._locks[prof.name]:
            creds = self._creds.get(prof.name)
            if creds is None:
                if prof.auth.type == "service_account":
                    raise NotImplementedError(
                        f"Profile {prof.name!r}: service-account auth is planned for phase 4 (docs/DESIGN.md)."
                    )
                creds = load_oauth_credentials(prof)
                self._creds[prof.name] = creds
            if not creds.valid:
                if not creds.refresh_token:
                    raise AuthError(f"Profile {prof.name!r}: token expired and has no refresh token.")
                try:
                    creds.refresh(Request())
                except Exception as e:  # google.auth.exceptions.RefreshError and transport errors
                    self._creds.pop(prof.name, None)
                    raise AuthError(
                        f"Profile {prof.name!r}: token refresh failed ({e}). Re-run `gwmp auth {prof.name}`."
                    ) from e
                assert isinstance(prof.auth, OAuthAuth)
                _write_atomic(prof.auth.token, creds.to_json())
        return prof, creds

    def access_token(self, name: str | None) -> tuple[Profile, str]:
        prof, creds = self.credentials(name)
        return prof, creds.token


__all__ = ["AuthError", "ConfigError", "Router", "load_oauth_credentials"]
