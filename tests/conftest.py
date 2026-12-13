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

