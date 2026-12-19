"""Tracing: every step of every agent goes to runs/<run_id>/trace.jsonl.

An event = {t, run, task, agent, kind, ...}. kinds: run_start, agent_start,
assistant_text, tool_call, tool_result, agent_end, verdict, checkpoint,
rollback, grade, run_end. viewer.py turns a trace into an HTML page.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

MAX_FIELD = 4000


def _clip(v, n=MAX_FIELD):
    if isinstance(v, str):
        return v if len(v) <= n else v[:n] + f"…(+{len(v) - n} chars)"
    if isinstance(v, dict):
        return {k: _clip(x, n) for k, x in v.items()}
    if isinstance(v, list):
        return [_clip(x, n) for x in v[:50]]
    return v


class Tracer:
    def __init__(self, run_dir: Path, run_id: str):
        self.dir = Path(run_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "trace.jsonl"
        self.run_id = run_id
        self.t0 = time.time()
        self._lock = threading.Lock()
        self.task = None

    def emit(self, kind: str, agent: str | None = None, **data) -> dict:
        ev = {"t": round(time.time() - self.t0, 2), "ts": time.time(), "run": self.run_id,
              "task": self.task, "agent": agent, "kind": kind, **_clip(data)}
        with self._lock, self.path.open("a") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        return ev


def load(path: Path) -> list[dict]:
    return [json.loads(l) for l in Path(path).read_text().splitlines() if l.strip()]
