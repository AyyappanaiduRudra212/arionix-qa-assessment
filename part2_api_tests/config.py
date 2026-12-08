"""Configuration for the Part 2 GitHub REST API suite.

Everything that could differ between machines or environments lives here and is
read from the environment. No token is hard-coded; GITHUB_TOKEN is optional and
only raises the rate limit (60 req/hour unauthenticated -> 5000 authenticated).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

try:  # optional convenience: load a local .env if python-dotenv is installed
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover - dotenv is a convenience, not a need
    pass


def _as_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


@dataclass(frozen=True)
class Settings:
    base_url: str = os.getenv("GITHUB_API_BASE_URL", "https://api.github.com").rstrip("/")
    token: str | None = os.getenv("GITHUB_TOKEN") or None

    # Repository under test. Overridable so the suite can be pointed at a fork.
    owner: str = os.getenv("GITHUB_TEST_OWNER", "apache")
    repo: str = os.getenv("GITHUB_TEST_REPO", "gora")
    missing_repo: str = os.getenv("GITHUB_MISSING_REPO", "this-repo-does-not-exist-xyz")

    # Brief: "response time is under 3 seconds".
    max_response_seconds: float = _as_float("MAX_RESPONSE_SECONDS", 3.0)
    # Transport timeout is deliberately larger than the SLA so a slow response
    # fails the assertion (a real finding) instead of raising a timeout error.
    request_timeout: float = _as_float("REQUEST_TIMEOUT_SECONDS", 15.0)

    pulls_per_page: int = int(os.getenv("PULLS_PER_PAGE", "5"))
    commits_per_page: int = int(os.getenv("COMMITS_PER_PAGE", "3"))

    headers: dict = field(default_factory=dict)

    @property
    def repo_path(self) -> str:
        return f"/repos/{self.owner}/{self.repo}"

    @property
    def missing_repo_path(self) -> str:
        return f"/repos/{self.owner}/{self.missing_repo}"

    def request_headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "arionix-qa-assessment",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def auth_mode(self) -> str:
        return "authenticated" if self.token else "unauthenticated (60 req/hour)"


SETTINGS = Settings()

# Rate-limit headers the API is expected to return on every call.
RATE_LIMIT_HEADERS = (
    "x-ratelimit-limit",
    "x-ratelimit-remaining",
    "x-ratelimit-reset",
    "x-ratelimit-used",
)
