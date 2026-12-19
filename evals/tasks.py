"""Eval tasks. Each task has a prompt for the agents and a grader that checks the
result independently of the agents (game data dump, bot playtest, hidden unit tests)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

BUG_FILE = "Assets/Scripts/Enemies/WaveSpawner.cs"
BUG_FROM = "lives = Mathf.Max(0, lives - enemy.DamageToBase);"
BUG_TO = "lives = Mathf.Max(0, lives);"


@dataclass
class Task:
    id: str
    kind: str            # data | content | code | bugfix
    difficulty: str      # easy | medium | hard
    prompt: str
    grade: Callable      # grade(g: Grader) -> list[(check, passed, detail)]
    hidden_tests: list[str] = field(default_factory=list)
    setup: Callable[[Path], None] | None = None


# ---------- helpers over the game data dump ----------
def towers(d):
    return d["TowerPlacer"]["towers"]


def tower(d, name):
    return next((t for t in towers(d) if t["name"] == name), None)


def waves(d):
    return d["WaveSpawner"]["waves"]


def grp(g):
    return (g["prefab"].split("/")[-1].replace(".prefab", ""), g["count"], round(g["interval"], 3),
            round(g["delay"], 3), round(g["healthMultiplier"], 3))


def stats(d, prefab, comp):
    return (d["prefabs"].get(prefab) or {}).get(comp)


def same(a, b):
    return a == b


# ---------- graders ----------
def g_ice(g):
    d, b = g.data, g.base
    t = tower(d, "Ice LV1")
    others_same = [x for x in towers(d) if x["name"] != "Ice LV1"] == [x for x in towers(b) if x["name"] != "Ice LV1"]
    return [("Ice LV1 costs 60", t is not None and t["cost"] == 60, t),
            ("other towers unchanged", others_same, ""),
            ("waves unchanged", waves(d) == waves(b), "")]


def g_wave3(g):
    d, b = g.data, g.base
    w3 = [grp(x) for x in waves(d)[2]["groups"]]
    old = [grp(x) for x in waves(b)[2]["groups"]]
    others = [w for i, w in enumerate(waves(d)) if i != 2] == [w for i, w in enumerate(waves(b)) if i != 2]
    return [("old wave 3 groups kept", all(o in w3 for o in old), w3),
            ("new tank group 4 x 3s, delay 8", ("Enemy_Tank", 4, 3.0, 8.0, 1.0) in w3, w3),
            ("wave 3 has 3 groups", len(w3) == 3, len(w3)),
            ("other waves unchanged", others, "")]


def g_final_wave(g):
    d, b = g.data, g.base
    ws = waves(d)
    last = [grp(x) for x in ws[-1]["groups"]] if ws else []
    p = g.playtest(bot=True)
    return [("9 waves", len(ws) == 9, len(ws)),
            ("first 8 waves unchanged", ws[:8] == waves(b), ""),
            ("sergeants 10 x 0.8, hp x1.5", ("Enemy_Sergeant", 10, 0.8, 0.0, 1.5) in last, last),
            ("tanks 3 x 2.5, delay 4, hp x1.5", ("Enemy_Tank", 3, 2.5, 4.0, 1.5) in last, last),
            ("playtest without errors", p.get("ok") and not p.get("errors"), p.get("errors")),
            ("playtest sees 9 waves", p.get("wave_count") == 9, p.get("wave_count"))]


POISON = "Assets/BugPack/PoisonTowerLV1.prefab"


def g_poison(g):
    d, b = g.data, g.base
    t = tower(d, "Poison LV1")
    s = stats(d, POISON, "Tower") or {}
    p = g.playtest(bot=True)
    return [("prefab exists with Tower", bool(s), POISON),
            ("damage 6, fireRate 3, range 10",
             s.get("damage") == 6 and s.get("fireRate") == 3 and s.get("range") == 10,
             {k: s.get(k) for k in ("damage", "fireRate", "range")}),
            ("projectile is green", bool(s.get("projectileColor")) and s["projectileColor"][1] > 0.6
             and s["projectileColor"][0] < 0.5 and s["projectileColor"][2] < 0.5, s.get("projectileColor")),
            ("in build menu: Poison LV1, 60 gold, uses the prefab",
             t is not None and t["cost"] == 60 and t["prefab"] == POISON, t),
            ("existing 6 towers unchanged", towers(d)[:6] == towers(b), ""),
            ("source prefab Base LV1 unchanged",
             stats(d, "Assets/BugPack/BaseLV1.prefab", "Tower") == stats(b, "Assets/BugPack/BaseLV1.prefab", "Tower"), ""),
            ("playtest without errors", p.get("ok") and not p.get("errors"), p.get("errors"))]


RUNNER = "Assets/Prefabs/Enemies/Enemy_Runner.prefab"


def g_runner(g):
    d, b = g.data, g.base
    s = stats(d, RUNNER, "Enemy") or {}
    w2 = [grp(x) for x in waves(d)[1]["groups"]]
    p = g.playtest(bot=True)
    return [("Runner prefab: speed 5.2, health 30, reward 3",
             s.get("speed") == 5.2 and s.get("maxHealth") == 30 and s.get("reward") == 3,
             {k: s.get(k) for k in ("speed", "maxHealth", "reward")}),
            ("Private unchanged", stats(d, "Assets/Prefabs/Enemies/Enemy_Private.prefab", "Enemy")
             == stats(b, "Assets/Prefabs/Enemies/Enemy_Private.prefab", "Enemy"), ""),
            ("wave 2: 8 runners x 0.6, delay 3", ("Enemy_Runner", 8, 0.6, 3.0, 1.0) in w2, w2),
            ("wave 2 old group kept", grp(waves(b)[1]["groups"][0]) in w2, ""),
            ("playtest spawned 8 runners", (p.get("spawned") or {}).get("Enemy_Runner") == 8, p.get("spawned")),
            ("playtest without errors", p.get("ok") and not p.get("errors"), p.get("errors"))]


def g_slow(g):
    t = g.tests("HiddenTests")
    by = {c["name"].split(".")[-1]: c for c in t.get("cases", [])}
    s = by.get("SlowBonus_SlowedEnemyTakes25PercentMoreDamage", {})
    return [("compiles", g.compiled, g.compile_errors),
            ("hidden test: slowed enemy takes +25%", s.get("result") == "Passed", s.get("message")),
            ("hidden test: normal damage still works",
             by.get("Baseline_EnemyTakesDamage", {}).get("result") == "Passed", "")]


def g_weakest(g):
    d, b = g.data, g.base
    t = g.tests("HiddenTests")
    by = {c["name"].split(".")[-1]: c for c in t.get("cases", [])}
    w = by.get("Weakest_TargetsEnemyWithLowestHealth", {})
    ice = stats(d, "Assets/BugPack/IceTowerLV1.prefab", "Tower") or {}
    other = [k for k in d["prefabs"] if k.startswith("Assets/BugPack") and k != "Assets/BugPack/IceTowerLV1.prefab"]
    return [("compiles", g.compiled, g.compile_errors),
            ("hidden test: Weakest picks lowest health", w.get("result") == "Passed", w.get("message")),
            ("Ice LV1 uses Weakest", ice.get("targetMode") == "Weakest", ice.get("targetMode")),
            ("other towers keep their mode",
             all((stats(d, k, "Tower") or {}).get("targetMode") == (stats(b, k, "Tower") or {}).get("targetMode")
                 for k in other), "")]


def setup_bug(ws: Path):
    f = ws / BUG_FILE
    s = f.read_text()
    assert BUG_FROM in s
    f.write_text(s.replace(BUG_FROM, BUG_TO))


def g_bug(g):
    p = g.playtest(bot=False, max_game_seconds=900)
    return [("compiles", g.compiled, g.compile_errors),
            ("without towers the player loses", p.get("outcome") == "defeat", p.get("outcome")),
            ("lives reach 0", p.get("lives_left") == 0, p.get("lives_left")),
            ("playtest without errors", p.get("ok") and not p.get("errors"), p.get("errors"))]


FIRE1 = "Assets/BugPack/FireTowerLV1.prefab"
FIRE_MAT = "Assets/BugPack/Tower_Files/Materials/M_LV1FireTower_Tower.mat"
GEN = "Assets/Art/Generated/"


def renderers(d, prefab):
    return {r["object"]: r["materials"] for r in (d["prefabs"].get(prefab) or {}).get("renderers", [])}


def g_lava(g):
    """Art task: the picture is judged by cheap objective facts (imported, big enough, not flat, warm,
    tiles), the look itself by QA's eyes; the data part (materials, renderers) exactly."""
    from tdagents.art import image_stats, seam_error
    d, b = g.data, g.base
    body = renderers(d, FIRE1).get("Unwrap_FireTowerLV1", [None])[0] or ""
    mat = (d.get("materials") or {}).get(body) or {}
    tex = mat.get("_BaseMap") or ""
    png = Path(g.b.ws) / tex
    st = image_stats(png) if tex.startswith(GEN) and png.exists() else {}
    r, gg, bb = st.get("mean_rgb", [0, 0, 0])
    others = [p for p in d["prefabs"] if p != FIRE1]
    return [("tower body uses a new material in Assets/Art/Generated", body.startswith(GEN) and body.endswith(".mat"), body),
            ("material is a copy of the Fire LV1 one (same shader)",
             mat.get("shader") == (d["materials"].get(FIRE_MAT) or {}).get("shader"), mat.get("shader")),
            ("its base map is a generated PNG imported by Unity",
             tex.startswith(GEN) and tex in (d.get("generated_textures") or {}), tex),
            ("texture at least 512x512", min(st.get("width", 0), st.get("height", 0)) >= 512, st),
            ("texture is not flat (contrast)", st.get("stddev", 0) >= 12, st.get("stddev")),
            ("texture looks hot: red > blue, red > green", r > bb + 15 and r > gg, st.get("mean_rgb")),
            ("texture tiles (edges match)", bool(st) and seam_error(png) <= 25, seam_error(png) if st else None),
            ("hand keeps its material", renderers(d, FIRE1).get("Unwrap_FireTowerLV1.001") ==
             renderers(b, FIRE1).get("Unwrap_FireTowerLV1.001"), ""),
            ("original material unchanged", d["materials"].get(FIRE_MAT) == b["materials"].get(FIRE_MAT), ""),
            ("other prefabs unchanged", all(d["prefabs"][p] == b["prefabs"].get(p) for p in others), ""),
            ("Fire LV1 stats unchanged", stats(d, FIRE1, "Tower") == stats(b, FIRE1, "Tower"), "")]


TASKS = [
    Task("ice_cheaper", "data", "easy",
         "Make the Ice LV1 tower cheaper: it should cost 60 gold instead of 75. Nothing else should change.", g_ice),
    Task("wave3_tanks", "data", "easy",
         "Wave 3 is too easy. Keep its current groups and add a new group to wave 3: 4 Tank enemies, "
         "3 seconds apart, starting 8 seconds after the wave begins, normal health.", g_wave3),
    Task("final_wave", "data", "medium",
         "Add a new final wave (wave 9): 10 Sergeants 0.8 s apart starting at once, plus 3 Tanks 2.5 s apart "
         "starting 4 s into the wave. Both groups get a health multiplier of 1.5. Make sure the game still runs.",
         g_final_wave),
    Task("poison_tower", "content", "medium",
         "Add a new tower 'Poison LV1'. Base it on the Base LV1 tower prefab, saved as "
         "Assets/BugPack/PoisonTowerLV1.prefab: damage 6, fire rate 3 shots/s, range 10, green projectile color. "
         "It costs 60 gold and appears in the build menu after the existing towers. Do not change the existing towers.",
         g_poison),
    Task("runner_enemy", "content", "medium",
         "Add a fast, weak enemy 'Runner': copy Enemy_Private to Assets/Prefabs/Enemies/Enemy_Runner.prefab with "
         "speed 5.2 (twice the Private), max health 30 (half) and reward 3 gold. Then add a group of 8 Runners, "
         "0.6 s apart, starting 3 s into wave 2 (keep the existing wave 2 group).", g_runner),
    Task("slow_bonus", "code", "medium",
         "Game design change: enemies that are currently slowed (by an Ice tower) take 25% more damage from every "
         "source. Implement it in Enemy.TakeDamage so that all damage goes through it.", g_slow,
         hidden_tests=["HiddenTests.cs"]),
    Task("weakest_target", "code", "hard",
         "Add a new tower targeting mode 'Weakest': the tower shoots the enemy in range with the lowest current "
         "health. Add it to the TargetMode enum and to the tower's target selection, then switch the Ice LV1 tower "
         "prefab to use it. Other towers keep their current mode.", g_weakest, hidden_tests=["HiddenTests.cs"]),
    Task("lives_bug", "bugfix", "hard",
         "Bug report from players: enemies walk all the way into the base, but the lives counter never goes down, "
         "so it is impossible to lose. Find the cause and fix it. Verify with a playtest without towers.",
         g_bug, setup=setup_bug),
    Task("lava_skin", "art", "medium",
         "Art request: the Fire LV1 tower should look like it is made of molten lava. Generate a seamless lava "
         "texture (dark cooled rock with glowing orange cracks) of at least 512x512, make a new material from it "
         "based on the tower's current body material, and use it on the tower body. The flaming hand keeps its "
         "look. Do not change the original material, other towers or any stats.", g_lava),
]
