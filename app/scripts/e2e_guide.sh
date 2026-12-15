set -eu
# Guide mode, end to end and dry: FixtureApp asks "where do I search", the
# scripted fake planner answers with a spoken line, a point at the search
# field's pixels and an acting click. Pass when the brain snapped the point to
# the field's element (`point #N`), the client re-read it (AX id search-field),
# the overlay landed on it with the label, the click was refused before it
# reached the client, and FixtureApp is untouched. No model, no microphone, no
# input: the brain and the client run in Guide mode, which never acts.
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
APP="$ROOT/app"
PY="${PYTHON:-$ROOT/.venv/bin/python}"
OPENSKYDIVE_CLIENT="$APP/.build/debug/openskydive-client"
LOG="${E2E_LOG:-$ROOT/.scratch/e2e-guide}"
PORT="${E2E_PORT:-8799}"  # not the app's 8765
mkdir -p "$LOG"
cleanup() {
  [ -n "${CLIENTPID:-}" ] && kill "$CLIENTPID" 2>/dev/null || true
  [ -n "${BRAINPID:-}" ] && kill "$BRAINPID" 2>/dev/null || true
  pkill -x FixtureApp 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "== FixtureApp (opened in the background, never activated)"
pkill -x FixtureApp 2>/dev/null || true
open -g -n "$APP/build/FixtureApp.app"
sleep 2
FIELD="$("$OPENSKYDIVE_CLIENT" locate --app FixtureApp --id search-field --in-app-frame)"
echo "   search-field at frame px $FIELD"
FRONT_BEFORE="$(osascript -e 'tell application "System Events" to get name of first process whose frontmost is true')"

# The planner's reply: pixels a little off the field's centre, plus a click
# that Guide must refuse.
set -- $FIELD
FX=$(( $1 + 6 ))
FY=$(( $2 + 1 ))
printf '%s\n' 'say "Type what you want to find in the search box at the top."' \
  "point $FX $FY \"Search here\"" "click $FX $FY" 'type "Jev"' >"$LOG/script.txt"

echo "== brain: serve --provider fake:scripted (port $PORT)"
OPENSKYDIVE_FAKE_SCRIPT_FILE="$LOG/script.txt" PYTHONPATH="$ROOT/src" "$PY" \
  -c 'import sys; from openskydive.cli import main; sys.exit(main())' \
  serve --port "$PORT" --provider fake:scripted --decider local >"$LOG/brain.log" 2>&1 &
BRAINPID=$!
sleep 2

echo "== openskydive-client connect --mode guide --target-app FixtureApp --overlay --text \"where do I search\""
"$OPENSKYDIVE_CLIENT" connect --brain "ws://127.0.0.1:$PORT" --mode guide --target-app FixtureApp --overlay \
  --text "where do I search" --once 14 >"$LOG/openskydive-client.log" 2>&1 &
CLIENTPID=$!
wait "$CLIENTPID" || true
CLIENTPID=""

FRONT_AFTER="$(osascript -e 'tell application "System Events" to get name of first process whose frontmost is true')"
VALUE="$("$OPENSKYDIVE_CLIENT" read --app FixtureApp --id search-field)"
RESULT="$("$OPENSKYDIVE_CLIENT" read --app FixtureApp --id result-label)"
echo "== client log"
grep -E "session.created|say |cmd |guide |overlay landed|error" "$LOG/openskydive-client.log" || true

POINT_CMD="$(grep -E 'cmd c_[0-9]+ ok point #[0-9]+ "Search here" +via=overlay' "$LOG/openskydive-client.log" | grep -c 'id=search-field' || true)"
AT="$(sed -n 's/.*guide point at \([0-9.]*,[0-9.]*\) rect .* label "Search here".*/\1/p' "$LOG/openskydive-client.log" | head -1)"
LANDED="$(sed -n 's/.*overlay landed at \([0-9.]*,[0-9.]*\) labels \["Search here"\].*/\1/p' "$LOG/openskydive-client.log" | head -1)"
ACTED="$(grep -cE 'cmd c_[0-9]+ .*(click|type) ' "$LOG/openskydive-client.log" || true)"
echo "== point cmd on search-field: $POINT_CMD; guide point at [$AT]; overlay landed at [$LANDED]"
echo "== acting lines that reached the client: $ACTED"
echo "== AX read-back: field=[$VALUE] result=[$RESULT]; frontmost before=[$FRONT_BEFORE] after=[$FRONT_AFTER]"

near() {  # two "x,y" points within 1 pt
  "$PY" -c 'import sys; a=[float(v) for v in sys.argv[1].split(",")]; b=[float(v) for v in sys.argv[2].split(",")]; sys.exit(0 if max(abs(a[0]-b[0]), abs(a[1]-b[1])) <= 1 else 1)' "$1" "$2"
}
if [ "$POINT_CMD" -ge 1 ] && [ -n "$AT" ] && [ -n "$LANDED" ] && near "$AT" "$LANDED" && [ "$ACTED" = "0" ] \
  && [ -z "$VALUE" ] && [ "$RESULT" = "No search yet" ] && [ "$FRONT_AFTER" = "$FRONT_BEFORE" ]; then
  echo "PASS"
else
  echo "FAIL"
  exit 1
fi
