"""Configuration: users, each with one or more Google accounts. Loads `$GWMP_CONFIG_DIR/profiles.yaml`.

Two shapes are accepted (see `profiles.example.yaml` and `users.example.yaml` in the repo root):

- **Single user (v1.00 format):** a top-level `profiles:` map. It loads as one user named `default`
  whose accounts are those profiles, with `identity: single`. Nothing about it changed.
- **Multi-user:** a top-level `users:` map. Each user has `accounts:` (same fields as a profile),
  optional `aliases:` (alias -> account name, e.g. `work: business`), an optional `default_account`
  and, for `identity: bearer`, `bearer_token_sha256:` (hex SHA-256 of each token that identifies
  this user; the token itself is never stored here).

`identity` says how a call is attributed to a user; see `identity.py`. "Profile" and "account" mean
the same thing: an account is a profile that belongs to a user.

Relative paths are resolved against the config directory. Nothing here talks to Google.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

DEFAULT_CONFIG_DIR = Path("~/.config/google-workspace-multi-profile-mcp").expanduser()
LEGACY_USER = "default"
IdentityMode = Literal["single", "bearer", "declared"]

_SCOPE_PREFIX = "https://www.googleapis.com/auth/"
# Short names that do not live under _SCOPE_PREFIX.
_SPECIAL_SCOPES = {
    "mail.google.com": "https://mail.google.com/",
    "openid": "openid",
    "email": "https://www.googleapis.com/auth/userinfo.email",
    "profile": "https://www.googleapis.com/auth/userinfo.profile",
}
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class ConfigError(ValueError):
    """The config file is missing or invalid, or a user/account name does not resolve."""


def expand_scope(scope: str) -> str:
    """`gmail.send` -> `https://www.googleapis.com/auth/gmail.send`; full URLs pass through."""
    s = scope.strip()
    if s.startswith("https://"):
        return s
    return _SPECIAL_SCOPES.get(s, _SCOPE_PREFIX + s)


def norm(s: str) -> str:
    """Normalise a name or alias for matching: case- and surrounding-space-insensitive."""
    return " ".join(s.strip().lower().split())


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
    """One Google account. `name` is the account name within its user; `user` is the owner."""

    name: str = ""  # filled from the mapping key
    user: str = ""  # filled from the owning user
    email: str
    auth: Auth
    scopes: list[str] = Field(min_length=1)
    defaults: Defaults = Defaults()

    @field_validator("scopes")
    @classmethod
    def _expand(cls, v: list[str]) -> list[str]:
        return [expand_scope(s) for s in v]

    @property
    def key(self) -> str:
        """Globally unique `user/account`. Caches and locks are keyed on this, never on `name` alone."""
        return f"{self.user}/{self.name}"


Account = Profile


class User(_Strict):
    name: str = ""
    accounts: dict[str, Profile] = Field(min_length=1)
    aliases: dict[str, str] = {}
    default_account: str | None = None
    bearer_token_sha256: list[str] = []

    @field_validator("bearer_token_sha256")
    @classmethod
    def _hashes(cls, v: list[str]) -> list[str]:
        out = [h.strip().lower() for h in v]
        for h in out:
            if not _SHA256_RE.match(h):
                raise ValueError("bearer_token_sha256 entries must be 64 hex characters (use `gwmp token`)")
        return out


class _ProfilesFile(_Strict):
    profiles: dict[str, Profile] = Field(min_length=1)


class _UsersFile(_Strict):
    identity: IdentityMode | None = None
    users: dict[str, User] = Field(min_length=1)


@dataclass
class Config:
    identity: IdentityMode
    users: dict[str, User]
    legacy: bool = False  # loaded from a `profiles:` file
    path: Path | None = None
    _token_index: dict[str, str] = field(default_factory=dict, repr=False)

    def user_for_token_hash(self, digest: str) -> User | None:
        name = self._token_index.get(digest)
        return self.users.get(name) if name else None

    def all_accounts(self) -> list[Profile]:
        return [a for u in self.users.values() for a in u.accounts.values()]


def config_dir() -> Path:
    env = os.environ.get("GWMP_CONFIG_DIR")
    return Path(env).expanduser() if env else DEFAULT_CONFIG_DIR


def _resolve(base: Path, p: Path) -> Path:
    p = p.expanduser()
    return p if p.is_absolute() else (base / p)


def _fill_account(base: Path, user: str, name: str, prof: Profile) -> None:
    prof.name, prof.user = name, user
    a = prof.auth
    if isinstance(a, OAuthAuth):
        a.client_secret = _resolve(base, a.client_secret)
        a.token = _resolve(base, a.token)
    else:
        a.key = _resolve(base, a.key)


def _validate(cfg: Config) -> None:
    where = cfg.path
    for uname, u in cfg.users.items():
        if not cfg.legacy and not _NAME_RE.match(uname):
            raise ConfigError(f"{where}: user name {uname!r} must be lowercase letters, digits, '-' or '_'")
        names = {norm(a) for a in u.accounts}
        for alias, target in u.aliases.items():
            if target not in u.accounts:
                raise ConfigError(f"{where}: user {uname!r}: alias {alias!r} points to unknown account {target!r}")
            if norm(alias) in names:
                raise ConfigError(f"{where}: user {uname!r}: alias {alias!r} is also an account name")
        if len({norm(a) for a in u.aliases}) != len(u.aliases):
            raise ConfigError(f"{where}: user {uname!r}: two aliases differ only in case or spacing")
        if u.default_account and u.default_account not in u.accounts:
            raise ConfigError(f"{where}: user {uname!r}: default_account {u.default_account!r} is not an account")

    # Isolation guard: no two accounts (in any users) may share a token or key file.
    seen: dict[Path, str] = {}
    for a in cfg.all_accounts():
        p = a.auth.token if isinstance(a.auth, OAuthAuth) else a.auth.key
        if p in seen and not isinstance(a.auth, ServiceAccountAuth):
            raise ConfigError(f"{where}: accounts {seen[p]} and {a.key} share the token file {p}")
        seen[p] = a.key

    if cfg.identity == "single" and len(cfg.users) != 1:
        raise ConfigError(f"{where}: identity 'single' needs exactly one user; set identity: bearer or declared")
    if cfg.identity == "bearer":
        for uname, u in cfg.users.items():
            if not u.bearer_token_sha256:
                raise ConfigError(f"{where}: identity is 'bearer' but user {uname!r} has no bearer_token_sha256 "
                                  "(create one with `gwmp token`)")
            for h in u.bearer_token_sha256:
                other = cfg._token_index.get(h)
                if other and other != uname:
                    raise ConfigError(f"{where}: users {other!r} and {uname!r} share a bearer token")
                cfg._token_index[h] = uname


def load_config(directory: Path | None = None) -> Config:
    """Load, validate and path-resolve the config. Raises ConfigError with a readable message."""
    base = (directory or config_dir()).resolve()
    path = base / "profiles.yaml"
    if not path.is_file():
        raise ConfigError(f"No profiles file at {path}. Copy profiles.example.yaml (one user) or "
                          "users.example.yaml (several users) there and name it profiles.yaml (set GWMP_CONFIG_DIR).")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: invalid YAML: {e}") from e
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a mapping with `profiles:` or `users:`")
    try:
        if "users" in raw:
            uf = _UsersFile.model_validate(raw)
            users = uf.users
            identity: IdentityMode = uf.identity or ("single" if len(users) == 1 else "bearer")
            legacy = False
        else:
            pf = _ProfilesFile.model_validate(raw)
            users = {LEGACY_USER: User(accounts=pf.profiles)}
            identity, legacy = "single", True
    except ValueError as e:
        raise ConfigError(f"{path}: {e}") from e

    for uname, u in users.items():
        u.name = uname
        for aname, prof in u.accounts.items():
            _fill_account(base, uname, aname, prof)
    cfg = Config(identity=identity, users=users, legacy=legacy, path=path)
    _validate(cfg)
    return cfg


def resolve_account(user: User, name: str | None) -> Profile:
    """Pick one of `user`'s accounts by name, alias or email (case-insensitive).

    Only `user`'s own accounts are considered, and an error lists only them: this is the second
    isolation boundary (the first is identity -> user).
    """
    accounts = user.accounts
    choices = sorted(accounts) + [f"{a} (= {t})" for a, t in sorted(user.aliases.items())]
    valid = ", ".join(choices)
    if not name or not name.strip():
        if user.default_account:
            return accounts[user.default_account]
        if len(accounts) == 1:
            return next(iter(accounts.values()))
        raise ConfigError(f"`profile` is required when more than one account is configured. Valid: {valid}")
    n = norm(name)
    for aname, prof in accounts.items():
        if norm(aname) == n:
            return prof
    for alias, target in user.aliases.items():
        if norm(alias) == n:
            return accounts[target]
    matches = [p for p in accounts.values() if p.email.lower() == n]
    if len(matches) == 1:
        return matches[0]
    raise ConfigError(f"Unknown profile {name!r}. Valid: {valid}")


# ---- v1.00 compatibility helpers (single user) -------------------------------------------------


def load_profiles(directory: Path | None = None) -> dict[str, Profile]:
    """The accounts of a single-user config. Raises if the config has several users."""
    cfg = load_config(directory)
    if len(cfg.users) != 1:
        raise ConfigError("load_profiles() is for single-user configs; use load_config()")
    return next(iter(cfg.users.values())).accounts


def resolve_profile(profiles: dict[str, Profile], name: str | None) -> Profile:
    return resolve_account(User(accounts=profiles), name)
