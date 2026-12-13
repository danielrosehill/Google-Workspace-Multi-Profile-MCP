"""Profile configuration: load and validate `$GWMP_CONFIG_DIR/profiles.yaml`.

Schema: see `profiles.example.yaml` in the repo root. Relative paths in a profile are resolved
against the config directory. Nothing here talks to Google; credentials live in `router.py`.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

DEFAULT_CONFIG_DIR = Path("~/.config/google-workspace-multi-profile-mcp").expanduser()

_SCOPE_PREFIX = "https://www.googleapis.com/auth/"
# Short names that do not live under _SCOPE_PREFIX.
_SPECIAL_SCOPES = {
    "mail.google.com": "https://mail.google.com/",
    "openid": "openid",
    "email": "https://www.googleapis.com/auth/userinfo.email",
    "profile": "https://www.googleapis.com/auth/userinfo.profile",
}


class ConfigError(ValueError):
    """The profiles file is missing or invalid, or a profile name does not resolve."""


def expand_scope(scope: str) -> str:
    """`gmail.send` -> `https://www.googleapis.com/auth/gmail.send`; full URLs pass through."""
    s = scope.strip()
    if s.startswith("https://"):
        return s
    return _SPECIAL_SCOPES.get(s, _SCOPE_PREFIX + s)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OAuthAuth(_Strict):
    type: Literal["oauth"]
    client_secret: Path
    token: Path


class ServiceAccountAuth(_Strict):
    type: Literal["service_account"]
    key: Path
    subject: str


Auth = Annotated[OAuthAuth | ServiceAccountAuth, Field(discriminator="type")]


class Defaults(_Strict):
    from_name: str | None = None
    signature: str | None = None
    include_signature: bool = True
    rtl_auto: bool = True


class Profile(_Strict):
    name: str = ""  # filled from the mapping key
    email: str
    auth: Auth
    scopes: list[str] = Field(min_length=1)
    defaults: Defaults = Defaults()

    @field_validator("scopes")
    @classmethod
    def _expand(cls, v: list[str]) -> list[str]:
        return [expand_scope(s) for s in v]


class ProfilesFile(_Strict):
    profiles: dict[str, Profile] = Field(min_length=1)


def config_dir() -> Path:
    env = os.environ.get("GWMP_CONFIG_DIR")
    return Path(env).expanduser() if env else DEFAULT_CONFIG_DIR


def _resolve(base: Path, p: Path) -> Path:
    p = p.expanduser()
    return p if p.is_absolute() else (base / p)


def load_profiles(directory: Path | None = None) -> dict[str, Profile]:
    """Load, validate and path-resolve every profile. Raises ConfigError with a readable message."""
    base = (directory or config_dir()).resolve()
    path = base / "profiles.yaml"
    if not path.is_file():
        raise ConfigError(f"No profiles file at {path}. Copy profiles.example.yaml there (set GWMP_CONFIG_DIR).")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        parsed = ProfilesFile.model_validate(raw)
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: invalid YAML: {e}") from e
    except ValueError as e:
        raise ConfigError(f"{path}: {e}") from e

    out: dict[str, Profile] = {}
    for name, prof in parsed.profiles.items():
        prof.name = name
        a = prof.auth
        if isinstance(a, OAuthAuth):
            a.client_secret = _resolve(base, a.client_secret)
            a.token = _resolve(base, a.token)
        else:
            a.key = _resolve(base, a.key)
        out[name] = prof
    return out


def resolve_profile(profiles: dict[str, Profile], name: str | None) -> Profile:
    """Pick a profile by name. Optional only when exactly one profile is configured."""
    valid = ", ".join(sorted(profiles))
    if not name:
        if len(profiles) == 1:
            return next(iter(profiles.values()))
        raise ConfigError(f"`profile` is required when more than one is configured. Valid profiles: {valid}")
    try:
        return profiles[name]
    except KeyError:
        raise ConfigError(f"Unknown profile {name!r}. Valid profiles: {valid}") from None
