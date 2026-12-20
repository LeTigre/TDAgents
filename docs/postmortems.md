# Post-mortems

Short write-ups of failures found by live runs. Each one has what happened, why, what changed, and how the
fix is checked. Traces of the runs are in `reports/` where they were kept.

## 1. lava_skin: four Haiku runs before the art task passed

The task: re-skin the Fire LV1 tower as molten lava with a generated, tileable texture. Each failed run
showed a gap in the tools.

**Run 1** (`reports/20261219-152916-haiku-art`, FAIL, $0.08). The planner asked for glowing cracks and a
different folder. The material tool could set a base texture but could not turn emission on, so the artist
had no way to make anything glow, and QA rejected the result.
Fix: op `material` with `_EmissionMap` enables the emission keyword and sets a white emission colour if it
was black; the planner prompt now lists what the art tools can and cannot do.

**Run 2** (FAIL, $0.06). QA saw a cross-shaped seam in the middle of the texture. It was right: the old
tiling method mirrored the image and left a visible cross. QA also could not prove that the tower's stats
were untouched. The third attempt then crashed: the SDK message buffer (1 MB) was too small for a Read of
a 1024 px PNG.
Fix: tiling by blending an overlap strip (no mirroring, no cross), `show_changes` prints a game-data diff
against the start of the task, SDK buffer raised to 64 MB.

**Run 3** (FAIL, $0.11, 20 min). The artist drew a separate glow mask with a second prompt. It never lined
up with the cracks of the base texture. Copied materials also kept their old normal map, which made the lava
look like the old tower's surface.
Fix: `make_emission_mask` derives the glow mask from the texture itself (bright, warm pixels), and the value
`"null"` clears a texture slot.

**Run 4** (`reports/20261219-161602-haiku-art4`, QA accepted on the first attempt, 3.8 min, $0.03). The
grader said FAIL, and this time the grader was wrong: once the tower stopped using its original material,
the material dropped out of the data dump, so "original material unchanged" compared a value with nothing.
Fix: the dump lists every BugPack material whether used or not. The accepted commit was re-graded: 11/11.

Lesson: when an agent fails, first ask whether it had a tool that could do the job and whether QA had a way
to check it. Three of four failures were missing capabilities; one was a bug in our own grader.

## 2. Queue: the second worker stood still

Two queue workers ran in one asyncio loop. Worker 2 did nothing while worker 1 waited for Unity.
Git and Unity calls were synchronous, so each one blocked the whole event loop for up to a minute.
Fix: every blocking call (checkpoint, dump, memory, finish) goes through `asyncio.to_thread`. Check:
`test_blocking_unity_calls_do_not_stall_the_other_worker` fails without the fix.

## 3. add_model: the model was added, the next edit crashed

The first live test of the new bridge op added the generated model to the prefab, then failed with
"the object has been destroyed". The log line read the model's transform after the prefab contents had
been unloaded. Fix: write the log line before unloading. Found by a live Unity check before any agent used
the op.

## 4. Balance: the "weak player" played exactly like the strong one

The first weak bot kept a gold reserve and bought a tower only with twice its price. Its game was identical
to the strong bot's, tower for tower: gold in this game piles up faster than towers can be placed, so a
reserve changes nothing. A weak player is now one who spends only part of the gold (bot_skill 0.5 = half):
11 towers instead of 22. Two identical runs of the strong bot on the untouched game gave identical results
(kills, gold, lives).

## 5. balance_waves: the balancer and QA measured different numbers

The live Haiku run passed, but the trace shows two weak spots. On its final data the balancer measured
11 lives; QA and the grader measured 14 on the same data. In a close game the bot is not perfectly repeatable,
most likely because at 6x speed frame timing decides which enemy a tower hits first (not proven yet). The balancer had also used all eight
playtests and never measured the weaker bot on the final data, so its own report did not show that both
targets held (QA and the grader did measure it). Fix: the balancer aims for the middle of the band, has ten
playtests and must spend the last ones measuring every bot level on the final data.

The same check found a small probe bug: an empty screenshot list made the bot crash on start
(`FormatException`). Empty items are skipped now.

## 6. tower_upgrade: the hidden test failed correct code

In the full 16-task eval Sonnet, Opus and the router failed `tower_upgrade`, and each time QA had accepted the work.
That looked like three QA false accepts. The grader's detail said `UpgradeIndex` returned -1 where 3 was expected.
All three solutions looked for the LV2 option with `towers[i].prefab != null && name == target`. The hidden test built
its tower list with names and prices only, so no option had a prefab and the lookup found nothing. In the game every
option has a prefab, and skipping one without it is the safer code. Haiku's solution had no such check and passed.
QA was right and the test was wrong. Fix: the test gives each option a placeholder prefab. The task was re-run for
every model: all four pass, and the test still fails on the untouched game.

## 7. crystal_tower: QA asked for something the tools could not do

Haiku's first run failed after three attempts. The model was generated and placed, the bot won with the new tower,
but QA asked to switch the old creature objects off (`SetActive(false)`), while the coder had only hidden their
renderers. The task asks only to hide the meshes, and the grader accepts hidden renderers, so QA was stricter than
the task. The coder then tried every way to address a GameObject in edit_game_data and reported that it could not do it.
Fix: edit_game_data has an `active` operation (target prefab, component = object name, value true/false), with a test.
Haiku failed the re-run too, for another self-made requirement: its planner asked for separate stone, wood and crystal
materials on a generated model that has one material, and the coder could not split the mesh. Sonnet, Opus and the
router passed this task on the first try, so this failure stays in the table.
