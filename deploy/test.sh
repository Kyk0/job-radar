#!/bin/sh
# Every check, test files in parallel (each process has its own throwaway database).
cd "$(dirname "$0")/.." || exit 1
B=.venv/bin; O=$(mktemp -d); trap 'rm -rf "$O"' EXIT
$B/ruff check . >"$O/ruff" 2>&1 & R=$!
$B/mypy >"$O/mypy" 2>&1 & M=$!
ls tests/test_*.py | xargs -P 6 -I{} sh -c \
  '.venv/bin/python -m pytest -q {} >"$0/$(basename {}).log" 2>&1 || touch "$0/failed.$(basename {})"' "$O"
wait $R || { cat "$O/ruff"; F=1; }
wait $M || { cat "$O/mypy"; F=1; }
for f in "$O"/failed.*; do [ -e "$f" ] && { F=1; tail -40 "$O/${f##*/failed.}.log"; }; done
echo "passed: $(cat "$O"/*.log | grep -oE '[0-9]+ passed' | awk '{s+=$1} END {print s+0}'), failed: $(cat "$O"/*.log | grep -oE '[0-9]+ failed' | awk '{s+=$1} END {print s+0}')"
exit ${F:-0}
