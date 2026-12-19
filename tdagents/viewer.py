"""Static HTML viewer for traces: runs/<id>/trace.html (one file, no server needed)."""
from __future__ import annotations

import html
import json
import re
import shutil
from pathlib import Path

from .tracing import load

COLORS = {"planner": "#7c5cff", "artist": "#d6457a", "coder": "#1f9d74", "balancer": "#2f6fd6",
          "level_designer": "#b8860b", "qa": "#e07a1f", "router": "#5b6472", None: "#888"}

CSS = """
body{font:14px/1.45 -apple-system,Segoe UI,Roboto,sans-serif;margin:0;background:#f6f7f9;color:#1d2330}
header{background:#1d2330;color:#fff;padding:18px 28px}header h1{margin:0 0 6px;font-size:19px}
.kpis{display:flex;gap:22px;flex-wrap:wrap;margin-top:8px}.kpi b{display:block;font-size:18px}.kpi span{opacity:.7;font-size:12px}
main{padding:18px 28px;max-width:1200px}
.lane{position:relative;height:26px;background:#e6e8ee;border-radius:6px;margin:4px 0 14px}
.seg{position:absolute;top:0;height:26px;border-radius:5px;color:#fff;font-size:11px;padding:4px 6px;box-sizing:border-box;overflow:hidden;white-space:nowrap}
.ev{background:#fff;border:1px solid #e3e5ea;border-left:4px solid #888;border-radius:6px;margin:6px 0;padding:6px 10px}
.ev .h{display:flex;gap:10px;align-items:baseline}.t{color:#8a90a0;font-variant-numeric:tabular-nums;min-width:58px}
.tag{font-size:11px;padding:1px 7px;border-radius:9px;color:#fff}
pre{white-space:pre-wrap;word-break:break-word;background:#f3f4f7;padding:8px;border-radius:5px;max-height:420px;overflow:auto;font-size:12px;margin:6px 0 0}
details summary{cursor:pointer;color:#4a5160}
.ok{color:#1f9d74;font-weight:600}.bad{color:#c8382c;font-weight:600}
.big{border-left-width:6px;background:#fbfbfd}
img.shot{max-width:520px;border-radius:6px;border:1px solid #ddd;margin:6px 8px 0 0}
table{border-collapse:collapse;background:#fff;margin:8px 0}td,th{border:1px solid #e3e5ea;padding:5px 10px;text-align:left}
"""


def _e(s) -> str:
    return html.escape(str(s))


def _fmt(v) -> str:
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, indent=1)
    return str(v)


def _copy_shots(text: str, run_dir: Path) -> list[str]:
    out = []
    for p in re.findall(r'(/[^"\s]+?\.png)', text or ""):
        src = Path(p)
        if src.exists():
            dst = run_dir / "shots" / f"{src.parent.name}-{src.name}"
            dst.parent.mkdir(exist_ok=True)
            if not dst.exists():
                shutil.copy(src, dst)
            out.append(f"shots/{dst.name}")
    return out


def render(events: list[dict], run_dir: Path, title: str = "Agent run") -> str:
    if not events:
        return "<p>empty trace</p>"
    total = max(e["t"] for e in events) or 1
    ends = [e for e in events if e["kind"] == "agent_end"]
    cost = sum(e.get("cost_usd", 0) for e in ends)
    tin = sum(e.get("input_tokens", 0) + e.get("cache_read_tokens", 0) for e in ends)
    tout = sum(e.get("output_tokens", 0) for e in ends)
    tcache = sum(e.get("cache_read_tokens", 0) for e in ends)
    task_end = [e for e in events if e["kind"] == "task_end"]
    status = ("<span class=ok>SUCCESS</span>" if task_end and task_end[-1].get("success")
              else "<span class=bad>FAILED</span>" if task_end else "running")
    task_text = next((e.get("task_text") for e in events if e.get("task_text")), "")
    h = [f"<header><h1>{_e(title)}</h1><div>{_e(task_text)}</div><div class=kpis>"]
    for label, val in [("result", status), ("time", f"{total / 60:.1f} min"), ("cost", f"${cost:.2f}"),
                       ("input tokens", f"{tin:,}"), ("from cache", f"{tcache / tin * 100:.0f}%" if tin else "-"),
                       ("output tokens", f"{tout:,}"),
                       ("tool calls", sum(1 for e in events if e["kind"] == "tool_call")),
                       ("agent runs", len(ends))]:
        h.append(f"<div class=kpi><b>{val}</b><span>{label}</span></div>")
    h.append("</div></header><main>")
    # timeline
    starts = [e for e in events if e["kind"] == "agent_start"]
    h.append("<h3>Timeline</h3><div class=lane>")
    for s in starts:
        end = next((e for e in events if e["kind"] == "agent_end" and e["agent"] == s["agent"] and e["t"] >= s["t"]), None)
        t1 = end["t"] if end else total
        left, width = 100 * s["t"] / total, max(0.5, 100 * (t1 - s["t"]) / total)
        c = COLORS.get(s["agent"], "#888")
        lab = f"{s['agent']} {(t1 - s['t']):.0f}s ${end.get('cost_usd', 0):.2f}" if end else s["agent"]
        h.append(f"<div class=seg title='{_e(lab)}' style='left:{left}%;width:{width}%;background:{c}'>{_e(lab)}</div>")
    h.append("</div>")
    # per-agent table
    if ends:
        h.append("<h3>Agents</h3><table><tr><th>agent</th><th>model</th><th>time</th><th>cost</th><th>turns</th>"
                 "<th>tool calls</th><th>tokens in (cached) / out</th></tr>")
        for s_, e_ in zip(starts, ends):
            h.append(f"<tr><td>{_e(e_['agent'])}</td><td>{_e(s_.get('model'))}</td><td>{e_.get('seconds', 0):.0f}s</td>"
                     f"<td>${e_.get('cost_usd', 0):.3f}</td><td>{e_.get('turns')}</td><td>{e_.get('tool_calls')}</td>"
                     f"<td>{e_.get('input_tokens', 0):,} ({e_.get('cache_read_tokens', 0):,}) / {e_.get('output_tokens', 0):,}</td></tr>")
        h.append("</table>")
    h.append("<h3>Steps</h3>")
    results = {e.get("id"): e for e in events if e["kind"] == "tool_result"}
    for e in events:
        k, a = e["kind"], e.get("agent")
        if k == "tool_result":
            continue  # shown together with its call
        c = COLORS.get(a, "#888")
        tag = f"<span class=tag style='background:{c}'>{_e(a or 'orchestrator')}</span>"
        head = f"<div class=h><span class=t>{e['t']:.0f}s</span>{tag}<b>{_e(k)}</b>"
        body = ""
        if k == "tool_call":
            res = results.get(e.get("id"), {})
            tool = (e.get("tool") or "").replace("mcp__unity__", "unity.").replace("mcp__art__", "art.")
            inp = e.get("input") or {}
            prev = inp.get("file_path") or inp.get("pattern") or (json.dumps(inp, ensure_ascii=False)[:110] if inp else "")
            dur = f" · {res['t'] - e['t']:.0f}s" if res else ""
            err = " <span class=bad>error</span>" if res.get("is_error") else ""
            head = (f"<div class=h><span class=t>{e['t']:.0f}s</span>{tag}<code><b>{_e(tool)}</b></code>"
                    f" <span style='color:#6b7280'>{_e(prev)}</span>{dur}{err}")
            out = res.get("output", "")
            body = (f"<details><summary>input / output ({len(out)} chars)</summary><pre>{_e(_fmt(inp))}</pre>"
                    f"<pre>{_e(out)}</pre></details>")
            if tool.endswith(("playtest", "preview_prefab", "generate_image", "generate_model", "level_preview")):
                body += "".join(f"<img class=shot src='{s_}'>" for s_ in _copy_shots(out, run_dir))
        elif k == "assistant_text":
            body = f"<div style='margin:4px 0 0 68px;color:#374151'>{_e(e.get('text'))}</div>"
        elif k == "agent_start":
            head += f" model <code>{_e(e.get('model'))}</code>"
            body = f"<details><summary>prompt</summary><pre>{_e(e.get('prompt'))}</pre></details>"
        elif k == "agent_end":
            ok = "<span class=ok>ok</span>" if e.get("ok") else f"<span class=bad>failed {_e(e.get('error') or '')}</span>"
            head += (f" {ok} · {e.get('seconds', 0):.0f}s · ${e.get('cost_usd', 0):.3f} · {e.get('turns')} turns ·"
                     f" {e.get('tool_calls')} tools")
            body = f"<details open><summary>structured output</summary><pre>{_e(_fmt(e.get('output')))}</pre></details>"
        elif k in ("verdict", "grade"):
            v = e.get("verdict") or {}
            passed = v.get("passed") if k == "verdict" else e.get("passed")
            label = ("PASSED", "REJECTED") if k == "verdict" else ("GRADER: PASS", "GRADER: FAIL")
            head += " " + (f"<span class=ok>{label[0]}</span>" if passed else f"<span class=bad>{label[1]}</span>")
            rows_ = v.get("checks", []) if k == "verdict" else e.get("checks", [])
            rows = "".join(f"<tr><td>{'✅' if c_.get('passed') else '❌'}</td><td>{_e(c_.get('check'))}</td>"
                           f"<td>{_e(c_.get('evidence', c_.get('detail', '')))}</td></tr>" for c_ in rows_)
            body = f"<table>{rows}</table>" + (f"<pre>{_e(_fmt(v.get('problems')))}</pre>" if v.get("problems") else "")
        elif k == "run_start":
            body = ""
        else:
            rest = {x: y for x, y in e.items() if x not in ("t", "ts", "run", "task", "agent", "kind", "task_text")}
            body = f"<pre>{_e(_fmt(rest))}</pre>" if rest else ""
        big = " big" if k in ("agent_start", "agent_end", "verdict", "rollback", "checkpoint", "task_end", "grade") else ""
        h.append(f"<div class='ev{big}' style='border-left-color:{c}'>{head}</div>{body}</div>")
    h.append("</main>")
    return f"<!doctype html><meta charset=utf-8><title>{_e(title)}</title><style>{CSS}</style>" + "".join(h)


def write_html(run_dir: Path, title: str | None = None) -> Path:
    run_dir = Path(run_dir)
    ev = load(run_dir / "trace.jsonl")
    out = run_dir / "trace.html"
    if title is None and (run_dir / "result.json").exists():
        r = json.loads((run_dir / "result.json").read_text())
        if "passed" in r:
            title = f"{r.get('task', run_dir.name)}: {'PASS' if r['passed'] else 'FAIL'}"
    out.write_text(render(ev, run_dir, title or f"Run {run_dir.name}"))
    return out


if __name__ == "__main__":
    import sys
    print(write_html(Path(sys.argv[1])))
