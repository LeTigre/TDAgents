"""Fine-tuned local router: a small open model (Qwen3-1.7B) learns the router's job with LoRA on Apple
silicon (MLX), so routing runs on the laptop for free instead of calling Haiku for every task.

  python scripts/make_router_data.py                 # labelled tasks: Sonnet writes, Opus labels (teacher)
  python -m tdagents.finetune train                  # LoRA adapter -> models/router-lora (a few minutes)
  python -m tdagents.finetune eval [--haiku]         # keywords / base model / fine-tuned / Haiku on held-out tasks
  TD_ROUTER=local python -m tdagents.orchestrator --route "..."    # the orchestrator uses the local router

The model sees the same instructions as Haiku (the router prompt) and answers with one JSON object.
Base model without the adapter is measured too, so the table shows what the fine-tuning itself bought.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

from . import config
from .router import CLASSIFY_PROMPT, DIFFICULTIES, KINDS, classify_keywords, plan_models

BASE_MODEL = os.environ.get("TD_ROUTER_BASE", "Qwen/Qwen3-1.7B")
DATA = config.ROOT / "data" / "router"
ADAPTER = Path(os.environ.get("TD_ROUTER_ADAPTER", config.ROOT / "models" / "router-lora"))
SYSTEM = CLASSIFY_PROMPT + '\nAnswer with one JSON object and nothing else: {"kind": "...", "difficulty": "..."}'


def to_chat(text: str, kind: str, difficulty: str) -> dict:
    """One training example in the chat format mlx-lm trains on (the loss is only on the answer)."""
    return {"messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text},
                         {"role": "assistant", "content": json.dumps({"kind": kind, "difficulty": difficulty})}]}


def parse_answer(text: str) -> tuple[str, str] | None:
    """The model's answer -> (kind, difficulty); None if it is not a valid label."""
    text = text.split("</think>")[-1]
    try:
        obj = json.loads(text[text.index("{"):text.rindex("}") + 1])
    except ValueError:
        return None
    k, d = obj.get("kind"), obj.get("difficulty")
    return (k, d) if k in KINDS and d in DIFFICULTIES else None


class LocalRouter:
    """Loads the model once (about 2 s), then classifies a task in a fraction of a second."""
    _cache: dict = {}

    def __init__(self, model: str = BASE_MODEL, adapter: Path | None = ADAPTER):
        from mlx_lm import load
        self.model, self.tok = load(model, adapter_path=str(adapter) if adapter else None)
        self.name = f"{model}+lora" if adapter else model

    @classmethod
    def get(cls, adapter: Path | None = ADAPTER) -> "LocalRouter":
        key = str(adapter)
        if key not in cls._cache:
            cls._cache[key] = cls(adapter=adapter)
        return cls._cache[key]

    def classify(self, task: str) -> tuple[str, str, str]:
        from mlx_lm import generate
        msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": task}]
        prompt = self.tok.apply_chat_template(msgs, add_generation_prompt=True, tokenize=False, enable_thinking=False)
        out = generate(self.model, self.tok, prompt=prompt, max_tokens=40, verbose=False)
        got = parse_answer(out)
        if got is None:                  # never block the team on a bad answer: fall back to keywords
            k, d, why = classify_keywords(task)
            return k, d, f"local model answer not valid ({out[:60]!r}), keywords: {why}"
        return got[0], got[1], f"local model {self.name}"


def train(iters: int = 400, layers: int = 16, lr: float = 1e-4, batch: int = 8) -> dict:
    """LoRA on the last `layers` transformer blocks; prompt tokens are masked, the loss is on the JSON answer."""
    ADAPTER.mkdir(parents=True, exist_ok=True)
    rel = lambda p: os.path.relpath(p, config.ROOT)       # relative paths: no local folders in the saved config
    cmd = [sys.executable, "-m", "mlx_lm", "lora", "--model", BASE_MODEL, "--train", "--data", rel(DATA),
           "--adapter-path", rel(ADAPTER), "--iters", str(iters), "--num-layers", str(layers),
           "--learning-rate", str(lr), "--batch-size", str(batch), "--mask-prompt", "--steps-per-eval", "50",
           "--val-batches", "-1", "--steps-per-report", "25", "--seed", "0", "--max-seq-length", "1024"]
    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=config.ROOT)
    log = re.sub(r"\x1b\[[0-9;]*m", "", p.stdout + p.stderr).replace("\r", "\n").replace(str(config.ROOT) + "/", "")
    (ADAPTER / "train.log").write_text(log)
    if p.returncode:
        raise RuntimeError(log[-3000:])
    val = [float(m) for m in re.findall(r"^\s*\d+\s+val\s+([\d.]+)", log, re.M)]
    info = {"base_model": BASE_MODEL, "iters": iters, "lora_layers": layers, "learning_rate": lr, "batch": batch,
            "train_examples": sum(1 for _ in (DATA / "train.jsonl").open()), "minutes": round((time.time() - t0) / 60, 1),
            "val_loss_first": val[0] if val else None, "val_loss_last": val[-1] if val else None,
            "val_loss_curve": val}
    (ADAPTER / "train_info.json").write_text(json.dumps(info, indent=1))
    return info


# ---------------- evaluation ----------------
def test_sets() -> dict[str, list[dict]]:
    """synthetic: held-out requests labelled by the teacher (Opus); real: the eval tasks, labelled by hand."""
    from evals.tasks import TASKS
    syn = [json.loads(l) for l in (DATA / "test_tasks.jsonl").read_text().splitlines()]
    real = [{"text": t.prompt, "kind": t.kind, "difficulty": t.difficulty} for t in TASKS]
    return {"synthetic": syn, "real": real}


def _score(rows: list[dict], preds: list[tuple[str, str]], ms: list[float]) -> dict:
    n = len(rows)
    same_models = sum(plan_models(d, k) == plan_models(r["difficulty"], r["kind"]) for r, (k, d) in zip(rows, preds))
    return {"n": n, "kind": round(sum(r["kind"] == k for r, (k, _) in zip(rows, preds)) / n, 3),
            "difficulty": round(sum(r["difficulty"] == d for r, (_, d) in zip(rows, preds)) / n, 3),
            "both": round(sum((r["kind"], r["difficulty"]) == p for r, p in zip(rows, preds)) / n, 3),
            "same_models": round(same_models / n, 3),
            "median_ms": round(statistics.median(ms)) if ms else 0}


def _run_local(router: LocalRouter, rows):
    preds, ms = [], []
    for r in rows:
        t0 = time.perf_counter()
        k, d, _ = router.classify(r["text"])
        ms.append((time.perf_counter() - t0) * 1000)
        preds.append((k, d))
    return preds, ms


async def _run_haiku(rows, conc: int = 4):
    from . import router as rt
    from .tracing import Tracer
    tracer = Tracer(config.RUNS_DIR / f"router-eval-{time.strftime('%Y%m%d-%H%M%S')}", "router-eval")
    sem = asyncio.Semaphore(conc)
    out: list = [None] * len(rows)

    async def one(i, r):
        async with sem:
            t0 = time.perf_counter()
            x = await rt.route(r["text"], tracer, use_llm=True)
            out[i] = ((x.kind, x.difficulty), (time.perf_counter() - t0) * 1000, x.cost_usd, x.by)
    await asyncio.gather(*[one(i, r) for i, r in enumerate(rows)])
    return out


def haiku_scores(out_dir: Path) -> dict:
    """Haiku on both test sets (a few cents); saved so the local models can be re-measured without paying again."""
    res_all = {}
    for name, rows in test_sets().items():
        res = asyncio.run(_run_haiku(rows))
        s = _score(rows, [x[0] for x in res], [x[1] for x in res])
        s["usd_per_1000"] = round(sum(x[2] for x in res) / len(res) * 1000, 2)
        s["fell_back_to_keywords"] = sum(x[3] != "llm" for x in res)
        s["predictions"] = [list(x[0]) for x in res]
        res_all[name] = s
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "haiku.json").write_text(json.dumps(res_all, indent=1))
    return res_all


def evaluate(with_haiku: bool = False, out_dir: Path | None = None) -> dict:
    sets = test_sets()
    report: dict = {"base_model": BASE_MODEL, "sets": {k: len(v) for k, v in sets.items()}, "methods": {}}
    methods = report["methods"]
    for name, rows in sets.items():
        preds = [classify_keywords(r["text"])[:2] for r in rows]
        methods.setdefault("keywords", {})[name] = {**_score(rows, preds, [0.1] * len(rows)), "usd_per_1000": 0}
    for label, adapter in (("base model, no fine-tuning", None), ("fine-tuned (LoRA)", ADAPTER)):
        r_ = LocalRouter(adapter=adapter)
        for name, rows in sets.items():
            preds, ms = _run_local(r_, rows)
            methods.setdefault(label, {})[name] = {**_score(rows, preds, ms), "usd_per_1000": 0}
        del r_
    saved = (out_dir / "haiku.json") if out_dir else None
    if with_haiku or (saved and saved.exists()):
        hs = json.loads(saved.read_text()) if saved and saved.exists() and not with_haiku else haiku_scores(out_dir)
        methods["Haiku 5.5 (current router)"] = {k: {x: y for x, y in v.items() if x != "predictions"} for k, v in hs.items()}
    info = ADAPTER / "train_info.json"
    if info.exists():
        report["training"] = json.loads(info.read_text())
    return report


def table(report: dict) -> str:
    lines = ["| method | test set | kind | difficulty | both | same models chosen | median time | $ per 1000 tasks |",
             "|---|---|---|---|---|---|---|---|"]
    for m, sets in report["methods"].items():
        for name, s in sets.items():
            t = f"{s['median_ms']} ms" if s["median_ms"] >= 1 else "<1 ms"
            lines.append(f"| {m} | {name} ({s['n']}) | {s['kind']:.0%} | {s['difficulty']:.0%} | {s['both']:.0%} | "
                         f"{s['same_models']:.0%} | {t} | {s['usd_per_1000']} |")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="Fine-tune and evaluate the local router")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("train")
    t.add_argument("--iters", type=int, default=400)
    t.add_argument("--layers", type=int, default=16)
    t.add_argument("--lr", type=float, default=1e-4)
    e = sub.add_parser("eval")
    e.add_argument("--haiku", action="store_true", help="measure the Haiku router again (costs a few cents); "
                   "otherwise a saved haiku.json in --out is reused")
    e.add_argument("--haiku-only", action="store_true", help="only measure Haiku and save haiku.json")
    e.add_argument("--out", default=str(config.ROOT / "reports" / "router_finetune"))
    c = sub.add_parser("classify")
    c.add_argument("task")
    a = ap.parse_args()
    if a.cmd == "train":
        print(json.dumps(train(a.iters, a.layers, a.lr), indent=1))
    elif a.cmd == "eval" and a.haiku_only:
        print(json.dumps({k: {x: y for x, y in v.items() if x != "predictions"} for k, v in haiku_scores(Path(a.out)).items()}, indent=1))
    elif a.cmd == "eval":
        out = Path(a.out)
        rep = evaluate(a.haiku, out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "results.json").write_text(json.dumps(rep, indent=1))
        (out / "table.md").write_text(table(rep) + "\n")
        print(table(rep))
    else:
        print(LocalRouter.get().classify(a.task))


if __name__ == "__main__":
    main()
