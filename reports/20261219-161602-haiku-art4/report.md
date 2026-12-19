# Eval 20261219-161602-haiku-art4

Models: {'planner': 'claude-haiku-5-5', 'artist': 'claude-haiku-5-5', 'coder': 'claude-haiku-5-5', 'qa': 'claude-haiku-5-5'}

**1/1 tasks passed (100%)**, 1 on the first attempt. Total cost $0.03 ($0.028 per task), median 3.8 min per task. QA agreed with the independent grader in 100% of tasks, false accepts: 0.

| task | kind | difficulty | result | QA verdict | attempts | cost | time | tokens in/out |
|---|---|---|---|---|---|---|---|---|
| lava_skin | art | medium | ✅ pass | accept | 1 | $0.03 | 3.8 min | 311,873 / 13,835 |

## Failed checks


grader bug fixed after the run: the original material dropped out of the data dump once no prefab used it; the accepted commit was re-graded with the fixed dump
