# Eval 20261219-061701-opus-5-5

Models: {'planner': 'claude-opus-5-5', 'coder': 'claude-opus-5-5', 'qa': 'claude-opus-5-5'}

**8/8 tasks passed (100%)**, 8 on the first attempt. Total cost $2.86 ($0.358 per task), median 2.4 min per task. QA agreed with the independent grader in 100% of tasks, false accepts: 0.

| task | kind | difficulty | result | QA verdict | attempts | cost | time | tokens in/out |
|---|---|---|---|---|---|---|---|---|
| ice_cheaper | data | easy | ✅ pass | accept | 1 | $0.22 | 1.2 min | 108,067 / 3,161 |
| wave3_tanks | data | easy | ✅ pass | accept | 1 | $0.32 | 2.4 min | 121,628 / 4,055 |
| final_wave | data | medium | ✅ pass | accept | 1 | $0.38 | 2.4 min | 155,970 / 4,582 |
| poison_tower | content | medium | ✅ pass | accept | 1 | $0.43 | 2.6 min | 178,438 / 5,745 |
| runner_enemy | content | medium | ✅ pass | accept | 1 | $0.37 | 2.3 min | 153,919 / 4,864 |
| slow_bonus | code | medium | ✅ pass | accept | 1 | $0.45 | 2.4 min | 213,185 / 5,394 |
| weakest_target | code | hard | ✅ pass | accept | 1 | $0.38 | 2.7 min | 178,600 / 5,916 |
| lives_bug | bugfix | hard | ✅ pass | accept | 1 | $0.31 | 2.1 min | 161,316 / 3,963 |

## Failed checks

