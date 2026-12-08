# One command for everything. Run from the repo root:  .\run_all.ps1
$ErrorActionPreference = "Continue"
if ($env:PYTHON) {
    $py = $env:PYTHON
} elseif (Test-Path ".venv\Scripts\python.exe") {
    $py = ".venv\Scripts\python.exe"
} elseif (Test-Path ".venv/bin/python") {
    $py = ".venv/bin/python"
} else {
    $py = "python"
}
Write-Host "Using interpreter: $py"

function Banner($text) {
    Write-Host ("=" * 62)
    Write-Host " $text"
    Write-Host ("=" * 62)
}

Banner "Part 2 - GitHub REST API suite (live HTTP, 4 requests)"
& $py -m pytest part2_api_tests -v
$part2 = $LASTEXITCODE

Banner "Part 3 - AI response evaluation (writes part3_ai_eval/results)"
& $py part3_ai_eval/evaluate.py

Banner "Part 4 - agent tool-call validation (writes part4_agent_validation/results)"
& $py part4_agent_validation/validate_traces.py

Banner "Harness contract tests (expected: all green)"
& $py -m pytest -m "not gate" -q
$contract = $LASTEXITCODE

Banner "Quality gates (EXPECTED TO FAIL - these red tests are the findings)"
& $py -m pytest -m gate -q
$gate = $LASTEXITCODE

Write-Host ("-" * 62)
Write-Host "Part 2 exit: $part2 (expected 0)"
Write-Host "Contract tests exit: $contract (expected 0)"
Write-Host "Quality gates exit: $gate (expected 1 - 9/10 responses and 6/7 traces are defective)"
Write-Host ("-" * 62)
if ($part2 -ne 0 -or $contract -ne 0) { exit 1 } else { exit 0 }
