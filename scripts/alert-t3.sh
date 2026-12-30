#!/usr/bin/env bash
# Send a failure alert from monkeydluffy into the configured T3 thread via SSH to Cell.
set -uo pipefail

EXIT_CODE="${1:-1}"
LOG_FILE="${2:-$HOME/.local/state/tge-github-star/last-run.log}"
ENV_FILE="${TGE_ALERT_ENV_FILE:-$HOME/.config/tge-github-star/alert.env}"

if [ -r "$ENV_FILE" ]; then
  # shellcheck disable=SC1090
  . "$ENV_FILE"
fi

if [ "${TGE_ALERT_ENABLED:-1}" != "1" ]; then
  exit 0
fi

SSH_TARGET="${TGE_ALERT_SSH_TARGET:-hunter@100.91.92.49}"
T3_BIN="${TGE_ALERT_T3_BIN:-/home/hunter/.local/bin/t3}"
T3_BASE_DIR="${TGE_ALERT_T3_BASE_DIR:-/home/hunter/.local/share/t3shepard/t3}"
THREAD_ID="${TGE_ALERT_THREAD_ID:-}"

if [ -z "$THREAD_ID" ]; then
  echo "alert-t3: TGE_ALERT_THREAD_ID is not configured" >&2
  exit 1
fi

TAIL=""
if [ -r "$LOG_FILE" ]; then
  # Keep the message bounded; never include environment or credentials.
  TAIL="$(tail -n 70 "$LOG_FILE" | cut -c1-500 | tail -n 45)"
fi

MSG="$(cat <<EOF
TGE GitHub-star daily run FAILED on $(hostname) (exit $EXIT_CODE) at $(date -Is).

Log tail ($LOG_FILE):
$TAIL
EOF
)"

REMOTE_CMD="$(printf '%q ' "$T3_BIN" thread send --base-dir "$T3_BASE_DIR" "$THREAD_ID" -)"
printf '%s\n' "$MSG" | timeout 35 ssh \
  -o BatchMode=yes \
  -o ConnectTimeout=10 \
  -o ServerAliveInterval=5 \
  "$SSH_TARGET" "$REMOTE_CMD"
