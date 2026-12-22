"""Task queue: many requests, several agent teams working at the same time.

  python -m tdagents.taskqueue add "Make the Ice LV1 tower cost 60" --models claude-haiku-5-5,claude-sonnet-5-6
  python -m tdagents.taskqueue add --eval ice_cheaper,runner_enemy      # eval tasks as jobs
  python -m tdagents.taskqueue work -n 2                                 # 2 workers until the queue is empty
  python -m tdagents.taskqueue status
  python -m tdagents.taskqueue serve -n 2 --webhook ci=https://...   # workers + HTTP: POST /jobs, GET /events
  python -m tdagents.taskqueue events                                   # the event log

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
- Event-driven: every state change also writes an event in the same transaction (see events.py). Idle
  workers sleep until an event instead of polling; webhooks and the /events stream get the same events.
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
import threading
import traceback
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from . import config, events

DB_PATH = Path(os.environ.get("TD_QUEUE_DB", config.ROOT / "memory" / "queue.db"))
DEFAULT_CHAIN = os.environ.get("TD_QUEUE_MODELS", "claude-haiku-5-5,claude-sonnet-5-6").split(",")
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
    """Jobs and their events in one SQLite file. Safe to share between threads (one lock per connection)
    and between processes (SQLite file locks, BEGIN IMMEDIATE)."""

    def __init__(self, path: Path | str | None = None, bus: events.Bus | None = None):
        self.path = Path(path or DB_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA + events.SCHEMA)
        self.bus = bus or events.Bus()
        self._lock = threading.RLock()
        self._pending_events: list[dict] = []

    @contextmanager
    def _tx(self):
        """One write transaction; its events are published only after COMMIT (never for a rolled-back change)."""
        with self._lock:
            self._pending_events = []
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                self._pending_events = []
                raise
            out, self._pending_events = self._pending_events, []
        for e in out:
            self.bus.publish(e)

    def _emit(self, type_: str, job_id: int, **data) -> None:
        """Write an event inside the current transaction (the outbox)."""
        ts = time.time()
        eid = self.db.execute("INSERT INTO events(ts, type, job_id, data) VALUES(?,?,?,?)",
                              (ts, type_, job_id, json.dumps(data, ensure_ascii=False, default=str))).lastrowid
        self._pending_events.append({"id": eid, "ts": ts, "type": type_, "job_id": job_id, "data": data})

    def add(self, task: str, models: list[str] | None = None, priority: int = 0, max_tries: int | None = None,
            eval_id: str | None = None) -> int:
        models = models or DEFAULT_CHAIN
        with self._tx():
            jid = self.db.execute("INSERT INTO jobs(task, eval_id, priority, models, max_tries, created) VALUES(?,?,?,?,?,?)",
                                  (task, eval_id, priority, json.dumps(models), max_tries or len(models),
                                   time.time())).lastrowid
            self._emit("job.queued", jid, task=task[:300], models=models, priority=priority, eval_id=eval_id)
        return jid

    def claim(self, worker: str) -> dict | None:
        """Atomically take the most important waiting job (or one whose worker died)."""
        with self._tx():
            now = time.time()
            cand = self.db.execute(
                "SELECT id, status, worker FROM jobs WHERE (status='queued' AND not_before <= ?) "
                "OR (status='running' AND lease_until < ?) ORDER BY priority DESC, id LIMIT 1", (now, now)).fetchone()
            if cand is None:
                return None
            row = dict(self.db.execute(
                "UPDATE jobs SET status='running', worker=?, lease_until=?, tries=tries+1, started=COALESCE(started, ?) "
                "WHERE id=? RETURNING *", (worker, now + LEASE_S, now, cand["id"])).fetchone())
            if cand["status"] == "running":
                self._emit("job.lease_expired", row["id"], worker=cand["worker"])
            self._emit("job.claimed", row["id"], worker=worker, model=model_for_try(json.loads(row["models"]), row["tries"]),
                       **{"try": row["tries"], "max_tries": row["max_tries"]})
        return row

    def renew(self, job_id: int, worker: str) -> None:
        with self._lock:
            self.db.execute("UPDATE jobs SET lease_until=? WHERE id=? AND worker=?", (time.time() + LEASE_S, job_id, worker))

    def finish(self, job: dict, ok: bool, attempt: dict, branch: str | None = None,
               retry: bool = False, backoff_s: float = 0) -> str:
        with self._tx():
            hist = json.loads(self.db.execute("SELECT history FROM jobs WHERE id=?", (job["id"],)).fetchone()[0])
            hist.append(attempt)
            runs = [h["run_dir"] for h in hist if h.get("run_dir")]
            cost = sum(h.get("cost_usd") or 0 for h in hist)
            if ok:
                status = "done"
            elif retry and job["tries"] < job["max_tries"]:
                status = "queued"
            else:
                status = "failed"
            now = time.time()
            self.db.execute("UPDATE jobs SET status=?, worker=NULL, lease_until=NULL, not_before=?, finished=?, cost_usd=?, "
                            "branch=COALESCE(?, branch), run_dirs=?, history=?, error=? WHERE id=?",
                            (status, now + backoff_s, now if status in ("done", "failed") else None, cost,
                             branch, json.dumps(runs), json.dumps(hist), None if ok else attempt.get("error"), job["id"]))
            common = {"try": job["tries"], "model": attempt.get("model"), "worker": attempt.get("worker"),
                      "seconds": attempt.get("seconds"), "cost_usd": cost}
            if status == "done":
                self._emit("job.done", job["id"], branch=branch, **common)
            elif status == "queued":
                self._emit("job.retry", job["id"], error=attempt.get("error"), backoff_s=backoff_s,
                           next_model=model_for_try(json.loads(job["models"]), job["tries"] + 1), **common)
            else:
                self._emit("job.failed", job["id"], error=attempt.get("error"), **common)
        return status

    def jobs(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM jobs ORDER BY id")]

    def pending(self) -> int:
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]

    def next_change_at(self) -> float | None:
        """When a job that cannot be taken now becomes takeable by itself: a backoff ends or a lease runs out."""
        with self._lock:
            return self.db.execute(
                "SELECT MIN(t) FROM (SELECT not_before AS t FROM jobs WHERE status='queued' "
                "UNION ALL SELECT lease_until FROM jobs WHERE status='running')").fetchone()[0]

    def events(self, after: int = 0, limit: int = 1000) -> list[dict]:
        with self._lock:
            rows = self.db.execute("SELECT * FROM events WHERE id > ? ORDER BY id LIMIT ?", (after, limit)).fetchall()
        return [events.row_to_event(r) for r in rows]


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
async def worker(n: int, q: Queue, memory=None, until_empty: bool = True,
                 on_event=lambda m: print(m, flush=True)) -> int:
    from .orchestrator import run_task
    from .tracing import Tracer
    from .viewer import write_html
    wsc = FakeWorkspace if config.BACKEND == "fake" else GitWorkspace
    wspace = await asyncio.to_thread(wsc, config.WORKSPACE, n)   # APFS clone on first use
    name = f"w{n}-{uuid.uuid4().hex[:4]}"
    waker = events.Waker(q.bus, asyncio.get_running_loop())
    try:
        return await _work(name, wspace, waker, q, memory, until_empty, on_event, run_task, Tracer, write_html)
    finally:
        waker.close()


async def _work(name, wspace, waker, q, memory, until_empty, on_event, run_task, Tracer, write_html) -> int:
    done = 0
    while True:
        waker.clear()                       # an event that arrives after this line is not lost
        job = await asyncio.to_thread(q.claim, name)
        if job is None:
            if until_empty and q.pending() == 0:
                return done
            # No polling: sleep until an event (job queued, a try ended) or until a backoff or a lease runs
            # out by itself. The RECONCILE_S check only catches jobs another process wrote straight into the file.
            nxt = q.next_change_at()
            timeout = events.RECONCILE_S if nxt is None else min(events.RECONCILE_S, nxt - time.time() + 0.01)
            await waker.wait(timeout)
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


# ---------------- queue server: jobs in over HTTP, events out as a live stream ----------------
QUEUE_URL = os.environ.get("TD_QUEUE_URL", "http://127.0.0.1:8792")


def make_handler(q: Queue, hooks: events.Webhooks | None = None):
    from http.server import BaseHTTPRequestHandler
    from urllib.parse import parse_qs, urlparse
    notifier = events.Notifier(q.bus)

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _json(self, code: int, body) -> None:
            data = json.dumps(body, ensure_ascii=False, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            if urlparse(self.path).path != "/jobs":
                return self._json(404, {"error": "not found"})
            try:
                b = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                task = str(b.get("task") or "").strip()
                if not task:
                    raise ValueError("task is empty")
                models = [m for m in (b.get("models") or DEFAULT_CHAIN) if isinstance(m, str) and m]
                jid = q.add(task, models, int(b.get("priority") or 0), b.get("max_tries"), b.get("eval_id"))
            except (ValueError, TypeError) as e:
                return self._json(400, {"error": str(e)})
            return self._json(201, {"id": jid})

        def do_GET(self):
            u = urlparse(self.path)
            after = int(parse_qs(u.query).get("after", ["0"])[0])
            if u.path == "/jobs":
                return self._json(200, q.jobs())
            if u.path == "/events.json":
                return self._json(200, q.events(after))
            if u.path == "/subscribers":
                return self._json(200, hooks.subscribers() if hooks else [])
            if u.path != "/events":
                return self._json(404, {"error": "not found"})
            # Server-Sent Events: the log from `after`, then every new event as it is committed
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            seen = notifier.seq
            try:
                while True:
                    for e in q.events(after):
                        self.wfile.write(f"id: {e['id']}\nevent: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n".encode())
                        after = e["id"]
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                    seen = notifier.wait(seen, 15)
            except (BrokenPipeError, ConnectionResetError):
                return
    return H


def serve(q: Queue, host: str = "127.0.0.1", port: int = 8792, hooks: events.Webhooks | None = None):
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer((host, port), make_handler(q, hooks))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, name="queue-http", daemon=True).start()
    return srv


def post_job(task: str, models: list[str], priority: int = 0, eval_id: str | None = None,
             url: str = QUEUE_URL) -> int | None:
    """Add through a running queue server (idle workers there wake at once). None if no server answers."""
    import urllib.request
    req = urllib.request.Request(url.rstrip("/") + "/jobs", method="POST", headers={"Content-Type": "application/json"},
                                 data=json.dumps({"task": task, "models": models, "priority": priority,
                                                  "eval_id": eval_id}).encode())
    try:
        with urllib.request.urlopen(req, timeout=2) as r:
            body = json.loads(r.read())
    except (OSError, ValueError):          # nothing listens, or something that is not the queue server
        return None
    return body.get("id") if isinstance(body, dict) else None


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
    p = sub.add_parser("serve", help="workers + HTTP: POST /jobs, GET /events (live stream), webhooks")
    p.add_argument("-n", type=int, default=2)
    p.add_argument("--port", type=int, default=8792)
    p.add_argument("--webhook", action="append", default=[], metavar="NAME=URL",
                   help="POST every event to URL (at least once, in order); repeat for more subscribers")
    p.add_argument("--no-memory", action="store_true")
    p.add_argument("--demo", action="store_true", help="scripted agents on the fake game: no Claude, no Unity")
    p = sub.add_parser("events", help="print the event log")
    p.add_argument("--after", type=int, default=0)
    sub.add_parser("status")
    a = ap.parse_args()
    q = Queue()
    if a.cmd == "add":
        models = [m for m in a.models.split(",") if m]
        items = []
        if a.eval:
            from evals.tasks import TASKS
            items = [(t.prompt, t.id) for t in TASKS if t.id in a.eval.split(",")]
        elif a.task:
            items = [(a.task, None)]
        else:
            ap.error("give a task or --eval ids")
        for task, eid in items:
            jid = post_job(task, models, a.priority, eid)
            how = "via the queue server" if jid else "into the queue file"
            jid = jid or q.add(task, models, a.priority, eval_id=eid)
            print("job", jid, eid or "", f"({how})")
    elif a.cmd == "work":
        memory = None
        if not a.no_memory:
            from .memory import Memory
            memory = Memory()
        t0 = time.time()
        counts = asyncio.run(run_workers(a.n, q, memory, until_empty=not a.forever))
        print(f"workers finished {sum(counts)} job tries in {(time.time() - t0) / 60:.1f} min")
        print(status_table(q))
    elif a.cmd == "serve":
        if a.demo:
            from . import orchestrator as orch
            from .fake_unity import FakeBackend
            from .playground import demo_agents
            config.BACKEND = "fake"
            orch.run_agent = demo_agents(FakeBackend(workspace=config.WORKSPACE.parent / "workers" / "demo"), 0.3)
        memory = None
        if not a.no_memory and not a.demo:
            from .memory import Memory
            memory = Memory()
        hooks = None
        if a.webhook:
            hooks = events.Webhooks(q.path, q.bus)
            for w in a.webhook:
                name, _, url = w.rpartition("=") if "=" in w and not w.startswith("http") else ("", "", w)
                hooks.subscribe(name or url, url)
            hooks.start()
        q.bus.subscribe(lambda e: print(events.format_event(e), flush=True))
        serve(q, port=a.port, hooks=hooks)
        print(f"queue server: http://127.0.0.1:{a.port}  POST /jobs, GET /events (live), GET /jobs; "
              f"{a.n} workers, Ctrl+C to stop", flush=True)
        try:
            asyncio.run(run_workers(a.n, q, memory, until_empty=False))
        except KeyboardInterrupt:
            pass
    elif a.cmd == "events":
        for e in q.events(a.after):
            print(events.format_event(e))
    else:
        print(status_table(q))


if __name__ == "__main__":
    main()
