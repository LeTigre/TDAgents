"""Orchestration logic (retry with QA feedback, rollback) with scripted agents, no LLM."""
import asyncio

import tdagents.orchestrator as orch
from tdagents.agents import AgentResult
from tdagents.fake_unity import FakeBackend
from tdagents.tracing import Tracer, load
from tdagents.viewer import write_html


def scripted(backend, qa_answers):
    answers = list(qa_answers)
    prompts = []

    async def fake_run_agent(role, prompt, tracer, **kw):
        prompts.append((role, prompt))
        tracer.emit("agent_start", role, model="scripted", prompt=prompt)
        out = {"planner": {"summary": "s", "steps": ["x"], "acceptance_checks": ["cost 60"], "needs_playtest": False},
               "coder": {"summary": "set cost", "changed_files": [], "compiles": True}}.get(role)
        if role == "coder":
            backend.edit([{"target": "scene", "component": "TowerPlacer", "path": "towers.Array.data[4].cost",
                           "op": "set", "value": "60"}])
            tracer.emit("tool_call", role, tool="mcp__unity__edit_game_data", input={})
        if role == "qa":
            ok = answers.pop(0)
            out = {"passed": ok, "checks": [{"check": "cost", "passed": ok, "evidence": "e"}],
                   "problems": [] if ok else ["cost is wrong"]}
        tracer.emit("agent_end", role, ok=True, output=out, cost_usd=0.01)
        return AgentResult(role=role, ok=True, output=out, text="", cost_usd=0.01)
    return fake_run_agent, prompts


def test_retry_then_success(tmp_path, monkeypatch):
    b = FakeBackend()
    fn, prompts = scripted(b, [False, True])
    monkeypatch.setattr(orch, "run_agent", fn)
    tr = Tracer(tmp_path, "t")
    r = asyncio.run(orch.run_task("make ice cheaper", tr, max_attempts=3, backend=b))
    assert r.success and r.attempts == 2 and not r.rolled_back
    assert b.data["TowerPlacer"]["towers"][4]["cost"] == 60
    coder_prompts = [p for role, p in prompts if role == "coder"]
    assert "cost is wrong" in coder_prompts[1]          # QA feedback reaches the coder
    kinds = [e["kind"] for e in load(tmp_path / "trace.jsonl")]
    assert kinds.count("verdict") == 2 and "task_end" in kinds
    html = write_html(tmp_path).read_text()
    assert "SUCCESS" in html and "REJECTED" in html


def test_rollback_after_all_attempts_fail(tmp_path, monkeypatch):
    b = FakeBackend()
    fn, _ = scripted(b, [False, False])
    monkeypatch.setattr(orch, "run_agent", fn)
    r = asyncio.run(orch.run_task("make ice cheaper", Tracer(tmp_path, "t"), max_attempts=2, backend=b))
    assert not r.success and r.rolled_back
    assert b.data["TowerPlacer"]["towers"][4]["cost"] == 75   # change was undone


def test_artist_runs_first_and_again_only_when_qa_rejects_the_art(tmp_path, monkeypatch):
    b = FakeBackend()
    verdicts = [{"passed": False, "redo_art": True, "checks": [], "problems": ["texture is blue, not lava"]},
                {"passed": False, "redo_art": False, "checks": [], "problems": ["hand changed too"]},
                {"passed": True, "redo_art": False, "checks": [], "problems": []}]
    roles = []

    async def fake_run_agent(role, prompt, tracer, **kw):
        roles.append(role)
        out = {"planner": {"summary": "s", "steps": [], "acceptance_checks": [], "needs_playtest": False,
                           "art_brief": "lava texture for Fire LV1"},
               "artist": {"summary": "drew lava", "images": [], "applied_to": []},
               "coder": {"summary": "ok", "changed_files": [], "compiles": True},
               "qa": verdicts.pop(0) if role == "qa" else None}[role]
        if role == "artist" and roles.count("artist") == 2:
            assert "texture is blue" in prompt            # the artist sees why its art was rejected
        if role == "coder":
            assert "THE ARTIST ALREADY DID" in prompt
        return AgentResult(role=role, ok=True, output=out, text="", cost_usd=0.01)
    monkeypatch.setattr(orch, "run_agent", fake_run_agent)
    r = asyncio.run(orch.run_task("lava look", Tracer(tmp_path, "t"), max_attempts=3, backend=b))
    assert r.success and r.attempts == 3
    assert roles == ["planner", "artist", "coder", "qa", "artist", "coder", "qa", "coder", "qa"]
