"""Artist pipeline without the image model: fake generator, fake Unity, real grader."""
import asyncio
import json

import pytest

from evals.tasks import TASKS
from tdagents import art
from tdagents.eval import Grader
from tdagents.fake_unity import FakeBackend

LAVA = next(t for t in TASKS if t.id == "lava_skin")
FIRE1 = "Assets/BugPack/FireTowerLV1.prefab"
FIRE_MAT = "Assets/BugPack/Tower_Files/Materials/M_LV1FireTower_Tower.mat"


def test_generate_writes_png_and_prompt(tmp_path):
    r = art.generate(tmp_path, "lava rock", "Assets/Art/Generated/T_Test.png", 256, 256, seed=3,
                     backend=art.FakeArt())
    assert r["ok"] and r["width"] == 256 and r["backend"] == "fake"
    assert (tmp_path / "Assets/Art/Generated/T_Test.png").exists()
    meta = json.loads((tmp_path / "Assets/Art/Generated/T_Test.prompt.json").read_text())
    assert meta["prompt"] == "lava rock" and meta["seed"] == 3


@pytest.mark.parametrize("bad", ["Assets/Scripts/x.png", "Assets/Art/Generated/../../x.png", "Assets/Art/Generated/x.jpg"])
def test_generate_refuses_paths_outside_the_art_folder(tmp_path, bad):
    with pytest.raises(art.ArtError):
        art.generate(tmp_path, "x", bad, backend=art.FakeArt())


def test_tileable_makes_edges_match(tmp_path):
    kw = dict(width=256, height=256, seed=5, backend=art.FakeArt())
    art.generate(tmp_path, "noise", "Assets/Art/Generated/a.png", tileable=False, **kw)
    art.generate(tmp_path, "noise", "Assets/Art/Generated/b.png", tileable=True, **kw)
    plain = art.seam_error(tmp_path / "Assets/Art/Generated/a.png")
    tiled = art.seam_error(tmp_path / "Assets/Art/Generated/b.png")
    assert tiled < plain / 2


def test_art_mcp_server_lists_and_runs_the_tool(tmp_path, monkeypatch):
    import tdagents.art_server as s
    monkeypatch.setattr(s.config, "WORKSPACE", tmp_path)
    monkeypatch.setattr(s, "backend", art.FakeArt())

    async def go():
        assert "generate_image" in {t.name for t in await s.mcp.list_tools()}
        r = await s.mcp.call_tool("generate_image", {"prompt": "ice", "out_path": "Assets/Art/Generated/T_Ice.png"})
        return json.loads(r.content[0].text)
    out = asyncio.run(go())
    assert out["ok"] and (tmp_path / "Assets/Art/Generated/T_Ice.png").exists()


class WarmArt(art.FakeArt):
    """Fake generator that paints in lava colours, so the colour check of the grader can pass."""
    def render(self, prompt, width, height, seed, out):
        from PIL import Image
        noise = Image.effect_noise((32, 32), 120).convert("RGB").resize((width, height), Image.BICUBIC)
        Image.blend(noise, Image.new("RGB", (width, height), (200, 70, 10)), 0.5).save(out)


def lava_reference(b):
    art.generate(b.ws, "lava", "Assets/Art/Generated/T_Lava.png", 512, 512, tileable=True, seed=1, backend=WarmArt())
    return b.edit([
        {"target": FIRE_MAT, "component": "-", "path": "-", "op": "copy_asset", "value": "Assets/Art/Generated/M_Lava.mat"},
        {"target": "Assets/Art/Generated/M_Lava.mat", "component": "-", "path": "_BaseMap", "op": "material",
         "value": "Assets/Art/Generated/T_Lava.png"},
        {"target": FIRE1, "component": "SkinnedMeshRenderer@Unwrap_FireTowerLV1", "path": "m_Materials.Array.data[0]",
         "op": "set", "value": "Assets/Art/Generated/M_Lava.mat"}])


def test_lava_grader_fails_on_baseline(tmp_path):
    b = FakeBackend(workspace=tmp_path / "ws")
    passed, checks = Grader(b, LAVA, b.compile_and_dump()["data"]).run()
    assert not passed


def test_lava_grader_passes_on_reference(tmp_path):
    b = FakeBackend(workspace=tmp_path / "ws")
    base = b.compile_and_dump()["data"]
    assert lava_reference(b)["ok"]
    passed, checks = Grader(b, LAVA, base).run()
    assert passed, [c for c in checks if not c["passed"]]
    assert b.data["materials"][FIRE_MAT] == base["materials"][FIRE_MAT]   # original untouched


def test_lava_grader_catches_wrong_renderer_and_cold_texture(tmp_path):
    b = FakeBackend(workspace=tmp_path / "ws")
    base = b.compile_and_dump()["data"]
    lava_reference(b)
    # put the material on the hand too: "hand keeps its material" must fail
    b.edit([{"target": FIRE1, "component": "SkinnedMeshRenderer@Unwrap_FireTowerLV1.001",
             "path": "m_Materials.Array.data[0]", "op": "set", "value": "Assets/Art/Generated/M_Lava.mat"}])
    passed, checks = Grader(b, LAVA, base).run()
    failed = {c["check"] for c in checks if not c["passed"]}
    assert not passed and "hand keeps its material" in failed


def test_emission_mask_lines_up_with_the_texture(tmp_path):
    from PIL import Image
    tex = tmp_path / "Assets/Art/Generated/T_L.png"
    tex.parent.mkdir(parents=True)
    img = Image.new("RGB", (64, 64), (30, 30, 35))          # dark rock
    for x in range(64):
        for y in (19, 20, 21):
            img.putpixel((x, y), (255, 140, 20))            # one glowing crack
    img.save(tex)
    r = art.emission_mask(tmp_path, "Assets/Art/Generated/T_L.png", "Assets/Art/Generated/T_L_E.png")
    m = Image.open(tmp_path / "Assets/Art/Generated/T_L_E.png").convert("L")
    assert r["ok"] and m.size == (64, 64)
    assert m.getpixel((10, 20)) > 200 and m.getpixel((10, 50)) < 10


def test_comfyui_backend_sends_the_workflow_and_fetches_the_image(tmp_path):
    """A stand-in ComfyUI server: /prompt takes the API workflow, /history reports the output, /view serves it."""
    import io
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, urlparse
    from PIL import Image as PILImage

    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body: bytes, ctype="application/json"):
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            seen["workflow"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["prompt"]
            self._send(b'{"prompt_id": "p1", "number": 0}')

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/history/p1":
                seen["polls"] = seen.get("polls", 0) + 1
                if seen["polls"] < 2:                                   # still running on the first poll
                    return self._send(b"{}")
                out = {"save": {"images": [{"filename": "tdagents_0001_.png", "subfolder": "", "type": "output"}]}}
                return self._send(json.dumps({"p1": {"status": {"status_str": "success"}, "outputs": out}}).encode())
            if u.path == "/view":
                seen["view"] = parse_qs(u.query)["filename"][0]
                w = seen["workflow"]["latent"]["inputs"]["width"]
                buf = io.BytesIO()
                PILImage.effect_noise((w, w), 50).convert("RGB").save(buf, "PNG")
                return self._send(buf.getvalue(), "image/png")
            self.send_error(404)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = art.generate(tmp_path, "lava rock", "Assets/Art/Generated/T_C.png", 256, 256, tileable=True, seed=42,
                         backend=art.ComfyArt(f"http://127.0.0.1:{srv.server_port}"))
    finally:
        srv.shutdown()
    wf = seen["workflow"]
    assert {n["class_type"] for n in wf.values()} >= {"UNETLoader", "CLIPLoader", "SamplerCustomAdvanced", "SaveImage"}
    assert wf["pos"]["inputs"]["text"] == "lava rock" and wf["noise"]["inputs"]["noise_seed"] == 42
    assert wf["latent"]["inputs"]["width"] == 256 + art.tile_margin(256)       # tileable: generated with a margin
    assert seen["view"] == "tdagents_0001_.png" and seen["polls"] == 2
    assert r["ok"] and r["backend"] == "comfyui" and (r["width"], r["height"]) == (256, 256)
    meta = json.loads((tmp_path / "Assets/Art/Generated/T_C.prompt.json").read_text())
    assert meta["backend"] == "comfyui" and meta["model"] == art.COMFY_UNET


def test_comfyui_backend_says_when_the_server_is_down(tmp_path):
    with pytest.raises(art.ArtError, match="not reachable"):
        art.generate(tmp_path, "x", "Assets/Art/Generated/x.png", 256, 256, backend=art.ComfyArt("http://127.0.0.1:9"))
