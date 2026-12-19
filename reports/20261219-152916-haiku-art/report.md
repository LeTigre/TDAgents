# Eval 20261219-152916-haiku-art

Models: {'planner': 'claude-haiku-5-5', 'artist': 'claude-haiku-5-5', 'coder': 'claude-haiku-5-5', 'qa': 'claude-haiku-5-5'}

**0/1 tasks passed (0%)**, 0 on the first attempt. Total cost $0.08 ($0.076 per task), median 7.4 min per task. QA agreed with the independent grader in 100% of tasks, false accepts: 0.

| task | kind | difficulty | result | QA verdict | attempts | cost | time | tokens in/out |
|---|---|---|---|---|---|---|---|---|
| lava_skin | art | medium | ❌ fail | reject | 3 | $0.08 | 7.4 min | 1,156,872 / 46,224 |

## Failed checks

- **lava_skin**: tower body uses a new material in Assets/Art/Generated → Assets/BugPack/Tower_Files/Materials/M_LV1FireTower_Tower.mat
- **lava_skin**: its base map is a generated PNG imported by Unity → Assets/BugPack/Tower_Files/Materials/T_LV1FireTower_AlbedoTransparency.png
- **lava_skin**: texture at least 512x512 → {}
- **lava_skin**: texture is not flat (contrast) → None
- **lava_skin**: texture looks hot: red > blue, red > green → None
- **lava_skin**: texture tiles (edges match) → None
