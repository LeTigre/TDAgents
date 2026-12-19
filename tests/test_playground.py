"""Playground web page: run, live events, stop, undo. Scripted agents on the fake game, real HTTP."""
import json
import time
import urllib.error
import urllib.request

import tdagents.orchestrator as orch
from tdagents.fake_unity import FakeBackend
from tdagents.playground import Playground, demo_agents, serve


def _api(port, path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read()) if "json" in r.headers["Content-Type"] else r.read().decode()


def _wait(port, rid, until=lambda j: j["status"] != "running", timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = _api(port, f"/api/runs/{rid}/events")
        if until(j):
            return j
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def _start(tmp_path, monkeypatch, delay):
    b = FakeBackend()
    monkeypatch.setattr(orch, "run_agent", demo_agents(b, step_delay=delay))
    pg = Playground(lambda: b, tmp_path / "runs", demo=True)
    srv = serve(pg, port=0)
    return b, pg, srv, srv.server_address[1]


def test_run_retry_accept_and_undo(tmp_path, monkeypatch):
    b, pg, srv, port = _start(tmp_path, monkeypatch, 0)
    try:
        assert "TDAgents playground" in _api(port, "/")
        st = _api(port, "/api/state")
        assert st["demo"] and any(t["id"] == "ice_cheaper" for t in st["tasks"])
        rid = _api(port, "/api/run", {"task": "make ice cheaper", "models": {"coder": "claude-haiku-5-5"}})["id"]
        j = _wait(port, rid)
        assert j["status"] == "accepted" and j["result"]["attempts"] == 2      # demo QA rejects once
        kinds = [e["kind"] for e in j["events"]]
        assert kinds.count("verdict") == 2 and "tool_call" in kinds and "task_end" in kinds
        assert b.data["TowerPlacer"]["towers"][4]["cost"] == 60
        assert "Playground" in _api(port, f"/runs/{rid}/trace.html")
        assert _api(port, f"/api/runs/{rid}/events?after=3")["events"][0]["i"] == 3
        _api(port, f"/api/runs/{rid}/undo", {})
        assert b.data["TowerPlacer"]["towers"][4]["cost"] == 75
        assert _api(port, f"/api/runs/{rid}/events")["undone"]
        assert any(h["id"] == rid for h in _api(port, "/api/state")["history"])
    finally:
        srv.shutdown()


def test_stop_rolls_back_and_one_run_at_a_time(tmp_path, monkeypatch):
    b, pg, srv, port = _start(tmp_path, monkeypatch, 0.4)
    try:
        rid = _api(port, "/api/run", {"task": "make ice cheaper"})["id"]
        try:
            _api(port, "/api/run", {"task": "another"})
            raise AssertionError("second run must be refused")
        except urllib.error.HTTPError as e:
            assert e.code == 409
        _wait(port, rid, until=lambda j: b.data["TowerPlacer"]["towers"][4]["cost"] == 60)   # coder changed it
        assert _api(port, f"/api/runs/{rid}/stop", {})["stopped"]
        j = _wait(port, rid)
        assert j["status"] == "stopped"
        assert b.data["TowerPlacer"]["towers"][4]["cost"] == 75                                # back to checkpoint
    finally:
        srv.shutdown()
