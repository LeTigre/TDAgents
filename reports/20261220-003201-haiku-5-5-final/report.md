# Eval 20261220-003201-haiku-5-5-final

Models: {'planner': 'claude-haiku-5-5', 'artist': 'claude-haiku-5-5', 'coder': 'claude-haiku-5-5', 'balancer': 'claude-haiku-5-5', 'level_designer': 'claude-haiku-5-5', 'qa': 'claude-haiku-5-5'}

**15/16 tasks passed (94%)**, 13 on the first attempt. Total cost $0.53 ($0.033 per task), median 2.5 min per task. QA agreed with the independent grader in 94% of tasks, false accepts: 0. 73% of input tokens came from the prompt cache.

| task | kind | difficulty | result | QA verdict | attempts | cost | time | tokens in/out |
|---|---|---|---|---|---|---|---|---|
| ice_cheaper | data | easy | ✅ pass | accept | 1 | $0.02 | 1.2 min | 125,496 / 3,369 |
| wave3_tanks | data | easy | ✅ pass | accept | 1 | $0.03 | 2.8 min | 328,828 / 6,079 |
| final_wave | data | medium | ✅ pass | accept | 1 | $0.04 | 3.2 min | 586,986 / 9,803 |
| poison_tower | content | medium | ✅ pass | accept | 1 | $0.02 | 1.5 min | 176,181 / 6,738 |
| runner_enemy | content | medium | ✅ pass | accept | 1 | $0.03 | 2.5 min | 279,109 / 8,390 |
| slow_bonus | code | medium | ✅ pass | accept | 1 | $0.02 | 2.0 min | 260,133 / 5,813 |
| weakest_target | code | hard | ✅ pass | accept | 1 | $0.02 | 2.2 min | 269,041 / 7,358 |
| lives_bug | bugfix | hard | ✅ pass | accept | 1 | $0.02 | 2.2 min | 242,348 / 6,122 |
| lava_skin | art | medium | ✅ pass | accept | 1 | $0.04 | 6.7 min | 706,527 / 21,439 |
| armor_tank | code | hard | ✅ pass | accept | 1 | $0.03 | 1.4 min | 383,427 / 7,133 |
| tower_upgrade | code | hard | ✅ pass | accept | 1 | $0.05 | 3.3 min | 428,989 / 23,039 |
| double_reward_bug | bugfix | hard | ✅ pass | accept | 1 | $0.03 | 2.6 min | 374,103 / 13,149 |
| crystal_tower | art | hard | ❌ fail | reject | 3 | $0.09 | 11.1 min | 1,060,282 / 39,744 |
| balance_waves | balance | hard | ✅ pass | accept | 2 | $0.08 | 33.4 min | 1,325,480 / 32,998 |
| longer_road | level | hard | ✅ pass | accept | 1 | $0.02 | 5.0 min | 204,360 / 25,006 |
| conflicting_prices | judgement | hard | ✅ pass | reject | 0 | $0.01 | 0.4 min | 39,196 / 1,074 |

## Failed checks

- **crystal_tower**: prefab exists with Tower → Assets/BugPack/CrystalTowerLV1.prefab
- **crystal_tower**: same stats as Ice LV1 → 
- **crystal_tower**: visible generated 3D model (.obj in Assets/Art/Generated) → []
- **crystal_tower**: model has 300..8000 triangles → None
- **crystal_tower**: model material uses a generated texture → 
- **crystal_tower**: texture is not flat → None
- **crystal_tower**: old creature meshes hidden, not deleted → 0
- **crystal_tower**: in build menu: Crystal LV1, 90 gold → None
