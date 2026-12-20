"""Copy finished eval runs from runs/ (git-ignored) into reports/ (committed) and write the model comparison.

- screenshots are re-encoded PNG -> JPG (a run drops from ~38 MB to a few MB), links in the HTML are rewritten
- local absolute paths in traces are made relative to the repo root
- reports/model_comparison.md: one row per eval run

  python scripts/export_reports.py runs/<eval_a> runs/<eval_b> ...
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports"
TEXT = {".html", ".jsonl", ".json", ".md"}


def scrub(text: str) -> str:
    text = text.replace(str(ROOT) + "/", "").replace(str(ROOT), ".")
    return text.replace(str(Path.home()), "~")


def to_jpg(src: Path, dst: Path):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vf", "scale='min(1280,iw)':-2",
                    "-q:v", "4", str(dst)], check=True)


def export(run: Path) -> dict:
    dst = OUT / run.name
    if dst.exists():
        shutil.rmtree(dst)
    jobs = []
    for f in run.rglob("*"):
        if f.is_dir():
            continue
        rel = f.relative_to(run)
        t = dst / rel
        t.parent.mkdir(parents=True, exist_ok=True)
        if f.suffix == ".png":
            jobs.append((f, t.with_suffix(".jpg")))
        elif f.suffix in TEXT:
            s = scrub(f.read_text(encoding="utf-8"))
            if f.suffix == ".html":
                s = s.replace(".png'", ".jpg'").replace('.png"', '.jpg"')
            t.write_text(s, encoding="utf-8")
        else:
            shutil.copy2(f, t)
    with ThreadPoolExecutor(10) as ex:
        list(ex.map(lambda j: to_jpg(*j), jobs))
    res = run / "results.json"
    return json.loads(res.read_text())["summary"] if res.exists() else {}


RERUN_NOTE = (
    "Two first-run failures were on our side and were fixed, then only those tasks were run again for every row "
    "(scripts/merge_reruns.py; the report of each row lists both runs). `tower_upgrade`: the hidden test built tower options "
    "without prefabs, and Sonnet, Opus and the router rightly skip such options, so the test failed correct code. "
    "`crystal_tower` (Haiku): QA asked to switch child objects off and edit_game_data had no way to do it; the op "
    "`active` was added. Haiku failed the re-run too, for a different reason (its planner asked for three materials "
    "on a one-material model), so that failure stays. See docs/postmortems.md, items 6 and 7. "
    "The earlier 8-task table: [model_comparison_8tasks.md](model_comparison_8tasks.md).\n\n")


def comparison(summaries: list[dict]) -> str:
    rows = ["| model (all roles) | solved | first try | QA = grader | QA false accepts | total cost | per task "
            "| median time | total time | tokens in / out | report |",
            "|---|---|---|---|---|---|---|---|---|---|---|"]
    for s in summaries:
        model = s["models"]["coder"].removeprefix("claude-").replace("-", " ").title().replace(" 5 5", " 5.5")
        if s.get("router") or "route" in s["eval"]:
            model = "Router (model per task and role)"
        rows.append(f"| {model} | {s['passed']}/{s['tasks']} | {s['first_try']}/{s['tasks']} "
                    f"| {s['qa_agreement']:.0%} | {s['qa_false_accepts']} | ${s['total_cost_usd']:.2f} "
                    f"| ${s['cost_per_task_usd']:.3f} | {s['median_minutes']} min | {s['total_minutes']} min "
                    f"| {s['tokens_in']:,} / {s['tokens_out']:,} | [{s['eval']}]({s['eval']}/index.html) |")
    return "\n".join(rows)


def main(runs: list[str]):
    OUT.mkdir(exist_ok=True)
    only_copy = "--no-table" in runs           # single-task runs (artist, queue) next to the model table
    runs = [r for r in runs if r != "--no-table"]
    summaries = [export(ROOT / r if not Path(r).is_absolute() else Path(r)) for r in runs]
    if only_copy:
        return
    table = comparison(summaries)
    (OUT / "model_comparison.md").write_text(
        f"# Model comparison on the {summaries[0]['tasks']}-task eval\n\n"
        "Same eval, same game baseline, one model for all roles (planner, artist, coder, balancer, level designer, QA); "
        "the router row picks a model per task and role. "
        "Cost is what the Claude Agent SDK reports (API prices), time is wall clock including Unity.\n\n"
        + RERUN_NOTE
        + table + "\n", encoding="utf-8")
    print(table)


if __name__ == "__main__":
    main(sys.argv[1:])
