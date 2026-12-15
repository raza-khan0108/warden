"""B4c: the fake writer/token path can never be reached in a production-like configuration."""
import pytest

from app import safety
from app.config import Settings
from app.mcp import github_tools, token_mint
from app.services import github_app

TEST_DB = "postgresql+psycopg://u:p@h:5432/warden_test"
DEV_DB = "postgresql+psycopg://u:p@h:5432/warden"


def S(**kw):
    kw.setdefault("database_url", TEST_DB)
    kw.setdefault("WARDEN_ALLOW_FAKE_WRITES", "")  # do not inherit the suite's env flag
    return Settings(_env_file=None, **kw)


def test_allowed_in_test_setup():
    safety.assert_boot_safe(S(env="test", WARDEN_ALLOW_FAKE_WRITES="1"))
    assert safety.fakes_allowed(S(env="test", WARDEN_ALLOW_FAKE_WRITES="1"))


def test_current_test_process_is_allowed():
    safety.assert_boot_safe()
    assert safety.fakes_allowed()


@pytest.mark.parametrize("kw", [
    dict(env="development", WARDEN_ALLOW_FAKE_WRITES="1"),
    dict(env="production", WARDEN_ALLOW_FAKE_WRITES="1"),
    dict(env="test"),
    dict(env="test", WARDEN_ALLOW_FAKE_WRITES="0"),
    dict(env="test", WARDEN_ALLOW_FAKE_WRITES="1", database_url=DEV_DB),
])
def test_refuses_to_boot(kw):
    with pytest.raises(RuntimeError, match="Refusing to boot"):
        safety.assert_boot_safe(S(**kw))


@pytest.mark.parametrize("kw", [
    dict(env="development"),
    dict(env="production"),
    dict(env="test"),
    dict(env="test", WARDEN_ALLOW_FAKE_WRITES="1", database_url=DEV_DB),
    dict(env="development", WARDEN_ALLOW_FAKE_WRITES="1"),
])
def test_fakes_not_allowed(kw):
    assert not safety.fakes_allowed(S(**kw))


def test_every_fake_factory_uses_the_predicate(monkeypatch):
    monkeypatch.setattr(safety, "fakes_allowed", lambda *a: False)
    monkeypatch.setattr(github_tools, "fakes_allowed", lambda *a: False)
    monkeypatch.setattr(token_mint, "fakes_allowed", lambda *a: False)
    monkeypatch.setattr(github_app, "fakes_allowed", lambda *a: False)
    assert isinstance(github_tools.get_github_writer(), github_tools.HttpGitHubWriter)
    assert isinstance(github_app.get_github_client(1), github_app.HttpGitHubClient)
    assert isinstance(github_app.get_github_app_client(), github_app.HttpGitHubAppClient)
    # no private key configured -> the real path is taken and errors; the fake token is never used
    with pytest.raises(github_app.GitHubError):
        token_mint.mint_installation_token(1, "a/b", {})
