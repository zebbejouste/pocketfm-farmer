#!/usr/bin/env bash
# supervisor.sh — run the farmer around the clock: farm while ad offers exist,
# take a break when the ads run dry, then resume farming.
#
# adwatch.py exits rc=0 when the offers are dry; the supervisor then runs
# keeper.py for KEEPER_WINDOW seconds (default 2700 = 45 min) before
# resuming. It plays the series only with the keep_playing option on, and
# otherwise just waits. Only one supervisor may run per checkout (flock on
# .supervisor.lock). Stop it with SIGTERM/SIGINT (farmer.py stop does this
# and forwards the signal to the running child).

set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE" || exit 1
mkdir -p logs

LOG="$HERE/logs/supervisor.log"
PIDFILE="$HERE/.supervisor.pid"
KEEPER_WINDOW="${KEEPER_WINDOW:-2700}"

log() { echo "$(date '+%m-%d %H:%M:%S') $*" >> "$LOG"; }

LOCK="$HERE/.supervisor.lock"
exec 9>"$LOCK"
if ! flock -n 9; then
    log "another supervisor already holds $LOCK; exiting"
    exit 1
fi
echo "$$" > "$PIDFILE"

CHILD=""
cleanup() {
    rm -f "$PIDFILE"
    if [ -n "$CHILD" ]; then
        kill -TERM "$CHILD" 2>/dev/null
    fi
    log "supervisor stopped"
    exit 0
}
trap cleanup TERM INT

while true; do
    python3 "$HERE/adwatch.py" 2>>"$LOG" &
    CHILD=$!
    wait "$CHILD"
    rc=$?
    CHILD=""
    if [ "$rc" -eq 0 ]; then
        log "adwatch: offers dry (rc=0); playback keeper for ${KEEPER_WINDOW}s"
        timeout "$KEEPER_WINDOW" python3 "$HERE/keeper.py" 2>>"$LOG" &
        CHILD=$!
        wait "$CHILD"
        CHILD=""
        log "keeper window done; resuming farming"
    elif [ "$rc" -eq 1 ]; then
        log "adwatch: another instance holds the watcher lock; exiting"
        rm -f "$PIDFILE"
        exit 1
    else
        log "adwatch exited rc=$rc; restarting in 10s"
        sleep 10 &
        CHILD=$!
        wait "$CHILD"
        CHILD=""
    fi
done