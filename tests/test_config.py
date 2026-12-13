import pytest

from gwmp.config import ConfigError, load_profiles, resolve_profile
from gwmp.router import Router


def test_one_profile_is_optional(one_profile):
    profiles = load_profiles(one_profile)
    assert resolve_profile(profiles, None).name == "personal"
    assert resolve_profile(profiles, "personal").email == "me@example.org"


def test_many_profiles_require_a_name(two_profiles):
    profiles = load_profiles(two_profiles)
    assert resolve_profile(profiles, "business").email == "me@company.example"
    with pytest.raises(ConfigError, match="required.*business, personal"):
        resolve_profile(profiles, None)


def test_unknown_profile_lists_valid_names(two_profiles):
    with pytest.raises(ConfigError, match=r"Unknown profile 'family'.*business, personal"):
        resolve_profile(load_profiles(two_profiles), "family")


def test_missing_config_file(tmp_path):
    with pytest.raises(ConfigError, match="No profiles file"):
        load_profiles(tmp_path)


def test_paths_resolve_against_config_dir_and_scopes_expand(two_profiles):
    p = load_profiles(two_profiles)
    assert p["personal"].auth.token == two_profiles.resolve() / "tokens/personal.json"
    assert p["business"].auth.key == two_profiles.resolve() / "sa.json"
    assert p["personal"].scopes == ["https://www.googleapis.com/auth/gmail.send", "https://mail.google.com/"]
    assert p["business"].defaults.rtl_auto is False


def test_unknown_keys_are_rejected(tmp_path):
    (tmp_path / "profiles.yaml").write_text(
        "profiles:\n  x:\n    email: a@b.c\n    auth: {type: oauth, client_secret: c, token: t}\n"
        "    scopes: [gmail.send]\n    typo_field: 1\n"
    )
    with pytest.raises(ConfigError, match="typo_field"):
        load_profiles(tmp_path)


def test_missing_token_is_a_clear_auth_error(one_profile):
    from gwmp.router import AuthError

    r = Router.from_config(one_profile)
    with pytest.raises(AuthError, match="gwmp auth personal"):
        r.credentials(r.profile(None))


def test_service_account_is_stubbed(two_profiles):
    r = Router.from_config(two_profiles)
    with pytest.raises(NotImplementedError, match="phase 4"):
        r.credentials(r.profile("business"))
