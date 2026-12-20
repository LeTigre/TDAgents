# Eval 20261220-131216-haiku-5-5-rerun

Models: {'planner': 'claude-haiku-5-5', 'artist': 'claude-haiku-5-5', 'coder': 'claude-haiku-5-5', 'balancer': 'claude-haiku-5-5', 'level_designer': 'claude-haiku-5-5', 'qa': 'claude-haiku-5-5'}

**1/2 tasks passed (50%)**, 1 on the first attempt. Total cost $0.13 ($0.067 per task), median 7.2 min per task. QA agreed with the independent grader in 100% of tasks, false accepts: 0. 69% of input tokens came from the prompt cache.

| task | kind | difficulty | result | QA verdict | attempts | cost | time | tokens in/out |
|---|---|---|---|---|---|---|---|---|
| tower_upgrade | code | hard | ✅ pass | accept | 1 | $0.05 | 3.3 min | 428,989 / 23,039 |
| crystal_tower | art | hard | ❌ fail | reject | 3 | $0.09 | 11.1 min | 1,060,282 / 39,744 |

## Failed checks

- **crystal_tower**: prefab exists with Tower → Assets/BugPack/CrystalTowerLV1.prefab
- **crystal_tower**: same stats as Ice LV1 → 
- **crystal_tower**: visible generated 3D model (.obj in Assets/Art/Generated) → []
- **crystal_tower**: model has 300..8000 triangles → None
- **crystal_tower**: model material uses a generated texture → 
- **crystal_tower**: texture is not flat → None
- **crystal_tower**: old creature meshes hidden, not deleted → 0
- **crystal_tower**: in build menu: Crystal LV1, 90 gold → None
