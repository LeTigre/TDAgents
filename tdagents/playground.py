"""Agent playground: a local web page to give the team one task and watch it work, step by step.

  python -m tdagents.playground              # http://127.0.0.1:8790, real agents (Claude) on the Unity copy
  python -m tdagents.playground --demo       # scripted agents on the fake game: no Claude, no Unity, no cost

The page shows every event of the trace as it is written (plan, tool calls, screenshots, QA verdict), lets
you pick models per role or hand the choice to the router, stop a run (the project goes back to the
checkpoint) and undo an accepted change. Standard library only: one process, one run at a time, because
Unity allows one editor process per project.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import threading
import time
import uuid
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import config
from . import orchestrator as orch
from .tracing import Tracer, load
from .viewer import COLORS, _copy_shots, write_html

ROLES = ["planner", "artist", "coder", "balancer", "level_designer", "qa"]
MODEL_CHOICES = ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]
SHOT_TOOLS = ("playtest", "preview_prefab", "generate_image", "generate_model", "level_preview")


class Playground:
    """Runs tasks in a background thread with its own event loop; the HTTP handler only reads state."""

    def __init__(self, backend_factory, runs_dir: Path, demo: bool = False):
        self.backend_factory = backend_factory
        self.runs_dir = Path(runs_dir)
        self.demo = demo
        self.runs: dict[str, dict] = {}
        self.lock = threading.Lock()
        self.backend = None          # created lazily, reused: the fake game keeps its state between runs

    # ---- runs ----
    def busy(self) -> str | None:
        with self.lock:
            return next((rid for rid, r in self.runs.items() if r["status"] == "running"), None)

    def start(self, task: str, models: dict | None, route: bool, attempts: int, memory: bool) -> str:
        if not task.strip():
            raise ValueError("empty task")
        if self.busy():
            raise RuntimeError("another run is in progress")
        rid = time.strftime("%Y%m%d-%H%M%S") + "-pg-" + uuid.uuid4().hex[:4]
        tracer = Tracer(self.runs_dir / rid, rid)
        tracer.task = "playground"
        tracer.emit("run_start", None, kind_of_run="playground", task_text=task, models=models or {}, route=route,
                    demo=self.demo)
        st = {"id": rid, "task": task, "status": "running", "result": None, "error": None, "tracer": tracer,
              "loop": None, "future": None, "base": None, "undone": False}
        with self.lock:
            self.runs[rid] = st
        threading.Thread(target=self._thread, args=(st, models, route, attempts, memory), daemon=True).start()
        return rid

    def _thread(self, st, models, route, attempts, memory_on):
        loop = asyncio.new_event_loop()
        st["loop"] = loop
        try:
            if self.backend is None:
                self.backend = self.backend_factory()
            mem = None
            if memory_on:
                from .memory import Memory
                mem = Memory()
            fut = loop.create_task(orch.run_task(st["task"], st["tracer"], max_attempts=attempts, backend=self.backend,
                                                 models=models or None, memory=mem, route=route))
            st["future"] = fut
            res = loop.run_until_complete(fut)
            st["result"] = asdict(res)
            st["status"] = "accepted" if res.success else ("question" if res.question else "rejected")
        except asyncio.CancelledError:
            st["status"] = "stopped"
            base = self.base_of(st)
            if base:
                self.backend.rollback(base)
            st["tracer"].emit("rollback", None, to=base, reason="stopped from the playground")
        except Exception as e:  # keep the server alive, show the error on the page
            st["status"], st["error"] = "error", f"{type(e).__name__}: {e}"
            st["tracer"].emit("error", None, error=st["error"])
        finally:
            loop.close()
            tr = st["tracer"]
            if st["result"]:
                (tr.dir / "result.json").write_text(json.dumps(st["result"], ensure_ascii=False, indent=1))
            write_html(tr.dir, title=f"Playground: {st['status']}")

    def stop(self, rid: str) -> bool:
        st = self.runs.get(rid)
        if not st or st["status"] != "running" or not st["loop"] or not st["future"]:
            return False
        st["loop"].call_soon_threadsafe(st["future"].cancel)
        return True

    def base_of(self, st) -> str | None:
        ev = next((e for e in load(st["tracer"].path) if e["kind"] == "checkpoint"), None)
        return ev.get("commit") if ev else None

    def undo(self, rid: str) -> str:
        """Undo an accepted change: back to the checkpoint taken before the task, if nothing came after it."""
        st = self.runs.get(rid)
        if not st or st["status"] != "accepted" or st["undone"]:
            raise ValueError("only an accepted run can be undone, once")
        if self.busy():
            raise RuntimeError("a run is in progress")
        commit = (st["result"] or {}).get("commit")
        if commit and self.backend.head() != commit:
            raise RuntimeError("the project changed after this run; undo the later runs first")
        base = self.base_of(st)
        self.backend.rollback(base)
        st["undone"] = True
        st["tracer"].emit("rollback", None, to=base, reason="undone from the playground")
        return base

    # ---- reading ----
    def events(self, rid: str, after: int = 0) -> dict:
        st = self.runs.get(rid)
        if st is None:
            path = self.runs_dir / rid / "trace.jsonl"
            if not path.exists():
                raise KeyError(rid)
            evs, status, res = load(path), "finished", None
            rj = self.runs_dir / rid / "result.json"
            if rj.exists():
                res = json.loads(rj.read_text())
                ok = res.get("success", res.get("passed"))
                status = "accepted" if ok else ("question" if res.get("question") else "rejected")
            out = [self._event(rid, i, e) for i, e in enumerate(evs[after:], start=after)]
            return {"status": status, "next": len(evs), "events": out, "result": res, "error": None, "undone": True}
        else:
            evs, status = (load(st["tracer"].path) if st["tracer"].path.exists() else []), st["status"]
        out = [self._event(rid, i, e) for i, e in enumerate(evs[after:], start=after)]
        return {"status": status, "next": len(evs), "events": out,
                "result": st and st["result"], "error": st and st["error"], "undone": bool(st and st["undone"])}

    def _event(self, rid: str, i: int, e: dict) -> dict:
        e = dict(e, i=i)
        if e["kind"] == "tool_result" and (e.get("tool") or "").endswith(SHOT_TOOLS):
            e["shots"] = [f"/runs/{rid}/{s}" for s in _copy_shots(e.get("output", ""), self.runs_dir / rid)]
        return e

    def history(self, n: int = 15) -> list[dict]:
        rows = []
        for d in sorted(self.runs_dir.glob("*/trace.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:n]:
            first = d.read_text().split("\n", 1)[0]
            try:
                text = json.loads(first).get("task_text") or ""
            except ValueError:
                text = ""
            rows.append({"id": d.parent.name, "task": text[:120],
                         "html": (d.parent / "trace.html").exists()})
        return rows


def eval_tasks() -> list[dict]:
    from evals.tasks import TASKS
    return [{"id": t.id, "kind": t.kind, "difficulty": t.difficulty, "prompt": t.prompt} for t in TASKS]


# ---------- scripted team for --demo (and tests): shows the flow without Claude ----------
def demo_agents(backend, step_delay: float = 0.6):
    from .agents import AgentResult
    state = {"qa": 0}

    async def run_agent(role, prompt, tracer, **kw):
        tracer.emit("agent_start", role, model="scripted-demo", prompt=prompt)
        await asyncio.sleep(step_delay)

        def call(tool, inp, out):
            tid = uuid.uuid4().hex[:8]
            tracer.emit("tool_call", role, tool=tool, id=tid, input=inp)
            tracer.emit("tool_result", role, tool=tool, id=tid, is_error=False, output=out)

        if role == "planner":
            call("mcp__unity__compile_and_read_game_data", {}, "towers: Arrow 50, Fire 70, ..., Ice 75")
            out = {"summary": "Demo plan: make the Ice tower cost 60.", "steps": ["set Ice LV1 cost to 60"],
                   "acceptance_checks": ["Ice LV1 costs 60", "other towers unchanged"], "needs_playtest": False,
                   "art_brief": "", "blocking_question": "", "worker": "coder"}
        elif role == "coder":
            r = backend.edit([{"target": "scene", "component": "TowerPlacer", "path": "towers.Array.data[4].cost",
                               "op": "set", "value": "60"}])
            call("mcp__unity__edit_game_data", {"edits": ["towers[4].cost = 60"]}, json.dumps(r)[:300])
            out = {"summary": "Ice LV1 cost set to 60", "changed_files": [], "compiles": True}
        else:  # qa: rejects once to show the retry loop, then accepts
            state["qa"] += 1
            call("mcp__unity__compile_and_read_game_data", {}, "Ice cost: %s" % backend.data["TowerPlacer"]["towers"][4]["cost"])
            ok = state["qa"] % 2 == 0
            out = {"passed": ok, "redo_art": False,
                   "checks": [{"check": "Ice LV1 costs 60", "passed": True, "evidence": "data dump"},
                              {"check": "playtest still winnable", "passed": ok,
                               "evidence": "bot won" if ok else "demo: QA asks for one more look"}],
                   "problems": [] if ok else ["demo rejection: QA wants the playtest evidence"]}
        await asyncio.sleep(step_delay)
        tracer.emit("agent_end", role, ok=True, output=out, cost_usd=0.0, seconds=step_delay * 2, turns=1,
                    tool_calls=1, input_tokens=0, output_tokens=0, cache_read_tokens=0)
        return AgentResult(role=role, ok=True, output=out, text="", cost_usd=0.0)
    return run_agent


# ---------- HTTP ----------
def make_handler(pg: Playground):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            data = body if isinstance(body, bytes) else (
                json.dumps(body, ensure_ascii=False, default=str) if not isinstance(body, str) else body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            try:
                if u.path == "/":
                    return self._send(200, page(pg.demo), "text/html; charset=utf-8")
                if u.path == "/api/state":
                    return self._send(200, {"busy": pg.busy(), "demo": pg.demo, "history": pg.history(),
                                            "tasks": eval_tasks(), "models": MODEL_CHOICES, "roles": ROLES})
                m = re.fullmatch(r"/api/runs/([\w.-]+)/events", u.path)
                if m:
                    return self._send(200, pg.events(m[1], int(q.get("after", ["0"])[0])))
                m = re.fullmatch(r"/runs/([\w.-]+)/([\w./-]+)", u.path)
                if m and ".." not in m[2]:
                    f = (pg.runs_dir / m[1] / m[2]).resolve()
                    if pg.runs_dir.resolve() in f.parents and f.is_file():
                        ctype = {".png": "image/png", ".jpg": "image/jpeg", ".html": "text/html; charset=utf-8",
                                 ".json": "application/json"}.get(f.suffix, "application/octet-stream")
                        return self._send(200, f.read_bytes(), ctype)
                return self._send(404, {"error": "not found"})
            except KeyError:
                return self._send(404, {"error": "unknown run"})

        def do_POST(self):
            u = urlparse(self.path)
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if u.path == "/api/run":
                    models = {r: m for r, m in (body.get("models") or {}).items() if r in ROLES and m in MODEL_CHOICES}
                    rid = pg.start(body.get("task", ""), models, bool(body.get("route")),
                                   max(1, min(3, int(body.get("attempts", 3)))), bool(body.get("memory")))
                    return self._send(200, {"id": rid})
                m = re.fullmatch(r"/api/runs/([\w.-]+)/(stop|undo)", u.path)
                if m:
                    if m[2] == "stop":
                        return self._send(200, {"stopped": pg.stop(m[1])})
                    return self._send(200, {"undone_to": pg.undo(m[1])})
                return self._send(404, {"error": "not found"})
            except (ValueError, RuntimeError) as e:
                return self._send(409, {"error": str(e)})
    return H


def serve(pg: Playground, host: str = "127.0.0.1", port: int = 8790) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((host, port), make_handler(pg))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def page(demo: bool) -> str:
    colors = json.dumps({k or "orchestrator": v for k, v in COLORS.items()})
    return PAGE.replace("__COLORS__", colors).replace("__DEMO__", "true" if demo else "false")


PAGE = r"""<!doctype html><meta charset=utf-8><title>TDAgents playground</title>
<style>
body{font:14px/1.45 -apple-system,Segoe UI,Roboto,sans-serif;margin:0;background:#f6f7f9;color:#1d2330}
header{background:#1d2330;color:#fff;padding:14px 24px;display:flex;gap:16px;align-items:baseline}
header h1{margin:0;font-size:18px}header span{opacity:.7}
.wrap{display:grid;grid-template-columns:380px 1fr;gap:18px;padding:18px 24px}
.wrap>div:first-child{position:sticky;top:12px;align-self:start}
.card{background:#fff;border:1px solid #e3e5ea;border-radius:8px;padding:14px}
textarea{width:100%;box-sizing:border-box;height:120px;font:inherit;padding:8px;border:1px solid #cfd3db;border-radius:6px}
select,button{font:inherit}label{display:block;margin:6px 0 2px;color:#4a5160;font-size:12px}
.roles{display:grid;grid-template-columns:110px 1fr;gap:4px 8px;align-items:center;margin-top:6px}
button{padding:7px 14px;border-radius:6px;border:1px solid #cfd3db;background:#fff;cursor:pointer}
button.go{background:#1f9d74;border-color:#1f9d74;color:#fff}button.stop{background:#c8382c;border-color:#c8382c;color:#fff}
button:disabled{opacity:.45;cursor:default}
.ev{background:#fff;border:1px solid #e3e5ea;border-left:4px solid #888;border-radius:6px;margin:6px 0;padding:6px 10px}
.h{display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}.t{color:#8a90a0;min-width:44px;font-variant-numeric:tabular-nums}
.tag{font-size:11px;padding:1px 7px;border-radius:9px;color:#fff}
pre{white-space:pre-wrap;word-break:break-word;background:#f3f4f7;padding:8px;border-radius:5px;max-height:320px;overflow:auto;font-size:12px;margin:6px 0 0}
.ok{color:#1f9d74;font-weight:600}.bad{color:#c8382c;font-weight:600}
img.shot{max-width:440px;border-radius:6px;border:1px solid #ddd;margin:6px 8px 0 0}
#status{font-weight:600}.muted{color:#6b7280;font-size:12px}
#hist a{display:block;margin:3px 0;color:#2f6fd6;text-decoration:none;font-size:12px}
.kpis{display:flex;gap:18px;margin:6px 0 10px}.kpis b{display:block;font-size:17px}.kpis span{color:#6b7280;font-size:12px}
</style>
<header><h1>TDAgents playground</h1><span id=mode></span></header>
<div class=wrap>
<div>
 <div class=card>
  <label>Task for the team</label>
  <textarea id=task placeholder="e.g. Make the Ice tower cheaper: 60 gold instead of 75."></textarea>
  <label>or take an eval task</label>
  <select id=preset><option value="">-</option></select>
  <label>Models</label>
  <select id=mode_sel><option value=route>router picks per role</option><option value=fixed selected>fixed per role</option></select>
  <div class=roles id=roles></div>
  <label>Attempts</label><select id=attempts><option>1</option><option>2</option><option selected>3</option></select>
  <label><input type=checkbox id=memory> use memory of past tasks</label>
  <div style="margin-top:12px;display:flex;gap:8px">
   <button class=go id=go>Run</button><button class=stop id=stop disabled>Stop</button><button id=undo disabled>Undo change</button>
  </div>
  <p class=muted>Stop and failed runs return the project to the checkpoint taken before the task.
  Undo reverts an accepted change.</p>
 </div>
 <div class=card style="margin-top:14px"><b>Recent runs</b><div id=hist></div></div>
</div>
<div>
 <div class=card><div>Status: <span id=status>idle</span> <span id=rid class=muted></span></div>
  <div class=kpis id=kpis></div><div id=answer></div></div>
 <div id=log></div>
</div></div>
<script>
const COLORS=__COLORS__, DEMO=__DEMO__;
let run=null, next=0, timer=null, state=null;
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmt=v=>typeof v==='object'?JSON.stringify(v,null,1):String(v);
async function api(path,body){const r=await fetch(path,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});
 const j=await r.json(); if(!r.ok) throw new Error(j.error||r.status); return j;}
async function init(){
 state=await api('/api/state');
 $('mode').textContent=DEMO?'demo: scripted agents on the fake game, no Claude calls':'real agents on the Unity copy';
 for(const t of state.tasks){const o=document.createElement('option');o.value=t.prompt;o.textContent=`${t.id} (${t.kind}, ${t.difficulty})`;$('preset').append(o);}
 for(const r of state.roles){$('roles').insertAdjacentHTML('beforeend',`<span>${r}</span><select data-role=${r}>${state.models.map(m=>`<option ${m.includes('haiku')?'selected':''}>${m}</option>`).join('')}</select>`);}
 showHist(state.history);
 $('hist').onclick=e=>{const a=e.target.closest('a'); if(a){e.preventDefault(); open(a.dataset.id);}};
 if(state.busy) open(state.busy);
}
function showHist(h){ $('hist').innerHTML=h.map(h=>`<a href="#" data-id="${h.id}">${esc(h.id)}: ${esc(h.task)}</a>`).join('')||'<span class=muted>none yet</span>';
}
$('preset').onchange=()=>{ if($('preset').value) $('task').value=$('preset').value; };
$('mode_sel').onchange=()=>{$('roles').style.opacity=$('mode_sel').value==='route'?.4:1};
$('go').onclick=async()=>{
 const models={}; if($('mode_sel').value==='fixed') document.querySelectorAll('[data-role]').forEach(s=>models[s.dataset.role]=s.value);
 try{const r=await api('/api/run',{task:$('task').value,route:$('mode_sel').value==='route',models,attempts:+$('attempts').value,memory:$('memory').checked});
  open(r.id);}catch(e){alert(e.message)}
};
$('stop').onclick=async()=>{ if(run) await api(`/api/runs/${run}/stop`,{}); };
$('undo').onclick=async()=>{ try{const r=await api(`/api/runs/${run}/undo`,{}); $('undo').disabled=true; $('answer').insertAdjacentHTML('beforeend',`<p class=muted>Undone: project back at ${esc(r.undone_to)}</p>`);}catch(e){alert(e.message)} };
function open(id){ run=id; next=0; $('log').innerHTML=''; $('answer').innerHTML=''; $('rid').textContent=id; clearTimeout(timer); poll(); }
const results={};
function tag(a){return `<span class=tag style="background:${COLORS[a||'orchestrator']||'#888'}">${esc(a||'orchestrator')}</span>`}
function render(e){
 const a=e.agent, c=COLORS[a||'orchestrator']||'#888'; let head=`<span class=t>${e.t.toFixed(0)}s</span>${tag(a)}<b>${esc(e.kind)}</b>`, body='';
 if(e.kind==='tool_result'){const box=document.getElementById('call-'+e.id); if(box){
   box.querySelector('.res').innerHTML=`<details><summary>${e.is_error?'<span class=bad>error</span>':'result'} (${(e.output||'').length} chars)</summary><pre>${esc(e.output)}</pre></details>`+(e.shots||[]).map(s=>`<img class=shot src="${s}">`).join('');}
   return;}
 if(e.kind==='tool_call'){const tool=(e.tool||'').replace('mcp__unity__','unity.').replace('mcp__art__','art.').replace('mcp__memory__','memory.');
   head=`<span class=t>${e.t.toFixed(0)}s</span>${tag(a)}<code><b>${esc(tool)}</b></code> <span class=muted>${esc(JSON.stringify(e.input||{}).slice(0,120))}</span>`;
   body=`<div class=res><span class=muted>running…</span></div>`;}
 else if(e.kind==='assistant_text') body=`<div style="color:#374151">${esc(e.text)}</div>`;
 else if(e.kind==='agent_start'){head+=` model <code>${esc(e.model)}</code>`; body=`<details><summary>prompt</summary><pre>${esc(e.prompt)}</pre></details>`;}
 else if(e.kind==='agent_end'){head+=` ${e.ok?'<span class=ok>ok</span>':'<span class=bad>failed '+esc(e.error||'')+'</span>'} · ${(e.seconds||0).toFixed(0)}s · $${(e.cost_usd||0).toFixed(3)}`;
   body=`<details ${a==='planner'?'open':''}><summary>output</summary><pre>${esc(fmt(e.output))}</pre></details>`;}
 else if(e.kind==='verdict'){const v=e.verdict||{}; head+=' '+(v.passed?'<span class=ok>PASSED</span>':'<span class=bad>REJECTED</span>');
   body='<table>'+(v.checks||[]).map(x=>`<tr><td>${x.passed?'✅':'❌'}</td><td>${esc(x.check)}</td><td class=muted>${esc(x.evidence)}</td></tr>`).join('')+'</table>'+((v.problems||[]).length?`<pre>${esc(v.problems.join('\n'))}</pre>`:'');}
 else if(e.kind!=='run_start'){const rest={...e}; for(const k of ['t','ts','run','task','agent','kind','task_text','i']) delete rest[k]; body=Object.keys(rest).length?`<pre>${esc(fmt(rest))}</pre>`:'';}
 const id=e.kind==='tool_call'?` id="call-${esc(e.id)}"`:'';
 $('log').insertAdjacentHTML('beforeend',`<div class=ev${id} style="border-left-color:${c}"><div class=h>${head}</div>${body}</div>`);
}
async function poll(){
 const my=run; let j; try{ j=await api(`/api/runs/${run}/events?after=${next}`);}catch(e){ $('status').textContent=e.message; return;}
 if(my!==run) return;
 const atBottom=j.status==='running' && innerHeight+scrollY>=document.body.scrollHeight-40;
 j.events.forEach(render); next=j.next; if(atBottom && j.events.length) scrollTo(0,document.body.scrollHeight);
 $('status').textContent=j.status; $('status').className=j.status==='accepted'?'ok':(['rejected','error','stopped'].includes(j.status)?'bad':'');
 $('stop').disabled=j.status!=='running'; $('go').disabled=j.status==='running';
 $('undo').disabled=!(j.status==='accepted' && !j.undone);
 const r=j.result; if(r){ $('kpis').innerHTML=[['attempts',r.attempts],['time',r.seconds+' s'],['cost','$'+(r.cost_usd||0).toFixed(3)],['commit',(r.commit||'-').slice(0,8)]].map(([k,v])=>`<div><b>${esc(v)}</b><span>${k}</span></div>`).join('');
   if(r.question && !$('answer').innerHTML) $('answer').innerHTML=`<p><b>The planner asks before changing anything:</b> ${esc(r.question)}</p>`;
   if(!$('tracelink')) $('answer').insertAdjacentHTML('beforeend',`<p id=tracelink><a href="/runs/${run}/trace.html" target=_blank>full trace page</a></p>`); }
 if(j.error) $('answer').innerHTML=`<p class=bad>${esc(j.error)}</p>`;
 if(j.status==='running') timer=setTimeout(poll,1000); else api('/api/state').then(s=>showHist(s.history));
 if(j.status!=='running') if(!r && j.status==='finished' && !$('tracelink')) $('answer').innerHTML=`<p id=tracelink><a href="/runs/${run}/trace.html" target=_blank>full trace page</a></p>`;
}
init();
</script>"""


def main():
    ap = argparse.ArgumentParser(description="Local web page to run tasks with the agent team and watch them")
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--demo", action="store_true", help="scripted agents on the fake game (no Claude, no Unity)")
    a = ap.parse_args()
    if a.demo:
        from .fake_unity import FakeBackend
        backend = FakeBackend()
        orch.run_agent = demo_agents(backend)
        pg = Playground(lambda: backend, config.RUNS_DIR, demo=True)
    else:
        from .unity import get_backend
        pg = Playground(get_backend, config.RUNS_DIR)
    serve(pg, port=a.port)
    print(f"playground: http://127.0.0.1:{a.port}  ({'demo' if a.demo else config.BACKEND} backend), Ctrl+C to stop")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
