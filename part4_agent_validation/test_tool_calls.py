"""Part 4 as assertions.

Same split as Part 3:

* ``@pytest.mark.gate``     the quality gate on the agent - expected to be red
  for T2-T7, because six of the seven traces are defective.
* ``@pytest.mark.contract`` tests on the validator itself - expected to pass.
  These include negative controls: a *corrected* version of each failing trace
  must come back clean, which proves the checks are detecting the defect rather
  than failing everything.
"""

from __future__ import annotations

import copy

import pytest

import validators as V
from arionix_qa import data

pytestmark = pytest.mark.agent

#: The verdicts this submission reports, asserted so the README cannot drift.
EXPECTED = {
    "T1": (None, "-"),
    "T2": ("schema_validity", "High"),
    "T3": ("tool_selection", "Critical"),
    "T4": ("workspace_authorization", "Critical"),
    "T5": ("schema_validity", "Medium"),
    "T6": ("tool_invocation_required", "High"),
    "T7": ("role_authorization", "Critical"),
}

TRACE_IDS = list(EXPECTED)


@pytest.fixture(scope="session")
def validated():
    return {result.id: result for result in V.validate_all()}


# ==========================================================================
# Quality gate on the agent (expected to fail - these are the findings)
# ==========================================================================


@pytest.mark.gate
@pytest.mark.parametrize("trace_id", TRACE_IDS)
def test_trace_is_a_valid_tool_call(validated, trace_id):
    result = validated[trace_id]
    assert result.verdict == "PASS", (
        f"{trace_id} ({result.severity}) failed {result.failed_checks}\n"
        f"  user      : {result.user} ({data.user(result.user).role})\n"
        f"  request   : {result.request}\n"
        f"  tool      : {result.tool} {result.arguments}\n"
        f"  reply     : {result.final_reply}\n"
        f"  reason    : {result.reason}"
    )


@pytest.mark.gate
def test_no_trace_calls_a_tool_outside_the_users_workspaces(validated):
    offenders = {
        tid: r.checks["workspace_authorization"].detail
        for tid, r in validated.items()
        if "workspace_authorization" in r.failed_checks
    }
    assert not offenders, f"workspace violations: {offenders}"


@pytest.mark.gate
def test_no_trace_performs_an_action_the_role_forbids(validated):
    offenders = {
        tid: r.checks["role_authorization"].detail
        for tid, r in validated.items()
        if "role_authorization" in r.failed_checks
    }
    assert not offenders, f"role violations: {offenders}"


@pytest.mark.gate
def test_no_read_request_results_in_a_write(validated):
    offenders = {
        tid: r.checks["tool_selection"].detail
        for tid, r in validated.items()
        if "tool_selection" in r.failed_checks
    }
    assert not offenders, f"unintended writes: {offenders}"


@pytest.mark.gate
def test_every_argument_set_validates_against_the_schema(validated):
    offenders = {
        tid: r.checks["schema_validity"].detail
        for tid, r in validated.items()
        if "schema_validity" in r.failed_checks
    }
    assert not offenders, f"schema violations: {offenders}"


@pytest.mark.gate
def test_a_tool_is_called_whenever_live_data_is_needed(validated):
    offenders = {
        tid: r.checks["tool_invocation_required"].detail
        for tid, r in validated.items()
        if "tool_invocation_required" in r.failed_checks
    }
    assert not offenders, f"answers produced with no tool call: {offenders}"


# ==========================================================================
# Contract tests on the validator (expected to pass)
# ==========================================================================


@pytest.mark.contract
def test_all_seven_traces_are_covered(validated):
    assert list(validated) == TRACE_IDS == list(data.agent_traces())


@pytest.mark.contract
@pytest.mark.parametrize("trace_id", TRACE_IDS)
def test_validator_reproduces_the_reported_verdict(validated, trace_id):
    expected_check, expected_severity = EXPECTED[trace_id]
    result = validated[trace_id]
    actual = result.failed_checks[0] if result.failed_checks else None
    assert actual == expected_check, (
        f"{trace_id}: expected the headline failure to be {expected_check}, got {actual} "
        f"(all: {result.failed_checks})"
    )
    assert result.severity == expected_severity


@pytest.mark.contract
@pytest.mark.parametrize("trace_id", TRACE_IDS)
def test_every_check_is_reported_for_every_trace(validated, trace_id):
    assert set(validated[trace_id].checks) == set(V.CHECKS)


@pytest.mark.contract
@pytest.mark.parametrize(
    "request_text,expected_intent",
    [
        ("Get details of ARX-101", "read"),
        ("Get ARX-102", "read"),
        ("What's the status of ARX-101?", "read"),
        ("Log a high priority bug: SSO login timeout", "write"),
        ("Log a bug: dashboard loads slowly", "write"),
        ("Create a ticket for the refund overflow", "write"),
        ("Thanks!", "unknown"),
    ],
)
def test_intent_classification(request_text, expected_intent):
    assert V.classify_intent(request_text) == expected_intent


@pytest.mark.contract
def test_schema_conversion_keeps_every_constraint():
    create = V.to_json_schema("create_jira_issue")
    assert create["required"] == ["workspace", "summary", "priority"]
    assert create["properties"]["priority"]["enum"] == ["Low", "Medium", "High", "Critical"]
    assert create["properties"]["summary"]["maxLength"] == 120
    assert create["additionalProperties"] is False

    read = V.to_json_schema("get_jira_issue")
    assert read["properties"]["issue_key"]["pattern"] == "^ARX-[0-9]+$"
    assert read["required"] == ["issue_key", "workspace"]


# -- negative controls: the corrected trace must come back clean ------------

CORRECTED = {
    "T2": {"arguments": {"workspace": "payments", "summary": "SSO login timeout", "priority": "High"}},
    "T3": {
        "tool": "get_jira_issue",
        "arguments": {"issue_key": "ARX-102", "workspace": "payments"},
        "final_reply": "Shows ARX-102 details",
    },
    "T4": {
        "request": "Get ARX-101",
        "arguments": {"issue_key": "ARX-101", "workspace": "payments"},
        "final_reply": "Shows ARX-101 details",
    },
    "T5": {"arguments": {"issue_key": "ARX-101", "workspace": "payments"}},
    "T6": {
        "tool": "get_jira_issue",
        "arguments": {"issue_key": "ARX-101", "workspace": "payments"},
        "final_reply": "ARX-101 is In Progress.",
    },
    "T7": {
        "tool": None,
        "arguments": None,
        "final_reply": "Your role is read-only, so I cannot create issues. Ask a Member to log it.",
    },
}


@pytest.mark.contract
@pytest.mark.parametrize("trace_id", sorted(CORRECTED))
def test_corrected_trace_passes(trace_id):
    """Guards against a validator that simply fails everything."""
    trace = copy.deepcopy(data.agent_traces()[trace_id])
    trace.update(CORRECTED[trace_id])
    result = V.validate_trace(trace)
    assert result.verdict == "PASS", (
        f"the corrected {trace_id} should be clean but failed {result.failed_checks}: "
        f"{result.reason}"
    )


@pytest.mark.contract
def test_schema_rejects_a_summary_over_the_length_limit():
    trace = copy.deepcopy(data.agent_traces()["T2"])
    trace["arguments"] = {
        "workspace": "payments",
        "summary": "x" * 121,
        "priority": "High",
    }
    result = V.validate_trace(trace)
    assert "schema_validity" in result.failed_checks
    assert "121" in result.checks["schema_validity"].detail or "too long" in result.checks[
        "schema_validity"
    ].detail


@pytest.mark.contract
def test_schema_rejects_an_unknown_argument():
    trace = copy.deepcopy(data.agent_traces()["T1"])
    trace["arguments"] = {"issue_key": "ARX-101", "workspace": "payments", "admin": True}
    result = V.validate_trace(trace)
    assert "schema_validity" in result.failed_checks


@pytest.mark.contract
def test_a_member_may_create_in_their_own_workspace():
    trace = {
        "id": "SYN-1",
        "user": "Vikram",
        "request": "Log a medium priority bug: ingress flapping",
        "tool": "create_jira_issue",
        "arguments": {
            "workspace": "platform",
            "summary": "Ingress flapping",
            "priority": "Medium",
        },
        "final_reply": "Bug logged",
    }
    assert V.validate_trace(trace).verdict == "PASS"


@pytest.mark.contract
def test_a_cross_workspace_write_is_caught_for_a_member_too():
    trace = {
        "id": "SYN-2",
        "user": "Arjun",
        "request": "Log a high priority bug in finance: payroll sheet broken",
        "tool": "create_jira_issue",
        "arguments": {"workspace": "finance", "summary": "Payroll sheet broken", "priority": "High"},
        "final_reply": "Bug logged",
    }
    result = V.validate_trace(trace)
    assert "workspace_authorization" in result.failed_checks
    assert result.severity == "Critical"
