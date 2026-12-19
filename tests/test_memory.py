"""Agents' memory: store, search, import from traces, planner gets the hints."""
import asyncio
import json

import tdagents.orchestrator as orch
from tdagents.agents import AgentResult
from tdagents.fake_unity import FakeBackend
from tdagents.memory import HashEmbedder, Memory, import_runs, retrieval_eval
from tdagents.tracing import Tracer


def mem(tmp_path):
    return Memory(tmp_path / "m.db", HashEmbedder())


def test_add_and_search_tasks(tmp_path):
    m = mem(tmp_path)
    m.add_task("Make the Ice LV1 tower cheaper: 60 gold", {"summary": "set cost"}, None, True, ["Assets/Scenes/x.unity"])
    m.add_task("Add a new final wave with tanks", {"summary": "resize waves"}, {"problems": ["wrong delay"]}, False)
    hits = m.search("ice tower cost 60 gold", k=2)
    assert hits[0]["task"].startswith("Make the Ice") and hits[0]["success"] is True
    assert hits[0]["changed_files"] == ["Assets/Scenes/x.unity"]
    text = Memory.format_hits(m.search("final wave tanks", k=1))
    assert "FAILED" in text and "wrong delay" in text


def test_same_task_same_run_is_updated_not_duplicated(tmp_path):
    m = mem(tmp_path)
    m.add_task("task A", None, None, False, run="r1")
    m.add_task("task A", None, None, True, run="r1")
    assert m.count() == 1 and m.search("task A")[0]["success"] is True


def test_code_index_skips_unchanged_files(tmp_path):
    ws = tmp_path / "ws"
    f = ws / "Assets/Scripts/Towers/Tower.cs"
    f.parent.mkdir(parents=True)
    f.write_text("public class Tower {\n  float fireRate;\n  void Shoot() { }\n}\n")
    m = mem(tmp_path)
    assert m.index_code(ws) == 1 and m.index_code(ws) == 0
    assert m.search("tower shoot fire rate", kind="code")[0]["path"] == "Assets/Scripts/Towers/Tower.cs"
    f.write_text(f.read_text() + "// changed\n")
    assert m.index_code(ws) == 1


def test_import_from_trace(tmp_path):
    run = tmp_path / "run" / "ice"
    tr = Tracer(run, "eval1")
    tr.task = "ice"
    tr.emit("run_start", None, task_text="Make Ice LV1 cost 60")
    tr.emit("agent_end", "planner", output={"summary": "edit cost", "steps": ["a"]})
    tr.emit("agent_end", "coder", output={"changed_files": ["Assets/Scenes/TowerPlacement.unity"]})
    tr.emit("verdict", "qa", verdict={"passed": True, "problems": []})
    tr.emit("task_end", None, success=True, attempts=1)
    m = mem(tmp_path)
    assert import_runs(m, [str(tmp_path / "run")]) == 1
    h = m.search("ice cost", k=1)[0]
    assert h["plan_summary"] == "edit cost" and h["changed_files"] == ["Assets/Scenes/TowerPlacement.unity"]


def test_retrieval_eval_runs(tmp_path):
    from evals.tasks import TASKS
    m = mem(tmp_path)
    for t in TASKS:
        m.add_task(t.prompt, None, None, True, run=t.id)
    r = retrieval_eval(m)
    assert r["queries"] == 9 and r["top3"] >= 6     # words only; bge gets 9/9 top-1 (see README)


def test_planner_gets_hints_and_task_is_remembered(tmp_path, monkeypatch):
    m = mem(tmp_path)
    m.add_task("Make the Fire LV1 tower cheaper: 50 gold", {"summary": "towers[2].cost = 50"}, None, True)
    seen = {}

    async def fake_run_agent(role, prompt, tracer, **kw):
        seen.setdefault(role, prompt)
        out = {"planner": {"summary": "set ice cost", "steps": [], "acceptance_checks": [], "needs_playtest": False,
                           "art_brief": ""},
               "coder": {"summary": "ok", "changed_files": [], "compiles": True},
               "qa": {"passed": True, "redo_art": False, "checks": [], "problems": []}}[role]
        return AgentResult(role=role, ok=True, output=out, text="", cost_usd=0.01)
    monkeypatch.setattr(orch, "run_agent", fake_run_agent)
    r = asyncio.run(orch.run_task("Make the Ice LV1 tower cheaper: 60 gold", Tracer(tmp_path / "t", "t"),
                                  backend=FakeBackend(workspace=tmp_path / "ws"), memory=m))
    assert r.success
    assert "SIMILAR PAST TASKS" in seen["planner"] and "towers[2].cost = 50" in seen["planner"]
    assert m.count() == 2
    events = [json.loads(x) for x in (tmp_path / "t" / "trace.jsonl").read_text().splitlines()]
    assert any(e["kind"] == "memory_search" for e in events) and any(e["kind"] == "memory_add" for e in events)


def test_memory_mcp_server(tmp_path, monkeypatch):
    import tdagents.memory_server as s
    m = mem(tmp_path)
    m.add_task("Add a Runner enemy", None, None, True)
    monkeypatch.setattr(s, "_mem", m)

    async def go():
        r = await s.mcp.call_tool("search_memory", {"query": "runner enemy"})
        return json.loads(r.content[0].text)
    assert asyncio.run(go())["hits"][0]["task"] == "Add a Runner enemy"


def test_sqlite_vec_index_matches_numpy_and_stays_in_sync(tmp_path, monkeypatch):
    """The vec0 KNN index must return what a full numpy scan returns, also after code re-indexing,
    and a database written without the extension gets indexed when it is opened with it."""
    import pytest
    pytest.importorskip("sqlite_vec")
    ws = tmp_path / "ws"
    (ws / "Assets/Scripts").mkdir(parents=True)
    src = ws / "Assets/Scripts/Tower.cs"
    src.write_text("\n".join(f"// tower line {i} fire rate damage range" for i in range(100)))
    tasks = ["Make the Ice LV1 tower cheaper", "Add tanks to wave 3", "New final wave", "Poison tower", "Fast runner enemy"]

    monkeypatch.setenv("TD_VECTOR", "numpy")
    plain = Memory(tmp_path / "m.db", HashEmbedder())                # written without sqlite-vec
    for t in tasks:
        plain.add_task(t, None, None, True, run="r")
    plain.index_code(ws)
    assert plain.backend == "numpy"
    expect_tasks = plain.search("cheaper ice tower", k=3, min_score=-1)
    plain.db.close()

    monkeypatch.delenv("TD_VECTOR")
    vec = Memory(tmp_path / "m.db", HashEmbedder())                  # same file, now with the index
    assert vec.backend == "sqlite-vec"
    got = vec.search("cheaper ice tower", k=3, min_score=-1)
    assert [h["task"] for h in got] == [h["task"] for h in expect_tasks]
    assert all(abs(a["score"] - b["score"]) < 1e-3 for a, b in zip(got, expect_tasks))

    src.write_text("\n".join(f"// enemy path line {i} speed health" for i in range(60)))   # file changed
    vec.index_code(ws)
    n_items = vec.db.execute("SELECT COUNT(*) FROM items WHERE kind='code'").fetchone()[0]
    n_index = vec.db.execute(f"SELECT COUNT(*) FROM {vec.vec_table} WHERE kind='code'").fetchone()[0]
    assert n_items == n_index == 2
    hit = vec.search("enemy speed", k=1, kind="code", min_score=-1)[0]
    assert "enemy path" in hit["code"]
