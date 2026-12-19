"""Events of the task queue: an append-only log in the queue's SQLite file, in-process subscribers, webhooks.

Every change of a job's state writes an event in the same transaction as the change (transactional outbox),
so the log never disagrees with the jobs table. Who reacts to the events:
- idle workers sleep until a job is queued (or a running one ends) instead of asking the database every
  few seconds; a slow safety check (RECONCILE_S) only catches jobs written into the file by another process;
- webhooks (Slack, CI, a dashboard) get every event at least once and in order; each subscriber's cursor is
  stored in the database, so after a restart or an outage delivery resumes where it stopped;
- GET /events on the queue server is a live Server-Sent Events stream for a browser or curl.

Event types: job.queued, job.claimed, job.lease_expired, job.retry, job.done, job.failed.
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

RECONCILE_S = float(os.environ.get("TD_QUEUE_RECONCILE_S", "30"))
# events that may give an idle worker something to do (or let it see that the queue is empty)
WAKE_TYPES = ("job.queued", "job.retry", "job.done", "job.failed", "job.lease_expired")

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, type TEXT NOT NULL, job_id INTEGER, data TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS subscribers (
  name TEXT PRIMARY KEY, url TEXT NOT NULL, cursor INTEGER NOT NULL DEFAULT 0,
  delivered INTEGER NOT NULL DEFAULT 0, fails INTEGER NOT NULL DEFAULT 0, last_error TEXT);
"""


def row_to_event(r) -> dict:
    return {"id": r["id"], "ts": r["ts"], "type": r["type"], "job_id": r["job_id"], "data": json.loads(r["data"])}


def format_event(e: dict) -> str:
    d = e["data"]
    detail = {
        "job.queued": lambda: f"{d.get('task', '')[:60]!r} chain={'>'.join(m.removeprefix('claude-') for m in d.get('models', []))}",
        "job.claimed": lambda: f"{d.get('worker')} try {d.get('try')} on {str(d.get('model', '')).removeprefix('claude-')}",
        "job.lease_expired": lambda: f"worker {d.get('worker')} stopped renewing its lease",
        "job.retry": lambda: f"try {d.get('try')} failed, next on {str(d.get('next_model', '')).removeprefix('claude-')}"
                             + (f" after {d['backoff_s']:.0f} s" if d.get("backoff_s") else ""),
        "job.done": lambda: f"{d.get('branch')} ${d.get('cost_usd', 0):.3f}",
        "job.failed": lambda: f"{(d.get('error') or '')[:70]}",
    }.get(e["type"], lambda: json.dumps(d, ensure_ascii=False)[:80])()
    return f"#{e['id']:<4} {time.strftime('%H:%M:%S', time.localtime(e['ts']))}  {e['type']:<17} job {e['job_id']}  {detail}"


class Bus:
    """In-process fan-out, called after the transaction commits. Callbacks run in the publisher's thread
    and must be quick (set a flag, notify a condition)."""

    def __init__(self):
        self._subs: list[Callable[[dict], None]] = []
        self._lock = threading.Lock()

    def subscribe(self, fn: Callable[[dict], None]) -> Callable[[], None]:
        with self._lock:
            self._subs.append(fn)
        return lambda: self._unsubscribe(fn)

    def _unsubscribe(self, fn):
        with self._lock:
            if fn in self._subs:
                self._subs.remove(fn)

    def publish(self, event: dict) -> None:
        with self._lock:
            subs = list(self._subs)
        for fn in subs:
            try:
                fn(event)
            except Exception as e:  # one broken subscriber must not stop the queue
                print(f"event subscriber failed: {type(e).__name__}: {e}", file=sys.stderr)


class Waker:
    """Lets an asyncio worker sleep until an event it cares about arrives. Events may come from any thread
    (the HTTP server adds jobs from its own thread). Call clear() before looking at the queue, then wait():
    an event that arrives in between is not lost."""

    def __init__(self, bus: Bus, loop: asyncio.AbstractEventLoop, types=WAKE_TYPES):
        self._ev = asyncio.Event()
        self._loop = loop
        self._types = set(types)
        self.close = bus.subscribe(self._on)

    def _on(self, e: dict):
        if e["type"] in self._types and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._ev.set)

    def clear(self):
        self._ev.clear()

    async def wait(self, timeout: float) -> bool:
        """True if woken by an event, False after the timeout."""
        try:
            await asyncio.wait_for(self._ev.wait(), max(0.0, timeout))
            return True
        except (asyncio.TimeoutError, TimeoutError):
            return False


class Notifier:
    """Thread-side counterpart of Waker: a condition that is notified on every event (SSE, webhooks)."""

    def __init__(self, bus: Bus):
        self.cond = threading.Condition()
        self.seq = 0
        self.close = bus.subscribe(self._on)

    def _on(self, e):
        with self.cond:
            self.seq += 1
            self.cond.notify_all()

    def wait(self, seen: int, timeout: float) -> int:
        with self.cond:
            self.cond.wait_for(lambda: self.seq != seen, timeout)
            return self.seq


class Webhooks:
    """Delivers every event to each subscriber URL as a JSON POST, at least once, in order.

    The subscriber's cursor (last delivered event id) lives in the database and moves only after a 2xx
    answer. A failed delivery stops that subscriber (later events wait, so the order holds) and is
    retried with a growing pause. Receivers should de-duplicate by the X-TD-Event-Id header."""

    def __init__(self, db_path: Path | str, bus: Bus, timeout_s: float = 5, max_backoff_s: float = 60):
        self.db = sqlite3.connect(db_path, timeout=30, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.timeout_s = timeout_s
        self.max_backoff_s = max_backoff_s
        self.notifier = Notifier(bus)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._retry_at: dict[str, float] = {}

    def subscribe(self, name: str, url: str, from_start: bool = False) -> None:
        """A new subscriber gets events from now on (or the whole log). An existing one keeps its cursor."""
        start = 0 if from_start else self.db.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
        self.db.execute("INSERT INTO subscribers(name, url, cursor) VALUES(?,?,?) "
                        "ON CONFLICT(name) DO UPDATE SET url=excluded.url", (name, url, start))

    def subscribers(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM subscribers ORDER BY name")]

    def _post(self, url: str, e: dict) -> None:
        req = urllib.request.Request(url, data=json.dumps(e, ensure_ascii=False).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "X-TD-Event-Id": str(e["id"]),
                                              "X-TD-Event-Type": e["type"]})
        with urllib.request.urlopen(req, timeout=self.timeout_s) as r:
            if not 200 <= r.status < 300:
                raise urllib.error.HTTPError(url, r.status, "not 2xx", r.headers, None)

    def deliver_once(self) -> int:
        """Send what is pending to every subscriber that is not in a pause. Returns how many were sent."""
        sent = 0
        now = time.time()
        for s in self.subscribers():
            if self._retry_at.get(s["name"], 0) > now:
                continue
            rows = self.db.execute("SELECT * FROM events WHERE id > ? ORDER BY id LIMIT 100", (s["cursor"],)).fetchall()
            for r in rows:
                e = row_to_event(r)
                try:
                    self._post(s["url"], e)
                except Exception as ex:
                    fails = s["fails"] + 1
                    self.db.execute("UPDATE subscribers SET fails=?, last_error=? WHERE name=?",
                                    (fails, f"{type(ex).__name__}: {ex}"[:300], s["name"]))
                    self._retry_at[s["name"]] = time.time() + min(self.max_backoff_s, 2 ** min(fails, 6) * 0.5)
                    break
                self.db.execute("UPDATE subscribers SET cursor=?, delivered=delivered+1, fails=0, last_error=NULL "
                                "WHERE name=?", (e["id"], s["name"]))
                s["fails"] = 0
                self._retry_at.pop(s["name"], None)
                sent += 1
        return sent

    def _run(self):
        seen = self.notifier.seq
        while not self._stop.is_set():
            self.deliver_once()
            waits = [t - time.time() for t in self._retry_at.values()]
            seen = self.notifier.wait(seen, max(0.05, min([RECONCILE_S, *waits])))

    def start(self) -> "Webhooks":
        self._thread = threading.Thread(target=self._run, name="webhooks", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self.notifier._on(None)                    # wake the thread so it sees the stop flag
        if self._thread:
            self._thread.join(timeout=5)
        self.notifier.close()
