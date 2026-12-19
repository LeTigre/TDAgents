#!/bin/bash
# Event-driven queue demo without Claude or Unity (scripted agents on the fake game):
# queue server with 2 workers, 3 jobs posted over HTTP, a live /events stream, and a webhook
# that fails twice before it accepts. Output goes to reports/queue_events_demo/.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=reports/queue_events_demo
TMP=$(mktemp -d)
mkdir -p "$OUT"
export TD_QUEUE_DB=$TMP/queue.db TD_RUNS=$TMP/runs TD_BACKEND=fake TD_WORKSPACE=$TMP/ws/TowerDefence
PORT=${TD_QUEUE_PORT:-8792}
export TD_QUEUE_URL=http://127.0.0.1:$PORT
PY=${PYTHON:-.venv/bin/python}
"$PY" scripts/webhook_receiver.py "$OUT/webhook.log" 8799 2 & RP=$!
"$PY" -m tdagents.taskqueue serve --demo -n 2 --port "$PORT" --webhook ci=http://127.0.0.1:8799/hook > "$OUT/server.log" 2>&1 & SP=$!
trap 'kill $RP $SP ${CP:-} 2>/dev/null || true' EXIT
for i in $(seq 50); do curl -sf "$TD_QUEUE_URL/jobs" >/dev/null && break; sleep 0.2; done
curl -sN "$TD_QUEUE_URL/events" > "$OUT/events_stream.txt" & CP=$!
{
  "$PY" -m tdagents.taskqueue add "Make the Ice LV1 tower cost 60"
  "$PY" -m tdagents.taskqueue add "Make the Ice LV1 tower cost 60, urgent" --priority 5
  "$PY" -m tdagents.taskqueue add "Make the Ice LV1 tower cost 60 again"
} > "$OUT/add.txt"
for i in $(seq 120); do
  left=$(curl -s "$TD_QUEUE_URL/jobs" | "$PY" -c "import json,sys; print(sum(j['status'] in ('queued','running') for j in json.load(sys.stdin)))")
  [ "$left" = 0 ] && break
  sleep 0.5
done
sleep 2   # let the webhook catch up
curl -s "$TD_QUEUE_URL/subscribers" > "$OUT/subscribers.json"
"$PY" -m tdagents.taskqueue status > "$OUT/status.txt"
echo "done: $OUT"
