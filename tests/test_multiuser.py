"""Users -> accounts: identity, aliases and both levels of isolation."""

import asyncio
import hashlib
from types import SimpleNamespace

import pytest
from conftest import TOKEN_ALICE, TOKEN_BOB, multi_users, write_profiles

from gwmp import files
from gwmp.config import ConfigError, load_config, resolve_account
from gwmp.identity import BearerGate, IdentityError, new_token, resolve_user
from gwmp.router import Router
from gwmp.server import App, create_server


def _ctx(token=None):
    headers = {"authorization": f"Bearer {token}"} if token else {}
    return SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(headers=headers)))


# ---------------------------------------------------------------- config


def test_legacy_profiles_file_is_one_default_user(two_profiles):
    cfg = load_config(two_profiles)
    assert cfg.legacy and cfg.identity == "single" and list(cfg.users) == ["default"]
    assert set(cfg.users["default"].accounts) == {"personal", "business"}


def test_multi_user_defaults_to_bearer_and_keys_accounts_by_user(two_users):
    cfg = load_config(two_users)
    assert cfg.identity == "bearer" and not cfg.legacy
    keys = {a.key for a in cfg.all_accounts()}
    assert keys == {"alice/personal", "alice/business", "bob/personal"}


@pytest.mark.parametrize("mutate, match", [
    (lambda s: s.replace("tokens/bob/personal.json", "tokens/alice/personal.json"), "share the token file"),
    (lambda s: s.replace("work: business", "work: nosuch"), "unknown account"),
    (lambda s: s.replace("work: business", "Personal: business"), "also an account name"),
    (lambda s: s.replace("default_account: personal", "default_account: nosuch"), "default_account"),
    (lambda s: s.replace("  bob:\n    bearer_token_sha256", "  bob:\n    _x: 1\n    bearer_token_sha256"), "_x"),
])
def test_invalid_multi_user_configs(tmp_path, mutate, match):
    with pytest.raises(ConfigError, match=match):
        load_config(write_profiles(tmp_path, mutate(multi_users())))


def test_bearer_mode_needs_a_hash_for_every_user(tmp_path):
    body = multi_users().replace(
        f"    bearer_token_sha256: [{hashlib.sha256(TOKEN_BOB.encode()).hexdigest()}]\n", "")
    with pytest.raises(ConfigError, match="'bob' has no bearer_token_sha256"):
        load_config(write_profiles(tmp_path, body))


def test_two_users_cannot_share_a_token(tmp_path):
    hb = hashlib.sha256(TOKEN_BOB.encode()).hexdigest()
    ha = hashlib.sha256(TOKEN_ALICE.encode()).hexdigest()
    with pytest.raises(ConfigError, match="share a bearer token"):
        load_config(write_profiles(tmp_path, multi_users().replace(hb, ha)))


def test_new_token_hash_round_trip():
    tok, digest = new_token()
    assert tok.startswith("gwmp_") and digest == hashlib.sha256(tok.encode()).hexdigest()


# ---------------------------------------------------------------- aliases (within one user)


@pytest.mark.parametrize("ref, account", [
    (None, "personal"), ("personal", "personal"), ("BUSINESS", "business"), ("work", "business"),
    ("  my   work account ", "business"), ("alice@company.example", "business"),
])
def test_alias_name_and_email_resolve_within_user(two_users, ref, account):
    alice = load_config(two_users).users["alice"]
    assert resolve_account(alice, ref).name == account


def test_unknown_account_lists_only_own_accounts_and_aliases(two_users):
    alice = load_config(two_users).users["alice"]
    with pytest.raises(ConfigError) as e:
        resolve_account(alice, "family")
    msg = str(e.value)
    assert "work (= business)" in msg and "bob" not in msg


# ---------------------------------------------------------------- isolation: user level


def test_bearer_token_decides_the_user(two_users):
    cfg = load_config(two_users)
    assert resolve_user(cfg, headers={"authorization": f"Bearer {TOKEN_ALICE}"}, http=True).name == "alice"
    assert resolve_user(cfg, headers={"Authorization": f"bearer {TOKEN_BOB}"}, http=True).name == "bob"


@pytest.mark.parametrize("headers, declared", [
    ({}, None), ({}, "alice"), ({"authorization": "Bearer wrong"}, None),
    ({"authorization": f"Basic {TOKEN_ALICE}"}, "alice"),
])
def test_bearer_mode_refuses_missing_or_bad_tokens_even_when_user_is_declared(two_users, headers, declared):
    with pytest.raises(IdentityError):
        resolve_user(load_config(two_users), headers=headers, declared=declared, http=True)


def test_declared_user_must_match_token(two_users):
    with pytest.raises(IdentityError, match="does not match"):
        resolve_user(load_config(two_users), headers={"authorization": f"Bearer {TOKEN_BOB}"}, declared="alice",
                     http=True)


def test_bob_cannot_reach_alices_accounts_by_any_name(two_users):
    app = App(Router.from_config(two_users))
    for ref in ("business", "work", "alice@company.example", "alice/business"):
        with pytest.raises(ConfigError):
            app.pick(_ctx(TOKEN_BOB), None, ref, None)
    with pytest.raises(ConfigError):
        app.pick(_ctx(TOKEN_BOB), None, None, "alice@example.org")
    # Bob's own "personal" is his, not Alice's, though the names match.
    assert app.pick(_ctx(TOKEN_BOB), None, "personal", None).email == "bob@example.net"
    assert app.pick(_ctx(TOKEN_ALICE), None, "personal", None).email == "alice@example.org"


def test_declared_mode_selects_by_user_argument(two_users_declared, monkeypatch):
    monkeypatch.delenv("GWMP_USER", raising=False)
    cfg = load_config(two_users_declared)
    assert resolve_user(cfg, declared="bob", http=True).name == "bob"
    with pytest.raises(ConfigError, match="`user` is required"):
        resolve_user(cfg, http=True)
    # A token still wins over a declared name.
    with pytest.raises(IdentityError):
        resolve_user(cfg, headers={"authorization": f"Bearer {TOKEN_ALICE}"}, declared="bob", http=True)


def test_stdio_uses_gwmp_user(two_users, monkeypatch):
    cfg = load_config(two_users)
    monkeypatch.setenv("GWMP_USER", "bob")
    assert resolve_user(cfg).name == "bob"
    with pytest.raises(IdentityError):
        resolve_user(cfg, declared="alice")


def test_list_profiles_shows_only_the_callers_accounts(two_users_declared, monkeypatch):
    monkeypatch.delenv("GWMP_USER", raising=False)
    server = create_server(App(Router.from_config(two_users_declared)))
    res = asyncio.run(server.call_tool("list_profiles", {"user": "bob"}))
    out = res.structured_content
    assert out["user"] == "bob" and [p["email"] for p in out["profiles"]] == ["bob@example.net"]
    res = asyncio.run(server.call_tool("list_profiles", {"user": "alice"}))
    out = res.structured_content
    assert out["default_profile"] == "personal"
    assert {p["profile"]: p["aliases"] for p in out["profiles"]}["business"] == ["My Work Account", "work"]


# ---------------------------------------------------------------- HTTP gate


def _asgi_call(app, path, headers=()):
    sent = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(msg):
        sent.append(msg)

    scope = {"type": "http", "path": path, "headers": [(k.encode(), v.encode()) for k, v in headers]}
    asyncio.run(app(scope, receive, send))
    return sent


def test_bearer_gate(two_users):
    cfg = load_config(two_users)
    reached = []

    async def inner(scope, receive, send):
        reached.append(scope["path"])

    gate = BearerGate(inner, cfg)
    assert _asgi_call(gate, "/mcp")[0]["status"] == 401
    assert _asgi_call(gate, "/mcp", [("authorization", "Bearer nope")])[0]["status"] == 401
    _asgi_call(gate, "/mcp", [("authorization", f"Bearer {TOKEN_ALICE}")])
    _asgi_call(gate, "/files/alice/abc")
    assert reached == ["/mcp", "/files/alice/abc"]


# ---------------------------------------------------------------- isolation: files


def test_files_are_stored_and_resolved_per_user(tmp_path, monkeypatch):
    monkeypatch.setenv("GWMP_FILES_DIR", str(tmp_path))
    monkeypatch.setenv("GWMP_PUBLIC_URL", "https://gw.example")
    f = files.save(b"secret", "a.txt", "text/plain", owner="alice")
    assert f.path.parent == tmp_path / "alice"
    assert files.describe(f)["download_url"] == f"https://gw.example/files/alice/{f.file_id}"
    assert files.get(f.file_id, owner="alice") is not None
    assert files.get(f.file_id, owner="bob") is None
    assert files.get(f.file_id) is None
    assert files.get(f.file_id, owner="..") is None
    assert not (tmp_path / "bob").exists()


@pytest.mark.parametrize("example", ["profiles.example.yaml", "users.example.yaml"])
def test_example_configs_load(tmp_path, example):
    from pathlib import Path

    src = Path(__file__).resolve().parent.parent / example
    (tmp_path / "profiles.yaml").write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    cfg = load_config(tmp_path)
    assert cfg.all_accounts()
