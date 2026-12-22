"""Task queue: atomic claims, parallel workers, fallback to a stronger model, crash recovery."""
import asyncio
import json
import time

import tdagents.orchestrator as orch
from tdagents.agents import AgentResult
from tdagents.taskqueue import Queue, is_infra_error, model_for_try, run_workers


def test_model_chain():
    chain = ["claude-haiku-5-5", "claude-sonnet-5-6"]
    assert [model_for_try(chain, t) for t in (1, 2, 3)] == ["claude-haiku-5-5", "claude-sonnet-5-6", "claude-sonnet-5-6"]
    assert is_infra_error("ProcessError: rate_limit_error 429") and not is_infra_error("QA did not accept the work")


def test_two_workers_never_get_the_same_job(tmp_path):
    a, b = Queue(tmp_path / "q.db"), Queue(tmp_path / "q.db")      # two connections = two processes
    ids = [a.add(f"task {i}") for i in range(5)]
    got = []
    for i in range(6):
        j = (a, b)[i % 2].claim(f"w{i % 2}")
        if j:
            got.append(j["id"])
    assert sorted(got) == ids                                       # each job exactly once


def test_priority_first(tmp_path):
    q = Queue(tmp_path / "q.db")
    q.add("low")
    hi = q.add("urgent", priority=5)
    assert q.claim("w")["id"] == hi


def test_dead_worker_lease_expires_and_job_comes_back(tmp_path):
    q = Queue(tmp_path / "q.db")
    jid = q.add("t")
    assert q.claim("w1")["id"] == jid
    assert q.claim("w2") is None                                   # still leased
    q.db.execute("UPDATE jobs SET lease_until=? WHERE id=?", (time.time() - 1, jid))
    again = q.claim("w2")
    assert again["id"] == jid and again["worker"] == "w2" and again["tries"] == 2


def scripted_agents(plan):
    """plan[task] = list of outcomes per try: 'ok' | 'reject' | 'crash'."""
    calls = []

    async def fake_run_agent(role, prompt, tracer, model=None, **kw):
        task = prompt.split("TASK:\n", 1)[1].split("\n", 1)[0]
        calls.append((task, role, model))
        tries = sum(1 for t, r, _ in calls if t == task and r == "planner")
        outcome = plan[task][tries - 1]
        if outcome == "crash" and role == "planner":
            raise RuntimeError("Unity crashed")
        await asyncio.sleep(0.05)                                  # let the other worker run meanwhile
        out = {"planner": {"summary": "p", "steps": [], "acceptance_checks": [], "needs_playtest": False, "art_brief": ""},
               "coder": {"summary": "c", "changed_files": [], "compiles": True},
               "qa": {"passed": outcome == "ok", "redo_art": False, "checks": [], "problems": [] if outcome == "ok" else ["no"]}}[role]
        return AgentResult(role=role, ok=True, output=out, text="", cost_usd=0.01)
    return fake_run_agent, calls


def test_workers_run_in_parallel_with_fallback_and_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(orch.config, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr("tdagents.taskqueue.LEASE_S", 60)
    plan = {"easy": ["ok"], "hard": ["reject", "ok"], "flaky": ["crash", "ok"], "impossible": ["reject", "reject"]}
    fn, calls = scripted_agents(plan)
    monkeypatch.setattr(orch, "run_agent", fn)
    q = Queue(tmp_path / "q.db")
    for t in plan:
        q.add(t, ["claude-haiku-5-5", "claude-sonnet-5-6"])
    monkeypatch.setattr("tdagents.taskqueue.BACKOFF_S", 0)
    asyncio.run(run_workers(2, q, until_empty=True))
    jobs = {j["task"]: j for j in q.jobs()}
    assert jobs["easy"]["status"] == "done" and jobs["easy"]["tries"] == 1
    assert jobs["hard"]["status"] == "done" and jobs["hard"]["tries"] == 2
    assert json.loads(jobs["hard"]["history"])[1]["model"] == "claude-sonnet-5-6"   # fallback to the stronger model
    assert jobs["flaky"]["status"] == "done"                                         # crash -> retried
    assert jobs["impossible"]["status"] == "failed" and jobs["impossible"]["tries"] == 2
    assert jobs["easy"]["branch"] == "queue/job-%d" % jobs["easy"]["id"]
    workers = {json.loads(j["history"])[0]["worker"][:2] for j in jobs.values()}
    assert workers == {"w1", "w2"}                                                   # both workers did work
    hard_models = [m for t, r, m in calls if t == "hard" and r == "coder"]
    # try 1: three QA rounds on Haiku inside the orchestrator, then try 2 goes to Sonnet
    assert hard_models == ["claude-haiku-5-5"] * 3 + ["claude-sonnet-5-6"]



def test_blocking_unity_calls_do_not_stall_the_other_worker(tmp_path, monkeypatch):
    """Real Unity calls block for a minute (Dump before the task, git). Found on the first live run: worker 2
    never started while worker 1 waited for Unity. Both workers' slow calls must overlap in time."""
    from tdagents.fake_unity import FakeBackend
    monkeypatch.setattr(orch.config, "RUNS_DIR", tmp_path / "runs")
    fn, _ = scripted_agents({"a": ["ok"], "b": ["ok"]})
    monkeypatch.setattr(orch, "run_agent", fn)
    spans = []
    real = FakeBackend.save_base_dump

    def slow_dump(self):
        t = time.time()
        time.sleep(0.4)                                            # blocking, like subprocess.run(Unity)
        real(self)
        spans.append((t, time.time()))
    monkeypatch.setattr(FakeBackend, "save_base_dump", slow_dump)
    q = Queue(tmp_path / "q.db")
    q.add("a"), q.add("b")
    asyncio.run(run_workers(2, q, until_empty=True))
    assert {j["status"] for j in q.jobs()} == {"done"}
    (s1, e1), (s2, e2) = sorted(spans)
    assert s2 < e1                                                 # the second dump started before the first ended
