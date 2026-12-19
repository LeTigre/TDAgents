"""Image -> 3D model for the artist agent.

  TD_3D_BACKEND=hunyuan3d  Hunyuan3D-2mini (Tencent, shape only) in a running ComfyUI server, ComfyUI's own
                           Hunyuan3D nodes. Free, local, runs on Apple Silicon (~30 s sampling on an M1 Max
                           plus model loading). Default.
  TD_3D_BACKEND=fake       a procedural tower (cylinder + cone), no model: CI, Docker, tests.

The generator only gives a dense shape (~500k triangles). Everything a game needs after that is plain code
here, the same for every backend: keep the main part (drop floating bits and the flat "shadow skirt"), reduce
to a triangle budget, stand it on the ground with height 1, colour it by projecting the concept picture from
the front (planar UVs), and write an OBJ + PNG that Unity imports without plugins.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image

from .art import ArtError, ComfyArt, check_out_path

H3D_CKPT = os.environ.get("TD_H3D_CKPT", "hunyuan3d-dit-v2-mini-turbo.safetensors")   # tencent/Hunyuan3D-2mini
MAX_TRIANGLES = 20000


# ---------- picture ----------
def clean_background(img: Image.Image, light: int = 200, grey: int = 28) -> tuple[Image.Image, np.ndarray]:
    """White out the background: light, grey pixels connected to the border (the paper and the soft ground
    shadow image models like to draw). Returns the cleaned picture and the object mask."""
    a = np.asarray(img.convert("RGB"), dtype=np.int16)
    h, w, _ = a.shape
    bg_like = (a.min(axis=2) >= light) & ((a.max(axis=2) - a.min(axis=2)) <= grey)
    seen = np.zeros((h, w), bool)
    q = deque((y, x) for y in range(h) for x in (0, w - 1)) + deque((y, x) for x in range(w) for y in (0, h - 1))
    while q:
        y, x = q.popleft()
        if seen[y, x] or not bg_like[y, x]:
            continue
        seen[y, x] = True
        if y > 0: q.append((y - 1, x))
        if y < h - 1: q.append((y + 1, x))
        if x > 0: q.append((y, x - 1))
        if x < w - 1: q.append((y, x + 1))
    out = a.copy()
    out[seen] = 255
    return Image.fromarray(out.astype(np.uint8)), ~seen


def pad_background(img: Image.Image, mask: np.ndarray) -> Image.Image:
    """Fill the white background with the nearest object colours. The generated shape is never exactly the
    picture's outline, and without this its edges would pick up white paper (white fringes)."""
    from PIL import ImageFilter
    a = np.asarray(img.convert("RGB"), np.float32)
    m = mask.astype(np.float32)
    out = a.copy()
    filled = m > 0.5
    for radius in (4, 12, 40, 120):
        k = ImageFilter.GaussianBlur(radius)
        cm = np.asarray(Image.fromarray((m * 255).astype(np.uint8)).filter(k), np.float32) / 255
        cc = np.stack([np.asarray(Image.fromarray((a[..., i] * m).astype(np.uint8)).filter(k), np.float32)
                       for i in range(3)], axis=2)
        ok = (cm > 0.02) & ~filled
        out[ok] = cc[ok] / cm[ok, None]
        filled |= ok
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))


# ---------- mesh ----------
def _components(faces: np.ndarray, n_vert: int) -> np.ndarray:
    """Connected component id per face (union-find over shared vertices)."""
    parent = np.arange(n_vert)

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for a, b, c in faces:
        ra, rb, rc = find(a), find(b), find(c)
        parent[rb] = ra
        parent[rc] = ra
    roots = np.array([find(i) for i in range(n_vert)])
    return roots[faces[:, 0]]


def keep_main_part(v: np.ndarray, f: np.ndarray, min_share: float = 0.05) -> tuple[np.ndarray, np.ndarray, int]:
    comp = _components(f, len(v))
    ids, counts = np.unique(comp, return_counts=True)
    keep = set(ids[counts >= counts.max() * min_share])
    f = f[np.isin(comp, list(keep))]
    return v, f, int(len(ids) - len(keep))


def cut_skirt(v: np.ndarray, f: np.ndarray, flat: float = 0.02) -> tuple[np.ndarray, np.ndarray, float]:
    """A soft shadow under the object becomes a thin flat sheet that sticks out at the bottom. Faces that lie
    entirely in the lowest `flat` of the height AND outside the footprint of the body just above are cut."""
    y = v[:, 1]
    y0, y1 = y.min(), y.max()
    low = y0 + (y1 - y0) * flat
    body = v[(y > low) & (y < y0 + (y1 - y0) * 0.15)]
    if len(body) < 10:
        return v, f, 0.0
    c = body[:, [0, 2]].mean(axis=0)
    r = np.percentile(np.linalg.norm(body[:, [0, 2]] - c, axis=1), 98) * 1.08
    fv = v[f]
    in_low = (fv[:, :, 1] <= low).all(axis=1)
    outside = (np.linalg.norm(fv[:, :, [0, 2]].mean(axis=1) - c, axis=1) > r)
    drop = in_low & outside
    return v, f[~drop], float(drop.mean())


def simplify(v: np.ndarray, f: np.ndarray, max_tris: int) -> tuple[np.ndarray, np.ndarray]:
    if len(f) <= max_tris:
        return v, f
    import fast_simplification
    v2, f2 = fast_simplification.simplify(v.astype(np.float32), f.astype(np.int32), 1 - max_tris / len(f))
    return np.asarray(v2, np.float64), np.asarray(f2, np.int64)


def compact(v, f):
    used = np.unique(f)
    remap = -np.ones(len(v), np.int64)
    remap[used] = np.arange(len(used))
    return v[used], remap[f]


def normalize(v: np.ndarray) -> np.ndarray:
    """Stand on y=0, centre x/z at 0, height 1 (the bridge scales the model to the prefab)."""
    v = v - [(v[:, 0].min() + v[:, 0].max()) / 2, v[:, 1].min(), (v[:, 2].min() + v[:, 2].max()) / 2]
    return v / max(v[:, 1].max(), 1e-6)


def vertex_normals(v, f):
    n = np.zeros_like(v)
    fn = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
    for k in range(3):
        np.add.at(n, f[:, k], fn)
    return n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9)


def front_uv(v: np.ndarray) -> np.ndarray:
    """Planar projection along z: the concept picture is painted on from the front and shows through to
    the back (fine for round, symmetric props; the texture is cropped to the object's outline)."""
    x0, x1 = v[:, 0].min(), v[:, 0].max()
    return np.stack([(v[:, 0] - x0) / max(x1 - x0, 1e-6), v[:, 1] / max(v[:, 1].max(), 1e-6)], axis=1)


def write_obj(path: Path, v, f, uv, n, mtl_name: str, tex_name: str):
    """Plain OBJ: Unity imports it without any package. Unity flips X on import (left-handed), so X is
    mirrored here to keep the picture the right way round."""
    v = v * [-1, 1, 1]
    n = n * [-1, 1, 1]
    f = f[:, ::-1]                                  # mirroring flips the winding: flip it back
    lines = [f"# generated by tdagents.art3d", f"mtllib {mtl_name}", "o model"]
    lines += [f"v {a:.5f} {b:.5f} {c:.5f}" for a, b, c in v]
    lines += [f"vt {a:.5f} {b:.5f}" for a, b in uv]
    lines += [f"vn {a:.4f} {b:.4f} {c:.4f}" for a, b, c in n]
    lines.append("usemtl model")
    lines += [f"f {a}/{a}/{a} {b}/{b}/{b} {c}/{c}/{c}" for a, b, c in (f + 1)]
    path.write_text("\n".join(lines) + "\n")
    path.with_name(mtl_name).write_text(f"newmtl model\nKd 1 1 1\nmap_Kd {tex_name}\n")


# ---------- backends ----------
class Hunyuan3D(ComfyArt):
    """Hunyuan3D-2mini through ComfyUI's built-in nodes (ImageOnlyCheckpointLoader -> Hunyuan3Dv2Conditioning
    -> KSampler -> VAEDecodeHunyuan3D -> VoxelToMesh -> SaveGLB)."""
    name = "hunyuan3d"
    model = H3D_CKPT

    def upload(self, png: Path) -> str:
        import urllib.request
        boundary = uuid.uuid4().hex
        name = f"td_{uuid.uuid4().hex[:8]}.png"
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{name}\"\r\n"
                f"Content-Type: image/png\r\n\r\n").encode() + png.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(self.url + "/upload/image", data=body,
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())["name"]
        except OSError as e:
            raise ArtError(f"ComfyUI is not reachable at {self.url} ({e}); start it or use TD_3D_BACKEND=fake")

    @staticmethod
    def workflow(image_name: str, seed: int, steps: int = 5, octree: int = 256) -> dict:
        return {
            "ckpt": {"class_type": "ImageOnlyCheckpointLoader", "inputs": {"ckpt_name": H3D_CKPT}},
            "img": {"class_type": "LoadImage", "inputs": {"image": image_name}},
            "enc": {"class_type": "CLIPVisionEncode", "inputs": {"clip_vision": ["ckpt", 1], "image": ["img", 0], "crop": "center"}},
            "cond": {"class_type": "Hunyuan3Dv2Conditioning", "inputs": {"clip_vision_output": ["enc", 0]}},
            "lat": {"class_type": "EmptyLatentHunyuan3Dv2", "inputs": {"resolution": 3072, "batch_size": 1}},
            "ks": {"class_type": "KSampler", "inputs": {
                "model": ["ckpt", 0], "seed": seed, "steps": steps, "cfg": 5.0, "sampler_name": "euler",
                "scheduler": "normal", "positive": ["cond", 0], "negative": ["cond", 1], "latent_image": ["lat", 0],
                "denoise": 1.0}},
            "dec": {"class_type": "VAEDecodeHunyuan3D", "inputs": {"samples": ["ks", 0], "vae": ["ckpt", 2],
                                                                    "num_chunks": 8000, "octree_resolution": octree}},
            "mesh": {"class_type": "VoxelToMesh", "inputs": {"voxel": ["dec", 0], "algorithm": "surface net", "threshold": 0.6}},
            "save": {"class_type": "SaveGLB", "inputs": {"mesh": ["mesh", 0], "filename_prefix": "tdagents3d/model"}},
        }

    def shape(self, png: Path, seed: int) -> tuple[np.ndarray, np.ndarray]:
        import trimesh
        r = self._call("/prompt", {"prompt": self.workflow(self.upload(png), seed), "client_id": uuid.uuid4().hex})
        pid = r["prompt_id"]
        t0 = time.time()
        while time.time() - t0 < self.timeout_s:
            h = self._call(f"/history/{pid}").get(pid)
            if h and h.get("status", {}).get("status_str") == "error":
                raise ArtError("ComfyUI failed: " + json.dumps(h["status"].get("messages", []))[-1500:])
            glbs = (h or {}).get("outputs", {}).get("save", {}).get("3d") or []
            if glbs:
                import urllib.parse
                q = urllib.parse.urlencode({k: glbs[0][k] for k in ("filename", "subfolder", "type")})
                tmp = png.with_suffix(".glb")
                tmp.write_bytes(self._call(f"/view?{q}"))
                m = trimesh.load(tmp, force="mesh")
                return np.asarray(m.vertices, np.float64), np.asarray(m.faces, np.int64)
            time.sleep(2)
        raise ArtError("ComfyUI did not finish the 3D model in time")


class Fake3D:
    """A tower-like solid of revolution (no model): CI, Docker, tests."""
    name = "fake"
    model = None

    def shape(self, png: Path, seed: int) -> tuple[np.ndarray, np.ndarray]:
        prof = [(0.0, 0.5), (0.15, 0.5), (0.2, 0.35), (0.7, 0.3), (0.75, 0.4), (0.8, 0.0)]   # (y, radius)
        seg = 48
        v = [[0, 0, 0]]
        for y, r in prof:
            for k in range(seg):
                a = 2 * np.pi * k / seg
                v.append([r * np.cos(a), y, r * np.sin(a)])
        v.append([0, 1.0, 0])
        f = []
        ring = lambda i, k: 1 + i * seg + k % seg
        for k in range(seg):
            f.append([0, ring(0, k + 1), ring(0, k)])
            for i in range(len(prof) - 1):
                f += [[ring(i, k), ring(i, k + 1), ring(i + 1, k + 1)], [ring(i, k), ring(i + 1, k + 1), ring(i + 1, k)]]
            f.append([ring(len(prof) - 1, k), ring(len(prof) - 1, k + 1), len(v) - 1])
        return np.array(v, np.float64), np.array(f, np.int64)


def get_3d_backend(name: str | None = None):
    name = name or os.environ.get("TD_3D_BACKEND") or ("fake" if os.environ.get("TD_BACKEND") == "fake" else "hunyuan3d")
    return {"fake": Fake3D, "hunyuan3d": Hunyuan3D}[name]()


def generate_model(ws: Path, image_path: str, out_path: str, max_triangles: int = 6000, seed: int = 1,
                   backend=None) -> dict:
    """Concept picture (in the project) -> OBJ + texture next to it (out_path ends with .obj)."""
    ws = Path(ws)
    src = ws / image_path
    if not image_path.startswith("Assets/") or not src.exists():
        raise ArtError(f"no image {image_path}: generate the concept picture first (generate_image)")
    out = check_out_path(ws, out_path, ".obj")
    if not 300 <= int(max_triangles) <= MAX_TRIANGLES:
        raise ArtError(f"max_triangles must be 300..{MAX_TRIANGLES}")
    backend = backend or get_3d_backend()
    t0 = time.time()
    clean, mask = clean_background(Image.open(src))
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = ws.parent / "out" / "art3d" / f"{int(time.time() * 1000)}-{out.stem}.png"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    clean.save(tmp)
    v, f = backend.shape(tmp, int(seed))
    raw = len(f)
    v, f, dropped = keep_main_part(v, f)
    v, f, skirt = cut_skirt(v, f)
    v, f = compact(v, f)
    v, f = simplify(v, f, int(max_triangles))
    v, f = compact(v, f)
    v = normalize(v)
    # texture: the cleaned concept cropped to the object's outline, so UV 0..1 covers the object exactly
    ys, xs = np.nonzero(mask)
    box = (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1) if len(xs) else (0, 0, clean.width, clean.height)
    tex = out.with_name("T_" + out.stem.removeprefix("SM_") + ".png")
    pad_background(clean, mask).crop(box).save(tex)
    write_obj(out, v, f, front_uv(v), vertex_normals(v, f), out.stem + ".mtl", tex.name)
    size = v.max(axis=0) - v.min(axis=0)
    meta = {"ok": True, "path": out_path, "texture": str(tex.relative_to(ws)), "backend": backend.name,
            "model": getattr(backend, "model", None), "seed": int(seed), "raw_triangles": int(raw),
            "triangles": int(len(f)), "vertices": int(len(v)), "dropped_parts": dropped,
            "skirt_cut_share": round(skirt, 3), "size_xyz": [round(float(s), 3) for s in size],
            "seconds": round(time.time() - t0, 1),
            "note": "height is 1 unit, standing on y=0, centred; texture is the concept projected from the front"}
    out.with_suffix(".model.json").write_text(json.dumps({**meta, "source_image": image_path}, indent=1))
    return meta
