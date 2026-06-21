#!/usr/bin/env bash
# ===========================================================================
#  Meeting-notes pipeline launcher (cron entry point: daily 12:45 IST + @reboot).
#
#  - cd's to its own project directory (cron starts in $HOME)
#  - takes a non-blocking flock so the @reboot run and the daily run can never
#    execute simultaneously (whichever loses the race exits 0, doing nothing)
#  - waits for network/DNS to come up (important for the @reboot run on a cold
#    boot) by polling oauth2.googleapis.com for up to ~2 minutes
#  - activates the project .venv, loads .env (SONIOX_API_KEY)
#  - puts the claude binary's directory on PATH (cron has a minimal PATH)
#  - runs the pipeline, appending all output to logs/pipeline.log
#  - forwards any CLI args to main.py (e.g. run_daily.sh --all)
#
#  Exit codes: 0 = success / nothing to do / lock held by another run;
#              1 = pipeline error.
# ===========================================================================
set -euo pipefail

# Resolve this script's own directory and work from there.
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

mkdir -p logs

# --- single-instance lock (boot run vs. daily run) -------------------------
# Hold an exclusive, non-blocking lock for the life of this script via fd 9.
LOCKFILE="$PROJECT_DIR/.run.lock"
exec 9>"$LOCKFILE"
if ! flock -n 9; then
  echo "===== [run_daily] $(date '+%Y-%m-%d %H:%M:%S %z') another run holds the lock; exiting 0 =====" \
    >> logs/pipeline.log
  exit 0
fi

# --- claude CLI on PATH (cron's PATH is bare: /usr/bin:/bin) ---------------
# claude is typically installed under ~/.local/bin. Override by exporting
# CLAUDE_BIN_DIR, or set an absolute CLAUDE_CMD in .env.
CLAUDE_BIN_DIR="${CLAUDE_BIN_DIR:-$HOME/.local/bin}"
export PATH="$CLAUDE_BIN_DIR:$PATH"

# --- load .env into the environment ----------------------------------------
if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

# --- activate venv ----------------------------------------------------------
if [[ ! -f .venv/bin/activate ]]; then
  echo "[run_daily] ERROR: .venv not found. Create it and pip install -r requirements.txt." >&2
  exit 1
fi
# shellcheck disable=SC1091
source .venv/bin/activate

# --- wait for network (cold-boot @reboot runs can start before DNS is up) ---
wait_for_network() {
  local url="https://oauth2.googleapis.com"
  local i
  for i in $(seq 1 24); do                 # 24 * 5s = up to ~120s
    if curl -sS -o /dev/null --max-time 5 "$url" 2>/dev/null; then
      return 0
    fi
    sleep 5
  done
  return 1
}

# --- run --------------------------------------------------------------------
{
  echo "===== [run_daily] start: $(date '+%Y-%m-%d %H:%M:%S %z') (args: $*) ====="
  if wait_for_network; then
    echo "[run_daily] network is up."
  else
    echo "[run_daily] WARNING: network not reachable after ~2min; attempting anyway."
  fi
  set +e
  python main.py "$@"
  rc=$?
  set -e
  echo "===== [run_daily] end (exit $rc): $(date '+%Y-%m-%d %H:%M:%S %z') ====="
  exit $rc
} >> logs/pipeline.log 2>&1
