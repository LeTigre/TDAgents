# Model comparison on the 8-task eval

Same eval, same game baseline, one model for all three roles (planner, coder, QA). Cost is what the Claude Agent SDK reports (API prices), time is wall clock including Unity.

| model (all roles) | solved | first try | QA = grader | QA false accepts | total cost | per task | median time | total time | tokens in / out | report |
|---|---|---|---|---|---|---|---|---|---|---|
| Opus 5.5 | 8/8 | 8/8 | 100% | 0 | $2.86 | $0.358 | 2.4 min | 18.2 min | 1,271,123 / 37,680 | [20261219-061701-opus-5-5](20261219-061701-opus-5-5/index.html) |
| Sonnet 5.5 | 8/8 | 8/8 | 100% | 0 | $1.05 | $0.131 | 1.3 min | 10.6 min | 639,287 / 22,149 | [20261219-064535-sonnet-5-5](20261219-064535-sonnet-5-5/index.html) |
| Haiku 5.5 | 8/8 | 7/8 | 100% | 0 | $0.10 | $0.013 | 2.1 min | 16.7 min | 1,263,311 / 57,301 | [20261219-070224-haiku-5-5](20261219-070224-haiku-5-5/index.html) |
