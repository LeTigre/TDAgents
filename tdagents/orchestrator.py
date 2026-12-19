"""Orchestrator: plan -> code -> QA, retry with QA feedback, roll back on failure.

The control flow is plain Python on purpose: retries, budgets and rollbacks are
deterministic and visible in the trace, the LLM only does the work inside each step.

  python -m tdagents.orchestrator "Add a new tower ..."
"""
from __future__ import annotations

import argparse
import asyncio
import json
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import config
from .agents import AgentResult, run_agent
from .router import escalate, route as route_task
from .tracing import Tracer
from .unity import get_backend


@dataclass
class TaskResult:
    task: str
    success: bool
    attempts: int
    cost_usd: float
    seconds: float
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    commit: str | None
    rolled_back: bool
    qa_verdict: dict | None
    agents: list[dict] = field(default_factory=list)
    error: str | None = None
    question: str | None = None      # the planner stopped: the task needs a decision from the user
    route: dict | None = None        # what the router chose (kind, difficulty, models)


# Several queue workers share one Memory (one SQLite connection): one thread at a time.
_MEMORY_LOCK = threading.Lock()


def _j(x) -> str:
    return json.dumps(x, ensure_ascii=False, indent=1)


async def run_task(task: str, tracer: Tracer, max_attempts: int = 3, budget_usd: float = 12.0,
                   backend=None, models: dict | None = None, memory=None, route: bool = False) -> TaskResult:
    """models: per-role model override (the queue uses it for fallback); memory: a Memory to look up
    similar past tasks for the planner and to remember this one afterwards; route: let the router pick
    the models from the task (explicit models still win) and move the coder a tier up on every retry."""
    backend = backend or get_backend()
    ws = Path(backend.ws)
    t0 = time.time()
    results: list[AgentResult] = []

    def spent() -> float:
        return sum(r.cost_usd for r in results)

    chosen: dict = dict(models or {})
    route_info = None
    if route:
        rt = await route_task(task, tracer)
        chosen = {**rt.models, **(models or {})}
        route_info = {"kind": rt.kind, "difficulty": rt.difficulty, "models": dict(chosen), "by": rt.by,
                      "reason": rt.reason}
        results.append(AgentResult(role="router", ok=True, output=route_info, text="", cost_usd=rt.cost_usd))

    async def agent(role: str, prompt: str) -> AgentResult:
        r = await run_agent(role, prompt, tracer, workspace=ws, model=chosen.get(role))
        results.append(r)
        return r

    # Git, Unity and embeddings block for seconds to minutes. They run in a thread so that other queue
    # workers in this event loop keep going (each worker has its own Unity copy and lock).
    base = await asyncio.to_thread(backend.checkpoint, "checkpoint before task")
    tracer.emit("checkpoint", None, commit=base, task_text=task)
    if hasattr(backend, "save_base_dump"):
        await asyncio.to_thread(backend.save_base_dump)   # show_changes lists game-data changes against this

    planner_prompt = f"TASK:\n{task}\n\nWrite the plan."
    if memory is not None:
        def look_up():
            with _MEMORY_LOCK:
                return memory.index_code(ws), memory.search(task, k=3)
        reindexed, hits = await asyncio.to_thread(look_up)
        tracer.emit("memory_search", "planner", query=task, embedder=memory.emb.name, code_files_reindexed=reindexed,
                    hits=[{k: h[k] for k in ("task", "score", "success")} for h in hits])
        if hits:
            planner_prompt = f"TASK:\n{task}\n\n{memory.format_hits(hits)}\n\nWrite the plan."
    plan = await agent("planner", planner_prompt)
    if not plan.ok:
        return await _finish(task, tracer, backend, base, results, t0, False, 0, None, f"planner failed: {plan.error}",
                       memory=memory, plan=None, route=route_info)
    question = (plan.output.get("blocking_question") or "").strip()
    if question:
        # a review gate before any change: a contradictory task goes back to the user, not to the coder
        tracer.emit("needs_clarification", "planner", question=question)
        return await _finish(task, tracer, backend, base, results, t0, False, 0, None, "needs clarification",
                             memory=None, plan=None, question=question, route=route_info)
    # the planner matches the task to an agent: code/content -> coder, a measured play target -> balancer,
    # a new map layout -> level_designer
    worker = plan.output.get("worker") if plan.output.get("worker") in ("coder", "balancer", "level_designer") else "coder"
    tracer.emit("assign", "planner", worker=worker)
    art_brief = (plan.output.get("art_brief") or "").strip()
    art = None

    feedback = ""
    verdict = None
    attempt = 0
    for attempt in range(1, max_attempts + 1):
        if spent() > budget_usd:
            tracer.emit("budget_stop", None, spent=spent(), budget=budget_usd)
            break
        tracer.emit("attempt", None, n=attempt)
        if route and attempt > 1 and worker not in (models or {}):
            chosen = escalate(chosen, worker)
            tracer.emit("escalate", "router", role=worker, model=chosen[worker], attempt=attempt)
        if art_brief and (attempt == 1 or (verdict or {}).get("redo_art")):
            artist_prompt = f"TASK:\n{task}\n\nART BRIEF (from the planner):\n{art_brief}"
            if attempt > 1:
                artist_prompt += "\n\nQA rejected the art of the previous attempt. QA problems:\n" + feedback
            art = await agent("artist", artist_prompt)
        coder_prompt = f"TASK:\n{task}\n\nPLAN:\n{_j(plan.output)}"
        if art is not None:
            coder_prompt += ("\n\nTHE ARTIST ALREADY DID THE ART PART (do not redo it, build on it):\n"
                             + (_j(art.output) if art.output else f"artist failed: {art.error}"))
        if feedback:
            coder_prompt += ("\n\nThis is attempt %d. QA rejected the previous attempt. The previous changes "
                             "are still in the project; fix them. QA problems:\n%s" % (attempt, feedback))
        coder = await agent(worker, coder_prompt)
        qa_prompt = (f"TASK:\n{task}\n\nACCEPTANCE CHECKS (from the planner):\n{_j(plan.output.get('acceptance_checks'))}"
                     f"\nPlanner says playtest needed: {plan.output.get('needs_playtest')}")
        if art is not None:
            qa_prompt += f"\n\nARTIST REPORT:\n{_j(art.output) if art.output else art.error}"
        qa_prompt += f"\n\n{worker.upper()} REPORT:\n{_j(coder.output) if coder.output else coder.error}\n\nVerify the task."
        qa = await agent("qa", qa_prompt)
        verdict = qa.output
        tracer.emit("verdict", "qa", attempt=attempt, verdict=verdict, error=qa.error)
        if qa.ok and verdict and verdict.get("passed"):
            return await _finish(task, tracer, backend, base, results, t0, True, attempt, verdict,
                           memory=memory, plan=plan.output, route=route_info)
        feedback = "\n".join(f"- {p}" for p in (verdict or {}).get("problems", [])) or (qa.error or "QA failed")
    return await _finish(task, tracer, backend, base, results, t0, False, attempt, verdict, "QA did not accept the work",
                   memory=memory, plan=plan.output, route=route_info)


async def _finish(*a, **kw) -> TaskResult:
    return await asyncio.to_thread(_finish_sync, *a, **kw)


def _finish_sync(task, tracer, backend, base, results, t0, success, attempts, verdict, error=None,
                 memory=None, plan=None, question=None, route=None) -> TaskResult:
    commit, rolled, changed = None, False, []
    if success:
        commit = backend.checkpoint(f"agents: {task[:60]}")
        tracer.emit("checkpoint", None, commit=commit, label="task accepted")
        changed = backend.changed_files(base, commit) if hasattr(backend, "changed_files") else []
    else:
        backend.rollback(base)
        rolled = True
        tracer.emit("rollback", None, to=base, reason=error)
    r = TaskResult(task=task, success=success, attempts=attempts,
                   cost_usd=round(sum(x.cost_usd for x in results), 4), seconds=round(time.time() - t0, 1),
                   input_tokens=sum(x.input_tokens + x.cache_read_tokens for x in results),
                   output_tokens=sum(x.output_tokens for x in results),
                   cache_read_tokens=sum(x.cache_read_tokens for x in results),
                   commit=commit, rolled_back=rolled, qa_verdict=verdict,
                   agents=[{k: v for k, v in asdict(x).items() if k not in ("text", "extra")} for x in results],
                   error=error, question=question, route=route)
    tracer.emit("task_end", None, success=success, attempts=attempts, cost_usd=r.cost_usd, seconds=r.seconds)
    if memory is not None and plan is not None:
        # remember both outcomes: a failure with QA's reasons is a useful warning next time
        with _MEMORY_LOCK:
            memory.add_task(task, plan, verdict, success, changed, attempts, run=tracer.run_id)
        tracer.emit("memory_add", None, success=success, changed_files=changed)
    return r


def main():
    ap = argparse.ArgumentParser(description="Run one task with the agent team")
    ap.add_argument("task")
    ap.add_argument("--attempts", type=int, default=3)
    ap.add_argument("--no-memory", action="store_true", help="do not use or update the agents' memory")
    ap.add_argument("--route", action="store_true", help="let the router pick a model per role")
    a = ap.parse_args()
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    tracer = Tracer(config.RUNS_DIR / run_id, run_id)
    tracer.task = "adhoc"
    tracer.emit("run_start", None, kind_of_run="single", task_text=a.task, models=config.MODELS)
    memory = None
    if not a.no_memory:
        from .memory import Memory
        memory = Memory()
    res = asyncio.run(run_task(a.task, tracer, a.attempts, memory=memory, route=a.route))
    (tracer.dir / "result.json").write_text(_j(asdict(res)))
    from .viewer import write_html
    html = write_html(tracer.dir)
    print(_j({k: v for k, v in asdict(res).items() if k != "agents"}))
    print("trace:", html)


if __name__ == "__main__":
    main()
