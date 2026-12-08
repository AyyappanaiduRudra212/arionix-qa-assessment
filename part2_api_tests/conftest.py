"""Shared fixtures for the GitHub API suite.

The unauthenticated rate limit is 60 requests per hour, so every endpoint is
called **once per session** and the response object is shared by all the tests
that assert on it. The whole suite therefore costs 4 API requests, not 14.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import RATE_LIMIT_HEADERS, SETTINGS  # noqa: E402


def _rate_limited(response: requests.Response) -> bool:
    """True when GitHub rejected the call because the quota is exhausted."""
    if response.status_code not in (403, 429):
        return False
    remaining = response.headers.get("x-ratelimit-remaining")
    if remaining == "0":
        return True
    return "rate limit" in response.text.lower()


@pytest.fixture(scope="session")
def http() -> requests.Session:
    session = requests.Session()
    session.headers.update(SETTINGS.request_headers())
    yield session
    session.close()


@pytest.fixture(scope="session")
def get(http: requests.Session):
    """Perform one GET and hand back the response, skipping on rate-limit."""

    def _get(path: str, params: dict | None = None) -> requests.Response:
        url = f"{SETTINGS.base_url}{path}"
        response = http.get(url, params=params, timeout=SETTINGS.request_timeout)
        if _rate_limited(response):
            reset = response.headers.get("x-ratelimit-reset", "unknown")
            pytest.skip(
                f"GitHub rate limit exhausted for {SETTINGS.auth_mode()} access "
                f"(resets at epoch {reset}). Set GITHUB_TOKEN to raise the limit."
            )
        return response

    return _get


# --- One response per endpoint, reused across tests -------------------------


@pytest.fixture(scope="session")
def repo_response(get) -> requests.Response:
    return get(SETTINGS.repo_path)


@pytest.fixture(scope="session")
def repo_body(repo_response) -> dict:
    assert repo_response.status_code == 200, "repo endpoint must be reachable"
    return repo_response.json()


@pytest.fixture(scope="session")
def closed_pulls_response(get) -> requests.Response:
    return get(
        f"{SETTINGS.repo_path}/pulls",
        params={"state": "closed", "per_page": SETTINGS.pulls_per_page},
    )


@pytest.fixture(scope="session")
def closed_pulls(closed_pulls_response) -> list:
    assert closed_pulls_response.status_code == 200, "pulls endpoint must be reachable"
    return closed_pulls_response.json()


@pytest.fixture(scope="session")
def commits_response(get) -> requests.Response:
    return get(
        f"{SETTINGS.repo_path}/commits",
        params={"per_page": SETTINGS.commits_per_page},
    )


@pytest.fixture(scope="session")
def commits(commits_response) -> list:
    assert commits_response.status_code == 200, "commits endpoint must be reachable"
    return commits_response.json()


@pytest.fixture(scope="session")
def missing_repo_response(http: requests.Session) -> requests.Response:
    """Deliberately not using `get`: a 404 must not be mistaken for a skip."""
    url = f"{SETTINGS.base_url}{SETTINGS.missing_repo_path}"
    return http.get(url, timeout=SETTINGS.request_timeout)


@pytest.fixture(scope="session")
def all_responses(
    repo_response,
    closed_pulls_response,
    commits_response,
    missing_repo_response,
) -> dict[str, requests.Response]:
    """Every response collected, for the cross-cutting header/latency checks."""
    return {
        "GET /repos/{owner}/{repo}": repo_response,
        "GET /repos/{owner}/{repo}/pulls?state=closed&per_page=5": closed_pulls_response,
        "GET /repos/{owner}/{repo}/commits?per_page=3": commits_response,
        "GET /repos/{owner}/{missing-repo}": missing_repo_response,
    }


def pytest_report_header(config) -> list[str]:
    return [
        f"GitHub API base URL: {SETTINGS.base_url}",
        f"Auth mode: {SETTINGS.auth_mode()}",
        f"Repo under test: {SETTINGS.owner}/{SETTINGS.repo}",
        f"Response-time SLA: {SETTINGS.max_response_seconds}s",
        f"Rate-limit headers asserted: {', '.join(RATE_LIMIT_HEADERS)}",
    ]
