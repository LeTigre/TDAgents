"""Event-driven queue: the outbox log, workers that wake on events (no polling), webhooks, the live stream."""
import asyncio
import json
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import tdagents.orchestrator as orch
from tdagents import events
from tdagents.taskqueue import Queue, post_job, run_workers, serve, worker
from test_taskqueue import scripted_agents


def types(q, job_id=None):
    return [e["type"] for e in q.events() if job_id is None or e["job_id"] == job_id]


def test_every_state_change_writes_an_event_in_the_same_transaction(tmp_path):
    q = Queue(tmp_path / "q.db")
    seen = []
    q.bus.subscribe(seen.append)
    jid = q.add("t", ["claude-haiku-5-5", "claude-sonnet-5-5"])
    job = q.claim("w1")
    assert q.finish(job, False, {"model": "claude-haiku-5-5", "error": "QA did not accept"}, retry=True) == "queued"
    job = q.claim("w1")
    q.finish(job, True, {"model": "claude-sonnet-5-5", "cost_usd": 0.02}, branch="queue/job-1")
    assert types(q, jid) == ["job.queued", "job.claimed", "job.retry", "job.claimed", "job.done"]
    retry = q.events()[2]["data"]
    assert retry["next_model"] == "claude-sonnet-5-5" and retry["try"] == 1
    assert [e["id"] for e in seen] == [e["id"] for e in q.events()]        # subscribers got the same events
    assert q.events()[-1]["data"]["branch"] == "queue/job-1"


def test_a_failed_transaction_leaves_no_event(tmp_path):
    q = Queue(tmp_path / "q.db")
    seen = []
    q.bus.subscribe(seen.append)
    with pytest.raises(TypeError):
        q.finish({"id": 999, "tries": 1, "max_tries": 1, "models": "[]"}, True, {})   # no such job
    assert q.events() == [] and seen == []


def test_lease_expiry_is_an_event(tmp_path):
    q = Queue(tmp_path / "q.db")
    jid = q.add("t")
    q.claim("w1")
    q.db.execute("UPDATE jobs SET lease_until=? WHERE id=?", (time.time() - 1, jid))
    q.claim("w2")
    assert types(q) == ["job.queued", "job.claimed", "job.lease_expired", "job.claimed"]
    assert q.events()[2]["data"]["worker"] == "w1"


def test_idle_worker_wakes_on_the_event_not_on_a_timer(tmp_path, monkeypatch):
    """The safety re-check is 30 s; the job added from another thread must start within a fraction of a second."""
    monkeypatch.setattr(orch.config, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(events, "RECONCILE_S", 30)
    fn, _ = scripted_agents({"late": ["ok"]})
    monkeypatch.setattr(orch, "run_agent", fn)
    q = Queue(tmp_path / "q.db")

    async def scenario():
        w = asyncio.create_task(worker(1, q, until_empty=False, on_event=lambda m: None))
        await asyncio.sleep(0.3)                                   # the worker is idle now
        added = time.time()
        threading.Thread(target=q.add, args=("late",)).start()     # like POST /jobs from the HTTP thread
        while not any(e["type"] == "job.claimed" for e in q.events()):
            await asyncio.sleep(0.01)
            assert time.time() - added < 5, "worker did not wake up"
        claimed = next(e for e in q.events() if e["type"] == "job.claimed")["ts"]
        while q.pending():
            await asyncio.sleep(0.01)
        w.cancel()
        return claimed - added
    assert asyncio.run(scenario()) < 0.5


def test_workers_leave_as_soon_as_the_last_job_ends(tmp_path, monkeypatch):
    """until_empty: the idle worker learns from job.done that nothing is left, it does not wait for the timer."""
    monkeypatch.setattr(orch.config, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(events, "RECONCILE_S", 30)
    fn, _ = scripted_agents({"only": ["ok"]})
    monkeypatch.setattr(orch, "run_agent", fn)
    q = Queue(tmp_path / "q.db")
    q.add("only")
    t0 = time.time()
    asyncio.run(run_workers(2, q, until_empty=True))
    assert time.time() - t0 < 10 and q.jobs()[0]["status"] == "done"


class Receiver:
    """A webhook endpoint that answers 500 to the first `fail` requests."""

    def __init__(self, fail=0):
        self.got, self.fail, self.calls = [], fail, 0
        rec = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                rec.calls += 1
                ok = rec.calls > rec.fail
                if ok:
                    rec.got.append((int(self.headers["X-TD-Event-Id"]), body["type"]))
                self.send_response(200 if ok else 500)
                self.send_header("Content-Length", "0")
                self.end_headers()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/hook"


def test_webhook_gets_every_event_in_order_after_failures_and_a_restart(tmp_path):
    q = Queue(tmp_path / "q.db")
    rec = Receiver(fail=2)
    hooks = events.Webhooks(q.path, q.bus, max_backoff_s=0.2)
    hooks.subscribe("ci", rec.url)
    hooks.start()
    a = q.add("a")
    q.finish(q.claim("w"), True, {"model": "m"}, branch="queue/job-1")
    deadline = time.time() + 10
    while len(rec.got) < 3 and time.time() < deadline:
        time.sleep(0.05)
    hooks.stop()
    assert rec.got == [(e["id"], e["type"]) for e in q.events()]            # all three, in order, after 2 failures
    assert hooks.subscribers()[0]["cursor"] == q.events()[-1]["id"]
    # the dispatcher is down while a job is queued; after the restart it sends only what it missed
    b = q.add("b")
    again = events.Webhooks(q.path, q.bus)
    again.subscribe("ci", rec.url)                                           # same name keeps the cursor
    assert again.deliver_once() == 1
    assert [t for _, t in rec.got] == ["job.queued", "job.claimed", "job.done", "job.queued"]
    assert {e[0] for e in rec.got} == {e["id"] for e in q.events()} and a != b


def test_http_intake_and_live_event_stream(tmp_path):
    q = Queue(tmp_path / "q.db")
    srv = serve(q, port=0)
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        stream = urllib.request.urlopen(url + "/events", timeout=5)
        stream.readline()                                         # ": keep-alive" (nothing in the log yet)
        jid = post_job("Make the Ice LV1 tower cost 60", ["claude-haiku-5-5"], url=url)
        lines = []
        while not lines or lines[-1] != b"\n" or len(lines) < 4:
            lines.append(stream.readline())
        text = b"".join(lines).decode()
        assert "event: job.queued" in text and f'"job_id": {jid}' in text
        assert q.jobs()[0]["task"] == "Make the Ice LV1 tower cost 60"
        bad = urllib.request.Request(url + "/jobs", data=b'{"task": ""}', method="POST")
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(bad, timeout=5)
        assert err.value.code == 400
        assert post_job("x", ["m"], url="http://127.0.0.1:9") is None      # no server -> caller writes the file
    finally:
        srv.shutdown()
