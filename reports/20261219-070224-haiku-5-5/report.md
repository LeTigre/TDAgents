# Eval 20261219-070224-haiku-5-5

Models: {'planner': 'claude-haiku-5-5', 'coder': 'claude-haiku-5-5', 'qa': 'claude-haiku-5-5'}

**8/8 tasks passed (100%)**, 7 on the first attempt. Total cost $0.1 ($0.013 per task), median 2.1 min per task. QA agreed with the independent grader in 100% of tasks, false accepts: 0.

| task | kind | difficulty | result | QA verdict | attempts | cost | time | tokens in/out |
|---|---|---|---|---|---|---|---|---|
| ice_cheaper | data | easy | ✅ pass | accept | 1 | $0.01 | 0.9 min | 113,430 / 3,848 |
| wave3_tanks | data | easy | ✅ pass | accept | 1 | $0.01 | 1.2 min | 106,353 / 5,455 |
| final_wave | data | medium | ✅ pass | accept | 1 | $0.01 | 2.2 min | 129,204 / 8,024 |
| poison_tower | content | medium | ✅ pass | accept | 1 | $0.01 | 2.1 min | 135,363 / 6,717 |
| runner_enemy | content | medium | ✅ pass | accept | 2 | $0.02 | 4.0 min | 205,913 / 11,532 |
| slow_bonus | code | medium | ✅ pass | accept | 1 | $0.01 | 1.9 min | 170,279 / 6,980 |
| weakest_target | code | hard | ✅ pass | accept | 1 | $0.01 | 2.2 min | 178,045 / 7,440 |
| lives_bug | bugfix | hard | ✅ pass | accept | 1 | $0.01 | 2.3 min | 224,724 / 7,305 |

## Failed checks

