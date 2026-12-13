import textwrap
from pathlib import Path

import pytest


def write_profiles(d: Path, body: str) -> Path:
    (d / "profiles.yaml").write_text(textwrap.dedent(body), encoding="utf-8")
    return d


ONE = """
profiles:
  personal:
    email: me@example.org
    auth: {type: oauth, client_secret: cs.json, token: tokens/personal.json}
    scopes: [gmail.send, mail.google.com]
"""

TWO = ONE + """
  business:
    email: me@company.example
    auth: {type: service_account, key: sa.json, subject: me@company.example}
    scopes: [gmail.send]
    defaults: {rtl_auto: false}
"""


@pytest.fixture
def one_profile(tmp_path):
    return write_profiles(tmp_path, ONE)


@pytest.fixture
def two_profiles(tmp_path):
    return write_profiles(tmp_path, TWO)



# Two users with overlapping account names, aliases and per-user tokens. The tokens are test values.
TOKEN_ALICE = "gwmp_test_alice_token"
TOKEN_BOB = "gwmp_test_bob_token"


def multi_users(identity: str = "bearer") -> str:
    import hashlib

    ha = hashlib.sha256(TOKEN_ALICE.encode()).hexdigest()
    hb = hashlib.sha256(TOKEN_BOB.encode()).hexdigest()
    return f"""
identity: {identity}
users:
  alice:
    bearer_token_sha256: [{ha}]
    default_account: personal
    aliases: {{work: business, "My Work Account": business}}
    accounts:
      personal:
        email: alice@example.org
        auth: {{type: oauth, client_secret: cs.json, token: tokens/alice/personal.json}}
        scopes: [gmail.modify]
      business:
        email: alice@company.example
        auth: {{type: oauth, client_secret: cs.json, token: tokens/alice/business.json}}
        scopes: [gmail.modify, gmail.settings.basic]
  bob:
    bearer_token_sha256: [{hb}]
    accounts:
      personal:
        email: bob@example.net
        auth: {{type: oauth, client_secret: cs.json, token: tokens/bob/personal.json}}
        scopes: [gmail.modify]
"""


@pytest.fixture
def two_users(tmp_path):
    return write_profiles(tmp_path, multi_users())


@pytest.fixture
def two_users_declared(tmp_path):
    return write_profiles(tmp_path, multi_users("declared"))
