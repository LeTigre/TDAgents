# Model comparison on the 16-task eval

Same eval, same game baseline, one model for all roles (planner, artist, coder, balancer, level designer, QA); the router row picks a model per task and role. Cost is what the Claude Agent SDK reports (API prices), time is wall clock including Unity.

Two first-run failures were on our side and were fixed, then only those tasks were run again for every row (scripts/merge_reruns.py; the report of each row lists both runs). `tower_upgrade`: the hidden test built tower options without prefabs, and Sonnet, Opus and the router rightly skip such options, so the test failed correct code. `crystal_tower` (Haiku): QA asked to switch child objects off and edit_game_data had no way to do it; the op `active` was added. Haiku failed the re-run too, for a different reason (its planner asked for three materials on a one-material model), so that failure stays. See docs/postmortems.md, items 6 and 7. The earlier 8-task table: [model_comparison_8tasks.md](model_comparison_8tasks.md).

| model (all roles) | solved | first try | QA = grader | QA false accepts | total cost | per task | median time | total time | tokens in / out | report |
|---|---|---|---|---|---|---|---|---|---|---|
| Opus 5.5 | 16/16 | 15/16 | 94% | 0 | $12.80 | $0.800 | 2.3 min | 57.4 min | 5,027,262 / 97,177 | [20261220-042758-opus-5-5-final](20261220-042758-opus-5-5-final/index.html) |
| Sonnet 5.5 | 16/16 | 15/16 | 94% | 0 | $4.78 | $0.299 | 1.9 min | 43.4 min | 3,056,482 / 58,583 | [20261220-021407-sonnet-5-5-final](20261220-021407-sonnet-5-5-final/index.html) |
| Haiku 5.5 | 15/16 | 13/16 | 94% | 0 | $0.53 | $0.033 | 2.5 min | 81.5 min | 6,790,486 / 217,254 | [20261220-003201-haiku-5-5-final](20261220-003201-haiku-5-5-final/index.html) |
| Router (model per task and role) | 16/16 | 14/16 | 94% | 0 | $3.78 | $0.236 | 2.0 min | 55.7 min | 4,259,083 / 84,351 | [20261220-031510-route-final](20261220-031510-route-final/index.html) |
