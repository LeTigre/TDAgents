"""Replace tasks of a finished eval run with the same tasks from a later re-run, and rebuild the summary and report.

Used after the 16-task eval of 20.12.2026: two failures came from our side (a hidden test whose fixture had tower
options without prefabs, and a missing edit_game_data op), the fixed tasks were re-run for every model, and the
final report keeps the first run's other tasks.

  python scripts/merge_reruns.py runs/<full run> runs/<re-run> [runs/<re-run> ...]
  -> runs/<full run with "-full" replaced by "-final">
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tdagents.eval import report_html, report_md, summarize  # noqa: E402


def main(full: str, reruns: list[str]) -> Path:
    src = ROOT / full
    out = src.with_name(src.name.replace("-full", "-final"))
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(src, out)
    data = json.loads((src / "results.json").read_text())
    rows = {r["task"]: r for r in data["rows"]}
    order = [r["task"] for r in data["rows"]]
    for rr in reruns:
        rdir = ROOT / rr
        for row in json.loads((rdir / "results.json").read_text())["rows"]:
            old = rows[row["task"]]
            row["rerun_of"] = {"eval": data["summary"]["eval"], "passed": old["passed"], "cost_usd": old["cost_usd"]}
            row["rerun_in"] = rdir.name
            rows[row["task"]] = row
            shutil.rmtree(out / row["task"])
            shutil.copytree(rdir / row["task"], out / row["task"])
            print(f"{row['task']}: {'PASS' if old['passed'] else 'FAIL'} -> {'PASS' if row['passed'] else 'FAIL'} ({rdir.name})")
    merged = [rows[t] for t in order]
    s = summarize(merged, out.name)
    s["models"] = data["summary"]["models"]
    s["router"] = "route" in src.name
    s["reruns"] = [Path(r).name for r in reruns]
    s["first_run"] = {k: data["summary"][k] for k in ("passed", "total_cost_usd", "qa_false_accepts")}
    (out / "results.json").write_text(json.dumps({"summary": s, "rows": merged}, ensure_ascii=False, indent=1))
    (out / "report.md").write_text(report_md(s, merged))
    (out / "index.html").write_text(report_html(s, merged))
    print(json.dumps({k: s[k] for k in ("eval", "passed", "tasks", "total_cost_usd", "first_try", "qa_false_accepts")}))
    return out


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
