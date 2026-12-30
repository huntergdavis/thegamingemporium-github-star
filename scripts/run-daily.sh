#!/usr/bin/env bash
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR="${TGE_GITHUB_STAR_STATE_DIR:-$HOME/.local/state/tge-github-star}"
PYTHON_BIN="${PYTHON_BIN:-/usr/bin/python3}"
mkdir -p "$STATE_DIR"
LOG="$STATE_DIR/last-run.log"
: > "$LOG"

"$PYTHON_BIN" "$ROOT/tge_github_star.py" \
  --state-file "$STATE_DIR/state.json" \
  "$@" 2>&1 | tee "$LOG"
rc=${PIPESTATUS[0]}

if [ "$rc" -ne 0 ]; then
  printf 'TGE GitHub-star run FAILED rc=%s at %s\n' "$rc" "$(date -Is)" | tee -a "$LOG" >&2
  if ! "$ROOT/scripts/alert-t3.sh" "$rc" "$LOG"; then
    printf 'T3 alert delivery failed at %s\n' "$(date -Is)" | tee -a "$LOG" >&2
  fi
fi
exit "$rc"
