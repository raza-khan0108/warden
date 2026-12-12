"""GitHub App client. No GitHub network calls in Week 1: real methods are not implemented."""
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

from app.config import get_settings


@dataclass
class InstallationInfo:
    id: int
    account_login: str


class GitHubAppClient(Protocol):
    def get_installation(self, installation_id: int) -> InstallationInfo: ...


class FakeGitHubAppClient:
    def get_installation(self, installation_id: int) -> InstallationInfo:
        return InstallationInfo(id=installation_id, account_login="fake-account")


class HttpGitHubAppClient:
    def get_installation(self, installation_id: int) -> InstallationInfo:
        raise NotImplementedError("Live GitHub App calls are not implemented yet")


def get_github_app_client() -> GitHubAppClient:
    if get_settings().env == "test":
        return FakeGitHubAppClient()
    return HttpGitHubAppClient()


def build_install_url(state: str) -> str | None:
    """Pure URL construction (no network). None if the app slug is not configured."""
    slug = get_settings().github_app_slug
    if not slug:
        return None
    return f"https://github.com/apps/{slug}/installations/new?{urlencode({'state': state})}"
