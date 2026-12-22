# TDAgents

[![CI](https://github.com/LeTigre/TDAgents/actions/workflows/ci.yml/badge.svg)](https://github.com/LeTigre/TDAgents/actions/workflows/ci.yml)

A team of AI agents that changes a Unity Tower Defence game from a plain-text task. The planner reads the
project, writes a plan with acceptance checks and picks who does the work. The artist draws textures with a local
FLUX.2 model and turns concept pictures into 3D models with Hunyuan3D. The coder edits C# and scene/prefab data.
The balancer tunes numbers by having a bot play the game until the result is in a target band. QA compiles the
game, has a bot play a match and looks at the screenshots. If the task contradicts itself, the planner stops and
asks a question before anything changes. If QA rejects the work, the team gets the QA notes and tries again; after three failed
attempts the project is rolled back to where it was before the task.

Tasks can go into a queue that several teams work on at once, each in its own copy of the project; a failed try
on a cheap model is repeated on a stronger one. A router can pick the model for every role from the task itself,
using Haiku or a fine-tuned Qwen3-1.7B that runs on the laptop. The level designer changes the map itself: the
road the enemies walk, with its terrain paint and the decor along it. A local web page (the playground) starts a
task and shows the agents working step by step. Before each task the planner looks up similar past tasks in the
team's memory and sees what worked and what QA complained about.

Ukrainian version with more detail: [README.md](README.md)

![Demo: a task from prompt to independent check](docs/demo.gif)

Full video (MP4): [docs/demo.mp4](docs/demo.mp4)

## Eval results

Sixteen tasks, the same game baseline, one model for all roles. The last row is the router, which picks a model for
each task and role. A separate grader checks every task without trusting the agents: it reads the scene and prefab
data, runs the bot, and adds hidden NUnit tests the agents never saw.

| model | solved | first try | QA false accepts | $ per task | $ total | median time | total time |
|---|---|---|---|---|---|---|---|
| Opus 5.5 | 16/16 | 15/16 | 0 | $0.800 | $12.80 | 2.3 min | 57 min |
| Sonnet 5.5 | 16/16 | 15/16 | 0 | $0.299 | $4.78 | 1.9 min | 43 min |
| Haiku 5.5 | 15/16 | 13/16 | 0 | $0.033 | $0.53 | 2.5 min | 82 min |
| Router | 16/16 | 14/16 | 0 | $0.236 | $3.78 | 2.0 min | 56 min |

Reports with a full trace per task are in [reports/](reports/model_comparison.md) (open a run's `index.html`).
Cost is what the Claude Agent SDK reports at API prices. The runs themselves went through a Claude subscription:
all 64 task runs used about 4% of its weekly limit.

Opus and Sonnet both solved every task, and Sonnet did it 2.7 times cheaper and a bit faster, so on this game Opus
gains nothing. The router solved everything for 21% less than Sonnet on all roles. It never picked Opus: planner and
QA ran on Sonnet, the worker ran on Haiku for data, content, art and balance tasks of medium difficulty, and on Sonnet
for code and hard tasks.

Haiku is nine times cheaper than Sonnet and failed one task, `crystal_tower`, in both runs. Both times the team
added a requirement the task did not have. In the first run QA asked to switch the old child objects off, although
the task only says to hide the meshes. In the re-run the planner asked for three materials on a generated model that
has a single one, and the coder could not do it.

QA never accepted broken work. Its verdict differs from the grader only on `conflicting_prices`, where the right
outcome is a question to the user: nothing gets built, so QA does not run (the report shows 94% agreement because of it).

Two failures of the first run were mine, and the table already includes the fixes. Sonnet, Opus and the router failed
`tower_upgrade` because their code skips tower options without a prefab. That is right for the game, but the hidden
test built options without prefabs. Haiku's first `crystal_tower` failure showed a missing tool: edit_game_data could
not switch an object off. I fixed the test, added the `active` operation, and re-ran only those tasks for every row.
The first-run reports are in reports/ as well, and both stories are in [docs/postmortems.md](docs/postmortems.md).

The tasks:

| task | what makes it hard | graded by |
|---|---|---|
| `ice_cheaper`, `wave3_tanks`, `final_wave` | data edits in the scene | data |
| `poison_tower`, `runner_enemy` | a new tower or enemy: prefab, stats, menu or wave | data, playtest |
| `slow_bonus`, `weakest_target` | a new rule in C# | hidden NUnit tests |
| `lives_bug` | lives do not go down, the cause is not named | playtest |
| `lava_skin` | generated, tileable texture with glow | image facts, data, QA's eyes |
| `armor_tank` | new C# field and rule plus prefab data | hidden NUnit test, data |
| `tower_upgrade` | click to upgrade LV1 → LV2: input, price, UI tag, sell refund | hidden tests on the rules, playtest |
| `double_reward_bug` | a bug report with no hint where the bug is (an enemy can die twice) | hidden test |
| `conflicting_prices` | the request contradicts itself | the right answer is a question and no change |
| `crystal_tower` | a new tower with a generated 3D model | data, triangle count, playtest |
| `balance_waves` | make the game harder for a good player but not unwinnable | two bot playtests |
| `longer_road` | a new map layout: the road, its paint and no-build zones must agree | layout rules, terrain paint per cell, playtest |

Every grader was checked to fail on the untouched game.

## How it works

- Agents run on the Claude Agent SDK. Each role has its own system prompt, tool set and JSON schema for its
  answer, so the orchestrator gets the plan, the artist's and coder's reports and the QA verdict as data.
- Agents reach the outside world only through three MCP servers of this repo: `unity`
  ([tdagents/mcp_server.py](tdagents/mcp_server.py): game data, edits, prefab preview, playtest with a bot, Unity
  tests, git diff), `art` ([tdagents/art_server.py](tdagents/art_server.py): image generation) and `memory`
  ([tdagents/memory_server.py](tdagents/memory_server.py): semantic search). Tools a role does not have are removed
  with `disallowed_tools`, and a `PreToolUse` hook keeps file tools inside the working copy and away from
  `.unity`/`.prefab` text and the test harness.
- The orchestrator ([tdagents/orchestrator.py](tdagents/orchestrator.py)) is about 200 lines of plain Python:
  retries, the budget and the rollback are decided by code from the QA verdict, which makes them easy to read
  in a trace and to test.
- Every event goes to `trace.jsonl`; [tdagents/viewer.py](tdagents/viewer.py) turns it into one static HTML page
  with a timeline, cost per agent, every tool call, the game screenshots and the artist's images.

### Artist

The planner writes an art brief; the artist writes its own prompts, generates images, looks at them, regenerates
up to four times, copies the tower's material into `Assets/Art/Generated/`, sets the new texture, assigns the
material to the right renderer and checks a render of the prefab. The model is
[FLUX.2 [klein] 4B](https://huggingface.co/black-forest-labs/FLUX.2-klein-4B), 4-bit
(`Runpod/FLUX.2-klein-4B-mflux-4bit`, 4.6 GB, Apache 2.0), running locally through
[mflux](https://github.com/filipstrand/mflux): 15–20 s and 4 GB of memory for a 512×512 texture. The generator is
behind its own MCP server and swappable (`TD_ART_BACKEND`); tests and CI use a noise generator.

`TD_ART_BACKEND=comfyui` runs the same model in a local [ComfyUI](https://github.com/comfyanonymous/ComfyUI) server:
`art.py` sends ComfyUI's official FLUX.2 [klein] 4B template (4 steps, CFG 1) as an API workflow to `/prompt` and
fetches the image through `/history` and `/view`. The weights are the template's bf16 files from
`Comfy-Org/flux2-klein-4B` (fp8 does not run on the Mac GPU). After the model is loaded, a 512 texture with its
tiling margin takes 30–36 s; mflux takes 33 s on the same job including loading. A test stands in for ComfyUI with
a small HTTP server and checks the workflow it receives. Live run of `lava_skin` on Haiku through ComfyUI: accepted
on the first try, 4.3 min, $0.03, 11/11 checks ([trace](reports/20261219-210451-haiku-comfyui/lava_skin/trace.html)).

The `lava_skin` eval task asks for a lava look on the Fire LV1 tower. Its grader measures what can be measured
(new material in `Assets/Art/Generated`, texture imported by Unity, at least 512 px, contrast, warm colour,
seamless edges, hand/original material/other prefabs/stats unchanged); whether it looks like lava is QA's call.

I ran `lava_skin` four times on Haiku 5.5 (all roles). QA rejected the first three, and each rejection pointed
at something the tools could not do yet. I fixed that and ran it again.

| run | result | time | cost | what QA found, what I changed |
|---|---|---|---|---|
| 1 | rejected | 7.4 min | $0.08 | The planner asked for glowing cracks, and the tools could not turn emission on. An emission map now turns it on, and the planner is told what the art tools can do. |
| 2 | rejected | 11.2 min | $0.06 | QA saw a cross-shaped seam in the middle of the texture, which was really there. QA also could not check that the tower stats were untouched. Tiling now works differently and leaves no seam, and `show_changes` lists game-data changes since the task started. |
| 3 | rejected | 20.6 min | $0.11 | The artist drew the glow mask as a separate image that did not match the cracks. New tool `make_emission_mask` builds the mask from the texture itself; unused texture slots can be cleared. |
| 4 | accepted on the first try | 3.8 min | $0.03 | The artist needed four steps: `generate_image` → `make_emission_mask` → one `edit_game_data` → `preview_prefab`. |

QA agreed with the grader in all four runs. The grader itself got run 4 wrong at first: the tower's original
material dropped out of the data dump once nothing used it. I fixed the dump and re-graded the same commit: 11/11
checks passed (the `regraded` field in `results.json` says so). Traces:
[accepted run](reports/20261219-161602-haiku-art4/lava_skin/trace.html),
[first rejected run](reports/20261219-152916-haiku-art/lava_skin/trace.html).

### 3D models

The artist can now replace a tower's look with a generated 3D model. It draws a concept picture with FLUX.2
(one object, white background), then `generate_model` sends it to
[Hunyuan3D-2mini](https://huggingface.co/tencent/Hunyuan3D-2mini) (Tencent, turbo variant, 3.8 GB) through
ComfyUI's built-in Hunyuan3D nodes. On an M1 Max the sampling takes about 30 s; a call with a cold model takes
4 to 5 minutes. The generator only returns a dense shape (about 500k triangles), so
[tdagents/art3d.py](tdagents/art3d.py) does the rest in plain code: it whites out the paper and the soft ground
shadow before generation, keeps the main part, cuts the flat sheet a shadow leaves under the model, reduces it to
a triangle budget, stands it on the ground with height 1 and paints it by projecting the concept from the front.
The result is an OBJ and a PNG that Unity imports without packages. A new bridge op `add_model` puts the model
into the prefab where the old meshes stood, at their height; the old creature's renderers are hidden, its bones
and fire point stay. A live check on Unity (no agents) turned a copy of Ice LV1 into a stone-and-crystal tower of
5,986 triangles. Tests use a procedural shape instead of the model.

I chose a local open model on purpose: the paid services (Meshy, Tripo, Rodin) give the API only on paid plans
or a few free credits, and an eval that depends on them cannot be repeated by someone else.

### Router and review gate

[tdagents/router.py](tdagents/router.py) classifies a task (kind and difficulty) with one cheap Haiku call and
looks up the models for every role in a table: a price change goes to Haiku everywhere, a hard code task gets
Sonnet for planning, coding and QA. When QA rejects an attempt, the worker moves one tier up (Haiku → Sonnet →
Opus). Without an LLM (tests, CI) a keyword classifier does the same job. `--route` turns it on in evals.

The planner has a `blocking_question` field. When the task contradicts itself (make Ice cheaper than Base, keep
Base the cheapest), the run stops after planning, nothing in the project changes and the question goes to the user.
The `conflicting_prices` task checks exactly this.

### Balancer

Balance tasks name a play result, not numbers: "a good player wins with 5 to 15 lives left, a weaker player
loses". The planner hands such tasks to the balancer instead of the coder. It measures first, changes one lever per
step and plays again, and reports a table of its measurements. The bot has no randomness: on the untouched game
two runs gave the same kills, gold and lives. In a close game the result still moves by a few lives (most likely frame timing at 6x),
so the balancer aims for the middle of the band. `bot_skill` sets the
share of gold the bot spends on towers (1 = all, 22 towers in the untouched game; 0.5 = half, 11 towers).
In the untouched game both win without losing a life; with 0.35 (6 towers) the bot loses.

Live run on Haiku 5.5 (all roles): the planner handed the task to the balancer by itself. The balancer measured
both bots (20 lives each), then raised health and counts in the last waves over six steps. Accepted on the first
try, 14.3 min, $0.05, 8/8 checks: the good bot wins with 14 lives, the weaker one loses in wave 7
([trace](reports/20261219-222334-haiku-balance/balance_waves/trace.html)). Two things showed up in the trace. The
balancer measured 11 lives on its final data, while QA and the grader measured 14 on the same data. It also used
all its playtests and never measured the weaker bot on the final data; QA and the grader did. The balancer now
aims for the middle of the band and must measure every bot level on the final data.
82% of the run's input tokens came from the prompt cache.

### Level designer

The road the enemies walk is several things that must agree: the path points (`EnemyPath`), invisible no-build
zones, the terrain paint (cobblestone over the field ground), pebbles along the road edges and small decor on the
field. The agent describes a layout as the list of cells where the road turns on the 12x8 grid, and the
`set_level_path` tool rebuilds all of it in one Unity session
([AgentBridge.Level.cs](unity_bridge/Editor/AgentBridge.Level.cs)). The new paint is copied from a straight piece
of the old road at the same distance from its middle, so the new road gets the same stones and edges. Where the old
road was, the field ground comes back, copied from the cleanest field cell. The field corners have grass painted
into them, and the first version carried a strip of it onto the old road.

[tdagents/level.py](tdagents/level.py) checks a layout before anything changes: entry and exit stay on their rows,
every corner is a real turn, the road never crosses or runs right next to itself. A broken rule comes back to the
agent as a sentence and the project stays as it was. `show_level` prints the map as text and `level_preview`
renders the field from above with the walking line on it. The data dump checks that the paint follows the road by
reading the terrain layer at the centre of every cell.

Live run on Haiku 5.5 (all roles), task `longer_road`: the road in the field at least 50% longer, at least 6 turns,
at least 60 cells left for towers, the good bot still wins. The planner handed the task to the level designer by
itself. It laid out a spiral with 6 turns, looked at the top view and played a game. Accepted on the first try,
5.8 min, $0.03, 11/11 checks: road 170 instead of 100, 62 buildable cells, the bot won with all 20 lives
([trace](reports/20261219-231626-haiku-level/longer_road/trace.html)).

| top view the agent rendered | the same map in the game |
|---|---|
| ![](docs/level_longer_road_top.jpg) | ![](docs/level_longer_road_game.jpg) |

### Fine-tuned router model

The router asks Haiku what kind of task it got and waits 3-4 s for the answer. I fine-tuned a small open model,
Qwen3-1.7B, to answer the same question on the laptop: LoRA with MLX ([tdagents/finetune.py](tdagents/finetune.py)),
switched on with `TD_ROUTER=local`.

Data ([scripts/make_router_data.py](scripts/make_router_data.py)): Sonnet wrote requests for every kind and
difficulty pair in many voices (producer, player, QA, a short chat message, non-native English). The test requests
come from separate calls with other voices, so the test set is not made of near-copies of training examples. Opus
labelled every request without knowing which pair it was written for, and the small model learns to copy this
teacher. Opus agreed with the intended kind for 89% of the requests and with the intended difficulty for 75%; the
line between medium and hard is blurry for people too. 521 requests in all: 365 to train on, 40 to validate during
training, 116 to test ([data/router](data/router)). Writing and labelling them cost $1.37.

Training: LoRA rank 8 on the last 16 layers (5M of 1.7B parameters), 400 steps, 35 min on an M1 Max. Validation
loss fell from 3.9 to 0.07 within 50 steps and stayed between 0.06 and 0.14 after that. The adapter is 20 MB
([models/router-lora](models/router-lora)).

| method | test set | kind | difficulty | both | same models | median time | $ per 1000 tasks |
|---|---|---|---|---|---|---|---|
| keywords | held-out (116) | 43% | 61% | 27% | 51% | <1 ms | 0 |
| keywords | real eval tasks (16) | 81% | 69% | 62% | 69% | <1 ms | 0 |
| Qwen3-1.7B, not fine-tuned | held-out (116) | 57% | 66% | 42% | 60% | 395 ms | 0 |
| Qwen3-1.7B, not fine-tuned | real eval tasks (16) | 69% | 56% | 44% | 56% | 452 ms | 0 |
| Qwen3-1.7B + LoRA | held-out (116) | 88% | 83% | 75% | 81% | 468 ms | 0 |
| Qwen3-1.7B + LoRA | real eval tasks (16) | 81% | 62% | 50% | 62% | 496 ms | 0 |
| Haiku 5.5 (current) | held-out (116) | 85% | 76% | 67% | 75% | 3432 ms | 0.36 |
| Haiku 5.5 (current) | real eval tasks (16) | 94% | 69% | 62% | 69% | 3304 ms | 0.36 |

"Both" means kind and difficulty both match. "Same models" means the router's table would give every role the same
model, so the mistake would change nothing. Full numbers: [reports/router_finetune](reports/router_finetune/table.md).

On the 116 held-out requests the fine-tuned model agrees with the teacher more often than Haiku does, 75% against
67%, and the same model without fine-tuning gets 42%, so the gain comes from the fine-tuning. It answers in half a
second for free. On the 16 real eval tasks, which I labelled myself, it is weaker than Haiku: 50% against 62%. It
rates difficulty lower (a bug report with no hint where to look comes out as medium) and twice called a new wave
"content" instead of "data". Keywords also reach 62% there, but I wrote them while looking at these very tasks, so
that comparison is not fair. 16 tasks are too few to conclude much, and the teacher's labels differ from mine in
places. The router therefore still asks Haiku by default.

### Playground

`python -m tdagents.playground` serves a page at http://127.0.0.1:8790. Type a task or pick an eval task, choose a
model per role (or let the router choose) and press Run. Trace events show up as soon as an agent writes them: the
plan, tool calls with their results, screenshots, the QA verdict, the cost. Stop ends the run and puts the project
back where it was before the task; Undo reverts an accepted change. Past runs open from a list. With `--demo` the
same page runs scripted agents on the fake game, with no Claude and no Unity. It is standard-library Python and runs
one task at a time, because Unity allows one editor per project.

Live run from the page: `ice_cheaper` on Haiku, accepted on the first try in 83 s for $0.019, then Undo put the
price back.

![Playground](docs/playground.jpg)

### Task queue

[tdagents/taskqueue.py](tdagents/taskqueue.py) keeps jobs in one SQLite file. A worker claims a job with a single
`UPDATE ... RETURNING`, so two workers never get the same one. Every worker has its own APFS clone of the Unity
project (Unity allows one process per project), starts each job from the main copy's HEAD and pushes an accepted
result back as a `queue/job-<id>` branch. A running job holds a lease the worker renews; when a worker dies, the
job returns to the queue. Try 1 uses the first model of the job's chain (Haiku by default), a failed try moves to
the next one (Sonnet); infrastructure errors are retried after a backoff.

Live run on real Unity (19.12.2026): two tasks (`ice_cheaper`, `wave3_tanks`), two workers, chain Haiku → Sonnet.
Both workers took their jobs in the same second, each in its own copy with its own Unity. Haiku solved both on
the first try, so Sonnet was never needed:

| task | worker | time | cost | branch | eval grader on the branch |
|---|---|---|---|---|---|
| `ice_cheaper` | w1 | 62 s | $0.011 | `queue/job-1` | 3/3 |
| `wave3_tanks` | w2 | 128 s | $0.017 | `queue/job-2` | 4/4 |

The whole queue took 2.2 minutes. One after the other, the two jobs would have taken 62 + 128 s, or 3.2 minutes. Command output, traces and grades
are in [reports/queue_demo/](reports/queue_demo/status.txt).

The first live run found a bug the tests had missed: worker 2 did not start while worker 1 was waiting for Unity.
The Unity data dump, the project clone and git ran synchronously inside asyncio and blocked the event loop. They
now run in a thread (`asyncio.to_thread`), and a test checks that two workers' slow calls overlap. Fallback to
Sonnet and retries after a crash are covered by tests on the fake backend.

#### Events instead of polling

Every change of a job's state writes an event into the same file, in the same transaction as the change
(transactional outbox): `job.queued`, `job.claimed`, `job.retry`, `job.done`, `job.failed`, `job.lease_expired`.
So the event log cannot disagree with the jobs table. Code: [tdagents/events.py](tdagents/events.py).

- An idle worker sleeps until an event arrives and takes a new job within a fraction of a second (`test_idle_worker_wakes_on_the_event_not_on_a_timer` requires under 0.5 s
  with the safety re-check set to 30 s). The re-check only catches jobs another process wrote straight into the file.
- Webhooks (Slack, CI, a dashboard) get every event at least once and in order. Each subscriber's cursor is
  stored in the database and moves only after a 2xx answer, so after an outage or a restart delivery resumes where
  it stopped. Receivers drop duplicates by the `X-TD-Event-Id` header.
- `GET /events` on the queue server is a live Server-Sent Events stream for a browser or `curl`.

The queue server takes jobs with `POST /jobs`; `taskqueue add` sends to it when it runs and writes the file when not.

```bash
.venv/bin/python -m tdagents.taskqueue serve -n 2 --webhook ci=https://example.com/hook
.venv/bin/python -m tdagents.taskqueue add "Make the Ice LV1 tower cost 60"
curl -N http://127.0.0.1:8792/events
```

`scripts/queue_events_demo.sh` runs it without Claude or Unity (scripted agents on the fake game): three jobs
posted over HTTP, both workers took theirs in the same second, QA rejected one and it was retried on the next model
of the chain (model names are only labels in the demo), and the webhook answered 500 twice, then got all 11 events
in order. Output: [reports/queue_events_demo/](reports/queue_events_demo/server.log). The queue server has not
run on real Unity yet; its workers are the same ones as in the live run above.

### Memory

[tdagents/memory.py](tdagents/memory.py) stores finished tasks (request, plan, changed files, QA problems,
outcome) and 40-line chunks of the game's C# code in SQLite, embedded with
[bge-small-en-v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5) (ONNX, 133 MB, CPU). The vectors sit in a
[sqlite-vec](https://github.com/asg017/sqlite-vec) index (a `vec0` table in the same file, partitioned into tasks
and code) and a KNN query finds the nearest ones, with no server. Without the sqlite-vec package the same file is
scanned with numpy; a test checks that both give the same answer. Before planning, the planner gets the three most similar past tasks, failures included;
`search_memory` lets the planner and the coder search past tasks or code themselves. On nine eval tasks reworded
by hand, bge-small ranks the right task first 9/9 times; plain word hashing gets 6/9. Memory is off in evals by
default so earlier runs of the same tasks cannot leak into a model comparison.

## Why it is built this way

I wrote my own MCP server because the existing Unity MCP servers drive an open editor through a plugin. Evals
and CI need Unity in batchmode, starting from the same state every time. The image model runs locally so that
art tasks can be repeated with a fixed seed and do not depend on someone else's service. The Unity project
itself is not in this repository: it uses Asset Store packages whose license does not allow publishing them.

The game uses plain GameObjects: logic lives in MonoBehaviours and data in component fields in the scene and
prefabs. The bridge reads and edits those fields through `SerializedObject`. A project on Entities (ECS) would
need a reworked bridge. There, authoring components in subscenes hold the data, and it reaches the game only
after baking. `edit_game_data` would edit the authoring components, and `compile_and_read_game_data` would read
the baked entities through `EntityManager`, so QA checks the same data the game will start with. The coder would
write `IComponentData` and Burst-compiled `ISystem`s, which cannot use managed types, and its prompt would need
its own rules and an example system. The playtest bot and the hidden tests would read game state through
`EntityQuery`. The orchestrator, the queue, QA and the evals would stay the same.

## Running it

macOS on Apple Silicon, Python 3.11+, Unity 6 (tested with 6000.6.2f1), a Claude subscription or an API key,
and [mflux](https://github.com/filipstrand/mflux) or a local ComfyUI server (`TD_ART_BACKEND=comfyui`) for the artist.
3D models need ComfyUI with `hunyuan3d-dit-v2-mini-turbo.safetensors` (from `tencent/Hunyuan3D-2mini`) in
`models/checkpoints`.

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev,memory,3d]"
```

```bash
scripts/login.sh && scripts/setup_workspace.sh /path/to/UnityProject
```

```bash
.venv/bin/python -m tdagents.eval --model claude-sonnet-5-6 --label sonnet-5-6
```

```bash
.venv/bin/python -m tdagents.eval --route --tasks balance_waves,tower_upgrade
```

```bash
.venv/bin/python -m tdagents.taskqueue add --eval ice_cheaper,wave3_tanks && .venv/bin/python -m tdagents.taskqueue work -n 2
```

The playground (http://127.0.0.1:8790; `--demo` runs without Claude and Unity), and fine-tuning the router
(`pip install -e ".[finetune]"`, Apple Silicon):

```bash
.venv/bin/python -m tdagents.playground
```

```bash
.venv/bin/python scripts/make_router_data.py && .venv/bin/python -m tdagents.finetune train && .venv/bin/python -m tdagents.finetune eval --haiku
```

Tests run without Unity, models or network access, the same way they run in GitHub Actions and in the Docker image:

```bash
TD_BACKEND=fake .venv/bin/python -m pytest -q
```

## Limitations

- One game that I made myself; the prompts know its structure. Eight of the sixteen tasks are small.
- One full run per model (plus the re-runs of the two fixed tasks), so run-to-run variance is not measured.
- The bot plays one simple strategy (towers next to the path, in turn). Balance is measured against it and its
  weaker variant, not against real players.
- 3D models get one texture projected from the front, so the back repeats the front, and Hunyuan3D-2mini makes
  shape only. Round props look fine; a character would not. For seamless tiling the image model draws a slightly
  larger image and the margin is cross-faded into the opposite edge, so the pattern can look doubled in that strip.
- The level designer only changes the road inside the 12x8 field: entry and exit in the forest stay where they are,
  and the road is made of straight legs along cells. No branching roads.
- The fine-tuned router learned from synthetic requests labelled by Opus. On the real eval tasks it is still weaker
  than Haiku (see above), so it is off by default.
- The task queue and the agents' memory are not part of the eval: they were tested on their own (see above).
  Failures found along the way: [docs/postmortems.md](docs/postmortems.md).
