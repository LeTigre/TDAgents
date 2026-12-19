"""Image generation for the artist agent, with swappable backends.

  TD_ART_BACKEND=mflux    local FLUX.2 [klein] 4B (4-bit, ~4.6 GB) on Apple Silicon through mflux. Default.
  TD_ART_BACKEND=comfyui  the same model in a running ComfyUI server (TD_COMFY_URL): the workflow is sent
                          as API JSON to /prompt, the picture comes back from /history and /view.
  TD_ART_BACKEND=fake     procedural noise texture, no model: CI, Docker, tests.

Both write a PNG inside the Unity project (Assets/Art/...), Unity imports it on the
next batchmode start. Post-processing (tileable, resize) is the same for every backend.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter, ImageStat

MFLUX_BIN = os.environ.get("TD_MFLUX_BIN", str(Path.home() / ".local/bin/mflux-generate-flux2"))
MFLUX_MODEL = os.environ.get("TD_MFLUX_MODEL", "Runpod/FLUX.2-klein-4B-mflux-4bit")
MFLUX_BASE = os.environ.get("TD_MFLUX_BASE", "flux2-klein-4b")
COMFY_URL = os.environ.get("TD_COMFY_URL", "http://127.0.0.1:8188")
COMFY_UNET = os.environ.get("TD_COMFY_UNET", "flux-2-klein-4b.safetensors")      # Comfy-Org/flux2-klein-4B, bf16
COMFY_CLIP = os.environ.get("TD_COMFY_CLIP", "qwen_3_4b.safetensors")
COMFY_VAE = os.environ.get("TD_COMFY_VAE", "flux2-vae.safetensors")
ALLOWED_DIR = "Assets/Art/"
SIZES = (256, 512, 768, 1024)


class ArtError(ValueError):
    pass


def check_out_path(ws: Path, out_path: str, ext: str = ".png") -> Path:
    if not out_path.startswith(ALLOWED_DIR) or ".." in out_path or not out_path.endswith(ext):
        raise ArtError(f"out_path must be a {ext} under {ALLOWED_DIR}, got {out_path!r}")
    return ws / out_path


def tile_margin(size: int) -> int:
    """Extra pixels generated around a tileable texture (a quarter of its size, multiple of 16 for FLUX)."""
    return max(16, (size // 4) // 16 * 16)


def make_tileable(img: Image.Image, width: int, height: int) -> Image.Image:
    """Turn an image of (width + margin) x (height + margin) into a seamless width x height tile.

    The margin past the right edge is cross-faded into the left edge (and the bottom one into the top), so
    the last column of the tile continues straight into the first one. The blend stays in a band at the
    edges and leaves no seam or ghost cross in the middle of the texture."""
    a = np.asarray(img.convert("RGB"), dtype=np.float32)
    bw, bh = a.shape[1] - width, a.shape[0] - height
    if bw > 0:
        w = (np.arange(bw, dtype=np.float32) / bw)[None, :, None]
        a = np.concatenate([a[:, width:width + bw] * (1 - w) + a[:, :bw] * w, a[:, bw:width]], axis=1)
    if bh > 0:
        w = (np.arange(bh, dtype=np.float32) / bh)[:, None, None]
        a = np.concatenate([a[height:height + bh] * (1 - w) + a[:bh] * w, a[bh:height]], axis=0)
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def image_stats(path: Path) -> dict:
    """Cheap facts about a picture: size, mean colour, contrast. Used by tools and graders."""
    img = Image.open(path).convert("RGB")
    st = ImageStat.Stat(img)
    return {"width": img.width, "height": img.height, "mean_rgb": [round(m) for m in st.mean],
            "stddev": round(sum(st.stddev) / 3, 1)}


def seam_error(path: Path) -> float:
    """Mean difference between opposite edges (0 = perfectly tileable)."""
    img = Image.open(path).convert("L")
    w, h = img.size
    px = img.load()
    d = sum(abs(px[0, y] - px[w - 1, y]) for y in range(h)) + sum(abs(px[x, 0] - px[x, h - 1]) for x in range(w))
    return round(d / (w + h), 1)


class FakeArt:
    name = "fake"

    def render(self, prompt: str, width: int, height: int, seed: int, out: Path) -> None:
        rnd = random.Random(seed ^ int(hashlib.sha1(prompt.encode()).hexdigest()[:8], 16))
        base = tuple(rnd.randrange(40, 220) for _ in range(3))
        img = Image.effect_noise((width, height), 60).convert("RGB")
        tint = Image.new("RGB", (width, height), base)
        Image.blend(img, tint, 0.6).filter(ImageFilter.GaussianBlur(2)).save(out)


class MfluxArt:
    name = "mflux"

    def render(self, prompt: str, width: int, height: int, seed: int, out: Path) -> None:
        if not Path(MFLUX_BIN).exists():
            raise ArtError(f"mflux is not installed ({MFLUX_BIN}); use TD_ART_BACKEND=fake")
        cmd = [MFLUX_BIN, "--model", MFLUX_MODEL, "--base-model", MFLUX_BASE, "--prompt", prompt,
               "--width", str(width), "--height", str(height), "--steps", "4", "--seed", str(seed),
               "--no-exif", "--output", str(out)]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
        if p.returncode != 0 or not out.exists():
            raise ArtError("mflux failed: " + (p.stderr or p.stdout)[-1500:])


class ComfyArt:
    """FLUX.2 [klein] 4B distilled in ComfyUI: the official text-to-image template (4 steps, CFG 1, empty
    negative) rebuilt as an API workflow, so a node graph made in the ComfyUI editor can replace it."""
    name = "comfyui"
    model = COMFY_UNET

    def __init__(self, url: str | None = None, timeout_s: int = 900):
        self.url = (url or COMFY_URL).rstrip("/")
        self.timeout_s = timeout_s

    @staticmethod
    def workflow(prompt: str, width: int, height: int, seed: int, steps: int = 4) -> dict:
        return {
            "unet": {"class_type": "UNETLoader", "inputs": {"unet_name": COMFY_UNET, "weight_dtype": "default"}},
            "clip": {"class_type": "CLIPLoader", "inputs": {"clip_name": COMFY_CLIP, "type": "flux2", "device": "default"}},
            "vae": {"class_type": "VAELoader", "inputs": {"vae_name": COMFY_VAE}},
            "pos": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["clip", 0]}},
            "neg": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["pos", 0]}},
            "guider": {"class_type": "CFGGuider", "inputs": {"model": ["unet", 0], "positive": ["pos", 0],
                                                             "negative": ["neg", 0], "cfg": 1.0}},
            "sampler": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
            "sigmas": {"class_type": "Flux2Scheduler", "inputs": {"steps": steps, "width": width, "height": height}},
            "noise": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
            "latent": {"class_type": "EmptyFlux2LatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
            "sample": {"class_type": "SamplerCustomAdvanced", "inputs": {
                "noise": ["noise", 0], "guider": ["guider", 0], "sampler": ["sampler", 0],
                "sigmas": ["sigmas", 0], "latent_image": ["latent", 0]}},
            "decode": {"class_type": "VAEDecode", "inputs": {"samples": ["sample", 0], "vae": ["vae", 0]}},
            "save": {"class_type": "SaveImage", "inputs": {"images": ["decode", 0], "filename_prefix": "tdagents"}},
        }

    def _call(self, path: str, body: dict | None = None):
        req = urllib.request.Request(self.url + path, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
        except urllib.error.HTTPError as e:      # ComfyUI explains a bad workflow in the 400 body
            raise ArtError(f"ComfyUI {path}: HTTP {e.code} {e.read().decode(errors='replace')[:1500]}")
        except OSError as e:
            raise ArtError(f"ComfyUI is not reachable at {self.url} ({e}); start it or use TD_ART_BACKEND=mflux")
        return data if path.startswith("/view") else json.loads(data)

    def render(self, prompt: str, width: int, height: int, seed: int, out: Path) -> None:
        r = self._call("/prompt", {"prompt": self.workflow(prompt, width, height, seed), "client_id": uuid.uuid4().hex})
        pid = r["prompt_id"]
        t0 = time.time()
        while time.time() - t0 < self.timeout_s:
            h = self._call(f"/history/{pid}").get(pid)
            if h and h.get("status", {}).get("status_str") == "error":
                msgs = [m for m in h["status"].get("messages", []) if m[0] == "execution_error"]
                raise ArtError(f"ComfyUI failed: {json.dumps(msgs)[:1500]}")
            images = [i for o in (h or {}).get("outputs", {}).values() for i in o.get("images", [])]
            if images:
                q = urllib.parse.urlencode({k: images[0][k] for k in ("filename", "subfolder", "type")})
                out.write_bytes(self._call(f"/view?{q}"))
                return
            time.sleep(0.5)
        raise ArtError(f"ComfyUI did not finish in {self.timeout_s} s")


def emission_mask(ws: Path, source: str, out_path: str, threshold: float = 0.55) -> dict:
    """Glow mask that lines up with a texture: bright, warm pixels (lava cracks, embers, runes) become white
    with a soft falloff, everything else black. The mask has the source's exact layout and size."""
    src = Path(ws) / source
    if not source.startswith("Assets/") or not src.exists():
        raise ArtError(f"no texture {source}")
    out = check_out_path(Path(ws), out_path)
    a = np.asarray(Image.open(src).convert("RGB"), dtype=np.float32) / 255
    luma = a @ np.array([0.299, 0.587, 0.114], np.float32)
    warmth = np.clip(a[..., 0] - a[..., 2], 0, 1)              # red over blue: fire colours
    score = luma * 0.6 + warmth * 0.8
    m = np.clip((score - threshold) / max(1e-3, 1 - threshold) * 2.5, 0, 1)
    img = Image.fromarray((m * 255).astype(np.uint8), "L").filter(ImageFilter.GaussianBlur(1)).convert("RGB")
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    return {"ok": True, "path": out_path, "from": source, "white_share": round(float((m > 0.5).mean()), 3), **image_stats(out)}


def get_art_backend(name: str | None = None):
    name = name or os.environ.get("TD_ART_BACKEND") or ("fake" if os.environ.get("TD_BACKEND") == "fake" else "mflux")
    return {"fake": FakeArt, "mflux": MfluxArt, "comfyui": ComfyArt}[name]()


def generate(ws: Path, prompt: str, out_path: str, width: int = 512, height: int = 512,
             tileable: bool = False, seed: int | None = None, backend=None) -> dict:
    """Generate one image into the project. Returns facts the agent can reason about."""
    out = check_out_path(Path(ws), out_path)
    if width not in SIZES or height not in SIZES:
        raise ArtError(f"width/height must be one of {SIZES}")
    if not prompt.strip():
        raise ArtError("empty prompt")
    backend = backend or get_art_backend()
    seed = int(seed) if seed is not None else random.randrange(1, 1_000_000)
    out.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp) / "raw.png"
        gw, gh = (width + tile_margin(width), height + tile_margin(height)) if tileable else (width, height)
        backend.render(prompt, gw, gh, seed, raw)
        img = Image.open(raw).convert("RGB")
        if img.size != (gw, gh):
            img = img.resize((gw, gh), Image.LANCZOS)
        img = make_tileable(img, width, height) if tileable else img
        img.save(out)
    # keep the prompt next to the picture: who made it and how (provenance for reviewers)
    (out.with_suffix(".prompt.json")).write_text(json.dumps(
        {"prompt": prompt, "seed": seed, "backend": backend.name,
         "model": MFLUX_MODEL if backend.name == "mflux" else getattr(backend, "model", None), "tileable": tileable}, indent=1))
    # a copy outside the project survives a rollback, so the trace viewer can still show what was drawn
    keep = Path(ws).parent / "out" / "art" / f"{int(time.time() * 1000)}-{out.name}"
    keep.parent.mkdir(parents=True, exist_ok=True)
    Image.open(out).save(keep)
    res = {"ok": True, "path": out_path, "file": str(keep), "backend": backend.name, "seed": seed,
           "seconds": round(time.time() - t0, 1), **image_stats(out)}
    if tileable:
        res["seam_error"] = seam_error(out)
    return res

