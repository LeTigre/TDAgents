"""MCP server "art": image generation for the artist agent.

The generator behind it is swappable (TD_ART_BACKEND=mflux | fake), the tool stays the same,
so another backend (ComfyUI, a cloud API) is one class in tdagents/art.py.

Run:  python -m tdagents.art_server        (stdio transport)
"""
from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from . import config
from .art import ALLOWED_DIR, ArtError, emission_mask, generate, get_art_backend

mcp = MCPServer("art", instructions="Generate images (textures, icons, concept art) into the Unity project with a local model.")
backend = get_art_backend()


GEN_HELP = f"""Generate one PNG with a local text-to-image model (FLUX.2 klein 4B, ~20 s for 512x512) and save it
in the Unity project. out_path must be under {ALLOWED_DIR}, e.g. "{ALLOWED_DIR}T_Lava.png".
width/height: 256, 512, 768 or 1024. tileable=true blends the edges so the texture repeats without
seams (use it for surface textures). Write prompts in English: subject, material, style, lighting,
"no text". Returns size, mean colour and contrast of the image; open the PNG with Read to look at it.
Unity imports the file the next time it starts (any Unity tool call)."""


@mcp.tool(description=GEN_HELP)
def generate_image(prompt: str, out_path: str, width: int = 512, height: int = 512,
                   tileable: bool = False, seed: int | None = None) -> str:
    try:
        r = generate(config.WORKSPACE, prompt, out_path, width, height, tileable, seed, backend=backend)
    except ArtError as e:
        r = {"ok": False, "error": str(e)}
    return json.dumps(r, ensure_ascii=False)


@mcp.tool()
def make_emission_mask(source: str, out_path: str, threshold: float = 0.55) -> str:
    """Make a glow (emission) mask that lines up exactly with a texture you generated: its bright, warm pixels
    (lava cracks, embers, glowing runes) become white, everything else black. Use the result as the material's
    _EmissionMap with an _EmissionColor such as [2,0.8,0.3,1]. Lower threshold = more glow (0.3-0.8).
    Returns white_share: the part of the image that will glow (0.05-0.3 is typical for cracks)."""
    try:
        r = emission_mask(config.WORKSPACE, source, out_path, threshold)
    except ArtError as e:
        r = {"ok": False, "error": str(e)}
    return json.dumps(r, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run()
