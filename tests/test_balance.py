"""Balance: the fake playtest's toy economy, the balance grader, and the planner handing work to the balancer."""
import asyncio

import tdagents.orchestrator as orch
from evals.tasks import TASKS
from tdagents.agents import AgentResult
from tdagents.eval import Grader
from tdagents.fake_unity import FakeBackend
from tdagents.tracing import Tracer, load

T = {t.id: t for t in TASKS}


def harder(b, factor):
    edits = []
    for i, w in enumerate(b.data["WaveSpawner"]["waves"]):
        for j, g in enumerate(w["groups"]):
            edits.append({"target": "scene", "component": "WaveSpawner", "op": "set",
                          "path": f"waves.Array.data[{i}].groups.Array.data[{j}].healthMultiplier",
                          "value": str(round(g["healthMultiplier"] * factor, 3))})
    assert b.edit(edits)["ok"]


def test_toy_economy_untouched_game_is_easy_and_weak_bot_is_worse():
    b = FakeBackend()
    strong, weak = b.playtest(bot_skill=1.0), b.playtest(bot_skill=0.5)
    assert strong["outcome"] == "victory" and strong["lives_left"] == 20
    assert weak["lives_left"] < strong["lives_left"]


def test_balance_grader_fails_on_baseline_and_passes_on_a_tuned_game():
    b = FakeBackend()
    task = T["balance_waves"]
    base = b.compile_and_dump()["data"]
    assert not Grader(b, task, base).run()[0]
    harder(b, 1.8)
    passed, checks = Grader(b, task, base).run()
    assert passed, [c for c in checks if not c["passed"]]
    harder(b, 2.0)                                     # far too hard: the good player loses too
    assert not Grader(b, task, base).run()[0]


def test_planner_can_hand_the_task_to_the_balancer(tmp_path, monkeypatch):
    b = FakeBackend()
    roles = []

    async def fn(role, prompt, tracer, **kw):
        roles.append(role)
        out = {"planner": {"summary": "s", "steps": ["measure", "tune"], "acceptance_checks": ["5..15 lives"],
                           "needs_playtest": True, "art_brief": "", "blocking_question": "", "worker": "balancer"},
               "balancer": {"summary": "x1.8 health", "changed_files": [], "compiles": True, "measurements": []},
               "qa": {"passed": True, "redo_art": False, "checks": [], "problems": []}}[role]
        if role == "balancer":
            harder(b, 1.8)
        tracer.emit("agent_end", role, ok=True, output=out, cost_usd=0.01)
        return AgentResult(role=role, ok=True, output=out, text="", cost_usd=0.01)
    monkeypatch.setattr(orch, "run_agent", fn)
    r = asyncio.run(orch.run_task(T["balance_waves"].prompt, Tracer(tmp_path, "t"), backend=b))
    assert r.success and roles == ["planner", "balancer", "qa"]
    assert any(e["kind"] == "assign" and e.get("worker") == "balancer" for e in load(tmp_path / "trace.jsonl"))
