| method | test set | kind | difficulty | both | same models chosen | median time | $ per 1000 tasks |
|---|---|---|---|---|---|---|---|
| keywords | synthetic (116) | 43% | 61% | 27% | 51% | <1 ms | 0 |
| keywords | real (16) | 81% | 69% | 62% | 69% | <1 ms | 0 |
| base model, no fine-tuning | synthetic (116) | 57% | 66% | 42% | 60% | 395 ms | 0 |
| base model, no fine-tuning | real (16) | 69% | 56% | 44% | 56% | 452 ms | 0 |
| fine-tuned (LoRA) | synthetic (116) | 88% | 83% | 75% | 81% | 468 ms | 0 |
| fine-tuned (LoRA) | real (16) | 81% | 62% | 50% | 62% | 496 ms | 0 |
| Haiku 5.5 (current router) | synthetic (116) | 85% | 76% | 67% | 75% | 3432 ms | 0.36 |
| Haiku 5.5 (current router) | real (16) | 94% | 69% | 62% | 69% | 3304 ms | 0.36 |
