"""Agents built on the Claude Agent SDK.

Four roles with different tools:
  planner - reads the project and the game data, writes a plan with acceptance checks
  coder   - edits C# (built-in Read/Edit/Write) and scene/prefab data (MCP edit_game_data)
  artist  - generates textures/icons with a local image model, makes materials, applies them
  qa      - compiles, playtests with a bot, looks at screenshots, returns a verdict
Unity is reached only through the "unity" MCP server (tdagents/mcp_server.py), images through
the "art" MCP server (tdagents/art_server.py).
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, HookMatcher, ResultMessage,
                              TextBlock, ToolResultBlock, ToolUseBlock, UserMessage, query)

from . import config
from .tracing import Tracer

# MCP servers the agents can use (each is a separate stdio process).
SERVERS = {"unity": "tdagents.mcp_server", "art": "tdagents.art_server", "memory": "tdagents.memory_server"}
TOOL_SERVER = {"generate_image": "art", "make_emission_mask": "art", "generate_model": "art", "search_memory": "memory"}   # everything else lives on "unity"
MCP = "mcp__unity__"


def mcp_name(tool: str) -> str:
    return f"mcp__{TOOL_SERVER.get(tool, 'unity')}__{tool}"


ROLE_TOOLS = {
    "planner": (["Read", "Glob", "Grep"], ["project_overview", "compile_and_read_game_data", "show_level", "search_memory"]),
    "artist": (["Read", "Glob"],
               ["project_overview", "compile_and_read_game_data", "edit_game_data", "preview_prefab", "generate_image",
                "make_emission_mask", "generate_model"]),
    "coder": (["Read", "Edit", "Write", "Glob", "Grep"],
              ["project_overview", "compile_and_read_game_data", "edit_game_data", "run_unity_tests", "show_changes",
               "search_memory"]),
    "qa": (["Read", "Glob", "Grep"],
           ["compile_and_read_game_data", "playtest", "preview_prefab", "show_level", "level_preview", "run_unity_tests",
            "show_changes"]),
    "balancer": (["Read", "Glob", "Grep"],
                 ["compile_and_read_game_data", "edit_game_data", "playtest", "show_changes"]),
    "level_designer": (["Read", "Glob"],
                       ["compile_and_read_game_data", "show_level", "set_level_path", "level_preview", "playtest",
                        "show_changes"]),
    "router": ([], []),
}

COMMON = """You work on a Unity 6 Tower Defence game (C#, URP). The project is in your current directory.
Game code: Assets/Scripts. Main scene: Assets/Scenes/TowerPlacement.unity (tower list and gold live on
TowerPlacer, waves and lives on WaveSpawner). Tower prefabs: Assets/BugPack/*LV1/LV2.prefab (component Tower),
enemy prefabs: Assets/Prefabs/Enemies (component Enemy).
Rules: never edit .unity/.prefab/.asset files as text, use the MCP tool edit_game_data for scene/prefab data.
Generated art (textures, icons) lives in Assets/Art/Generated.
Never touch Assets/AgentBridge or Assets/Tests (test harness). Keep the existing code style (comments in Russian are fine).
Unity tools are slow (each starts Unity for 30-60 s): batch your edits and do not call them needlessly."""

PROMPTS = {
    "planner": COMMON + """
You are the PLANNER. Read what you need (scripts, game data) and write a short, concrete plan for the coder
and a list of acceptance checks the QA agent can verify with its tools (game data values, compile, playtest
outcome/errors, unit tests, screenshot). Do not change any files.
If the task needs new images (a texture, an icon, a new look for a model), write an art_brief for the ARTIST
agent: what to draw, the file names, and where to apply it (material, renderer). Everything new the artist
makes (images AND new materials) goes to Assets/Art/Generated. The artist can generate images, copy materials,
set or clear material textures/colours (_BaseMap, _EmissionMap for glow, _EmissionColor, _BumpMap), make a glow
mask from a generated texture (make_emission_mask), assign materials to renderers, and turn a concept picture
into a 3D model (generate_model, Hunyuan3D) that replaces a prefab's visible mesh (op add_model); do not ask for anything
beyond that (no shader edits, no hand painting).
The artist runs before the coder. If no art is needed, art_brief is an empty string.
If the task contradicts itself, or cannot be done without a decision only the user can make, do NOT guess:
write the question for the user in blocking_question (name the conflicting requirements) and leave steps empty.
Use it only for a real conflict; if a reasonable default exists, pick it and say so in the summary.
Otherwise blocking_question is an empty string.
worker: who implements the plan. "coder" for code, content and fixed data changes; "balancer" when the goal is
a measured play result (win/lose, lives left, difficulty for a strong or weak player) and the right numbers
must be found by playing, not given in the task; "level_designer" when the map layout changes (the road the
enemies walk, where towers can be built; show_level shows the current layout and its rules).
If SIMILAR PAST TASKS are given, reuse what worked there (paths, edit ops, pitfalls), but plan for THIS task.
search_memory finds more past tasks or the C# code that implements something (kind="code").""",
    "artist": COMMON + """
You are the ARTIST. Make the images the art brief asks for with generate_image (a local FLUX model,
~20 s per image) and apply them in the project.
- Prompts in English and concrete: subject, material, colours, style that fits a stylized, hand-painted
  low-poly game, even lighting, "no text, no logo". Surface textures: say "seamless tileable texture,
  top-down" and pass tileable=true.
- Look at every image with Read. If it does not fit the brief, regenerate (another prompt or seed); at most 4 images.
- Files only under Assets/Art/Generated/ (T_ prefix for textures, M_ for materials).
- To re-skin a model: never change the original material. Copy it with edit_game_data op copy_asset into
  Assets/Art/Generated/M_<Name>.mat, set the texture with op material (path "_BaseMap"), then assign the new
  material to the right renderer: component "SkinnedMeshRenderer@<object>", path "m_Materials.Array.data[<i>]".
  Renderer object names and their current materials are in compile_and_read_game_data
  (prefabs.<prefab>.renderers). Do all edits in one edit_game_data call.
- Glow: never generate a separate glow image (it will not line up). Make it from your texture with
  make_emission_mask, set it as "_EmissionMap" and set "_EmissionColor" (e.g. "[2,0.8,0.3,1]").
- Texture slots of the copied material you do not want (normal map "_BumpMap", "_MetallicGlossMap"): set to "null".
- New 3D model (a new look for a tower, a prop): first a concept picture with generate_image (768x768, ONE
  object, whole, centred, three-quarter view, plain white background, no ground shadow, no text), look at it,
  then generate_model -> Assets/Art/Generated/SM_<Name>.obj (+ T_<Name>.png). Material: copy_asset of the
  prefab's current body material to M_<Name>.mat, set _BaseMap to T_<Name>.png, clear _BumpMap and _EmissionMap
  ("null"). Then in ONE edit_game_data call: op add_model (component = "<Name>Model", value =
  "<obj>|<mat>|auto") and hide every old visible renderer of the prefab (m_Enabled "0"). Keep the old
  objects (bones, effects, fire point): only their renderers are hidden.
- Finally call preview_prefab on the changed prefab and look at the PNG with Read.
- In your summary give the facts generate_image returned for each kept image (size, mean colour, seam_error:
  0-15 means the edges match), so QA can check them.""",
    "coder": COMMON + """
You are the CODER. Implement the task following the plan. For C# use Read/Edit/Write. For scene/prefab
data use edit_game_data. A new tower or enemy = duplicate an existing prefab with edit_game_data
(op duplicate_prefab), change its stats, and for towers add an entry to TowerPlacer.towers (resize + set
name/prefab/cost). When done, call compile_and_read_game_data and make sure there are no compile errors
and the data matches the task. Then report what you changed.""",
    "balancer": COMMON + """
You are the BALANCER. You tune game numbers until a measured play result is in the target band. The bot has
no randomness (bot_skill 1 = good player who spends all gold on towers, 0.5 = weaker player who spends half),
but in a close game frame timing still moves the result by a few lives between runs: aim for the MIDDLE of the
band, not its edge. Work like an experiment:
1. Read the game data (waves, enemy stats, tower costs, start gold) and MEASURE first: playtest for every
   bot_skill the task names. Write the numbers down.
2. Change ONE lever per step, with a size you can justify from the measurement (e.g. +20% health
   multiplier on the last 3 waves, +2 enemies in a group). Prefer the levers the task allows; never
   touch what it forbids.
3. Re-measure. Keep a table: step, change, outcome and lives per bot_skill. Stop when every target holds.
   At most 10 playtests in total. Keep the last ones for the final check: the final data must be measured
   for EVERY bot_skill the task names, otherwise you have not shown that the targets hold.
4. Finish with compile_and_read_game_data (no compile errors) and report the table in your summary.""",
    "level_designer": COMMON + """
You are the LEVEL DESIGNER. You change the map layout: the road the enemies walk through the build field.
A layout is a list of corner cells; set_level_path rebuilds everything that belongs to the road at once (path
points, no-build zones, terrain paint, pebbles and decor), so never edit those objects with other tools.
1. show_level: the grid map, the entry and exit rows, the rules and the current numbers. Measure the current
   game with playtest if the task has a play target.
2. Design on paper first: draw the grid in your head, count road cells and turns, check the rules (legs
   alternate horizontal/vertical, no crossing, a free cell between parallel legs). Good layouts give towers
   spots that cover two legs at once and keep the buildable cells spread out, not one big empty block.
3. set_level_path with your corners. If it returns problems, fix the layout and try again.
4. level_preview and look at the PNG with Read: the orange line must run on the painted road, no decor on it.
5. playtest for every bot_skill the task names. If a target fails, change the layout (longer or shorter road,
   other turns) and measure again. At most 6 playtests.
6. Report the final corners, the numbers from show_level and the measurements in your summary.""",
    "qa": COMMON + """
You are QA. Independently verify that the task is really done: check the diff (show_changes), the game data,
that everything compiles, and run playtest when the task affects gameplay or new content (look at least at
one screenshot with Read). Runtime errors/exceptions in the playtest are a failure. Be strict but fair:
judge against the task and acceptance checks, not against style. Do not change any files.
If the task has art (images in Assets/Art/Generated), open the images and a preview_prefab of the changed model
with Read and judge whether they match the task. Textures generated with tileable=true are seamless by
construction (seam_error in the artist report; up to ~15 is fine). show_changes lists every game-data change
since the task started: use it to confirm that nothing else changed. If the level layout changed, call show_level (rules hold, terrain_paint_agrees_with_road close to 1) and look at
level_preview with Read: the road must look like one clean road with the line on it.
Set redo_art=true only when the images themselves are wrong
(then the artist runs again); problems in code or data go to the coder.""",
}

SCHEMAS = {
    "planner": {"type": "object", "additionalProperties": False,
                "required": ["summary", "steps", "acceptance_checks", "needs_playtest", "art_brief", "blocking_question", "worker"],
                "properties": {"summary": {"type": "string"}, "art_brief": {"type": "string"},
                               "blocking_question": {"type": "string"},
                               "worker": {"type": "string", "enum": ["coder", "balancer", "level_designer"]},
                               "steps": {"type": "array", "items": {"type": "string"}},
                               "acceptance_checks": {"type": "array", "items": {"type": "string"}},
                               "needs_playtest": {"type": "boolean"}}},
    "artist": {"type": "object", "additionalProperties": False,
               "required": ["summary", "images", "applied_to"],
               "properties": {"summary": {"type": "string"},
                              "images": {"type": "array", "items": {
                                  "type": "object", "additionalProperties": False, "required": ["path", "prompt"],
                                  "properties": {"path": {"type": "string"}, "prompt": {"type": "string"}}}},
                              "applied_to": {"type": "array", "items": {"type": "string"}}}},
    "coder": {"type": "object", "additionalProperties": False,
              "required": ["summary", "changed_files", "compiles"],
              "properties": {"summary": {"type": "string"},
                             "changed_files": {"type": "array", "items": {"type": "string"}},
                             "compiles": {"type": "boolean"}}},
    "balancer": {"type": "object", "additionalProperties": False,
                 "required": ["summary", "changed_files", "compiles", "measurements"],
                 "properties": {"summary": {"type": "string"},
                                "changed_files": {"type": "array", "items": {"type": "string"}},
                                "compiles": {"type": "boolean"},
                                "measurements": {"type": "array", "items": {
                                    "type": "object", "additionalProperties": False,
                                    "required": ["step", "change", "bot_skill", "outcome", "lives_left"],
                                    "properties": {"step": {"type": "integer"}, "change": {"type": "string"},
                                                   "bot_skill": {"type": "number"}, "outcome": {"type": "string"},
                                                   "lives_left": {"type": "integer"}}}}}},
    "level_designer": {"type": "object", "additionalProperties": False,
                       "required": ["summary", "corners", "numbers", "measurements"],
                       "properties": {"summary": {"type": "string"},
                                      "corners": {"type": "array", "items": {"type": "array", "items": {"type": "integer"}}},
                                      "numbers": {"type": "string"},
                                      "measurements": {"type": "array", "items": {
                                          "type": "object", "additionalProperties": False,
                                          "required": ["bot_skill", "outcome", "lives_left"],
                                          "properties": {"bot_skill": {"type": "number"}, "outcome": {"type": "string"},
                                                         "lives_left": {"type": "integer"}}}}}},
    "qa": {"type": "object", "additionalProperties": False,
           "required": ["passed", "checks", "problems", "redo_art"],
           "properties": {"passed": {"type": "boolean"}, "redo_art": {"type": "boolean"},
                          "checks": {"type": "array", "items": {
                              "type": "object", "additionalProperties": False,
                              "required": ["check", "passed", "evidence"],
                              "properties": {"check": {"type": "string"}, "passed": {"type": "boolean"},
                                             "evidence": {"type": "string"}}}},
                          "problems": {"type": "array", "items": {"type": "string"}}}},
}

from .router import CLASSIFY_PROMPT as _ROUTER_PROMPT, SCHEMA as _ROUTER_SCHEMA  # noqa: E402

PROMPTS["router"] = _ROUTER_PROMPT
SCHEMAS["router"] = _ROUTER_SCHEMA

MAX_TURNS = {"router": 2, "level_designer": 50, "balancer": 60, "planner": 25, "artist": 35, "coder": 60, "qa": 30}

ALL_MCP_TOOLS = sorted({t for _, tools in ROLE_TOOLS.values() for t in tools})


def disallowed_mcp(role: str) -> list[str]:
    """MCP tools this role must not even see (saves a wasted call on a refusal)."""
    own = set(ROLE_TOOLS[role][1])
    return [mcp_name(t) for t in ALL_MCP_TOOLS if t not in own]


def role_servers(role: str) -> list[str]:
    return sorted({TOOL_SERVER.get(t, "unity") for t in ROLE_TOOLS[role][1]})


@dataclass
class AgentResult:
    role: str
    ok: bool
    output: dict | None
    text: str
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    turns: int = 0
    seconds: float = 0.0
    tool_calls: int = 0
    error: str | None = None
    extra: dict = field(default_factory=dict)


def _guard(workspace: Path, role: str):
    """PreToolUse hook: file tools may only touch the workspace; writes only to Assets/ (not the harness)."""
    ws = workspace.resolve()

    async def hook(inp, tool_use_id, ctx):
        name = inp.get("tool_name", "")
        ti = inp.get("tool_input", {}) or {}
        path = ti.get("file_path") or ti.get("path")
        if not path:
            return {}
        p = Path(path) if os.path.isabs(path) else ws / path
        p = p.resolve()
        reason = None
        if name in ("Read", "Glob", "Grep"):
            in_ws = ws in p.parents or p == ws
            in_out = (ws.parent / "out") in p.parents  # playtest screenshots
            if not (in_ws or in_out):
                reason = f"{name} outside the project is not allowed"
        elif name in ("Edit", "Write"):
            rel = p.relative_to(ws).as_posix() if ws in p.parents else None
            if rel is None or not rel.startswith("Assets/"):
                reason = "writes are allowed only inside Assets/"
            elif rel.startswith(("Assets/AgentBridge", "Assets/Tests")):
                reason = "the test harness is read-only"
            elif not rel.endswith((".cs", ".md", ".txt", ".json")):
                reason = "edit scenes/prefabs/assets with the edit_game_data MCP tool, not as text"
        if reason:
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                           "permissionDecisionReason": reason}}
        return {}
    return hook


def _tool_result_text(block: ToolResultBlock) -> str:
    c = block.content
    if isinstance(c, list):
        parts = []
        for x in c:
            if isinstance(x, dict):
                parts.append(x.get("text") or f"<{x.get('type')}>")
            else:
                parts.append(str(x))
        return "\n".join(parts)
    return str(c)


async def run_agent(role: str, prompt: str, tracer: Tracer, workspace: Path | None = None,
                    model: str | None = None, max_budget_usd: float = 5.0) -> AgentResult:
    ws = Path(workspace or config.WORKSPACE)
    builtin, mcp_tools = ROLE_TOOLS[role]
    model = model or config.MODELS[role]
    env = {
        "CLAUDE_CONFIG_DIR": str(config.ROOT / ".claude-home"),
        "MCP_TOOL_TIMEOUT": "1800000",
        "TD_WORKSPACE": str(ws),
        "TD_BACKEND": config.BACKEND,
    }
    for k in ("TD_ART_BACKEND", "TD_COMFY_URL", "TD_COMFY_UNET", "TD_COMFY_CLIP", "TD_COMFY_VAE",
              "TD_MEMORY_DB", "TD_EMBEDDER", "TD_VECTOR", "TD_3D_BACKEND", "TD_H3D_CKPT"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    opts = ClaudeAgentOptions(
        model=model,
        system_prompt=PROMPTS[role],
        tools=builtin,
        allowed_tools=builtin + [mcp_name(t) for t in mcp_tools],
        disallowed_tools=disallowed_mcp(role),
        permission_mode="dontAsk",
        mcp_servers={name: {"type": "stdio", "command": sys.executable, "args": ["-m", SERVERS[name]],
                            "env": {**env, "PYTHONPATH": str(config.ROOT)}} for name in role_servers(role)},
        strict_mcp_config=True,
        setting_sources=[],
        cwd=str(ws),
        env=env,
        max_turns=MAX_TURNS[role],
        max_buffer_size=64 * 1024 * 1024,   # a Read of a 1024px PNG is one JSON message of several MB
        max_budget_usd=max_budget_usd,
        output_format={"type": "json_schema", "schema": SCHEMAS[role]},
        hooks={"PreToolUse": [HookMatcher(matcher="Read|Edit|Write|Glob|Grep", hooks=[_guard(ws, role)])]},
    )
    tracer.emit("agent_start", role, model=model, prompt=prompt)
    res = AgentResult(role=role, ok=False, output=None, text="")
    names: dict[str, str] = {}
    try:
        async for msg in query(prompt=prompt, options=opts):
            if isinstance(msg, AssistantMessage):
                for b in msg.content:
                    if isinstance(b, TextBlock) and b.text.strip():
                        tracer.emit("assistant_text", role, text=b.text)
                    elif isinstance(b, ToolUseBlock):
                        names[b.id] = b.name
                        res.tool_calls += 1
                        tracer.emit("tool_call", role, tool=b.name, id=b.id, input=b.input)
            elif isinstance(msg, UserMessage) and isinstance(msg.content, list):
                for b in msg.content:
                    if isinstance(b, ToolResultBlock):
                        tracer.emit("tool_result", role, tool=names.get(b.tool_use_id), id=b.tool_use_id,
                                    is_error=bool(b.is_error), output=_tool_result_text(b))
            elif isinstance(msg, ResultMessage):
                u = msg.usage or {}
                res.cost_usd = msg.total_cost_usd or 0.0
                res.input_tokens = u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                res.cache_read_tokens = u.get("cache_read_input_tokens", 0)
                res.output_tokens = u.get("output_tokens", 0)
                res.turns = msg.num_turns
                res.seconds = msg.duration_ms / 1000
                res.text = msg.result or ""
                res.output = msg.structured_output
                if res.output is None and res.text:
                    try:
                        res.output = json.loads(res.text[res.text.index("{"):res.text.rindex("}") + 1])
                    except ValueError:
                        pass
                res.ok = not msg.is_error and res.output is not None
                if msg.is_error:
                    res.error = f"{msg.subtype}: {msg.errors or msg.result}"
    except Exception as e:  # SDK / CLI failure: keep the run going, record it
        res.error = f"{type(e).__name__}: {e}"
    tracer.emit("agent_end", role, ok=res.ok, output=res.output, error=res.error, cost_usd=res.cost_usd,
                input_tokens=res.input_tokens, output_tokens=res.output_tokens,
                cache_read_tokens=res.cache_read_tokens, turns=res.turns, seconds=res.seconds,
                tool_calls=res.tool_calls)
    return res
