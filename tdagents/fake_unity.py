"""Offline stand-in for Unity (TD_BACKEND=fake): same interface as UnityBackend,
works on a JSON snapshot of the game data. Used in CI and in Docker, where the
Unity editor is not available. It is not a game simulator, only enough to test
the orchestration, tracing, the MCP server and the graders."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

from . import config

FIXTURE = config.ROOT / "tests" / "fixtures" / "game_data.json"
_TOKEN = re.compile(r"([A-Za-z_]\w*)|\[(\d+)\]")


def parse_path(path: str) -> list:
    """'waves.Array.data[1].groups.Array.data[0].count' -> ['waves', 1, 'groups', 0, 'count']"""
    return [int(i) if i else n for n, i in _TOKEN.findall(path.replace(".Array.data[", "["))]


def _coerce(old, value: str):
    if isinstance(old, bool):
        return value in ("true", "1")
    if isinstance(old, (int, float)) and not isinstance(old, bool):
        f = float(value)  # the JSON dump loses int/float, so keep fractions
        return int(f) if f.is_integer() else f
    if isinstance(old, list):
        return json.loads(value)
    if value == "null":
        return None
    try:
        return float(value) if "." in value else int(value)
    except ValueError:
        return value


class FakeBackend:
    def __init__(self, data: dict | None = None, workspace: Path | None = None):
        self.ws = Path(workspace or config.WORKSPACE)
        self.data = copy.deepcopy(data) if data else json.loads(FIXTURE.read_text())
        self._commits: dict[str, dict] = {}
        self._n = 0
        self.checkpoint("baseline")
        self._commits["baseline"] = copy.deepcopy(self.data)
        self.calls: list[str] = []

    # --- tools ---
    def compile_and_dump(self) -> dict:
        self.calls.append("compile")
        data = copy.deepcopy(self.data)
        gen = self.ws / "Assets" / "Art" / "Generated"
        if gen.is_dir():  # like Unity: every PNG put into the project gets imported
            from PIL import Image
            for f in sorted(gen.rglob("*.png")):
                with Image.open(f) as im:
                    data.setdefault("generated_textures", {})[f.relative_to(self.ws).as_posix()] = \
                        {"width": im.width, "height": im.height}
            for f in sorted(gen.rglob("*.obj")):     # and every model
                tris = sum(1 for line in f.read_text().splitlines() if line.startswith("f "))
                data.setdefault("generated_models", {})[f.relative_to(self.ws).as_posix()] = {"triangles": tris}
        return {"ok": True, "compile_errors": [], "data": data, "seconds": 0}

    def preview(self, prefab: str) -> dict:
        self.calls.append("preview")
        if prefab not in self.data["prefabs"]:
            return {"ok": False, "error": "no prefab " + prefab}
        from PIL import Image
        out = self.ws.parent / "out"
        out.mkdir(parents=True, exist_ok=True)
        png = out / f"preview-{Path(prefab).stem}.png"
        Image.new("RGB", (512, 512), (38, 43, 61)).save(png)
        return {"ok": True, "png": str(png)}

    def set_level(self, corners: list) -> dict:
        """Same checks as the real bridge; the fake 'paints' the terrain perfectly."""
        from . import level as lv
        self.calls.append("set_level")
        lev = self.data["level"]
        errs = lv.validate(lev, corners)
        if errs:
            return {"ok": False, "problems": errs}
        pts = lev["path_points"]
        lev["path_points"] = [pts[0]] + [list(lv.center(lev, c, r)) for c, r in corners] + [pts[-1]]
        road = set(lv.road_cells(lev, corners))
        w, h = lev["grid_size"]
        lev["paint_map"] = ["".join("#" if (c, r) in road else "." for c in range(w)) for r in range(h - 1, -1, -1)]
        lev["paint_agrees"] = 1
        lev["no_build_boxes"] = len(corners) + 1
        return {"ok": True, "log": [f"path: {len(corners)} corners"], "level": lv.describe(lev)}

    def level_preview(self) -> dict:
        from PIL import Image
        from . import level as lv
        self.calls.append("level_preview")
        out = self.ws.parent / "out"
        out.mkdir(parents=True, exist_ok=True)
        png = out / "level-preview.png"
        Image.new("RGB", (840, 560), (60, 40, 40)).save(png)
        return {"ok": True, "png": str(png), "level": lv.describe(self.data["level"])}

    def _component(self, target: str, comp: str) -> dict:
        if target == "scene":
            return self.data[comp]
        return self.data["prefabs"][target][comp]

    def edit(self, edits: list[dict]) -> dict:
        self.calls.append("edit")
        log = []
        try:
            for e in edits:
                if e["op"] in ("duplicate_prefab", "copy_asset"):
                    src, dst = e["target"], e["value"]
                    if src.endswith(".mat"):
                        self.data.setdefault("materials", {})[dst] = copy.deepcopy(self.data["materials"][src])
                    else:
                        self.data["prefabs"][dst] = copy.deepcopy(self.data["prefabs"][src])
                    log.append(f"copied {src} -> {dst}")
                    continue
                if e["op"] == "material":
                    mat = self.data["materials"][e["target"]]
                    if e["path"] not in mat:
                        raise KeyError(f"material has no property {e['path']}")
                    v = str(e["value"])
                    mat[e["path"]] = json.loads(v) if v.startswith("[") else (None if v == "null" else v)
                    if e["path"] == "_BaseMap" and "_MainTex" in mat:
                        mat["_MainTex"] = v
                    if e["path"] == "_EmissionMap":
                        mat["emission_on"] = True
                    log.append(f"material {e['target']}.{e['path']} = {v}")
                    continue
                if e["op"] == "add_model":
                    model, mat, *_ = (str(e["value"]).split("|") + ["-", "auto"])
                    obj = self.ws / model
                    if not obj.exists():
                        raise KeyError(f"no model {model}")
                    tris = sum(1 for line in obj.read_text().splitlines() if line.startswith("f "))
                    self.data["prefabs"][e["target"]].setdefault("renderers", []).append(
                        {"object": e["component"], "type": "MeshRenderer", "enabled": True, "mesh": model,
                         "triangles": tris, "materials": [None if mat in ("-", "") else mat]})
                    log.append(f"{e['target']}: added model {model} as '{e['component']}'")
                    continue
                if e["op"] == "active":
                    rs = [x for x in self.data["prefabs"][e["target"]].get("renderers", []) if x["object"] == e["component"]]
                    if not rs:
                        raise KeyError(f"no object {e['component']} in {e['target']}")
                    on = str(e["value"]).lower() in ("1", "true")
                    for r in rs:  # the fake has no separate object flag: an inactive object means a hidden renderer
                        r["enabled"] = on
                    log.append(f"{e['target']}: object {e['component']} active = {on}")
                    continue
                if "@" in e["component"]:  # renderer on a child object: m_Materials and m_Enabled are modelled
                    comp, child = e["component"].split("@", 1)
                    r = next(x for x in self.data["prefabs"][e["target"]]["renderers"]
                             if x["object"] == child and x["type"] == comp)
                    idx = parse_path(e["path"])
                    if idx[0] == "m_Enabled":
                        r["enabled"] = str(e["value"]).lower() in ("1", "true")
                        log.append(f"{e['target']} {e['component']}.m_Enabled = {e['value']}")
                        continue
                    if idx[0] != "m_Materials":
                        raise KeyError(f"fake backend models only m_Materials on renderers, not {e['path']}")
                    r["materials"][idx[1]] = e["value"]
                    log.append(f"{e['target']} {e['component']}.{e['path']} = {e['value']}")
                    continue
                node = self._component(e["target"], e["component"])
                keys = parse_path(e["path"])
                for k in keys[:-1]:
                    node = node[k]
                last = keys[-1]
                if e["op"] == "resize":
                    arr = node[last]
                    n = int(e["value"])
                    while len(arr) < n:
                        arr.append(copy.deepcopy(arr[-1]))
                    del arr[n:]
                else:
                    node[last] = _coerce(node[last] if not isinstance(node, list) or last < len(node) else None,
                                         str(e["value"]))
                log.append(f"{e['target']} {e['component']}.{e['path']} = {e.get('value')}")
            return {"ok": True, "log": log}
        except (KeyError, IndexError, ValueError, TypeError, StopIteration) as ex:
            return {"ok": False, "error": f"{type(ex).__name__}: {ex}", "log": log}

    def build(self) -> dict:
        return {"ok": True, "result": "Succeeded", "seconds": 0}

    def _balance_numbers(self, data) -> tuple[float, float]:
        """Toy economy for the balance loop: total enemy health against what the bot can buy."""
        enemy = lambda p: (data["prefabs"].get(p) or {}).get("Enemy") or {}
        power = income = 0.0
        for w in data["WaveSpawner"]["waves"]:
            for g in w["groups"]:
                e = enemy(g["prefab"])
                power += g["count"] * e.get("maxHealth", 100) * g.get("healthMultiplier", 1)
                income += g["count"] * e.get("reward", 10)
        lv1 = [t["cost"] for t in data["TowerPlacer"]["towers"] if "LV2" not in t["name"]] or [50]
        return power, (data["TowerPlacer"].get("gold", 300) + income) / (sum(lv1) / len(lv1))

    def playtest(self, bot: bool = True, max_game_seconds: int = 600, bot_skill: float = 1.0, **_) -> dict:
        """No game runs here. With the bot, lives left come from a toy model: the ratio of enemy health
        to the towers the bot can afford (calibrated so the untouched game is an easy win with 20 lives,
        and a weak bot, bot_skill 0.5, still wins with about half). Enough to test the balance loop in CI."""
        self.calls.append("playtest")
        waves = self.data["WaveSpawner"]["waves"]
        spawned: dict[str, int] = {}
        for w in waves:
            for g in w["groups"]:
                name = g["prefab"].split("/")[-1].replace(".prefab", "")
                spawned[name] = spawned.get(name, 0) + g["count"]
        lives = 0
        if bot:
            p0, t0 = self._balance_numbers(self._commits["baseline"])
            p, t = self._balance_numbers(self.data)
            ratio = 0.5 * (p / p0) / ((t / t0) * max(0.1, min(1.0, bot_skill)))
            if "level" in self.data:   # a longer road gives the towers more time: easier
                from . import level as lv
                base = lv.metrics(self._commits["baseline"]["level"], lv.corners_now(self._commits["baseline"]["level"]))
                now = lv.metrics(self.data["level"], lv.corners_now(self.data["level"]))
                ratio *= base["road_length_in_field"] / now["road_length_in_field"]
            lives = max(0, min(20, round(20 * (1.5 - ratio))))
        return {"ok": True, "outcome": "victory" if lives > 0 else "defeat", "wave_reached": len(waves),
                "wave_count": len(waves), "lives_left": lives, "bot_skill": bot_skill if bot else None,
                "spawned": spawned, "errors": [], "screenshots": []}

    def run_tests(self, test_filter=None) -> dict:
        return {"ok": True, "passed": 0, "total": 0, "cases": []}

    # --- checkpoints ---
    def head(self) -> str:
        return f"c{self._n}"

    def save_base_dump(self) -> None:
        self._base_dump = self.compile_and_dump()["data"]

    def diff(self) -> str:
        from .datadiff import format_data_diff
        base = getattr(self, "_base_dump", None)
        return "(fake backend: no file diff)" + ("\n" + format_data_diff(base, self.compile_and_dump()["data"])
                                                  if base is not None else "")

    def checkpoint(self, message: str) -> str:
        self._n += 1
        self._commits[self.head()] = copy.deepcopy(self.data)
        return self.head()

    def rollback(self, commit: str) -> None:
        self.data = copy.deepcopy(self._commits[commit])
