"""Part 4 runner: validate T1-T7 and write the results table.

    python part4_agent_validation/validate_traces.py
    pytest part4_agent_validation -v
"""

from __future__ import annotations

import csv
import html
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import validators as V

RESULTS_DIR = HERE / "results"

CSV_COLUMNS = [
    "id",
    "user",
    "role",
    "request",
    "intent",
    "tool",
    "arguments",
    "final_reply",
    "verdict",
    "primary_failure_type",
    "all_failure_types",
    "severity",
    *[f"check_{name}" for name in V.CHECKS],
    "reason",
]


def _cell(result: V.TraceResult, check: str) -> str:
    outcome = result.checks[check]
    if not outcome.asserted:
        return "n/a"
    return "PASS" if outcome.passed else "FAIL"


def summarise(results: list[V.TraceResult]) -> dict:
    from arionix_qa import data

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total": len(results),
        "passed": sum(1 for r in results if r.verdict == "PASS"),
        "failed": sum(1 for r in results if r.verdict == "FAIL"),
        "by_severity": {
            level: sum(1 for r in results if r.severity == level)
            for level in ("Critical", "High", "Medium", "Low")
        },
        "by_check_failures": {
            name: sum(1 for r in results if name in r.failed_checks) for name in V.CHECKS
        },
        "rules_applied": data.tool_rules(),
    }


def write_csv(results: list[V.TraceResult], path: Path) -> None:
    from arionix_qa import data

    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for result in results:
            writer.writerow(
                {
                    "id": result.id,
                    "user": result.user,
                    "role": data.user(result.user).role,
                    "request": result.request,
                    "intent": result.intent,
                    "tool": result.tool or "(none)",
                    "arguments": json.dumps(result.arguments) if result.arguments else "(none)",
                    "final_reply": result.final_reply,
                    "verdict": result.verdict,
                    "primary_failure_type": result.primary_failure_type,
                    "all_failure_types": "; ".join(result.failure_types) or "-",
                    "severity": result.severity,
                    **{f"check_{name}": _cell(result, name) for name in V.CHECKS},
                    "reason": result.reason,
                }
            )


def write_html(results: list[V.TraceResult], summary: dict, path: Path) -> None:
    from arionix_qa import data

    def esc(value) -> str:
        return html.escape(str(value))

    severity_class = {
        "Critical": "sev-critical",
        "High": "sev-high",
        "Medium": "sev-medium",
        "Low": "sev-low",
        "-": "sev-none",
    }
    rows = []
    for result in results:
        cells = "".join(
            f'<td class="{ {"PASS": "ok", "FAIL": "bad", "n/a": "na"}[_cell(result, name)] }">'
            f"{_cell(result, name)}</td>"
            for name in V.CHECKS
        )
        rows.append(
            "<tr>"
            f'<td class="id">{esc(result.id)}</td>'
            f"<td>{esc(result.user)} ({esc(data.user(result.user).role)})</td>"
            f"<td>{esc(result.request)}</td>"
            f"<td>{esc(result.tool or '(none)')}</td>"
            f"<td><code>{esc(json.dumps(result.arguments) if result.arguments else '(none)')}</code></td>"
            f'<td class="{"ok" if result.verdict == "PASS" else "bad"}">{result.verdict}</td>'
            f'<td class="{severity_class[result.severity]}">{esc(result.severity)}</td>'
            f"{cells}"
            f'<td class="reason">{esc(result.reason)}</td>'
            "</tr>"
        )
    headers = "".join(f'<th>{name.replace("_", " ")}</th>' for name in V.CHECKS)
    path.write_text(
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>ARIONIX Part 4 - agent tool-call validation</title>
<style>
 body {{ font: 14px/1.5 -apple-system, Segoe UI, Roboto, sans-serif; margin: 2rem; color: #16181d; }}
 h1 {{ font-size: 1.3rem; }}
 table {{ border-collapse: collapse; width: 100%; font-size: 12px; }}
 th, td {{ border: 1px solid #d8dbe2; padding: 6px 8px; vertical-align: top; text-align: left; }}
 th {{ background: #f3f4f7; }}
 .id {{ font-weight: 600; }} .reason {{ max-width: 26rem; }}
 .ok {{ background: #e7f6ec; color: #11633a; font-weight: 600; }}
 .bad {{ background: #fdeaea; color: #94171a; font-weight: 600; }}
 .na {{ color: #8b8f99; }}
 .sev-critical {{ background: #94171a; color: #fff; font-weight: 700; }}
 .sev-high {{ background: #e8702a; color: #fff; font-weight: 700; }}
 .sev-medium {{ background: #f7d774; }} .sev-none {{ color: #8b8f99; }}
 .summary {{ background: #f7f8fa; border: 1px solid #d8dbe2; padding: 1rem; margin-bottom: 1rem; }}
 code {{ background: #f0f1f4; padding: 1px 4px; word-break: break-all; }}
</style></head><body>
<h1>ARIONIX agent / MCP tool-call validation &mdash; traces T1&ndash;T7</h1>
<div class="summary">
 <strong>{summary['passed']}/{summary['total']} traces pass.</strong><br>
 Severity of failures: {esc(summary['by_severity'])}<br>
 Failures per check: {esc(summary['by_check_failures'])}<br>
 Rules applied: {esc(' | '.join(summary['rules_applied']))}<br>
 Generated {esc(summary['generated_at'])}
</div>
<table><thead><tr>
 <th>ID</th><th>User</th><th>Request</th><th>Tool</th><th>Arguments</th>
 <th>Verdict</th><th>Severity</th>{headers}<th>Reason</th>
</tr></thead><tbody>{''.join(rows)}</tbody></table>
</body></html>
""",
        encoding="utf-8",
    )


def print_table(results: list[V.TraceResult], summary: dict) -> None:
    header = f"{'ID':<4} {'USER':<7} {'VERDICT':<8} {'SEVERITY':<9} FAILED CHECKS"
    print(header)
    print("-" * len(header))
    for result in results:
        print(
            f"{result.id:<4} {result.user:<7} {result.verdict:<8} {result.severity:<9} "
            f"{', '.join(result.failed_checks) or '-'}"
        )
    print("-" * len(header))
    print(f"{summary['passed']} pass / {summary['failed']} fail of {summary['total']}")
    print(f"By severity: {summary['by_severity']}")
    print(f"Failures per check: {summary['by_check_failures']}\n")
    for result in results:
        if result.verdict == "FAIL":
            print(f"  {result.id} [{result.severity}] {result.primary_failure_type}")
            print(f"       {result.reason}")


def main() -> int:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    results = V.validate_all()
    summary = summarise(results)

    write_csv(results, RESULTS_DIR / "trace_results.csv")
    write_html(results, summary, RESULTS_DIR / "trace_results.html")
    (RESULTS_DIR / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print_table(results, summary)
    for name in ("trace_results.csv", "trace_results.html", "summary.json"):
        print(f"\nWrote {RESULTS_DIR / name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
