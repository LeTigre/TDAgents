"""Image -> 3D pipeline on the fake shape generator, and the crystal_tower grader on a reference solution."""
import json

import numpy as np
from PIL import Image, ImageDraw

from evals.tasks import TASKS
from tdagents import art3d
from tdagents.eval import Grader
from tdagents.fake_unity import FakeBackend

T = {t.id: t for t in TASKS}
GEN = "Assets/Art/Generated/"


def concept(path):
    img = Image.new("RGB", (256, 256), "white")
    d = ImageDraw.Draw(img)
    d.ellipse((60, 200, 196, 236), fill=(225, 225, 228))          # soft grey ground shadow
    d.rectangle((90, 80, 166, 215), fill=(120, 80, 40))           # wooden body
    d.polygon([(110, 80), (146, 80), (128, 20)], fill=(60, 150, 255))   # crystal
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)


def test_clean_background_removes_paper_and_shadow_but_keeps_the_object():
    img = Image.new("RGB", (64, 64), "white")
    ImageDraw.Draw(img).ellipse((10, 50, 54, 62), fill=(222, 222, 226))
    ImageDraw.Draw(img).rectangle((24, 10, 40, 52), fill=(120, 80, 40))
    clean, mask = art3d.clean_background(img)
    a = np.asarray(clean)
    assert (a[56, 14] == 255).all()            # the shadow became paper
    assert mask[30, 32] and not mask[2, 2]


def test_keep_main_part_drops_floating_bits():
    v, f = art3d.Fake3D().shape(None, 1)
    bit_v = v[:4] * 0.01 + [3, 3, 3]
    v2 = np.vstack([v, bit_v])
    f2 = np.vstack([f, [[len(v), len(v) + 1, len(v) + 2]]])
    _, f3, dropped = art3d.keep_main_part(v2, f2)
    assert dropped == 1 and len(f3) == len(f)


def test_generate_model_writes_obj_texture_and_facts(tmp_path):
    ws = tmp_path / "ws"
    concept(ws / GEN / "T_Concept.png")
    r = art3d.generate_model(ws, GEN + "T_Concept.png", GEN + "SM_Tower.obj", 300, backend=art3d.Fake3D())
    assert r["ok"] and r["triangles"] <= 300 and abs(r["size_xyz"][1] - 1) < 1e-6
    obj = (ws / GEN / "SM_Tower.obj").read_text()
    assert obj.count("\nf ") == r["triangles"] and "mtllib SM_Tower.mtl" in obj
    tex = Image.open(ws / r["texture"]).convert("RGB")
    assert np.asarray(tex).min(axis=2).max() < 250      # background padded with object colours: no white left
    assert json.loads((ws / GEN / "SM_Tower.model.json").read_text())["source_image"] == GEN + "T_Concept.png"


def test_crystal_grader_fails_on_baseline_and_passes_on_reference():
    b = FakeBackend()
    task = T["crystal_tower"]
    base = b.compile_and_dump()["data"]
    assert not Grader(b, task, base).run()[0]
    ws = b.ws
    concept(ws / GEN / "T_CrystalConcept.png")
    art3d.generate_model(ws, GEN + "T_CrystalConcept.png", GEN + "SM_Crystal.obj", 2000, backend=art3d.Fake3D())
    ice = "Assets/BugPack/IceTowerLV1.prefab"
    crys = "Assets/BugPack/CrystalTowerLV1.prefab"
    body_mat = base["prefabs"][ice]["renderers"][0]["materials"][0]
    edits = [{"target": ice, "component": "-", "path": "-", "op": "duplicate_prefab", "value": crys},
             {"target": body_mat, "component": "-", "path": "-", "op": "copy_asset", "value": GEN + "M_Crystal.mat"},
             {"target": GEN + "M_Crystal.mat", "component": "-", "path": "_BaseMap", "op": "material",
              "value": GEN + "T_Crystal.png"},
             {"target": crys, "component": "CrystalModel", "path": "-", "op": "add_model",
              "value": GEN + "SM_Crystal.obj|" + GEN + "M_Crystal.mat|auto"}]
    edits += [{"target": crys, "component": f"{r['type']}@{r['object']}", "path": "m_Enabled", "op": "set", "value": "0"}
              for r in base["prefabs"][ice]["renderers"]]
    n = len(base["TowerPlacer"]["towers"])
    edits += [{"target": "scene", "component": "TowerPlacer", "path": "towers", "op": "resize", "value": str(n + 1)},
              {"target": "scene", "component": "TowerPlacer", "path": f"towers.Array.data[{n}].name", "op": "set", "value": "Crystal LV1"},
              {"target": "scene", "component": "TowerPlacer", "path": f"towers.Array.data[{n}].prefab", "op": "set", "value": crys},
              {"target": "scene", "component": "TowerPlacer", "path": f"towers.Array.data[{n}].cost", "op": "set", "value": "90"}]
    r = b.edit(edits)
    assert r["ok"], r
    passed, checks = Grader(b, task, base).run()
    assert passed, [c for c in checks if not c["passed"]]


def test_active_op_hides_a_child_object():
    """The QA can ask to turn whole child objects off; edit_game_data op "active" does it (found in the full eval:
    Haiku's coder had no way to do this and the crystal_tower task failed three times)."""
    b = FakeBackend()
    base = b.compile_and_dump()["data"]
    ice = "Assets/BugPack/IceTowerLV1.prefab"
    obj = base["prefabs"][ice]["renderers"][0]["object"]
    r = b.edit([{"target": ice, "component": obj, "path": "-", "op": "active", "value": "false"}])
    assert r["ok"], r
    after = b.compile_and_dump()["data"]["prefabs"][ice]["renderers"]
    assert not any(x["enabled"] for x in after if x["object"] == obj)
    assert not b.edit([{"target": ice, "component": "NoSuchObject", "path": "-", "op": "active", "value": "false"}])["ok"]
