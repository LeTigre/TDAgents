"""Graders must fail on the untouched game and pass on a reference solution."""
import pytest

from evals.tasks import TASKS
from tdagents.eval import Grader
from tdagents.fake_unity import FakeBackend

T = {t.id: t for t in TASKS}
S = "scene"

REFERENCE = {
    "ice_cheaper": [(S, "TowerPlacer", "towers.Array.data[4].cost", "set", "60")],
    "wave3_tanks": [
        (S, "WaveSpawner", "waves.Array.data[2].groups", "resize", "3"),
        (S, "WaveSpawner", "waves.Array.data[2].groups.Array.data[2].prefab", "set", "Assets/Prefabs/Enemies/Enemy_Tank.prefab"),
        (S, "WaveSpawner", "waves.Array.data[2].groups.Array.data[2].count", "set", "4"),
        (S, "WaveSpawner", "waves.Array.data[2].groups.Array.data[2].interval", "set", "3"),
        (S, "WaveSpawner", "waves.Array.data[2].groups.Array.data[2].delay", "set", "8"),
    ],
    "runner_enemy": [
        ("Assets/Prefabs/Enemies/Enemy_Private.prefab", "-", "-", "duplicate_prefab", "Assets/Prefabs/Enemies/Enemy_Runner.prefab"),
        ("Assets/Prefabs/Enemies/Enemy_Runner.prefab", "Enemy", "speed", "set", "5.2"),
        ("Assets/Prefabs/Enemies/Enemy_Runner.prefab", "Enemy", "maxHealth", "set", "30"),
        ("Assets/Prefabs/Enemies/Enemy_Runner.prefab", "Enemy", "reward", "set", "3"),
        (S, "WaveSpawner", "waves.Array.data[1].groups", "resize", "2"),
        (S, "WaveSpawner", "waves.Array.data[1].groups.Array.data[1].prefab", "set", "Assets/Prefabs/Enemies/Enemy_Runner.prefab"),
        (S, "WaveSpawner", "waves.Array.data[1].groups.Array.data[1].count", "set", "8"),
        (S, "WaveSpawner", "waves.Array.data[1].groups.Array.data[1].interval", "set", "0.6"),
        (S, "WaveSpawner", "waves.Array.data[1].groups.Array.data[1].delay", "set", "3"),
    ],
    "poison_tower": [
        ("Assets/BugPack/BaseLV1.prefab", "-", "-", "duplicate_prefab", "Assets/BugPack/PoisonTowerLV1.prefab"),
        ("Assets/BugPack/PoisonTowerLV1.prefab", "Tower", "damage", "set", "6"),
        ("Assets/BugPack/PoisonTowerLV1.prefab", "Tower", "fireRate", "set", "3"),
        ("Assets/BugPack/PoisonTowerLV1.prefab", "Tower", "range", "set", "10"),
        ("Assets/BugPack/PoisonTowerLV1.prefab", "Tower", "projectileColor", "set", "[0.2,0.9,0.2,1]"),
        (S, "TowerPlacer", "towers", "resize", "7"),
        (S, "TowerPlacer", "towers.Array.data[6].name", "set", "Poison LV1"),
        (S, "TowerPlacer", "towers.Array.data[6].prefab", "set", "Assets/BugPack/PoisonTowerLV1.prefab"),
        (S, "TowerPlacer", "towers.Array.data[6].cost", "set", "60"),
    ],
}


def edits(rows):
    return [dict(zip(("target", "component", "path", "op", "value"), r)) for r in rows]


@pytest.mark.parametrize("task_id", list(REFERENCE))
def test_grader_fails_on_baseline(task_id):
    b = FakeBackend()
    base = b.compile_and_dump()["data"]
    passed, checks = Grader(b, T[task_id], base).run()
    assert not passed, checks


@pytest.mark.parametrize("task_id", list(REFERENCE))
def test_grader_passes_on_reference(task_id):
    b = FakeBackend()
    base = b.compile_and_dump()["data"]
    r = b.edit(edits(REFERENCE[task_id]))
    assert r["ok"], r
    passed, checks = Grader(b, T[task_id], base).run()
    assert passed, [c for c in checks if not c["passed"]]
