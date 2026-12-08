"""Part 2 - API automation against the public GitHub REST API.

Run with:  pytest part2_api_tests -v

Coverage (14 tests, 4 HTTP requests):
  GET /repos/apache/gora                              status, fields, types, values
  GET /repos/apache/gora/pulls?state=closed&per_page=5 per_page, item schema, Link header
  GET /repos/apache/gora/commits?per_page=3            count, per-commit fields
  GET /repos/apache/this-repo-does-not-exist-xyz       404 + error body
  cross-cutting                                        rate-limit headers, <3s latency
"""

from __future__ import annotations

import re
from datetime import datetime

import pytest
from jsonschema import Draft202012Validator

from config import RATE_LIMIT_HEADERS, SETTINGS

pytestmark = pytest.mark.api


# --------------------------------------------------------------------------
# JSON schemas (field presence + types in one place)
# --------------------------------------------------------------------------

REPO_SCHEMA = {
    "type": "object",
    "required": ["name", "full_name", "default_branch", "private"],
    "properties": {
        "id": {"type": "integer"},
        "name": {"type": "string", "minLength": 1},
        "full_name": {"type": "string", "pattern": r"^[^/]+/[^/]+$"},
        "default_branch": {"type": "string", "minLength": 1},
        "private": {"type": "boolean"},
        "owner": {"type": "object", "required": ["login"]},
    },
}

PULL_SCHEMA = {
    "type": "object",
    "required": ["number", "state", "title", "html_url", "created_at", "user"],
    "properties": {
        "number": {"type": "integer", "minimum": 1},
        "state": {"type": "string", "enum": ["closed"]},
        "title": {"type": "string"},
        "html_url": {"type": "string", "pattern": r"^https://github\.com/"},
        "created_at": {"type": "string"},
        "user": {"type": "object", "required": ["login"]},
        "head": {"type": "object", "required": ["sha"]},
        "base": {"type": "object", "required": ["sha"]},
    },
}

COMMIT_SCHEMA = {
    "type": "object",
    "required": ["sha", "commit", "html_url", "url"],
    "properties": {
        "sha": {"type": "string", "pattern": r"^[0-9a-f]{40}$"},
        "html_url": {"type": "string", "pattern": r"^https://github\.com/"},
        "commit": {
            "type": "object",
            "required": ["author", "message", "committer"],
            "properties": {
                "message": {"type": "string"},
                "author": {
                    "type": "object",
                    "required": ["name", "date"],
                    "properties": {
                        "name": {"type": "string", "minLength": 1},
                        "date": {"type": "string"},
                    },
                },
            },
        },
    },
}

ERROR_SCHEMA = {
    "type": "object",
    "required": ["message"],
    "properties": {
        "message": {"type": "string", "minLength": 1},
        "documentation_url": {"type": "string"},
        "status": {"type": "string"},
    },
}


def assert_valid(instance, schema, label: str) -> None:
    """Report *every* schema violation at once, not just the first."""
    errors = sorted(
        Draft202012Validator(schema).iter_errors(instance), key=lambda e: list(e.path)
    )
    if errors:
        detail = "\n".join(
            f"  - {'.'.join(str(p) for p in e.path) or '<root>'}: {e.message}" for e in errors
        )
        pytest.fail(f"{label} does not match its schema:\n{detail}")


def assert_iso8601(value: str, label: str) -> None:
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        pytest.fail(f"{label} is not an ISO-8601 timestamp: {value!r}")


# --------------------------------------------------------------------------
# GET /repos/{owner}/{repo}
# --------------------------------------------------------------------------


def test_repo_returns_200_and_json(repo_response):
    """TC-API-01: the repository endpoint answers 200 with a JSON object."""
    assert repo_response.status_code == 200, (
        f"expected 200 for {SETTINGS.repo_path}, got {repo_response.status_code}: "
        f"{repo_response.text[:200]}"
    )
    assert "application/json" in repo_response.headers.get("content-type", "")
    assert isinstance(repo_response.json(), dict)


def test_repo_required_fields_and_types(repo_body):
    """TC-API-02: name, full_name, default_branch, private are present and typed."""
    for field in ("name", "full_name", "default_branch", "private"):
        assert field in repo_body, f"required field {field!r} missing from the response"

    assert_valid(repo_body, REPO_SCHEMA, "repository payload")

    # Spelled out explicitly as well as via schema, because the brief names them.
    assert isinstance(repo_body["name"], str)
    assert isinstance(repo_body["full_name"], str)
    assert isinstance(repo_body["default_branch"], str)
    assert isinstance(repo_body["private"], bool)


def test_repo_field_values_identify_the_requested_repo(repo_body):
    """TC-API-03: the payload describes the repo that was asked for, and it is public."""
    assert repo_body["name"] == SETTINGS.repo
    assert repo_body["full_name"] == f"{SETTINGS.owner}/{SETTINGS.repo}"
    assert repo_body["private"] is False, "a public repo must report private=False"
    assert repo_body["default_branch"].strip(), "default_branch must not be blank"
    assert repo_body.get("owner", {}).get("login", "").lower() == SETTINGS.owner.lower()


# --------------------------------------------------------------------------
# GET /repos/{owner}/{repo}/pulls?state=closed&per_page=5
# --------------------------------------------------------------------------


def test_closed_pulls_respects_per_page(closed_pulls_response, closed_pulls):
    """TC-API-04: per_page=5 caps the page at five items."""
    assert closed_pulls_response.status_code == 200
    assert isinstance(closed_pulls, list), "the pulls endpoint must return an array"
    assert len(closed_pulls) <= SETTINGS.pulls_per_page, (
        f"per_page={SETTINGS.pulls_per_page} not respected: got {len(closed_pulls)} items"
    )
    assert closed_pulls, "expected at least one closed pull request in this repository"


def test_closed_pulls_item_schema(closed_pulls):
    """TC-API-05: every item matches the pull-request schema and state=closed."""
    for index, pull in enumerate(closed_pulls):
        assert_valid(pull, PULL_SCHEMA, f"pull[{index}] (number={pull.get('number')})")
        assert pull["state"] == "closed", (
            f"state=closed was requested but pull #{pull['number']} is {pull['state']!r}"
        )
        assert_iso8601(pull["created_at"], f"pull[{index}].created_at")


def test_closed_pulls_link_pagination_header(closed_pulls_response):
    """TC-API-06: the Link header advertises next/last pages in RFC-5988 form."""
    link = closed_pulls_response.headers.get("Link")
    assert link, (
        "Link pagination header missing. Headers present: "
        f"{sorted(closed_pulls_response.headers.keys())}"
    )
    rels = set(re.findall(r'rel="([^"]+)"', link))
    assert {"next", "last"} & rels, f"Link header has no next/last relation: {link!r}"

    next_url = next(
        (
            segment.split(";")[0].strip(" <>")
            for segment in link.split(",")
            if 'rel="next"' in segment
        ),
        None,
    )
    if next_url:
        assert f"per_page={SETTINGS.pulls_per_page}" in next_url, (
            f"the next-page link drops per_page: {next_url}"
        )
        assert "page=2" in next_url, f"the next-page link should point at page 2: {next_url}"


# --------------------------------------------------------------------------
# GET /repos/{owner}/{repo}/commits?per_page=3
# --------------------------------------------------------------------------


def test_commits_count_matches_per_page(commits_response, commits):
    """TC-API-07: per_page=3 returns exactly three commits for an active repo."""
    assert commits_response.status_code == 200
    assert isinstance(commits, list)
    assert len(commits) == SETTINGS.commits_per_page, (
        f"expected {SETTINGS.commits_per_page} commits, got {len(commits)}"
    )


def test_commits_required_fields_per_commit(commits):
    """TC-API-08: each commit carries sha, message, author name and author date."""
    for index, commit in enumerate(commits):
        assert_valid(commit, COMMIT_SCHEMA, f"commit[{index}] (sha={commit.get('sha')})")
        author = commit["commit"]["author"]
        assert author["name"].strip(), f"commit[{index}] has a blank author name"
        assert_iso8601(author["date"], f"commit[{index}].commit.author.date")

    shas = [commit["sha"] for commit in commits]
    assert len(set(shas)) == len(shas), f"the page repeats a commit sha: {shas}"


# --------------------------------------------------------------------------
# GET /repos/{owner}/{missing-repo}
# --------------------------------------------------------------------------


def test_missing_repo_returns_404(missing_repo_response):
    """TC-API-09: an unknown repository is a 404, not a 200 or a 5xx."""
    assert missing_repo_response.status_code == 404, (
        f"expected 404 for {SETTINGS.missing_repo_path}, "
        f"got {missing_repo_response.status_code}"
    )


def test_missing_repo_error_body(missing_repo_response):
    """TC-API-10: the 404 body is a documented error object, with no repo data."""
    assert "application/json" in missing_repo_response.headers.get("content-type", "")
    body = missing_repo_response.json()
    assert_valid(body, ERROR_SCHEMA, "404 error payload")
    assert body["message"] == "Not Found", f"unexpected error message: {body['message']!r}"
    assert "documentation_url" in body, "the error body should link to the docs"
    for leaked in ("full_name", "default_branch", "private", "owner"):
        assert leaked not in body, f"the error body leaks repository field {leaked!r}"


# --------------------------------------------------------------------------
# Cross-cutting: rate-limit headers and response time
# --------------------------------------------------------------------------


@pytest.mark.parametrize("header", RATE_LIMIT_HEADERS)
def test_rate_limit_headers_present(all_responses, header):
    """TC-API-11: every response exposes the rate-limit budget headers."""
    missing = [name for name, response in all_responses.items() if header not in response.headers]
    assert not missing, f"{header!r} missing from: {missing}"


def test_rate_limit_values_are_coherent(repo_response):
    """TC-API-12: limit/remaining/used are integers that add up."""
    headers = repo_response.headers
    limit = int(headers["x-ratelimit-limit"])
    remaining = int(headers["x-ratelimit-remaining"])
    used = int(headers["x-ratelimit-used"])
    assert limit > 0
    assert 0 <= remaining <= limit
    assert used + remaining == limit, (
        f"used({used}) + remaining({remaining}) != limit({limit})"
    )
    assert int(headers["x-ratelimit-reset"]) > 0


def test_all_responses_under_latency_sla(all_responses):
    """TC-API-13: no endpoint takes 3 seconds or more."""
    slow = {
        name: round(response.elapsed.total_seconds(), 3)
        for name, response in all_responses.items()
        if response.elapsed.total_seconds() >= SETTINGS.max_response_seconds
    }
    assert not slow, (
        f"endpoints slower than the {SETTINGS.max_response_seconds}s SLA: {slow}"
    )


def test_no_credentials_echoed_in_responses(all_responses):
    """TC-API-14: a configured token is never reflected back in a response body."""
    if not SETTINGS.token:
        pytest.skip("no GITHUB_TOKEN configured, nothing to leak")
    for name, response in all_responses.items():
        assert SETTINGS.token not in response.text, f"{name} echoed the bearer token"
