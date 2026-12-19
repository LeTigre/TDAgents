"""Agents' memory (RAG): past tasks and the game's code, searchable by meaning.

Storage is one SQLite file. Vectors live in a sqlite-vec index (vec0 virtual table, one per
embedder, partitioned by kind) and search is a KNN query inside SQLite. Without the sqlite-vec
package the same file is searched with numpy over the float32 blobs in `items` (CI, Docker).

Two kinds of rows:
  task  a finished task: request, plan, changed files, QA verdict, success. Written by the
        orchestrator after every task, read by the planner before it plans.
  code  a chunk of a C# file (~40 lines), re-indexed when the file changes.

Embedders:
  bge   BAAI/bge-small-en-v1.5 (ONNX, 133 MB, runs on CPU in ~5 ms per text). Default when installed.
  hash  feature hashing of words, no model: CI, Docker, tests.

  python -m tdagents.memory import-runs reports/*/        # learn from past runs (trace.jsonl)
  python -m tdagents.memory index-code                     # (re)index the game's C# code
  python -m tdagents.memory search "make a tower cheaper"
  python -m tdagents.memory eval                           # retrieval check: paraphrases -> right task
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path

import numpy as np

from . import config

DB_PATH = Path(os.environ.get("TD_MEMORY_DB", config.ROOT / "memory" / "memory.db"))
BGE_REPO = "BAAI/bge-small-en-v1.5"
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "  # bge's recipe for short queries
CHUNK_LINES = 40


def _load_sqlite_vec(db: sqlite3.Connection) -> bool:
    """True when the sqlite-vec extension is loaded (TD_VECTOR=numpy turns it off)."""
    if os.environ.get("TD_VECTOR") == "numpy":
        return False
    try:
        import sqlite_vec
        db.enable_load_extension(True)
        sqlite_vec.load(db)
        db.enable_load_extension(False)
        return True
    except Exception:  # package missing or a Python built without extension loading
        return False


# ---------------- embedders ----------------
class HashEmbedder:
    """Bag of words + word pairs hashed into 512 buckets. Understands shared words, not meaning."""
    name, dim, min_score = "hash", 512, 0.25

    def embed(self, texts: list[str], query: bool = False) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), np.float32)
        for i, t in enumerate(texts):
            words = re.findall(r"[a-z0-9]+", t.lower())
            for f in words + [a + "_" + b for a, b in zip(words, words[1:])]:
                h = int(hashlib.md5(f.encode()).hexdigest()[:8], 16)
                out[i, h % self.dim] += 1.0 if (h >> 20) & 1 else -1.0
        return _normalize(out)


class BgeEmbedder:
    name, dim, min_score = "bge", 384, 0.55

    def __init__(self):
        import onnxruntime as ort
        from huggingface_hub import snapshot_download
        from tokenizers import Tokenizer
        path = Path(snapshot_download(BGE_REPO, allow_patterns=["onnx/model.onnx", "tokenizer.json"],
                                      local_files_only=True))
        self.tok = Tokenizer.from_file(str(path / "tokenizer.json"))
        self.tok.enable_truncation(512)
        self.tok.enable_padding()
        so = ort.SessionOptions()
        so.intra_op_num_threads = os.cpu_count() or 4
        self.sess = ort.InferenceSession(str(path / "onnx" / "model.onnx"), so, providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.sess.get_inputs()}

    def embed(self, texts: list[str], query: bool = False) -> np.ndarray:
        vecs = []
        for i in range(0, len(texts), 32):
            batch = [(QUERY_PREFIX + t) if query else t for t in texts[i:i + 32]]
            enc = self.tok.encode_batch(batch)
            feed = {"input_ids": np.array([e.ids for e in enc], np.int64),
                    "attention_mask": np.array([e.attention_mask for e in enc], np.int64)}
            if "token_type_ids" in self.inputs:
                feed["token_type_ids"] = np.array([e.type_ids for e in enc], np.int64)
            hidden = self.sess.run(None, feed)[0]
            vecs.append(hidden[:, 0])            # bge uses the [CLS] token
        return _normalize(np.concatenate(vecs).astype(np.float32))


def _normalize(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v, axis=1, keepdims=True)
    return v / np.where(n == 0, 1, n)


def get_embedder(name: str | None = None):
    name = name or os.environ.get("TD_EMBEDDER") or ("hash" if config.BACKEND == "fake" else "bge")
    if name == "bge":
        try:
            return BgeEmbedder()
        except Exception as e:  # no model / no onnxruntime: keep working, say so
            print(f"[memory] bge-small not available ({type(e).__name__}), using the hashing embedder")
            return HashEmbedder()
    return HashEmbedder()


# ---------------- store ----------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL, text TEXT NOT NULL,
  meta TEXT NOT NULL DEFAULT '{}', success INTEGER, created REAL NOT NULL,
  embedder TEXT NOT NULL, vec BLOB NOT NULL, UNIQUE(kind, key, embedder));
CREATE TABLE IF NOT EXISTS files (path TEXT, embedder TEXT, sha TEXT, PRIMARY KEY(path, embedder));
"""


class Memory:
    def __init__(self, path: Path | str | None = None, embedder=None):
        self.path = Path(path or DB_PATH)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.emb = embedder or get_embedder()
        self.db = sqlite3.connect(self.path, timeout=30, check_same_thread=False)  # workers share one file
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.vec_table = None
        if _load_sqlite_vec(self.db):
            self.vec_table = f"vec_{self.emb.name}"
            self.db.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS {self.vec_table} USING vec0("
                            f"kind TEXT PARTITION KEY, embedding FLOAT[{self.emb.dim}] distance_metric=cosine)")
            self._sync_index()

    @property
    def backend(self) -> str:
        return "sqlite-vec" if self.vec_table else "numpy"

    def _index(self, item_id: int, kind: str, vec: bytes) -> None:
        if self.vec_table:
            self.db.execute(f"DELETE FROM {self.vec_table} WHERE rowid=?", (item_id,))
            self.db.execute(f"INSERT INTO {self.vec_table}(rowid, kind, embedding) VALUES(?,?,?)", (item_id, kind, vec))

    def _sync_index(self) -> None:
        """Bring the vec0 index in line with `items` (a database made before sqlite-vec, or rows
        deleted while the extension was not loaded)."""
        t = self.vec_table
        self.db.execute(f"DELETE FROM {t} WHERE rowid NOT IN (SELECT id FROM items WHERE embedder=?)", (self.emb.name,))
        missing = self.db.execute(f"SELECT id, kind, vec FROM items WHERE embedder=? AND id NOT IN (SELECT rowid FROM {t})",
                                  (self.emb.name,)).fetchall()
        for item_id, kind, vec in missing:
            self._index(item_id, kind, vec)
        self.db.commit()

    def _put(self, kind: str, key: str, text: str, meta: dict, success: bool | None, embed_text: str | None = None):
        vec = self.emb.embed([embed_text or text])[0]
        self.db.execute(
            "INSERT INTO items(kind,key,text,meta,success,created,embedder,vec) VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(kind,key,embedder) DO UPDATE SET text=excluded.text, meta=excluded.meta, "
            "success=excluded.success, created=excluded.created, vec=excluded.vec",
            (kind, key, text, json.dumps(meta, ensure_ascii=False), None if success is None else int(success),
             time.time(), self.emb.name, vec.astype(np.float32).tobytes()))
        item_id = self.db.execute("SELECT id FROM items WHERE kind=? AND key=? AND embedder=?",
                                  (kind, key, self.emb.name)).fetchone()[0]
        self._index(item_id, kind, vec.astype(np.float32).tobytes())
        self.db.commit()

    # ---- tasks ----
    def add_task(self, task: str, plan: dict | None, verdict: dict | None, success: bool,
                 changed_files: list[str] | None = None, attempts: int = 1, run: str = "") -> None:
        meta = {"plan_summary": (plan or {}).get("summary", ""), "steps": (plan or {}).get("steps", [])[:12],
                "art_brief": (plan or {}).get("art_brief", ""), "changed_files": changed_files or [],
                "qa_problems": (verdict or {}).get("problems", []), "attempts": attempts, "run": run}
        key = hashlib.sha1((task + run).encode()).hexdigest()[:16]
        self._put("task", key, task, meta, success)

    # ---- code ----
    def index_code(self, ws: Path, pattern: str = "Assets/Scripts/**/*.cs") -> int:
        """(Re)index changed C# files. Returns the number of files re-embedded."""
        ws = Path(ws)
        n = 0
        for f in sorted(ws.glob(pattern)):
            rel = f.relative_to(ws).as_posix()
            text = f.read_text(errors="replace")
            sha = hashlib.sha1(text.encode()).hexdigest()
            row = self.db.execute("SELECT sha FROM files WHERE path=? AND embedder=?", (rel, self.emb.name)).fetchone()
            if row and row[0] == sha:
                continue
            old = self.db.execute("SELECT id FROM items WHERE kind='code' AND key LIKE ? AND embedder=?",
                                  (rel + ":%", self.emb.name)).fetchall()
            for (item_id,) in old:
                if self.vec_table:
                    self.db.execute(f"DELETE FROM {self.vec_table} WHERE rowid=?", (item_id,))
                self.db.execute("DELETE FROM items WHERE id=?", (item_id,))
            lines = text.splitlines()
            chunks = [(i + 1, "\n".join(lines[i:i + CHUNK_LINES])) for i in range(0, len(lines), CHUNK_LINES - 5)]
            vecs = self.emb.embed([f"{rel}\n{c}" for _, c in chunks]) if chunks else []
            for (line, c), v in zip(chunks, vecs):
                cur = self.db.execute("INSERT INTO items(kind,key,text,meta,success,created,embedder,vec) "
                                      "VALUES('code',?,?,?,NULL,?,?,?)", (f"{rel}:{line}", c, json.dumps({"path": rel, "line": line}),
                                                                         time.time(), self.emb.name, v.tobytes()))
                self._index(cur.lastrowid, "code", v.tobytes())
            self.db.execute("INSERT OR REPLACE INTO files VALUES(?,?,?)", (rel, self.emb.name, sha))
            n += 1
        self.db.commit()
        return n

    # ---- search ----
    def _nearest(self, q: np.ndarray, kind: str, n: int) -> list[tuple]:
        """(score, key, text, meta, success) for the n nearest rows, best first. Score = cosine similarity."""
        if self.vec_table:
            hits = self.db.execute(
                f"SELECT v.distance, i.key, i.text, i.meta, i.success FROM {self.vec_table} v JOIN items i ON i.id = v.rowid "
                f"WHERE v.embedding MATCH ? AND v.k = ? AND v.kind = ? ORDER BY v.distance",
                (q.astype(np.float32).tobytes(), n, kind)).fetchall()
            return [(1.0 - d, *rest) for d, *rest in hits]
        rows = self.db.execute("SELECT key,text,meta,success,vec FROM items WHERE kind=? AND embedder=?",
                               (kind, self.emb.name)).fetchall()
        if not rows:
            return []
        scores = np.frombuffer(b"".join(r[4] for r in rows), np.float32).reshape(len(rows), -1) @ q
        return [(float(scores[i]), *rows[i][:4]) for i in np.argsort(-scores)[:n]]

    def search(self, query: str, k: int = 3, kind: str = "task", min_score: float | None = None) -> list[dict]:
        if not self.count(kind):
            return []
        q = self.emb.embed([query], query=True)[0]
        floor = self.emb.min_score if min_score is None else min_score
        # the same request may be stored several times (one row per run): fetch extra rows, show each text once
        out, seen = [], set()
        for score, key, text, meta, success in self._nearest(q, kind, max(k * 8, 32)):
            if score < floor or len(out) >= k:
                break
            if text in seen:
                continue
            seen.add(text)
            out.append({"key": key, "task" if kind == "task" else "code": text, "score": round(float(score), 3),
                        "success": None if success is None else bool(success), **json.loads(meta)})
        return out

    def count(self, kind: str = "task") -> int:
        return self.db.execute("SELECT COUNT(*) FROM items WHERE kind=? AND embedder=?", (kind, self.emb.name)).fetchone()[0]

    @staticmethod
    def format_hits(hits: list[dict]) -> str:
        """Text the planner sees: short, with what worked and what QA complained about."""
        out = ["SIMILAR PAST TASKS (from the team's memory; use them as hints, the project may have changed since):"]
        for h in hits:
            status = "accepted by QA" if h.get("success") else "FAILED"
            out.append(f"- [{status}, similarity {h['score']}] {h['task']}")
            if h.get("plan_summary"):
                out.append(f"  plan: {h['plan_summary']}")
            if h.get("changed_files"):
                out.append(f"  changed: {', '.join(h['changed_files'][:8])}")
            if h.get("qa_problems"):
                out.append(f"  QA problems: {'; '.join(h['qa_problems'][:3])}")
        return "\n".join(out)


# ---------------- import past runs ----------------
def task_from_trace(trace: Path) -> dict | None:
    """Rebuild a memory row from a finished run's trace.jsonl."""
    ev = [json.loads(x) for x in trace.read_text().splitlines() if x.strip()]
    task = next((e.get("task_text") for e in ev if e.get("task_text")), None)
    end = [e for e in ev if e["kind"] == "task_end"]
    if not task or not end:
        return None
    plan = next((e.get("output") for e in ev if e["kind"] == "agent_end" and e["agent"] == "planner"), None)
    verdicts = [e.get("verdict") for e in ev if e["kind"] == "verdict"]
    coders = [e.get("output") or {} for e in ev if e["kind"] == "agent_end" and e["agent"] == "coder"]
    changed = sorted({f for c in coders for f in c.get("changed_files", [])})
    return {"task": task, "plan": plan, "verdict": verdicts[-1] if verdicts else None, "success": bool(end[-1].get("success")),
            "changed_files": changed, "attempts": end[-1].get("attempts", 1), "run": ev[0].get("run", "") + "/" + (ev[0].get("task") or "")}


def import_runs(mem: Memory, roots: list[str]) -> int:
    n = 0
    for root in roots:
        for trace in sorted(Path(root).rglob("trace.jsonl")):
            t = task_from_trace(trace)
            if t:
                mem.add_task(**t)
                n += 1
    return n


# Retrieval check: a differently worded request must find the task it describes.
RETRIEVAL_EVAL = [
    ("Lower the price of the frost tower to 60 coins", "Ice LV1 tower cheaper"),
    ("Third wave needs more heavy enemies", "Wave 3 is too easy"),
    ("Append one more wave at the end with sergeants and tanks", "new final wave"),
    ("Create a green toxic turret based on the basic one", "Poison LV1"),
    ("I want a quick enemy with little HP in the second wave", "Runner"),
    ("Frozen bugs should get hurt more", "slowed (by an Ice tower)"),
    ("Towers should be able to aim at the enemy with the least HP", "Weakest"),
    ("Players can never lose, the base does not lose health", "lives counter never goes down"),
    ("Re-texture the flame tower so it looks like magma", "molten lava"),
]


def retrieval_eval(mem: Memory) -> dict:
    rows = []
    for q, expect in RETRIEVAL_EVAL:
        hits = mem.search(q, k=3, min_score=-1)
        rank = next((i + 1 for i, h in enumerate(hits) if expect.lower() in h["task"].lower()), None)
        rows.append({"query": q, "expected": expect, "rank": rank, "top": hits[0]["task"][:70] if hits else None,
                     "score": hits[0]["score"] if hits else None})
    top1 = sum(r["rank"] == 1 for r in rows)
    return {"embedder": mem.emb.name, "store": mem.backend, "queries": len(rows), "top1": top1,
            "top3": sum(r["rank"] is not None for r in rows), "rows": rows}


def main():
    ap = argparse.ArgumentParser(description="Agents' memory")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("import-runs"); p.add_argument("roots", nargs="+")
    sub.add_parser("index-code")
    p = sub.add_parser("search"); p.add_argument("query"); p.add_argument("--kind", default="task"); p.add_argument("-k", type=int, default=3)
    p = sub.add_parser("eval"); p.add_argument("--embedder", default=None)
    sub.add_parser("stats")
    a = ap.parse_args()
    if a.cmd == "eval":
        # fresh in-memory index of the eval tasks themselves, so the check does not depend on run history
        from evals.tasks import TASKS
        mem = Memory(":memory:", get_embedder(a.embedder))
        for t in TASKS:
            mem.add_task(t.prompt, None, None, True, run=t.id)
        print(json.dumps(retrieval_eval(mem), ensure_ascii=False, indent=1))
        return
    mem = Memory()
    if a.cmd == "import-runs":
        print("imported", import_runs(mem, a.roots), "tasks;", mem.count(), "in memory")
    elif a.cmd == "index-code":
        print("re-indexed", mem.index_code(config.WORKSPACE), "files;", mem.count("code"), "chunks")
    elif a.cmd == "search":
        print(json.dumps(mem.search(a.query, a.k, a.kind), ensure_ascii=False, indent=1))
    else:
        print({"tasks": mem.count(), "code_chunks": mem.count("code"), "embedder": mem.emb.name, "store": mem.backend, "db": str(mem.path)})


if __name__ == "__main__":
    main()
