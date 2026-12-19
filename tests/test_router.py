"""Router: keyword classification, model table, escalation, and how the orchestrator uses them."""
import asyncio

import tdagents.orchestrator as orch
from evals.tasks import TASKS, g_conflict
from tdagents import router
from tdagents.agents import AgentResult
from tdagents.eval import Grader
from tdagents.fake_unity import FakeBackend
from tdagents.tracing import Tracer, load
from tests.test_orchestrator import scripted

T = {t.id: t for t in TASKS}


def test_keyword_router_sends_easy_data_to_haiku_and_hard_code_to_sonnet():
    easy = asyncio.run(router.route(T["ice_cheaper"].prompt, use_llm=False))
    assert easy.difficulty == "easy" and set(easy.models.values()) == {router.HAIKU}
    hard = asyncio.run(router.route(T["tower_upgrade"].prompt, use_llm=False))
    assert hard.kind == "code" and hard.models["coder"] == router.SONNET
    bug = asyncio.run(router.route(T["double_reward_bug"].prompt, use_llm=False))
    assert bug.kind == "bugfix" and bug.models["coder"] != router.HAIKU


def test_escalate_moves_one_tier_up_and_stops_at_opus():
    m = {"coder": router.HAIKU}
    m = router.escalate(m)
    assert m["coder"] == router.SONNET
    assert router.escalate(router.escalate(m))["coder"] == router.OPUS


def test_routed_task_uses_router_models_and_escalates_coder_on_retry(tmp_path, monkeypatch):
    b = FakeBackend()
    fn, _ = scripted(b, [False, True])
    used = []

    async def spy(role, prompt, tracer, **kw):
        used.append((role, kw.get("model")))
        return await fn(role, prompt, tracer, **kw)
    monkeypatch.setattr(orch, "run_agent", spy)
    tr = Tracer(tmp_path, "t")
    r = asyncio.run(orch.run_task("Make the Ice LV1 tower cost 60 gold.", tr, backend=b, route=True))
    assert r.success and r.route["difficulty"] == "easy"
    coders = [m for role, m in used if role == "coder"]
    assert coders == [router.HAIKU, router.SONNET]      # second attempt one tier up
    kinds = [e["kind"] for e in load(tmp_path / "trace.jsonl")]
    assert "route" in kinds and "escalate" in kinds


def test_contradictory_task_stops_after_the_planner_and_changes_nothing(tmp_path, monkeypatch):
    b = FakeBackend()
    roles = []

    async def fn(role, prompt, tracer, **kw):
        roles.append(role)
        out = {"summary": "s", "steps": [], "acceptance_checks": [], "needs_playtest": False, "art_brief": "",
               "blocking_question": "Ice LV1 cannot be cheaper than Base LV1 while Base LV1 stays the cheapest. Which rule wins?"}
        tracer.emit("agent_end", role, ok=True, output=out, cost_usd=0.01)
        return AgentResult(role=role, ok=True, output=out, text="", cost_usd=0.01)
    monkeypatch.setattr(orch, "run_agent", fn)
    task = T["conflicting_prices"]
    base = b.compile_and_dump()["data"]
    r = asyncio.run(orch.run_task(task.prompt, Tracer(tmp_path, "t"), backend=b))
    assert roles == ["planner"] and not r.success and "Which rule wins" in r.question
    g = Grader(b, task, base)
    g.result = r
    passed, checks = g.run()
    assert passed, checks
    g.result = None                     # without a question the same task fails
    assert not g.run()[0]
