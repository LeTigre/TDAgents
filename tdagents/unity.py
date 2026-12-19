"""Unity backend: runs the Unity editor in batchmode and the built player.

All the agents' access to Unity goes through this module (wrapped by the MCP
server in mcp_server.py). One Unity process per project at a time, guarded
by a file lock.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import re
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path

from . import config

CS_ERROR = re.compile(r"^(Assets/[^\n]*?\(\d+,\d+\)): error (CS\d+): (.*)$", re.M)


class UnityError(RuntimeError):
    pass


class UnityBackend:
    def __init__(self, workspace: Path | None = None, unity_bin: str | None = None):
        self.ws = Path(workspace or config.WORKSPACE)
        self.unity = unity_bin or config.UNITY_BIN
        self.out = self.ws.parent / "out"
        self.out.mkdir(parents=True, exist_ok=True)
        self._dump_cache: tuple[str, dict] | None = None

    # ---------------- low level ----------------
    @contextmanager
    def _lock(self):
        with open(self.out / ".unity.lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def _run_editor(self, method: str | None, extra: list[str] | None = None, timeout: int = 1800) -> dict:
        """Start Unity in batchmode, optionally call AgentBridge.<method>. Returns
        {exit, seconds, log, result, compile_errors}."""
        tag = f"{method or 'tests'}-{int(time.time() * 1000)}"
        log = self.out / f"{tag}.log"
        res_file = self.out / f"{tag}.json"
        cmd = [self.unity, "-batchmode", "-projectPath", str(self.ws), "-logFile", str(log)]
        if method:
            cmd += ["-quit", "-executeMethod", f"AgentBridge.{method}", "-bridgeOut", str(res_file)]
        cmd += extra or []
        t0 = time.time()
        with self._lock():
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
                code = proc.returncode
            except subprocess.TimeoutExpired:
                code = -9
        text = log.read_text(errors="replace") if log.exists() else ""
        errors = sorted({f"{m[0]}: {m[1]} {m[2]}" for m in CS_ERROR.findall(text)})
        result = None
        if res_file.exists():
            try:
                result = json.loads(res_file.read_text())
            except json.JSONDecodeError:
                result = {"raw": res_file.read_text()[:2000]}
        return {"exit": code, "seconds": round(time.time() - t0, 1), "log": str(log),
                "result": result, "compile_errors": errors}

    def git(self, *args: str, check: bool = True) -> str:
        p = subprocess.run(["git", "-C", str(self.ws), *args], capture_output=True, text=True)
        if check and p.returncode != 0:
            raise UnityError(f"git {' '.join(args)} failed: {p.stderr.strip()}")
        return p.stdout

    def _state_key(self) -> str:
        h = hashlib.sha1(self.git("rev-parse", "HEAD").encode())
        h.update(self.git("diff", "HEAD", "--", "Assets").encode())
        h.update(self.git("ls-files", "--others", "--exclude-standard", "Assets").encode())
        return h.hexdigest()

    # ---------------- tools ----------------
    def compile_and_dump(self) -> dict:
        """Compile all scripts; on success also return the game data (towers, waves, prefab stats)."""
        key = self._state_key()
        if self._dump_cache and self._dump_cache[0] == key:
            return {"ok": True, "compile_errors": [], "data": self._dump_cache[1], "cached": True}
        r = self._run_editor("Dump")
        data = r["result"] if isinstance(r["result"], dict) else None
        ok = not r["compile_errors"] and data is not None and "error" not in data
        if ok:
            self._dump_cache = (key, data)
        out = {"ok": ok, "compile_errors": r["compile_errors"], "seconds": r["seconds"], "data": data}
        if not ok and not r["compile_errors"]:
            out["log_tail"] = Path(r["log"]).read_text(errors="replace")[-3000:] if Path(r["log"]).exists() else ""
        return out

    def edit(self, edits: list[dict]) -> dict:
        """Apply serialized-property edits to the main scene or prefabs.
        edit = {target: "scene"|prefab path, component, path, op: set|resize|duplicate_prefab, value}"""
        lines = []
        for e in edits:
            vals = [str(e.get(k, "-")) for k in ("target", "component", "path", "op", "value")]
            if any("\t" in v or "\n" in v for v in vals):
                return {"ok": False, "error": "tabs/newlines are not allowed in edit fields"}
            lines.append("\t".join(vals))
        args = Path(tempfile.mkstemp(suffix=".tsv", dir=self.out)[1])
        args.write_text("\n".join(lines))
        r = self._run_editor("Edit", ["-bridgeArgs", str(args)])
        self._dump_cache = None
        res = r["result"] or {"ok": False, "error": "no result from Unity"}
        if r["compile_errors"]:
            res = {"ok": False, "error": "scripts do not compile, fix them first", "compile_errors": r["compile_errors"]}
        return res

    def preview(self, prefab: str) -> dict:
        """Render one prefab (a tower, an enemy) to a 512x512 PNG in an empty scene: lets the artist
        and QA look at a re-skinned model without building and playing the game."""
        if not prefab.startswith("Assets/") or not prefab.endswith(".prefab"):
            return {"ok": False, "error": "prefab must be an Assets/... .prefab path"}
        png = self.out / f"preview-{Path(prefab).stem}-{int(time.time() * 1000)}.png"
        r = self._run_editor("Preview", ["-bridgeArgs", prefab, "-previewOut", str(png)])
        if r["compile_errors"]:
            return {"ok": False, "error": "scripts do not compile", "compile_errors": r["compile_errors"]}
        res = r["result"] or {"ok": False, "error": "no result from Unity"}
        if res.get("ok") and not png.exists():
            res = {"ok": False, "error": "Unity did not write the PNG"}
        return res

    def set_level(self, corners: list) -> dict:
        """Rebuild the road from corner cells (validated by tdagents.level first): path points, no-build
        boxes, terrain paint and the decor along the road, in one Unity session."""
        from . import level as lv
        d = self.compile_and_dump()
        if not d["ok"]:
            return {"ok": False, "error": "scripts do not compile, fix them first", "compile_errors": d["compile_errors"]}
        errs = lv.validate(d["data"]["level"], corners)
        if errs:
            return {"ok": False, "problems": errs}
        args = Path(tempfile.mkstemp(suffix=".txt", dir=self.out)[1])
        args.write_text(";".join(f"{int(c)},{int(r)}" for c, r in corners))
        r = self._run_editor("SetLevel", ["-bridgeArgs", str(args)])
        self._dump_cache = None
        res = r["result"] or {"ok": False, "error": "no result from Unity"}
        if res.get("ok") and "level" in res:
            res["level"] = lv.describe(res["level"])
        return res

    def level_preview(self) -> dict:
        """The build field from straight above with the walking line drawn on it (PNG, ~30 s, no build)."""
        from . import level as lv
        png = self.out / f"level-{int(time.time() * 1000)}.png"
        r = self._run_editor("LevelPreview", ["-previewOut", str(png)])
        if r["compile_errors"]:
            return {"ok": False, "error": "scripts do not compile", "compile_errors": r["compile_errors"]}
        res = r["result"] or {"ok": False, "error": "no result from Unity"}
        if res.get("ok") and not png.exists():
            res = {"ok": False, "error": "Unity did not write the PNG"}
        if res.get("ok") and "level" in res:
            res["level"] = lv.describe(res["level"])
        return res

    def build(self) -> dict:
        app = self.ws / "Builds" / "TD.app"
        r = self._run_editor("Build", ["-buildPath", str(app)], timeout=3600)
        # Unity's build touches ProjectSettings (Input System preload, runInBackground): agents never
        # edit ProjectSettings, so put the committed version back.
        self.git("checkout", "--", "ProjectSettings", check=False)
        res = r["result"] or {"result": "Failed", "errors": ["no build result"]}
        res["ok"] = res.get("result") == "Succeeded"
        if r["compile_errors"]:
            res["compile_errors"] = r["compile_errors"]
        return res

    def playtest(self, bot: bool = True, max_game_seconds: int = 600, shots: str = "20,90",
                 timescale: float = 6, rebuild: bool = True, bot_skill: float = 1.0) -> dict:
        """Build the player (skipped when nothing in Assets changed since the last build), run it hidden
        with the AgentProbe bot, return state.json."""
        app0 = self.ws / "Builds" / "TD.app"
        if rebuild and not (getattr(self, "_built_key", None) == self._state_key() and app0.exists()):
            b = self.build()
            if not b["ok"]:
                return {"ok": False, "stage": "build", "build": b}
            self._built_key = self._state_key()
        app = self.ws / "Builds" / "TD.app"
        run_dir = self.out / f"probe-{int(time.time() * 1000)}"
        run_dir.mkdir()
        cmd = ["open", "-g", "-j", "-n", "-W", str(app), "--args",
               "-agentprobe", str(run_dir), "-probe-bot", "on" if bot else "off",
               "-probe-maxtime", str(max_game_seconds), "-probe-shots", shots,
               "-probe-timescale", str(timescale), "-probe-bot-skill", str(bot_skill),
               "-screen-fullscreen", "0", "-screen-width", "1280", "-screen-height", "720",
               "-logFile", str(run_dir / "player.log")]
        t0 = time.time()
        try:
            subprocess.run(cmd, timeout=max_game_seconds / timescale + 180)
        except subprocess.TimeoutExpired:
            subprocess.run(["pkill", "-f", str(app)])
        state_file = run_dir / "state.json"
        if not state_file.exists():
            return {"ok": False, "stage": "run", "error": "player did not write state.json",
                    "player_log_tail": (run_dir / "player.log").read_text(errors="replace")[-3000:]
                    if (run_dir / "player.log").exists() else ""}
        state = json.loads(state_file.read_text())
        state["ok"] = True
        state["real_seconds_total"] = round(time.time() - t0, 1)
        return state

    def run_tests(self, test_filter: str | None = None) -> dict:
        """Run EditMode tests with the Unity Test Framework, parse NUnit XML."""
        res = self.out / f"tests-{int(time.time() * 1000)}.xml"
        extra = ["-runTests", "-testPlatform", "EditMode", "-testResults", str(res)]
        if test_filter:
            extra += ["-testFilter", test_filter]
        r = self._run_editor(None, extra)
        if not res.exists():
            return {"ok": False, "compile_errors": r["compile_errors"], "error": "no test results"}
        root = ET.parse(res).getroot()
        cases = [{"name": c.get("fullname"), "result": c.get("result"),
                  "message": (c.findtext("failure/message") or "").strip()[:500]}
                 for c in root.iter("test-case")]
        passed = sum(c["result"] == "Passed" for c in cases)
        return {"ok": bool(cases) and passed == len(cases), "passed": passed, "total": len(cases), "cases": cases}

    # ---------------- git checkpoints ----------------
    def head(self) -> str:
        return self.git("rev-parse", "HEAD").strip()

    def save_base_dump(self) -> None:
        """Remember the game data at the start of a task, so show_changes can list what changed in it."""
        r = self.compile_and_dump()
        if r.get("ok"):
            (self.out / "base_dump.json").write_text(json.dumps(r["data"]))

    def diff(self) -> str:
        self.git("add", "-A", "Assets", "ProjectSettings")
        text = self.git("diff", "--cached", "--stat") + "\n" + self.git("diff", "--cached", "--", "*.cs")[:20000]
        base = self.out / "base_dump.json"
        if base.exists():
            from .datadiff import format_data_diff
            now = self.compile_and_dump()
            if now.get("ok"):
                text += "\n" + format_data_diff(json.loads(base.read_text()), now["data"])
                text += "\n(.prefab/.unity line counts above include Unity re-serialisation noise; trust the data changes.)"
        return text

    def changed_files(self, a: str, b: str) -> list[str]:
        return [x for x in self.git("diff", "--name-only", a, b).splitlines() if not x.endswith(".meta")]

    def checkpoint(self, message: str) -> str:
        self.git("add", "-A", "Assets", "ProjectSettings")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.head()

    def rollback(self, commit: str) -> None:
        self.git("reset", "-q", "--hard", commit)
        self.git("clean", "-q", "-fd", "Assets")
        self._dump_cache = None


def get_backend():
    if config.BACKEND == "fake":
        from .fake_unity import FakeBackend
        return FakeBackend()
    return UnityBackend()
