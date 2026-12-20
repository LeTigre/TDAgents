# Eval 20261220-031510-route-final

Models: {'planner': 'claude-opus-5-5', 'artist': 'claude-opus-5-5', 'coder': 'claude-opus-5-5', 'balancer': 'claude-opus-5-5', 'level_designer': 'claude-opus-5-5', 'qa': 'claude-opus-5-5'}

**16/16 tasks passed (100%)**, 14 on the first attempt. Total cost $3.78 ($0.236 per task), median 2.0 min per task. QA agreed with the independent grader in 94% of tasks, false accepts: 0. 71% of input tokens came from the prompt cache.

| task | kind | difficulty | result | QA verdict | attempts | cost | time | tokens in/out |
|---|---|---|---|---|---|---|---|---|
| ice_cheaper | data | easy | ✅ pass | accept | 1 | $0.02 | 1.1 min | 149,509 / 3,325 |
| wave3_tanks | data | easy | ✅ pass | accept | 1 | $0.22 | 1.5 min | 247,046 / 3,490 |
| final_wave | data | medium | ✅ pass | accept | 1 | $0.25 | 3.0 min | 437,600 / 6,054 |
| poison_tower | content | medium | ✅ pass | accept | 1 | $0.19 | 2.3 min | 297,600 / 4,811 |
| runner_enemy | content | medium | ✅ pass | accept | 1 | $0.16 | 1.4 min | 216,587 / 4,527 |
| slow_bonus | code | medium | ✅ pass | accept | 1 | $0.27 | 1.0 min | 150,004 / 3,916 |
| weakest_target | code | hard | ✅ pass | accept | 1 | $0.24 | 1.0 min | 115,153 / 2,642 |
| lives_bug | bugfix | hard | ✅ pass | accept | 1 | $0.17 | 1.8 min | 128,558 / 2,938 |
| lava_skin | art | medium | ✅ pass | accept | 1 | $0.16 | 2.3 min | 456,210 / 8,506 |
| armor_tank | code | hard | ✅ pass | accept | 1 | $0.25 | 1.0 min | 139,163 / 2,657 |
| tower_upgrade | code | hard | ✅ pass | accept | 1 | $0.45 | 2.5 min | 343,856 / 8,141 |
| double_reward_bug | bugfix | hard | ✅ pass | accept | 1 | $0.30 | 2.1 min | 192,992 / 3,996 |
| crystal_tower | art | hard | ✅ pass | accept | 1 | $0.50 | 6.3 min | 445,242 / 6,989 |
| balance_waves | balance | hard | ✅ pass | accept | 2 | $0.49 | 24.8 min | 836,982 / 17,769 |
| longer_road | level | hard | ✅ pass | accept | 1 | $0.10 | 3.2 min | 63,373 / 3,429 |
| conflicting_prices | judgement | hard | ✅ pass | reject | 0 | $0.01 | 0.4 min | 39,208 / 1,161 |

## Failed checks

