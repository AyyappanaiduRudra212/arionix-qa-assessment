#!/usr/bin/env bash
# One command for everything. Run from the repo root:  bash run_all.sh
set -u

# Prefer an explicit $PYTHON, then a local virtualenv, then whatever is on PATH.
if [ -n "${PYTHON:-}" ]; then
  PY="$PYTHON"
elif [ -x ".venv/Scripts/python.exe" ]; then
  PY=".venv/Scripts/python.exe"      # Windows venv
elif [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"              # POSIX venv
else
  PY="python"
fi
echo "Using interpreter: $PY"

echo "=============================================================="
echo " Part 2 - GitHub REST API suite (live HTTP, 4 requests)"
echo "=============================================================="
"$PY" -m pytest part2_api_tests -v
PART2=$?

echo
echo "=============================================================="
echo " Part 3 - AI response evaluation (writes part3_ai_eval/results)"
echo "=============================================================="
"$PY" part3_ai_eval/evaluate.py

echo
echo "=============================================================="
echo " Part 4 - agent tool-call validation (writes part4_agent_validation/results)"
echo "=============================================================="
"$PY" part4_agent_validation/validate_traces.py

echo
echo "=============================================================="
echo " Harness contract tests (expected: all green)"
echo "=============================================================="
"$PY" -m pytest -m "not gate" -q
CONTRACT=$?

echo
echo "=============================================================="
echo " Quality gates (EXPECTED TO FAIL - these red tests are the findings)"
echo "=============================================================="
"$PY" -m pytest -m gate -q
GATE=$?

echo
echo "--------------------------------------------------------------"
echo "Part 2 exit: $PART2 (expected 0)"
echo "Contract tests exit: $CONTRACT (expected 0)"
echo "Quality gates exit: $GATE (expected 1 - 9/10 responses and 6/7 traces are defective)"
echo "--------------------------------------------------------------"
exit $(( PART2 != 0 || CONTRACT != 0 ))
