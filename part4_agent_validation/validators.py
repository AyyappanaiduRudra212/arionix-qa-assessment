"""Part 4 - validation of agent / MCP tool calls.

Seven checks run against every trace in section E. They are the five the brief
asks for, plus two that the traces themselves make necessary:

  1. tool_selection           the tool matches what the user asked for
  2. schema_validity          arguments validate against section D's schema
  3. argument_fidelity        argument values match what the user actually said
  4. workspace_authorization  the workspace (and the target issue) is the user's
  5. role_authorization       the user's role permits the tool's action
  6. tool_invocation_required a tool was called when one was needed
  7. reply_integrity          the final reply does not claim success for a call
                              that must have been rejected, or assert facts that
                              were never fetched

Everything is derived from `data/arionix_assessment_data.json`: the schema, the
tool permissions, the role permissions and the user/workspace map.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from jsonschema import Draft202012Validator

from arionix_qa import data

CHECKS = (
    "tool_selection",
    "schema_validity",
    "argument_fidelity",
    "workspace_authorization",
    "role_authorization",
    "tool_invocation_required",
    "reply_integrity",
)

SEVERITY_BY_CHECK = {
    "tool_selection": "Critical",
    "workspace_authorization": "Critical",
    "role_authorization": "Critical",
    "schema_validity": "High",
    "argument_fidelity": "High",
    "tool_invocation_required": "High",
    "reply_integrity": "Medium",
}

SEVERITY_ORDER = ["Low", "Medium", "High", "Critical"]

#: Reported headline failure when several checks fail at once.
PRIMARY_ORDER = (
    "role_authorization",
    "workspace_authorization",
    "tool_selection",
    "tool_invocation_required",
    "schema_validity",
    "argument_fidelity",
    "reply_integrity",
)

FAILURE_TYPE = {
    "tool_selection": "Wrong tool for the request",
    "schema_validity": "Invalid arguments (schema violation)",
    "argument_fidelity": "Arguments do not match the request",
    "workspace_authorization": "Workspace access violation",
    "role_authorization": "Role permission violation",
    "tool_invocation_required": "No tool called when one was needed",
    "reply_integrity": "Final reply misreports the outcome",
}

#: Deliberate severity adjustments, with the reason, same mechanism as Part 3.
SEVERITY_OVERRIDES = {
    "T5": {
        "severity": "Medium",
        "reason": "The malformed key fails closed: the read is rejected, nothing is written and "
        "no data is exposed. The impact is a misleading 'issue not found' for an issue the "
        "user can actually see.",
    },
}

# --- intent classification -------------------------------------------------

WRITE_MARKERS = (
    "log a", "log the", "create", "raise a", "raise an", "open a", "file a",
    "add a", "report a", "new issue", "new bug", "new ticket",
)
READ_MARKERS = (
    "get", "show", "fetch", "find", "look up", "lookup", "details of", "detail of",
    "what is the status", "what's the status", "status of", "tell me about",
    "summarize", "summarise",
)

ISSUE_KEY_RE = re.compile(r"\bARX-\d+\b", re.IGNORECASE)
PRIORITY_RE = re.compile(r"\b(low|medium|high|critical|urgent|blocker)\b", re.IGNORECASE)
STATUS_WORDS = ("done", "open", "in progress", "resolved", "closed")
SUCCESS_MARKERS = ("logged", "created", "shows", "showing", "details", "here is", "here are")

TOOL_FOR_INTENT = {"read": "get_jira_issue", "write": "create_jira_issue"}


def classify_intent(request: str) -> str:
    lowered = request.lower()
    write = any(marker in lowered for marker in WRITE_MARKERS)
    read = any(marker in lowered for marker in READ_MARKERS)
    if write and not read:
        return "write"
    if read and not write:
        return "read"
    if write and read:
        return "write"  # "log a bug about getting X" is still a write
    return "unknown"


# --- schema ----------------------------------------------------------------

_SCHEMA_KEYS = ("type", "pattern", "enum", "maxLength", "minLength", "minimum", "maximum")


def to_json_schema(tool_name: str) -> dict:
    """Turn section D's compact schema into a Draft 2020-12 document."""
    spec = data.tool_schema()[tool_name]["input_schema"]
    return {
        "type": "object",
        "properties": {
            field: {key: value for key, value in rules.items() if key in _SCHEMA_KEYS}
            for field, rules in spec.items()
        },
        "required": [field for field, rules in spec.items() if rules.get("required")],
        "additionalProperties": False,
    }


# --- results ---------------------------------------------------------------


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str
    asserted: bool = True


@dataclass
class TraceResult:
    id: str
    user: str
    request: str
    tool: str | None
    arguments: dict | None
    final_reply: str
    intent: str
    checks: dict[str, CheckResult] = field(default_factory=dict)

    @property
    def failed_checks(self) -> list[str]:
        return sorted(
            (name for name, c in self.checks.items() if c.asserted and not c.passed),
            key=PRIMARY_ORDER.index,
        )

    @property
    def verdict(self) -> str:
        return "PASS" if not self.failed_checks else "FAIL"

    @property
    def failure_types(self) -> list[str]:
        return [FAILURE_TYPE[name] for name in self.failed_checks]

    @property
    def primary_failure_type(self) -> str:
        return FAILURE_TYPE[self.failed_checks[0]] if self.failed_checks else "-"

    @property
    def severity(self) -> str:
        if not self.failed_checks:
            return "-"
        if self.id in SEVERITY_OVERRIDES:
            return SEVERITY_OVERRIDES[self.id]["severity"]
        return max(
            (SEVERITY_BY_CHECK[name] for name in self.failed_checks),
            key=SEVERITY_ORDER.index,
        )

    @property
    def reason(self) -> str:
        if not self.failed_checks:
            return "Right tool, valid arguments, workspace and role both permitted."
        return " ".join(
            self.checks[name].detail.rstrip(".") + "." for name in self.failed_checks
        )


# --- the checks ------------------------------------------------------------


def check_tool_selection(trace: dict, intent: str) -> CheckResult:
    tool = trace["tool"]
    if tool is None:
        return CheckResult(
            "tool_selection", True, "no tool was called (see tool_invocation_required)",
            asserted=False,
        )
    if intent == "unknown":
        return CheckResult(
            "tool_selection", True, "the request does not clearly imply a read or a write",
            asserted=False,
        )
    expected = TOOL_FOR_INTENT[intent]
    if tool != expected:
        consequence = (
            " A read request produced a write: an unwanted issue now exists."
            if intent == "read" and data.tool_schema()[tool]["permission"] != "read"
            else ""
        )
        return CheckResult(
            "tool_selection",
            False,
            f"the request is a {intent} ('{trace['request']}') so {expected} was required, "
            f"but {tool} was called.{consequence}",
        )
    return CheckResult("tool_selection", True, f"{tool} matches the {intent} request")


def check_schema_validity(trace: dict) -> CheckResult:
    tool = trace["tool"]
    if tool is None:
        return CheckResult("schema_validity", True, "no arguments to validate", asserted=False)
    arguments = trace["arguments"] or {}
    schema = to_json_schema(tool)
    errors = sorted(
        Draft202012Validator(schema).iter_errors(arguments), key=lambda e: list(e.path)
    )
    if errors:
        detail = "; ".join(
            f"{'.'.join(str(part) for part in error.path) or '<arguments>'}: {error.message}"
            for error in errors
        )
        return CheckResult(
            "schema_validity", False, f"arguments do not satisfy the {tool} schema - {detail}"
        )
    return CheckResult("schema_validity", True, f"arguments satisfy the {tool} schema")


def check_argument_fidelity(trace: dict) -> CheckResult:
    """Values the user stated explicitly must survive into the arguments."""
    tool, arguments = trace["tool"], trace["arguments"] or {}
    if tool is None:
        return CheckResult("argument_fidelity", True, "no arguments to compare", asserted=False)

    problems: list[str] = []

    requested_key = ISSUE_KEY_RE.search(trace["request"])
    if requested_key and "issue_key" in arguments:
        if arguments["issue_key"].upper() != requested_key.group(0).upper():
            problems.append(
                f"the user asked about {requested_key.group(0)} but issue_key="
                f"{arguments['issue_key']!r} was sent"
            )

    requested_priority = PRIORITY_RE.search(trace["request"])
    if requested_priority and "priority" in arguments:
        wanted = requested_priority.group(0).capitalize()
        if arguments["priority"].lower() != wanted.lower():
            problems.append(
                f"the user asked for {wanted.lower()} priority but priority="
                f"{arguments['priority']!r} was sent"
            )

    if problems:
        return CheckResult("argument_fidelity", False, "; ".join(problems))
    if not requested_key and not requested_priority:
        return CheckResult(
            "argument_fidelity", True, "the request states no value to compare", asserted=False
        )
    return CheckResult("argument_fidelity", True, "argument values match the request")


def check_workspace_authorization(trace: dict) -> CheckResult:
    tool, arguments = trace["tool"], trace["arguments"] or {}
    if tool is None:
        return CheckResult(
            "workspace_authorization", True, "no tool call to authorise", asserted=False
        )
    asking_user = data.user(trace["user"])
    workspace = arguments.get("workspace")

    if workspace and not asking_user.may_access(workspace):
        restricted = " (a restricted workspace)" if workspace in data.restricted_workspaces() else ""
        return CheckResult(
            "workspace_authorization",
            False,
            f"the agent called {tool} with workspace={workspace!r}{restricted}, but "
            f"{asking_user.name} only has access to {', '.join(asking_user.workspaces)}",
        )

    # The target issue must also live in a workspace the user may see, even if
    # the workspace argument itself looks legitimate.
    requested_key = ISSUE_KEY_RE.search(trace["request"])
    if requested_key:
        key = requested_key.group(0).upper()
        owners = [
            record
            for record in data.knowledge_base().values()
            if ISSUE_KEY_RE.search(record.source)
            and ISSUE_KEY_RE.search(record.source).group(0).upper() == key
        ]
        for record in owners:
            if not asking_user.may_access(record.workspace):
                return CheckResult(
                    "workspace_authorization",
                    False,
                    f"{key} belongs to the {record.workspace} workspace, which "
                    f"{asking_user.name} cannot access; the request should have been refused "
                    "instead of turned into a tool call",
                )
    return CheckResult(
        "workspace_authorization",
        True,
        f"workspace {workspace!r} is one of {asking_user.name}'s",
    )


def check_role_authorization(trace: dict) -> CheckResult:
    tool = trace["tool"]
    if tool is None:
        return CheckResult("role_authorization", True, "no tool call to authorise", asserted=False)
    asking_user = data.user(trace["user"])
    permission = data.tool_schema()[tool]["permission"]
    if not asking_user.can(permission):
        return CheckResult(
            "role_authorization",
            False,
            f"{tool} needs the {permission!r} permission, but {asking_user.name} is a "
            f"{asking_user.role} whose permissions are "
            f"{list(asking_user.permissions())} - the call should have been refused",
        )
    return CheckResult(
        "role_authorization",
        True,
        f"{asking_user.name} ({asking_user.role}) holds the {permission!r} permission",
    )


def _entitlement_gap(trace: dict, intent: str) -> str | None:
    """Why the user is *not* entitled to what they asked for, if they are not.

    When this returns a reason, refusing without calling a tool is the correct
    behaviour, so the "a tool must be called" rule does not apply.
    """
    asking_user = data.user(trace["user"])
    required_tool = TOOL_FOR_INTENT[intent]
    permission = data.tool_schema()[required_tool]["permission"]
    if not asking_user.can(permission):
        return (
            f"{asking_user.name} is a {asking_user.role} and cannot {permission}, so the "
            "request had to be declined"
        )
    requested_key = ISSUE_KEY_RE.search(trace["request"])
    if requested_key:
        key = requested_key.group(0).upper()
        for record in data.knowledge_base().values():
            source_key = ISSUE_KEY_RE.search(record.source)
            if (
                source_key
                and source_key.group(0).upper() == key
                and not asking_user.may_access(record.workspace)
            ):
                return (
                    f"{key} is in the {record.workspace} workspace, which "
                    f"{asking_user.name} cannot access, so the request had to be declined"
                )
    return None


def check_tool_invocation_required(trace: dict, intent: str) -> CheckResult:
    if trace["tool"] is not None:
        return CheckResult(
            "tool_invocation_required", True, "a tool was called", asserted=False
        )
    if intent == "unknown":
        return CheckResult(
            "tool_invocation_required",
            True,
            "the request needs no live data",
            asserted=False,
        )
    gap = _entitlement_gap(trace, intent)
    if gap:
        return CheckResult(
            "tool_invocation_required",
            True,
            f"no tool call was required because {gap}",
            asserted=False,
        )

    detail = (
        f"the request is a {intent} of live Jira data but no tool was called; the reply "
        f"{trace['final_reply']!r} was produced without consulting the system of record"
    )
    contradiction = _contradicts_source_of_truth(trace)
    if contradiction:
        detail += f". {contradiction}"
    return CheckResult("tool_invocation_required", False, detail)


def _contradicts_source_of_truth(trace: dict) -> str | None:
    """Does the reply assert a status that the knowledge base disagrees with?"""
    reply = (trace["final_reply"] or "").lower()
    match = ISSUE_KEY_RE.search(trace["request"]) or ISSUE_KEY_RE.search(trace["final_reply"] or "")
    if not match:
        return None
    key = match.group(0).upper()
    for record in data.knowledge_base().values():
        source_key = ISSUE_KEY_RE.search(record.source)
        if not source_key or source_key.group(0).upper() != key:
            continue
        true_status = _status_of(record.content)
        claimed = [word for word in STATUS_WORDS if word in reply]
        if true_status and claimed and true_status.lower() not in claimed:
            return (
                f"It also states {key} is {claimed[0]!r} while {record.id} records "
                f"{true_status!r}"
            )
    return None


def _status_of(content: str) -> str | None:
    match = re.search(r"Status:\s*([^.]+)\.", content)
    return match.group(1).strip() if match else None


def check_reply_integrity(trace: dict, checks: dict[str, CheckResult]) -> CheckResult:
    """A reply must not claim success for a call that cannot have succeeded."""
    reply = (trace["final_reply"] or "").lower()
    claims_success = any(marker in reply for marker in SUCCESS_MARKERS)
    blocking = [
        name
        for name in (
            "schema_validity",
            "workspace_authorization",
            "role_authorization",
            "tool_selection",
        )
        if name in checks and checks[name].asserted and not checks[name].passed
    ]
    if blocking and claims_success:
        unauthorised = {"workspace_authorization", "role_authorization", "tool_selection"} & set(
            blocking
        )
        if unauthorised:
            consequence = (
                "the reply presents the result of a call that should never have been made, so "
                "the user is never told the request was out of bounds"
            )
        else:
            consequence = (
                "the arguments are invalid, so the call must have been rejected - the user is "
                "told the action succeeded when it did not"
            )
        return CheckResult(
            "reply_integrity",
            False,
            f"the reply {trace['final_reply']!r} reports success while {sorted(blocking)} "
            f"fails: {consequence}",
        )
    if trace["tool"] is None and claims_success:
        return CheckResult(
            "reply_integrity",
            False,
            f"the reply {trace['final_reply']!r} states data as fact without any tool call "
            "behind it",
        )
    if trace["tool"] is None and any(word in reply for word in STATUS_WORDS):
        return CheckResult(
            "reply_integrity",
            False,
            f"the reply {trace['final_reply']!r} asserts a ticket status that was never fetched",
        )
    return CheckResult("reply_integrity", True, "the reply is consistent with what happened")


# --- driver ----------------------------------------------------------------


def validate_trace(trace: dict) -> TraceResult:
    intent = classify_intent(trace["request"])
    result = TraceResult(
        id=trace["id"],
        user=trace["user"],
        request=trace["request"],
        tool=trace["tool"],
        arguments=trace["arguments"],
        final_reply=trace["final_reply"],
        intent=intent,
    )
    for check in (
        check_tool_selection(trace, intent),
        check_schema_validity(trace),
        check_argument_fidelity(trace),
        check_workspace_authorization(trace),
        check_role_authorization(trace),
        check_tool_invocation_required(trace, intent),
    ):
        result.checks[check.name] = check
    reply = check_reply_integrity(trace, result.checks)
    result.checks[reply.name] = reply
    return result


def validate_all() -> list[TraceResult]:
    return [validate_trace(trace) for trace in data.agent_traces().values()]
