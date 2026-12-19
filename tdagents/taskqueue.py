"""Task queue: many requests, several agent teams working at the same time.

  python -m tdagents.taskqueue add "Make the Ice LV1 tower cost 60" --models claude-haiku-5-5,claude-sonnet-5-5
  python -m tdagents.taskqueue add --eval ice_cheaper,runner_enemy      # eval tasks as jobs
  python -m tdagents.taskqueue work -n 2                                 # 2 workers until the queue is empty
  python -m tdagents.taskqueue status

How it works
- Jobs live in one SQLite file (no Redis/RabbitMQ to run). A worker takes the next job in one
  atomic UPDATE ... RETURNING, so two workers never get the same job.
- Every worker has its own APFS copy of the Unity project (cp -c: instant, no extra disk) with its own
  Unity lock, so the teams do not wait for each other. Each job starts from the main copy's HEAD; an
  accepted result is pushed back to the main copy as a branch queue/job-<id> (like a pull request).
- A running job holds a lease that the worker renews; if the worker dies, the lease runs out and the
  job goes back to the queue (crash recovery).
- Retries with fallback: try 1 uses the first model of the job's chain (cheap), a failed try is
  repeated with the next model (stronger), up to max_tries. Infrastructure errors (an exception, an
  API/rate-limit error) are retried after a backoff even when the chain is used up.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import time
import traceback
import uuid
from dataclasses import asdict
from pathlib import Path

from . import config

DB_PATH = Path(os.environ.get("TD_QUEUE_DB", config.ROOT / "memory" / "queue.db"))
DEFAULT_CHAIN = os.environ.get("TD_QUEUE_MODELS", "claude-haiku-5-5,claude-sonnet-5-5").split(",")
LEASE_S = 600
BACKOFF_S = 30          # wait before retrying after an infrastructure error
INFRA_WORDS = ("rate_limit", "rate limit", "overloaded", "529", "api_error", "timeout", "connection", "Exception")

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, task TEXT NOT NULL, eval_id TEXT, priority INTEGER NOT NULL DEFAULT 0,
  models TEXT NOT NULL, max_tries INTEGER NOT NULL DEFAULT 2, tries INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'queued',      -- queued | running | done | failed
  worker TEXT, lease_until REAL, not_before REAL NOT NULL DEFAULT 0,
  created REAL NOT NULL, started REAL, finished REAL,
  cost_usd REAL NOT NULL DEFAULT 0, branch TEXT, run_dirs TEXT NOT NULL DEFAULT '[]',
  history TEXT NOT NULL DEFAULT '[]', error TEXT);
CREATE INDEX IF NOT EXISTS jobs_pick ON jobs(status, priority, id);
"""


class Queue:
    def __init__(self, path: Path | str | None = None):
        self.path = Path(path or DB_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def add(self, task: str, models: list[str] | None = None, priority: int = 0, max_tries: int | None = None,
            eval_id: str | None = None) -> int:
        models = models or DEFAULT_CHAIN
        cur = self.db.execute("INSERT INTO jobs(task, eval_id, priority, models, max_tries, created) VALUES(?,?,?,?,?,?)",
                              (task, eval_id, priority, json.dumps(models), max_tries or len(models), time.time()))
        return cur.lastrowid

    def claim(self, worker: str) -> dict | None:
        """Atomically take the most important waiting job (or one whose worker died)."""
        now = time.time()
        row = self.db.execute(
            "UPDATE jobs SET status='running', worker=?, lease_until=?, tries=tries+1, started=COALESCE(started, ?) "
            "WHERE id = (SELECT id FROM jobs WHERE (status='queued' AND not_before <= ?) "
            "            OR (status='running' AND lease_until < ?) ORDER BY priority DESC, id LIMIT 1) "
            "RETURNING *", (worker, now + LEASE_S, now, now, now)).fetchone()
        return dict(row) if row else None

    def renew(self, job_id: int, worker: str) -> None:
        self.db.execute("UPDATE jobs SET lease_until=? WHERE id=? AND worker=?", (time.time() + LEASE_S, job_id, worker))

    def finish(self, job: dict, ok: bool, attempt: dict, branch: str | None = None,
               retry: bool = False, backoff_s: float = 0) -> str:
        hist = json.loads(self.db.execute("SELECT history FROM jobs WHERE id=?", (job["id"],)).fetchone()[0])
        hist.append(attempt)
        runs = [h["run_dir"] for h in hist if h.get("run_dir")]
        cost = sum(h.get("cost_usd", 0) for h in hist)
        if ok:
            status = "done"
        elif retry and job["tries"] < job["max_tries"]:
            status = "queued"
        else:
            status = "failed"
        self.db.execute("UPDATE jobs SET status=?, worker=NULL, lease_until=NULL, not_before=?, finished=?, cost_usd=?, "
                        "branch=COALESCE(?, branch), run_dirs=?, history=?, error=? WHERE id=?",
                        (status, time.time() + backoff_s, time.time() if status in ("done", "failed") else None, cost,
                         branch, json.dumps(runs), json.dumps(hist), None if ok else attempt.get("error"), job["id"]))
        return status

    def jobs(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM jobs ORDER BY id")]

    def pending(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]


def model_for_try(models: list[str], tries: int) -> str:
    """Try 1 -> models[0], try 2 -> models[1], ... the last one repeats."""
    return models[min(tries, len(models)) - 1]


def is_infra_error(err: str | None) -> bool:
    return bool(err) and any(w.lower() in err.lower() for w in INFRA_WORDS)


# ---------------- per-worker copies of the Unity project ----------------
class GitWorkspace:
    """A worker's own APFS clone of the main workspace; results go back as branches."""

    def __init__(self, main: Path, n: int):
        self.main = Path(main)
        self.ws = self.main.parent / "workers" / f"w{n}" / self.main.name
        if not self.ws.exists():
            self.ws.parent.mkdir(parents=True, exist_ok=True)
            # -c = APFS clonefile: instant and shares disk blocks with the original (Library included)
            if subprocess.run(["cp", "-cR", str(self.main), str(self.ws)]).returncode != 0:
                shutil.copytree(self.main, self.ws, symlinks=True)

    def _git(self, *a: str) -> str:
        return subprocess.run(["git", "-C", str(self.ws), *a], capture_output=True, text=True, check=True).stdout

    def sync(self) -> str:
        """Start the job from the main copy's current HEAD."""
        self._git("fetch", "-q", str(self.main), "HEAD")
        self._git("reset", "-q", "--hard", "FETCH_HEAD")
        self._git("clean", "-q", "-fd", "Assets")
        return self._git("rev-parse", "HEAD").strip()

    def publish(self, job_id: int, commit: str) -> str:
        branch = f"queue/job-{job_id}"
        self._git("push", "-q", "-f", str(self.main), f"{commit}:refs/heads/{branch}")
        return branch

    def backend(self):
        from .unity import UnityBackend
        return UnityBackend(workspace=self.ws)


class FakeWorkspace:
    """Same interface for tests/CI: the fake Unity backend, no git."""

    def __init__(self, main: Path, n: int):
        self.ws = Path(main).parent / "workers" / f"w{n}" / "TowerDefence"
        self._b = None

    def sync(self) -> str:
        from .fake_unity import FakeBackend
        self._b = FakeBackend(workspace=self.ws)
        return self._b.head()

    def publish(self, job_id: int, commit: str) -> str:
        return f"queue/job-{job_id}"

    def backend(self):
        return self._b


# ---------------- worker ----------------
async def worker(n: int, q: Queue, memory=None, until_empty: bool = True, poll_s: float = 2.0,
                 on_event=lambda m: print(m, flush=True)) -> int:
    from .orchestrator import run_task
    from .tracing import Tracer
    from .viewer import write_html
    wsc = FakeWorkspace if config.BACKEND == "fake" else GitWorkspace
    wspace = await asyncio.to_thread(wsc, config.WORKSPACE, n)   # APFS clone on first use
    name = f"w{n}-{uuid.uuid4().hex[:4]}"
    done = 0
    while True:
        job = q.claim(name)
        if job is None:
            if until_empty and q.pending() == 0:
                return done
            await asyncio.sleep(poll_s)
            continue
        models = json.loads(job["models"])
        model = model_for_try(models, job["tries"])
        run_id = time.strftime("%Y%m%d-%H%M%S") + f"-job{job['id']}-try{job['tries']}"
        tracer = Tracer(config.RUNS_DIR / "queue" / run_id, run_id)
        tracer.task = job["eval_id"] or f"job{job['id']}"
        tracer.emit("run_start", None, task_text=job["task"], worker=name, job=job["id"], try_n=job["tries"],
                    model=model, models=dict.fromkeys(("planner", "artist", "coder", "balancer", "qa"), model))
        on_event(f"[{name}] job {job['id']} try {job['tries']}/{job['max_tries']} on {model}: {job['task'][:60]}")
        attempt = {"try": job["tries"], "model": model, "worker": name, "run_dir": str(tracer.dir)}

        async def heartbeat():
            while True:
                await asyncio.sleep(LEASE_S / 3)
                q.renew(job["id"], name)
        hb = asyncio.create_task(heartbeat())
        try:
            base = await asyncio.to_thread(wspace.sync)
            res = await run_task(job["task"], tracer, backend=wspace.backend(), memory=memory,
                                 models=dict.fromkeys(("planner", "artist", "coder", "balancer", "qa"), model))
            attempt.update(success=res.success, cost_usd=res.cost_usd, seconds=res.seconds, error=res.error,
                           attempts=res.attempts, base=base)
            branch = (await asyncio.to_thread(wspace.publish, job["id"], res.commit)
                      if res.success and res.commit else None)
            infra = is_infra_error(res.error) or any(is_infra_error(a.get("error")) for a in res.agents)
            status = q.finish(job, res.success, attempt, branch, retry=True, backoff_s=BACKOFF_S if infra else 0)
            (tracer.dir / "result.json").write_text(json.dumps(asdict(res), ensure_ascii=False, indent=1))
        except Exception as e:  # infrastructure failure: Unity crashed, git failed, SDK blew up...
            attempt.update(success=False, error=f"{type(e).__name__}: {e}", trace=traceback.format_exc()[-2000:])
            tracer.emit("worker_error", None, error=attempt["error"])
            status = q.finish(job, False, attempt, retry=True, backoff_s=BACKOFF_S)
        finally:
            hb.cancel()
        write_html(tracer.dir, f"job {job['id']} try {attempt['try']} ({model}): {status}")
        on_event(f"[{name}] job {job['id']} -> {status}" + (f" ({attempt.get('error')})" if status != "done" else ""))
        done += 1


async def run_workers(n: int, q: Queue, memory=None, until_empty: bool = True) -> list[int]:
    return await asyncio.gather(*(worker(i + 1, q, memory, until_empty) for i in range(n)))


def status_table(q: Queue) -> str:
    rows = ["  id  status   tries  model now/chain                         cost    branch / error",
            "  --  -------  -----  ------------------------------------    ------  --------------"]
    for j in q.jobs():
        models = json.loads(j["models"])
        hist = json.loads(j["history"])
        last = hist[-1]["model"] if hist else "-"
        chain = " > ".join(m.removeprefix("claude-") for m in models)
        tail = j["branch"] or (j["error"] or "")[:50]
        rows.append(f"  {j['id']:>2}  {j['status']:<7}  {j['tries']}/{j['max_tries']}    "
                    f"{(last.removeprefix('claude-') + ' (' + chain + ')'):<36}  ${j['cost_usd']:<5.2f}  {tail}")
        rows.append(f"      {j['task'][:90]}")
    return "\n".join(rows)


def main():
    ap = argparse.ArgumentParser(description="Task queue for the agent team")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("add")
    p.add_argument("task", nargs="?")
    p.add_argument("--eval", default="", help="comma-separated eval task ids to enqueue")
    p.add_argument("--models", default=",".join(DEFAULT_CHAIN), help="fallback chain, cheapest first")
    p.add_argument("--priority", type=int, default=0)
    p = sub.add_parser("work")
    p.add_argument("-n", type=int, default=2, help="parallel workers (each has its own Unity copy)")
    p.add_argument("--forever", action="store_true", help="keep waiting for new jobs")
    p.add_argument("--no-memory", action="store_true")
    sub.add_parser("status")
    a = ap.parse_args()
    q = Queue()
    if a.cmd == "add":
        models = [m for m in a.models.split(",") if m]
        if a.eval:
            from evals.tasks import TASKS
            for t in TASKS:
                if t.id in a.eval.split(","):
                    print("job", q.add(t.prompt, models, a.priority, eval_id=t.id), t.id)
        elif a.task:
            print("job", q.add(a.task, models, a.priority))
        else:
            ap.error("give a task or --eval ids")
    elif a.cmd == "work":
        memory = None
        if not a.no_memory:
            from .memory import Memory
            memory = Memory()
        t0 = time.time()
        counts = asyncio.run(run_workers(a.n, q, memory, until_empty=not a.forever))
        print(f"workers finished {sum(counts)} job tries in {(time.time() - t0) / 60:.1f} min")
        print(status_table(q))
    else:
        print(status_table(q))


if __name__ == "__main__":
    main()
