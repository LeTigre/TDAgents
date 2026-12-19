"""Level layout: rules, numbers, the fake game's road rebuild, the grader and the orchestrator handing the task
to the level designer."""
import asyncio
import json

import tdagents.orchestrator as orch
from evals.tasks import TASKS
from tdagents import level as lv
from tdagents.agents import AgentResult
from tdagents.eval import Grader
from tdagents.fake_unity import FakeBackend
from tdagents.tracing import Tracer

T = {t.id: t for t in TASKS}
LONG = [[1, 4], [1, 0], [4, 0], [4, 6], [6, 6], [6, 1], [9, 1], [9, 6]]


def base_level():
    return FakeBackend().data["level"]


def test_current_layout_and_numbers():
    L = base_level()
    assert lv.corners_now(L) == [[3, 4], [3, 1], [8, 1], [8, 6]]
    m = lv.metrics(L, lv.corners_now(L))
    assert m == {**m, "corners": 4, "road_cells": 20, "buildable_cells": 76, "road_length_in_field": 100}
    rows = lv.ascii_map(L, lv.corners_now(L)).splitlines()
    assert rows[4].endswith(">###+....#...") or ">###+" in rows[4]      # entry row 4 drawn with '>'


def test_rules_reject_bad_layouts_with_reasons():
    L = base_level()
    assert lv.validate(L, LONG) == []
    assert "even number" in lv.validate(L, [[3, 4], [3, 1], [8, 1]])[0]
    assert "entry row" in " ".join(lv.validate(L, [[3, 3], [3, 1], [8, 1], [8, 6]]))
    assert "not a turn" in " ".join(lv.validate(L, [[3, 4], [5, 4], [5, 1], [8, 1], [8, 6], [9, 6]]))
    crossing = [[6, 4], [6, 1], [2, 1], [2, 6], [9, 6], [9, 6]]
    assert lv.validate(L, crossing)
    side_by_side = [[5, 4], [5, 2], [8, 2], [8, 3], [6, 3], [6, 6]]
    assert any("side by side" in e or "crosses" in e for e in lv.validate(L, side_by_side))


def test_fake_set_level_then_grader_passes_and_baseline_fails():
    b = FakeBackend()
    base = b.compile_and_dump()["data"]
    _, rows = Grader(b, T["longer_road"], base).run()
    assert not all(r["passed"] for r in rows)                      # the untouched game fails the task
    r = b.set_level(LONG)
    assert r["ok"] and r["level"]["road_length_in_field"] == 160
    assert b.set_level([[3, 3]])["ok"] is False                    # invalid: nothing changes
    passed, rows = Grader(b, T["longer_road"], base).run()
    assert passed, [x for x in rows if not x["passed"]]


def test_mcp_tools_show_and_change_the_level():
    import tdagents.mcp_server as m

    async def go():
        info = json.loads((await m.mcp.call_tool("show_level", {})).content[0].text)
        assert info["corner_cells"] == [[3, 4], [3, 1], [8, 1], [8, 6]] and "map" in info and "rules" in info
        bad = json.loads((await m.mcp.call_tool("set_level_path", {"corners": [[3, 3], [3, 1]]})).content[0].text)
        assert bad["ok"] is False and bad["problems"]
        prev = json.loads((await m.mcp.call_tool("level_preview", {})).content[0].text)
        assert prev["ok"] and prev["png"].endswith(".png")
    asyncio.run(go())


def test_planner_hands_level_work_to_the_level_designer(tmp_path, monkeypatch):
    b = FakeBackend()
    roles = []

    async def fake(role, prompt, tracer, **kw):
        roles.append(role)
        if role == "level_designer":
            b.set_level(LONG)
        out = {"planner": {"summary": "s", "steps": [], "acceptance_checks": [], "needs_playtest": True,
                           "art_brief": "", "blocking_question": "", "worker": "level_designer"},
               "level_designer": {"summary": "longer road", "corners": LONG, "numbers": "160", "measurements": []},
               "qa": {"passed": True, "checks": [], "problems": [], "redo_art": False}}[role]
        return AgentResult(role=role, ok=True, output=out, text="", cost_usd=0.0)
    monkeypatch.setattr(orch, "run_agent", fake)
    r = asyncio.run(orch.run_task(T["longer_road"].prompt, Tracer(tmp_path, "t"), backend=b))
    assert r.success and roles == ["planner", "level_designer", "qa"]
    assert lv.corners_now(b.data["level"]) == LONG


def test_keyword_router_sends_the_level_task_to_the_level_kind():
    from tdagents import router
    k, d, _ = router.classify_keywords(T["longer_road"].prompt)
    assert (k, d) == ("level", "hard")
    assert router.classify_keywords(T["balance_waves"].prompt)[0] == "balance"
