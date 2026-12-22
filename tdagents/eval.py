"""Eval runner: runs the agent team on every task from evals/tasks.py, grades the
result independently, and writes runs/<eval_id>/report.md + index.html.

  python -m tdagents.eval                      # all tasks
  python -m tdagents.eval --tasks ice_cheaper,lives_bug --model claude-sonnet-5-6
  python -m tdagents.eval --check-graders      # graders must FAIL on the untouched project
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import statistics
import time
import uuid
from dataclasses import asdict
from pathlib import Path

from evals.tasks import TASKS, Task

from . import config
from .orchestrator import run_task
from .tracing import Tracer
from .unity import get_backend
from .viewer import write_html

HIDDEN = config.ROOT / "evals" / "hidden_tests"


class Grader:
    """Independent checks after the agents finished (never shown to the agents)."""

    def __init__(self, backend, task: Task, base: dict):
        self.b, self.task, self.base = backend, task, base
        if task.hidden_tests:
            dst = Path(backend.ws) / "Assets" / "Tests" / "Editor"
            dst.mkdir(parents=True, exist_ok=True)
            for f in task.hidden_tests:
                shutil.copy(HIDDEN / f, dst / f)
        r = backend.compile_and_dump()
        self.compiled = r["ok"]
        self.compile_errors = r.get("compile_errors")
        self.data = r.get("data") or {}
        self._play: dict = {}
        self.unity_seconds = r.get("seconds", 0)

    def playtest(self, **kw) -> dict:
        key = json.dumps(kw, sort_keys=True)
        if key not in self._play:
            if not self.compiled:
                self._play[key] = {"ok": False, "error": "does not compile"}
            else:
                t = time.time()
                self._play[key] = self.b.playtest(**kw)
                self.unity_seconds += time.time() - t
        return self._play[key]

    def tests(self, flt: str) -> dict:
        t = time.time()
        r = self.b.run_tests(flt)
        self.unity_seconds += time.time() - t
        return r

    def run(self) -> tuple[bool, list[dict]]:
        try:
            checks = self.task.grade(self)
        except Exception as e:  # a crash in grading = failed task (e.g. missing data)
            checks = [("grader ran", False, f"{type(e).__name__}: {e}")]
        rows = [{"check": c, "passed": bool(p), "detail": d if isinstance(d, (str, int, float, type(None))) else
                 json.dumps(d, ensure_ascii=False)[:300]} for c, p, d in checks]
        return all(r["passed"] for r in rows), rows


def prepare(backend, task: Task) -> dict:
    backend.rollback("baseline")
    if task.setup:
        task.setup(Path(backend.ws))
        backend.checkpoint(f"eval setup for {task.id}")
    base = backend.compile_and_dump()
    if not base["ok"]:
        raise RuntimeError(f"baseline for {task.id} does not compile: {base}")
    return base["data"]


async def run_eval(task_ids: list[str] | None, label: str, attempts: int, memory=None, route: bool = False) -> Path:
    """memory=None (default) keeps the eval clean: no hints from earlier runs of the same tasks."""
    backend = get_backend()
    eval_id = time.strftime("%Y%m%d-%H%M%S") + "-" + label
    root = config.RUNS_DIR / eval_id
    root.mkdir(parents=True)
    tasks = [t for t in TASKS if not task_ids or t.id in task_ids]
    rows = []
    for task in tasks:
        print(f"== {task.id}", flush=True)
        tdir = root / task.id
        tracer = Tracer(tdir, eval_id)
        tracer.task = task.id
        tracer.emit("run_start", None, task_text=task.prompt, models=config.MODELS, eval=eval_id)
        base = prepare(backend, task)
        res = await run_task(task.prompt, tracer, max_attempts=attempts, backend=backend, memory=memory, route=route)
        t = time.time()
        grader = Grader(backend, task, base)
        grader.result = res          # judgement tasks grade the outcome itself (did the team ask?)
        passed, checks = grader.run()
        grade_s = round(time.time() - t, 1)
        tracer.emit("grade", None, passed=passed, checks=checks, seconds=grade_s)
        write_html(tdir, f"{task.id}: {'PASS' if passed else 'FAIL'}")
        qa_passed = bool(res.qa_verdict and res.qa_verdict.get("passed"))
        row = {"task": task.id, "kind": task.kind, "difficulty": task.difficulty, "passed": passed,
               "qa_passed": qa_passed, "attempts": res.attempts, "cost_usd": res.cost_usd,
               "seconds": res.seconds, "input_tokens": res.input_tokens, "output_tokens": res.output_tokens,
               "cache_read_tokens": res.cache_read_tokens,
               "checks": checks, "agents": res.agents, "error": res.error, "grade_seconds": grade_s,
               "question": res.question, "route": res.route}
        rows.append(row)
        (tdir / "result.json").write_text(json.dumps(row, ensure_ascii=False, indent=1))
        print(f"   {'PASS' if passed else 'FAIL'}  qa={qa_passed}  ${res.cost_usd:.2f}  {res.seconds:.0f}s  "
              f"attempts={res.attempts}", flush=True)
    backend.rollback("baseline")
    summary = summarize(rows, eval_id)
    (root / "results.json").write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1))
    (root / "report.md").write_text(report_md(summary, rows))
    (root / "index.html").write_text(report_html(summary, rows))
    print(json.dumps(summary, indent=1))
    return root


def summarize(rows, eval_id):
    n = len(rows)
    ok = [r for r in rows if r["passed"]]
    return {
        "eval": eval_id, "models": config.MODELS, "tasks": n, "passed": len(ok),
        "success_rate": round(len(ok) / n, 3) if n else 0,
        "total_cost_usd": round(sum(r["cost_usd"] for r in rows), 2),
        "cost_per_task_usd": round(sum(r["cost_usd"] for r in rows) / n, 3) if n else 0,
        "median_minutes": round(statistics.median(r["seconds"] for r in rows) / 60, 1) if n else 0,
        "total_minutes": round(sum(r["seconds"] for r in rows) / 60, 1),
        "tokens_in": sum(r["input_tokens"] for r in rows), "tokens_out": sum(r["output_tokens"] for r in rows),
        # input tokens served from the prompt cache (system prompt, tool list, earlier turns): ~10% of the price
        "cache_share": round(sum(r.get("cache_read_tokens", 0) for r in rows) / max(1, sum(r["input_tokens"] for r in rows)), 3),
        "first_try": sum(1 for r in ok if r["attempts"] == 1),
        "qa_agreement": round(sum(r["qa_passed"] == r["passed"] for r in rows) / n, 3) if n else 0,
        "qa_false_accepts": sum(1 for r in rows if r["qa_passed"] and not r["passed"]),
    }


def report_md(s, rows) -> str:
    out = [f"# Eval {s['eval']}", "", f"Models: {s['models']}", "",
           f"**{s['passed']}/{s['tasks']} tasks passed ({s['success_rate'] * 100:.0f}%)**, "
           f"{s['first_try']} on the first attempt. Total cost ${s['total_cost_usd']} "
           f"(${s['cost_per_task_usd']} per task), median {s['median_minutes']} min per task. "
           f"QA agreed with the independent grader in {s['qa_agreement'] * 100:.0f}% of tasks, "
           f"false accepts: {s['qa_false_accepts']}. {s['cache_share'] * 100:.0f}% of input tokens came from the "
           f"prompt cache.", "",
           "| task | kind | difficulty | result | QA verdict | attempts | cost | time | tokens in/out |",
           "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        out.append(f"| {r['task']} | {r['kind']} | {r['difficulty']} | {'✅ pass' if r['passed'] else '❌ fail'} | "
                   f"{'accept' if r['qa_passed'] else 'reject'} | {r['attempts']} | ${r['cost_usd']:.2f} | "
                   f"{r['seconds'] / 60:.1f} min | {r['input_tokens']:,} / {r['output_tokens']:,} |")
    out += ["", "## Failed checks", ""]
    for r in rows:
        for c in r["checks"]:
            if not c["passed"]:
                out.append(f"- **{r['task']}**: {c['check']} → {c['detail']}")
    return "\n".join(out) + "\n"


def report_html(s, rows) -> str:
    from html import escape as e
    trs = "".join(
        f"<tr><td><a href='{r['task']}/trace.html'>{e(r['task'])}</a></td><td>{r['kind']}</td><td>{r['difficulty']}</td>"
        f"<td class={'ok' if r['passed'] else 'bad'}>{'PASS' if r['passed'] else 'FAIL'}</td>"
        f"<td>{'accept' if r['qa_passed'] else 'reject'}</td><td>{r['attempts']}</td><td>${r['cost_usd']:.2f}</td>"
        f"<td>{r['seconds'] / 60:.1f} min</td><td>{r['input_tokens']:,} / {r['output_tokens']:,}</td>"
        f"<td>{''.join(('✅' if c['passed'] else '❌') for c in r['checks'])}</td></tr>" for r in rows)
    kpi = "".join(f"<div class=kpi><b>{v}</b><span>{k}</span></div>" for k, v in [
        ("success", f"{s['passed']}/{s['tasks']}"), ("first try", s["first_try"]),
        ("total cost", f"${s['total_cost_usd']}"), ("per task", f"${s['cost_per_task_usd']}"),
        ("median time", f"{s['median_minutes']} min"), ("QA agreement", f"{s['qa_agreement'] * 100:.0f}%"),
        ("QA false accepts", s["qa_false_accepts"])])
    from .viewer import CSS
    return (f"<!doctype html><meta charset=utf-8><title>Eval {e(s['eval'])}</title><style>{CSS}</style>"
            f"<header><h1>Eval {e(s['eval'])}</h1><div>models: {e(json.dumps(s['models']))}</div>"
            f"<div class=kpis>{kpi}</div></header><main><table><tr><th>task</th><th>kind</th><th>difficulty</th>"
            f"<th>grader</th><th>QA</th><th>attempts</th><th>cost</th><th>time</th><th>tokens in/out</th>"
            f"<th>checks</th></tr>{trs}</table><p>Click a task to open its trace.</p></main>")


def check_graders(task_ids):
    """Sanity check: on the untouched project every grader must fail."""
    backend = get_backend()
    for task in [t for t in TASKS if not task_ids or t.id in task_ids]:
        base = prepare(backend, task)
        passed, checks = Grader(backend, task, base).run()
        print(f"{task.id}: {'PASSES ON BASELINE (bad grader!)' if passed else 'fails on baseline (good)'}")
        for c in checks:
            print(f"   {'ok ' if c['passed'] else 'NO '} {c['check']}  {c['detail'] if not c['passed'] else ''}")
    backend.rollback("baseline")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", default="")
    ap.add_argument("--model", default="", help="use this model for all roles")
    ap.add_argument("--attempts", type=int, default=3)
    ap.add_argument("--label", default="")
    ap.add_argument("--check-graders", action="store_true")
    ap.add_argument("--memory", action="store_true", help="let the planner use the agents' memory (off by default)")
    ap.add_argument("--route", action="store_true", help="the router picks a model per task and role")
    a = ap.parse_args()
    ids = [x for x in a.tasks.split(",") if x]
    if a.check_graders:
        return check_graders(ids)
    if a.model:
        for k in config.MODELS:
            config.MODELS[k] = a.model
    label = a.label or ("router" if a.route else (a.model or config.MODELS["coder"]).replace("claude-", ""))
    memory = None
    if a.memory:
        from .memory import Memory
        memory = Memory()
        label += "-memory"
    root = asyncio.run(run_eval(ids, label, a.attempts, memory, route=a.route))
    print("report:", root / "index.html")


if __name__ == "__main__":
    main()
