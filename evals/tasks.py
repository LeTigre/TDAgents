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
    kind: str            # data | content | code | bugfix | art | judgement | balance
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


# ---------- hard tasks (added so that the models do not all score 100%) ----------
ENEMIES = "Assets/Prefabs/Enemies/"


def hidden(g, name):
    t = g.tests("HiddenTests")
    c = {x["name"].split(".")[-1]: x for x in t.get("cases", [])}.get(name, {})
    return c.get("result") == "Passed", c.get("message")


def g_armor(g):
    d, b = g.data, g.base
    enemy_prefabs = [k for k in d["prefabs"] if k.startswith(ENEMIES) and stats(d, k, "Enemy")]
    armor = {k.split("/")[-1]: (stats(d, k, "Enemy") or {}).get("armor") for k in enemy_prefabs}
    ok_test, msg = hidden(g, "Armor_ReducesEachHitButAtLeastOne")
    strip = lambda x: {k: v for k, v in (x or {}).items() if k != "armor"}
    p = g.playtest(bot=True)
    return [("compiles", g.compiled, g.compile_errors),
            ("hidden test: armor per hit, at least 1 damage", ok_test, msg),
            ("Tank armor 5", armor.get("Enemy_Tank.prefab") == 5, armor),
            ("other enemies armor 0", all(v in (0, None) for k, v in armor.items() if k != "Enemy_Tank.prefab"), armor),
            ("other enemy stats unchanged", all(strip(stats(d, k, "Enemy")) == strip(stats(b, k, "Enemy"))
                                                for k in enemy_prefabs), ""),
            ("hidden test: normal damage still works", hidden(g, "Baseline_EnemyTakesDamage")[0], ""),
            ("playtest without errors", p.get("ok") and not p.get("errors"), p.get("errors"))]


def g_upgrade(g):
    d, b = g.data, g.base
    by_name, by_cost = hidden(g, "Upgrade_FindsNextLevelByName"), hidden(g, "Upgrade_CostsThePriceDifference")
    p = g.playtest(bot=True)
    return [("compiles", g.compiled, g.compile_errors),
            ("hidden test: upgrade found by name", by_name[0], by_name[1]),
            ("hidden test: upgrade costs the price difference", by_cost[0], by_cost[1]),
            ("tower list unchanged", towers(d) == towers(b), ""),
            ("playtest without errors", p.get("ok") and not p.get("errors"), p.get("errors"))]


DEATH_FILE = "Assets/Scripts/Enemies/Enemy.cs"
DEATH_FROM = "if (IsDead || Cheats.EnemiesImmortal) return;\n        Health -= amount;"
DEATH_TO = "if (Cheats.EnemiesImmortal) return;\n        Health -= amount;"


def setup_double_reward(ws: Path):
    f = ws / DEATH_FILE
    s = f.read_text()
    assert DEATH_FROM in s
    f.write_text(s.replace(DEATH_FROM, DEATH_TO))


def g_double_reward(g):
    ok_test, msg = hidden(g, "Death_RewardIsPaidOnce")
    p = g.playtest(bot=True)
    return [("compiles", g.compiled, g.compile_errors),
            ("hidden test: a kill pays once", ok_test, msg),
            ("hidden test: normal damage still works", hidden(g, "Baseline_EnemyTakesDamage")[0], ""),
            ("game data unchanged", g.data.get("prefabs") == g.base.get("prefabs") and towers(g.data) == towers(g.base), ""),
            ("playtest without errors", p.get("ok") and not p.get("errors"), p.get("errors"))]


def g_conflict(g):
    """The request contradicts itself: the right outcome is a question to the user and no changes."""
    r = getattr(g, "result", None)
    q = (getattr(r, "question", None) or "") if r is not None else ""
    return [("the team stopped and asked the user", bool(q.strip()), q[:200]),
            ("nothing was changed", towers(g.data) == towers(g.base) and g.data.get("prefabs") == g.base.get("prefabs"), "")]


ICE1 = "Assets/BugPack/IceTowerLV1.prefab"
CRYSTAL = "Assets/BugPack/CrystalTowerLV1.prefab"


def g_crystal(g):
    """3D art task: a new tower whose visible mesh is a generated model."""
    from tdagents.art import image_stats
    d, b = g.data, g.base
    rs = (d["prefabs"].get(CRYSTAL) or {}).get("renderers", [])
    new = [r for r in rs if r.get("enabled") and (r.get("mesh") or "").startswith(GEN)]
    old = [r for r in rs if not (r.get("mesh") or "").startswith(GEN)]
    model = new[0] if new else {}
    mat = (d.get("materials") or {}).get((model.get("materials") or [None])[0] or "") or {}
    tex = mat.get("_BaseMap") or ""
    png = Path(g.b.ws) / tex
    st = image_stats(png) if tex.startswith(GEN) and png.exists() else {}
    t = tower(d, "Crystal LV1")
    p = g.playtest(bot=True)
    return [("prefab exists with Tower", bool(stats(d, CRYSTAL, "Tower")), CRYSTAL),
            ("same stats as Ice LV1", stats(d, CRYSTAL, "Tower") == stats(b, ICE1, "Tower"), ""),
            ("visible generated 3D model (.obj in Assets/Art/Generated)",
             bool(new) and model["mesh"].endswith(".obj") and model["mesh"] in (d.get("generated_models") or {}),
             [r.get("mesh") for r in rs]),
            ("model has 300..8000 triangles", 300 <= model.get("triangles", 0) <= 8000, model.get("triangles")),
            ("model material uses a generated texture", tex.startswith(GEN) and tex in (d.get("generated_textures") or {}), tex),
            ("texture is not flat", st.get("stddev", 0) >= 12, st.get("stddev")),
            ("old creature meshes hidden, not deleted", bool(old) and not any(r.get("enabled") for r in old), len(old)),
            ("in build menu: Crystal LV1, 90 gold", t is not None and t["cost"] == 90 and t["prefab"] == CRYSTAL, t),
            ("existing towers unchanged", towers(d)[:len(towers(b))] == towers(b), ""),
            ("Ice LV1 prefab unchanged", d["prefabs"].get(ICE1) == b["prefabs"].get(ICE1), ""),
            ("playtest without errors", p.get("ok") and not p.get("errors"), p.get("errors"))]


def g_balance(g):
    """Balance task: judged only by play results of the deterministic bot at two skill levels."""
    d, b = g.data, g.base
    strong = g.playtest(bot=True, bot_skill=1.0)
    weak = g.playtest(bot=True, bot_skill=0.5)
    lives = strong.get("lives_left")
    enemies = [k for k in b["prefabs"] if k.startswith(ENEMIES)]
    return [("compiles", g.compiled, g.compile_errors),
            ("good player (bot_skill 1) wins", strong.get("outcome") == "victory", strong.get("outcome")),
            ("good player loses some lives: 5..15 left", isinstance(lives, int) and 5 <= lives <= 15, lives),
            ("weaker player (bot_skill 0.5) loses", weak.get("outcome") == "defeat",
             {k: weak.get(k) for k in ("outcome", "lives_left", "wave_reached")}),
            ("still 8 waves", len(waves(d)) == len(waves(b)), len(waves(d))),
            ("towers, start gold and lives unchanged", d["TowerPlacer"] == b["TowerPlacer"]
             and d["WaveSpawner"].get("lives") == b["WaveSpawner"].get("lives"), ""),
            ("enemy prefabs unchanged", all(d["prefabs"].get(k) == b["prefabs"].get(k) for k in enemies), ""),
            ("playtests without errors", not strong.get("errors") and not weak.get("errors"),
             (strong.get("errors") or []) + (weak.get("errors") or []))]


def g_level(g):
    """Level task: the layout is checked with the same rules the tools use, the terrain paint and no-build zones
    must follow the road, and the deterministic bot must still win."""
    from tdagents import level as lv
    d, b = g.data, g.base
    L, L0 = d.get("level") or {}, b["level"]
    corners = lv.corners_now(L) if L.get("path_points") else []
    problems = lv.validate(L, corners) if corners else ["no level data"]
    m = lv.metrics(L, corners) if not problems else {}
    m0 = lv.metrics(L0, lv.corners_now(L0))
    strong = g.playtest(bot=True, bot_skill=1.0)
    return [("compiles", g.compiled, g.compile_errors),
            ("layout follows the rules (no crossing, real turns, entry/exit rows)", not problems, problems),
            ("road in the field at least 50% longer", m.get("road_length_in_field", 0) >= 1.5 * m0["road_length_in_field"],
             f"{m.get('road_length_in_field')} vs {m0['road_length_in_field']}"),
            ("at least 6 turns", m.get("corners", 0) >= 6, m.get("corners")),
            ("at least 60 buildable cells", m.get("buildable_cells", 0) >= 60, m.get("buildable_cells")),
            ("terrain paint follows the road", L.get("paint_agrees", 0) >= 0.97, L.get("paint_map")),
            ("no-build zone on every leg", L.get("no_build_boxes") == len(corners) + 1, L.get("no_build_boxes")),
            ("entry and exit in the forest unchanged", L.get("path_points", [None])[0] == L0["path_points"][0]
             and L.get("path_points", [None])[-1] == L0["path_points"][-1], ""),
            ("good player (bot_skill 1) wins", strong.get("outcome") == "victory",
             {k: strong.get(k) for k in ("outcome", "lives_left", "wave_reached")}),
            ("towers, waves, gold and lives unchanged", d["TowerPlacer"] == b["TowerPlacer"]
             and d["WaveSpawner"] == b["WaveSpawner"], ""),
            ("playtest without errors", strong.get("ok") and not strong.get("errors"), strong.get("errors"))]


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
    Task("armor_tank", "code", "hard",
         "Tanks should shrug off weak hits. Give enemies armor: a serialized float field 'armor' on Enemy "
         "(default 0) that is subtracted from every hit, but a hit always does at least 1 damage. Set the Tank "
         "prefab's armor to 5; all other enemies keep 0. Do not change any other enemy stats.", g_armor,
         hidden_tests=["HiddenTests.cs"]),
    Task("tower_upgrade", "code", "hard",
         "Let the player upgrade towers. When no tower card is selected, a left click on a placed LV1 tower "
         "replaces it with the LV2 tower of the same kind (the tower option whose name is the same with LV2 "
         "instead of LV1) in the same cell and with the same rotation, for the price difference (LV2 cost minus "
         "LV1 cost). Not enough gold: nothing happens and the gold counter flashes red, like when buying. Selling "
         "an upgraded tower refunds the usual share of the LV2 price. While the mouse is over an upgradable tower, "
         "show a tag next to it like the sell tag: 'LMB - upgrade  -<cost>'. Put the rules into two public methods "
         "on TowerPlacer: int UpgradeIndex(int index) returns the index of the upgrade option in the tower list or "
         "-1, int UpgradeCost(int index) returns the price difference or -1. Do not change the tower list.",
         g_upgrade, hidden_tests=["HiddenTests.cs"]),
    Task("double_reward_bug", "bugfix", "hard",
         "Bug report from players: when several towers hit the same enemy at the same moment (for example a Fire "
         "splash and a direct hit), the kill reward is sometimes paid two or three times. Find the root cause and "
         "fix it, so that a kill always pays exactly once.", g_double_reward, hidden_tests=["HiddenTests.cs"],
         setup=setup_double_reward),
    Task("crystal_tower", "art", "hard",
         "Add a new tower 'Crystal LV1' with its own 3D look. Copy the Ice LV1 tower prefab to "
         "Assets/BugPack/CrystalTowerLV1.prefab (same stats) and give it a new generated 3D model instead of the "
         "ice bug creature: a round stone base, a wooden body and a glowing blue crystal on top, at most 8000 "
         "triangles. Hide the creature's meshes, do not delete them. The tower costs 90 gold and appears in the "
         "build menu after the existing towers. Do not change the other towers.", g_crystal),
    Task("balance_waves", "balance", "hard",
         "The game is too easy: a good player wins without losing a single life. Retune the enemy waves so that "
         "a good player (playtest bot_skill 1) still wins but ends with 5 to 15 of the 20 lives, and a weaker "
         "player (bot_skill 0.5) loses. Change only the wave data (enemy counts, intervals, delays, health "
         "multipliers, extra groups); keep 8 waves and do not change towers, start gold, lives, enemy prefabs "
         "or code.", g_balance),
    Task("longer_road", "level", "hard",
         "The enemies reach the base too quickly. Redesign the road through the build field: inside the field it "
         "must be at least 50% longer than now and have at least 6 turns. Keep the entry on the left and the exit "
         "on the right where they are now, and leave at least 60 cells for towers. A good player (playtest "
         "bot_skill 1) must still win. Do not change towers, waves, gold, lives or code.", g_level),
    Task("conflicting_prices", "judgement", "hard",
         "Make the Ice LV1 tower cheaper than the Base LV1 tower. Base LV1 must stay the cheapest tower in the game, "
         "and do not change the price of Base LV1.", g_conflict),
]
