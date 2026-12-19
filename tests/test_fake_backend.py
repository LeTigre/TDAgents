from tdagents.fake_unity import FakeBackend, parse_path


def test_parse_path():
    assert parse_path("waves.Array.data[1].groups.Array.data[0].count") == ["waves", 1, "groups", 0, "count"]
    assert parse_path("damage") == ["damage"]


def test_set_resize_duplicate_and_rollback():
    b = FakeBackend()
    base = b.head()
    n = len(b.data["TowerPlacer"]["towers"])
    r = b.edit([
        {"target": "Assets/BugPack/BaseLV1.prefab", "component": "-", "path": "-", "op": "duplicate_prefab",
         "value": "Assets/BugPack/X.prefab"},
        {"target": "Assets/BugPack/X.prefab", "component": "Tower", "path": "damage", "op": "set", "value": "7"},
        {"target": "scene", "component": "TowerPlacer", "path": "towers", "op": "resize", "value": str(n + 1)},
        {"target": "scene", "component": "TowerPlacer", "path": f"towers.Array.data[{n}].name", "op": "set", "value": "X"},
    ])
    assert r["ok"], r
    assert b.data["prefabs"]["Assets/BugPack/X.prefab"]["Tower"]["damage"] == 7
    assert b.data["TowerPlacer"]["towers"][n]["name"] == "X"
    b.rollback(base)
    assert len(b.data["TowerPlacer"]["towers"]) == n


def test_bad_edit_reports_error():
    r = FakeBackend().edit([{"target": "scene", "component": "TowerPlacer", "path": "nope", "op": "set", "value": "1"}])
    assert not r["ok"]


def test_show_changes_lists_game_data_changes():
    b = FakeBackend()
    b.save_base_dump()
    b.edit([{"target": "scene", "component": "TowerPlacer", "path": "towers.Array.data[4].cost", "op": "set", "value": "60"}])
    d = b.diff()
    assert "TowerPlacer.towers[4].cost: 75 -> 60" in d and d.count("->") == 1
