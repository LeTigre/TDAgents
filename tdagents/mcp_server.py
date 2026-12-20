"""MCP server "unity": gives agents (or any MCP client: Claude Code, Cursor...)
access to the Unity project in batchmode.

Run:  python -m tdagents.mcp_server        (stdio transport)
"""
from __future__ import annotations

import json
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from . import config
from .unity import get_backend

mcp = MCPServer("unity", instructions="Access to a Unity Tower Defence project in batchmode: read/edit game data, compile, playtest with a bot, run tests.")
backend = get_backend()

EDIT_HELP = """Each edit is an object:
  target:    "scene" (main scene Assets/Scenes/TowerPlacement.unity) or a prefab path like "Assets/BugPack/FireTowerLV1.prefab"
  component: component type name, e.g. "TowerPlacer", "WaveSpawner", "Tower", "Enemy"
  path:      Unity serialized property path, e.g. "towers.Array.data[2].cost",
             "waves.Array.data[1].groups.Array.data[0].count", "damage", "slowFactor"
  op:        "set" | "resize" (array size; new elements copy the last one) | "duplicate_prefab" | "copy_asset" | "material" | "add_model" | "active"
  value:     new value as text. Numbers "12.5", bools "true", enums by name "Strongest",
             object references by asset path "Assets/Prefabs/Enemies/Enemy_Tank.prefab", colors "[1,0.5,0,1]".
For duplicate_prefab / copy_asset: target = source asset (prefab, .mat...), value = new path (component/path = "-").
For material: target = a .mat file, path = shader property ("_BaseMap" texture, "_BaseColor" colour,
  "_EmissionMap" glow texture (turns emission on; tint it with "_EmissionColor"), "_Smoothness" number),
  value = texture path "Assets/Art/Generated/T_X.png" | "null" (clear a texture slot) | "[r,g,b,a]" (HDR above 1
  allowed) | number.
Renderers live on child objects: component "SkinnedMeshRenderer@<object name>" (names and current materials
  are in compile_and_read_game_data -> prefabs.<prefab>.renderers), path "m_Materials.Array.data[0]",
  value = material path.
Hide a renderer (e.g. the old creature mesh): component "SkinnedMeshRenderer@<object>", path "m_Enabled", value "0".
Turn a whole child object off or on (GameObject.SetActive): op "active", target = prefab, component = object name,
  path = "-", value "false" | "true".
For add_model: target = prefab, component = name of the new child object (e.g. "CrystalModel"), path = "-",
  value = "<model .obj>|<material .mat or ->|<height or auto>". The model (from generate_model, 1 unit high)
  is placed where the prefab's visible meshes stand and "auto" gives it their height, so add the model first
  and hide the old meshes (m_Enabled "0") after it, in the same call.
Edits run in order in one Unity session, so you can resize an array and then set the new element."""


def _short(obj, limit=60000) -> str:
    s = json.dumps(obj, ensure_ascii=False, indent=1)
    return s if len(s) <= limit else s[:limit] + "\n…(truncated)"


@mcp.tool()
def project_overview() -> str:
    """Fast (no Unity start): list C# scripts with line counts, scenes and prefabs of the project."""
    ws = Path(backend.ws)
    scripts = sorted(ws.glob("Assets/Scripts/**/*.cs"))
    lines = ["Unity project: " + str(ws), "Main scene: " + config.MAIN_SCENE, "", "Scripts:"]
    lines += [f"  {p.relative_to(ws)} ({sum(1 for _ in p.open(errors='replace'))} lines)" for p in scripts]
    lines += ["", "Prefabs (towers live in Assets/BugPack, enemies in Assets/Prefabs/Enemies):"]
    lines += [f"  {p.relative_to(ws)}" for p in sorted(ws.glob("Assets/Prefabs/**/*.prefab")) + sorted(ws.glob("Assets/BugPack/*.prefab"))]
    return "\n".join(lines)


@mcp.tool()
def compile_and_read_game_data() -> str:
    """Start Unity in batchmode (~30-60 s): compile all C# scripts and, if they compile,
    return the game data as JSON: TowerPlacer (tower list, costs, gold), WaveSpawner (waves,
    groups, lives) and Tower/Enemy stats of every prefab. Compile errors are returned as a list."""
    return _short(backend.compile_and_dump(), 90000)


@mcp.tool(description="Change serialized data of the main scene or prefabs through Unity's SerializedObject API "
          "(~30-60 s; safe: never edit .unity/.prefab YAML by hand).\n" + EDIT_HELP)
def edit_game_data(edits: list[dict]) -> str:
    return _short(backend.edit(edits))


@mcp.tool()
def playtest(bot: bool = True, max_game_seconds: int = 600, bot_skill: float = 1.0) -> str:
    """Build the macOS player (~1-3 min; skipped if nothing changed since the last build) and run it hidden
    at 6x speed. With bot=true a simple bot places LV1 towers next to the path whenever it has gold; with
    bot=false nobody builds towers. bot_skill = the share of its gold the bot spends on towers: 1 = all of it
    as soon as it can (a good player), 0.5 = only half (a weaker player). The bot has no randomness: the same
    game data always gives the same result.
    Waves start back to back. Returns state JSON: outcome (victory/defeat/timeout), wave reached,
    lives left, kills, leaks, spawned enemies per type, runtime errors/exceptions, events, and
    paths of PNG screenshots (open them with the Read tool to look at the game)."""
    return _short(backend.playtest(bot=bot, max_game_seconds=max_game_seconds, bot_skill=bot_skill))


@mcp.tool()
def preview_prefab(prefab: str) -> str:
    """Render one prefab (tower or enemy) alone in an empty scene to a 512x512 PNG (~20-40 s, no build).
    Use it to look at a model after changing its materials: open the returned png path with Read."""
    return _short(backend.preview(prefab))


@mcp.tool()
def show_level() -> str:
    """The level layout as a grid map (# road, + corner, . buildable; > entry and exit), its corner cells,
    numbers (road length in the build field, buildable cells, cells next to the road) and whether the terrain
    paint follows the road (paint_map: # road painted, ? road not painted, ! paint where no road)."""
    from . import level as lv
    d = backend.compile_and_dump()
    if not d["ok"]:
        return _short({"ok": False, "compile_errors": d["compile_errors"]})
    info = lv.describe(d["data"]["level"])
    info["rules"] = lv.__doc__.split("Rules that keep")[1].strip()
    return _short(info)


@mcp.tool()
def set_level_path(corners: list[list[int]]) -> str:
    """Rebuild the enemies' road from a list of corner cells [[col, row], ...] (cols 0..11 left to right,
    rows 0..7 bottom to top). Changes the path points, the no-build zones, the terrain paint and the decor
    together (~40-60 s). The layout is checked first; if it breaks a rule nothing changes and the problems
    are returned. Call show_level first for the grid, the entry/exit rows and the rules."""
    return _short(backend.set_level(corners))


@mcp.tool()
def level_preview() -> str:
    """Render the build field from straight above (~30 s, no build) with the walking line drawn in orange
    and the grid border in white. Open the returned png path with Read to look at the road."""
    return _short(backend.level_preview())


@mcp.tool()
def run_unity_tests(test_filter: str = "") -> str:
    """Run EditMode tests with the Unity Test Framework (tests live in Assets/Tests/Editor)."""
    return _short(backend.run_tests(test_filter or None))


@mcp.tool()
def show_changes() -> str:
    """Show what changed in the project since the task started (git diff stat + C# diff)."""
    return backend.diff()


if __name__ == "__main__":
    mcp.run()
