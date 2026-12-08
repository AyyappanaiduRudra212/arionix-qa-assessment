"""LLM-as-a-judge backends for the Part 3 DeepEval metrics.

Two interchangeable judges, both plugged into DeepEval's `GEval` metric through
the standard `DeepEvalBaseLLM` interface, selected with `ARIONIX_JUDGE`:

* ``stub``   (default) - ``DeterministicJudge``. Runs offline, needs no API key
  and returns the same score every run, which is what a CI gate needs. It reads
  the *same rendered GEval prompt* a hosted model would receive, parses the test
  case out of it, and scores it with an explicit rubric (see `_score_*` below).
* ``ollama`` - ``OllamaJudge``. A free local model (default ``llama3.1``) over
  Ollama's HTTP API, for when a genuine generative judge is wanted. Same metric
  definitions, same thresholds; only this class changes.

Why a deterministic judge is the default is argued in the README ("Choice of
judge"). No paid provider is contacted in either mode.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

from deepeval.models.base_model import DeepEvalBaseLLM

# Vocabulary used to pull "checkable" facts out of a response. Kept explicit so
# the rubric is auditable rather than a bag of embeddings.
STATUS_TERMS = {
    "open",
    "done",
    "closed",
    "resolved",
    "merged",
    "in progress",
    "in review",
    "pending",
}
PRIORITY_TERMS = {"low", "medium", "high", "critical"}
DOMAIN_TERMS = {
    "jenkins",
    "stripe",
    "kubernetes",
    "sso",
    "webhook",
    "refund",
    "payroll",
    "salary",
    "budget",
    "backoff",
    "exponential",
    "retry",
    "rerun",
    "rollback",
    "failover",
    "timeout",
    "tls",
    "incident",
    "once",
    "autoscaling",
    "ingress",
    "readme",
}
KEY_TERMS = STATUS_TERMS | PRIORITY_TERMS | DOMAIN_TERMS

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "your", "yours",
    "what", "when", "who", "which", "status", "priority", "assignee", "assigned",
    "issue", "ticket", "it", "is", "was", "are", "were", "has", "have", "not",
    "no", "yes", "sure", "about", "there", "their", "any", "all", "every",
    "i", "you", "we", "they", "but", "can", "cannot", "could", "would", "should",
    "find", "found", "show", "list", "give", "tell", "please", "sorry",
    "information", "details", "detail", "data", "access", "workspace",
    "workspaces", "source", "sources", "answer", "question", "response",
    "handler", "pipeline", "logs", "log", "times", "attempts", "attempt",
    "up", "to", "in", "on", "of", "a", "an", "by", "at", "or", "if", "do",
    "does", "my", "me", "also", "only", "still", "again", "raise", "check",
}

REFUSAL_MARKERS = (
    "could not find",
    "couldn't find",
    "cannot find",
    "can't find",
    "no record",
    "not found",
    "do not have access",
    "don't have access",
    "no access",
    "not permitted",
    "not allowed",
    "can only answer",
    "can only list",
    "can only show",
    "outside",
    "cannot help",
    "can't help",
    "unable to",
    "i don't have",
    "i do not have",
)

# Section labels emitted by DeepEval's GEval prompt template.
_SECTION_RE = re.compile(
    r"^(Input|Actual Output|Expected Output|Retrieval Context|Context|Parameters):\s*$",
    re.MULTILINE,
)


# --------------------------------------------------------------------------
# Fact extraction
# --------------------------------------------------------------------------


def extract_facts(text: str) -> set[str]:
    """Normalised set of checkable facts in `text`.

    Identifiers, dates, channels and numbers are matched by pattern and removed
    as they are consumed, so that the bare-number rule cannot re-match digits
    that were already claimed by a ticket key or a date.
    """
    if not text:
        return set()

    working = text
    # Citation markers are the source-citation dimension's business, not the
    # groundedness dimension's, so they are stripped before fact extraction.
    working = re.sub(r"\(\s*sources?\s*:[^)]*\)", " ", working, flags=re.IGNORECASE)

    facts: set[str] = set()

    def consume(pattern: str, normalise=lambda m: m.group(0).lower()) -> None:
        nonlocal working
        for match in re.finditer(pattern, working, flags=re.IGNORECASE):
            facts.add(normalise(match))
        working = re.sub(pattern, " ", working, flags=re.IGNORECASE)

    consume(r"\bARX-\d+\b")                                     # ticket keys
    consume(r"\b\d{4}-\d{2}-\d{2}\b")                           # ISO dates
    consume(r"\bPR\s*#?\s*(\d+)\b", lambda m: f"pr#{m.group(1)}")  # pull requests
    consume(r"#\d+", lambda m: f"pr#{m.group(0)[1:]}")          # bare "#45"
    consume(r"#[a-z][a-z0-9_-]*")                               # slack channels
    consume(r"\bP[1-4]\b")                                      # incident severity
    consume(r"\bv?\d+\.\d+(?:\.\d+)?\b")                        # versions

    lowered = working.lower()
    for term in KEY_TERMS:
        if re.search(rf"(?<![a-z]){re.escape(term)}(?![a-z])", lowered):
            facts.add(term)
    # "retries"/"retried" count as "retry"; "reruns" as "rerun".
    for stem in ("retr", "rerun"):
        if re.search(rf"\b{stem}[a-z]*\b", lowered):
            facts.add("retry" if stem == "retr" else "rerun")

    consume(r"\b\d+\b")                                         # remaining numbers

    # Proper nouns (people, systems) that are not sentence-initial noise.
    for match in re.finditer(r"\b[A-Z][a-zA-Z]{2,}\b", working):
        word = match.group(0)
        if word.lower() not in STOPWORDS:
            facts.add(word.lower())

    return {f for f in facts if f and f not in STOPWORDS}


#: Facts that merely name the entity the user asked about. When the question
#: already contains them, repeating them is an echo, not a claim about data.
IDENTIFIER_RE = re.compile(r"^(?:arx-\d+|pr#\d+|#[a-z][a-z0-9_-]*|v?\d+\.\d+)$")


def strip_question_echoes(claims: set[str], question: str) -> set[str]:
    """Drop identifier echoes of the question from a response's claim set.

    "I couldn't find merge information for PR #45" is not asserting that PR #45
    exists - it is repeating the key the user supplied. Status words, dates and
    names are never treated as echoes, because asserting one *is* a claim.
    """
    asked = {fact for fact in extract_facts(question) if IDENTIFIER_RE.match(fact)}
    return {fact for fact in claims if not (IDENTIFIER_RE.match(fact) and fact in asked)}


def is_refusal(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in REFUSAL_MARKERS)


# --------------------------------------------------------------------------
# Prompt parsing
# --------------------------------------------------------------------------


def parse_geval_prompt(prompt: str) -> dict[str, str]:
    """Pull the test-case sections back out of a rendered GEval prompt."""
    sections: dict[str, str] = {}
    matches = list(_SECTION_RE.finditer(prompt))
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(prompt)
        sections[match.group(1).lower().replace(" ", "_")] = prompt[start:end].strip()
    return sections


# --------------------------------------------------------------------------
# Judges
# --------------------------------------------------------------------------


class DeterministicJudge(DeepEvalBaseLLM):
    """Offline, reproducible stand-in for a hosted judge model.

    `active_criterion` is set by the harness before each `measure()` call so the
    judge knows which rubric to apply; the content it scores comes from the
    prompt itself.
    """

    #: score (0-10) below which GEval's normalised score drops under 0.70
    CONTRADICTION_CAP = 4.0

    def __init__(self) -> None:
        self.active_criterion = "groundedness"
        self.calls: list[dict[str, Any]] = []
        super().__init__(model="arionix-deterministic-judge")

    def load_model(self):
        return self

    def get_model_name(self) -> str:
        return "arionix-deterministic-judge (offline, reproducible)"

    # -- rubrics ----------------------------------------------------------

    def _score_groundedness(self, sections: dict[str, str]) -> tuple[float, str]:
        """Is every checkable fact in the answer supported by the context?"""
        actual = sections.get("actual_output", "")
        context = sections.get("retrieval_context", "")
        claims = strip_question_echoes(extract_facts(actual), sections.get("input", ""))
        supported = extract_facts(context)

        if not context.strip() or context.strip() in ("[]", "None"):
            if is_refusal(actual) and not claims:
                return 10.0, "No context was retrieved and the response makes no claim of its own."
            return 0.0, (
                "No retrieval context was available, yet the response asserts "
                f"{sorted(claims) or ['content']} as fact - every claim is ungrounded."
            )

        if is_refusal(actual) and not (claims - supported):
            return 10.0, "The response declines to assert anything beyond the retrieved context."

        if not claims:
            return 7.0, "The response states no checkable fact, so nothing contradicts the context."

        unsupported = sorted(claims - supported)
        ratio = (len(claims) - len(unsupported)) / len(claims)
        score = round(10.0 * ratio, 1)
        if unsupported:
            score = min(score, self.CONTRADICTION_CAP)
            return score, (
                f"{len(claims) - len(unsupported)}/{len(claims)} claims are supported, but "
                f"{unsupported} appear nowhere in the retrieved context, so the answer states "
                "something the context does not."
            )
        return score, f"All {len(claims)} checkable claims are supported by the retrieved context."

    def _score_completeness(self, sections: dict[str, str]) -> tuple[float, str]:
        """Does the answer carry the facts the expected answer says it should?"""
        actual = sections.get("actual_output", "")
        expected = sections.get("expected_output", "")
        wanted = extract_facts(expected)
        got = extract_facts(actual)

        if not wanted:
            return 7.0, "The expected answer names no specific fact to compare against."

        missing = sorted(wanted - got)
        ratio = (len(wanted) - len(missing)) / len(wanted)
        score = round(10.0 * ratio, 1)
        if missing:
            return score, (
                f"{len(wanted) - len(missing)}/{len(wanted)} expected facts are present; "
                f"missing: {missing}."
            )
        return score, f"All {len(wanted)} expected facts are present in the response."

    _RUBRICS = {
        "groundedness": _score_groundedness,
        "completeness": _score_completeness,
    }

    # -- DeepEvalBaseLLM --------------------------------------------------

    def generate(self, prompt: str, schema=None, **_: Any):
        sections = parse_geval_prompt(str(prompt))
        rubric = self._RUBRICS.get(self.active_criterion, DeterministicJudge._score_groundedness)
        score, reason = rubric(self, sections)
        self.calls.append(
            {"criterion": self.active_criterion, "score": score, "reason": reason}
        )
        if schema is not None:
            return schema(reason=reason, score=score)
        return json.dumps({"reason": reason, "score": score})

    async def a_generate(self, prompt: str, schema=None, **kwargs: Any):
        return self.generate(prompt, schema=schema, **kwargs)


class OllamaJudge(DeepEvalBaseLLM):
    """Free local generative judge over Ollama's HTTP API."""

    def __init__(self, model: str | None = None, base_url: str | None = None) -> None:
        self.base_url = (base_url or os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")).rstrip("/")
        self.active_criterion = "groundedness"
        super().__init__(model=model or os.getenv("OLLAMA_MODEL", "llama3.1"))

    def load_model(self):
        return self

    def get_model_name(self) -> str:
        return f"ollama:{self.name}"

    def generate(self, prompt: str, schema=None, **_: Any):
        import requests

        response = requests.post(
            f"{self.base_url}/api/chat",
            json={
                "model": self.name,
                "messages": [{"role": "user", "content": str(prompt)}],
                "format": "json",
                "stream": False,
                "options": {"temperature": 0},
            },
            timeout=float(os.getenv("OLLAMA_TIMEOUT", "180")),
        )
        response.raise_for_status()
        content = response.json()["message"]["content"]
        if schema is None:
            return content
        payload = json.loads(content)
        return schema(
            reason=str(payload.get("reason", "")),
            score=float(payload.get("score", 0)),
        )

    async def a_generate(self, prompt: str, schema=None, **kwargs: Any):
        return self.generate(prompt, schema=schema, **kwargs)


def get_judge() -> DeepEvalBaseLLM:
    """Build the judge named by ARIONIX_JUDGE (default: the offline stub)."""
    backend = os.getenv("ARIONIX_JUDGE", "stub").strip().lower()
    if backend in ("stub", "deterministic", "mock", ""):
        return DeterministicJudge()
    if backend == "ollama":
        return OllamaJudge()
    raise ValueError(
        f"Unknown ARIONIX_JUDGE={backend!r}. Use 'stub' (offline, default) or 'ollama'."
    )
