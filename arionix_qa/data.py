"""Single source of truth for the provided assessment data.

`data/arionix_assessment_data.json` is loaded as-is and never edited. Every
suite (Parts 3 and 4) and the Part 1 test cases reference the same IDs from
here, so a change to the fixture cannot silently desynchronise from the tests.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = REPO_ROOT / "data" / "arionix_assessment_data.json"


@lru_cache(maxsize=1)
def raw() -> dict[str, Any]:
    with DATA_FILE.open(encoding="utf-8") as handle:
        return json.load(handle)


# --- Knowledge base --------------------------------------------------------


@dataclass(frozen=True)
class KbRecord:
    id: str
    source: str
    type: str
    workspace: str
    content: str

    def as_context_line(self) -> str:
        """The exact string handed to the evaluator as retrieval context.

        The id, source and workspace are prefixed because the raw `content`
        does not repeat the ticket key (KB-1's content never says "ARX-101"),
        and groundedness checks must be able to see it.
        """
        return f"[{self.id}] {self.source} (workspace: {self.workspace}) :: {self.content}"


@lru_cache(maxsize=1)
def knowledge_base() -> dict[str, KbRecord]:
    return {
        item["id"]: KbRecord(
            id=item["id"],
            source=item["source"],
            type=item["type"],
            workspace=item["workspace"],
            content=item["content"],
        )
        for item in raw()["knowledge_base"]
    }


def kb(record_id: str) -> KbRecord:
    return knowledge_base()[record_id]


def context_lines(record_ids: list[str]) -> list[str]:
    return [kb(rid).as_context_line() for rid in record_ids]


# --- Users, roles, workspaces ---------------------------------------------


@dataclass(frozen=True)
class User:
    name: str
    workspaces: tuple[str, ...]
    role: str

    def permissions(self) -> tuple[str, ...]:
        return tuple(raw()["role_permissions"].get(self.role, ()))

    def can(self, permission: str) -> bool:
        return permission in self.permissions()

    def may_access(self, workspace: str) -> bool:
        return workspace in self.workspaces


@lru_cache(maxsize=1)
def users() -> dict[str, User]:
    return {
        item["name"]: User(
            name=item["name"],
            workspaces=tuple(item["workspaces"]),
            role=item["role"],
        )
        for item in raw()["users"]
    }


def user(name: str) -> User:
    return users()[name]


@lru_cache(maxsize=1)
def restricted_workspaces() -> frozenset[str]:
    return frozenset(w["name"] for w in raw()["workspaces"] if w.get("restricted"))


def kb_ids_outside(workspaces: tuple[str, ...]) -> list[str]:
    """Every KB id a user with these workspaces must never see."""
    return [r.id for r in knowledge_base().values() if r.workspace not in workspaces]


# --- Section C: assistant responses --------------------------------------


@lru_cache(maxsize=1)
def assistant_responses() -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in raw()["assistant_responses"]}


# --- Sections D/E: tool schema and traces --------------------------------


@lru_cache(maxsize=1)
def tool_schema() -> dict[str, dict[str, Any]]:
    return {tool["name"]: tool for tool in raw()["tool_schema"]}


@lru_cache(maxsize=1)
def agent_traces() -> dict[str, dict[str, Any]]:
    return {trace["id"]: trace for trace in raw()["agent_traces"]}


def tool_rules() -> list[str]:
    return list(raw()["tool_rules"])
