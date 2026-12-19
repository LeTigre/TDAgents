# TDAgents

[![CI](https://github.com/LeTigre/TDAgents/actions/workflows/ci.yml/badge.svg)](https://github.com/LeTigre/TDAgents/actions/workflows/ci.yml)

A team of four AI agents that changes a Unity Tower Defence game from a plain-text task. The planner reads the
project and writes a plan with acceptance checks. The artist draws textures with a local FLUX.2 model and puts
them on the model. The coder edits C# and scene/prefab data. QA compiles the game, has a bot play a match and
looks at the screenshots. If QA rejects the work, the team gets the QA notes and tries again; after three failed
attempts the project is rolled back to where it was before the task.

Tasks can go into a queue that several teams work on at once, each in its own copy of the project; a failed try
on a cheap model is repeated on a stronger one. Before each task the planner looks up similar past tasks in the
team's memory and sees what worked and what QA complained about.

Ukrainian version with more detail: [README.md](README.md)

![Demo: a task from prompt to independent check](docs/demo.gif)

Full video (MP4): [docs/demo.mp4](docs/demo.mp4)

## Eval results

Eight tasks, same game baseline, one model for all roles. A separate grader checks every task without trusting
the agents: it reads the scene and prefab data, runs the bot, and adds hidden NUnit tests the agents never saw.

| model | solved | first try | QA = grader | QA false accepts | $ per task | median time | total time |
|---|---|---|---|---|---|---|---|
| Opus 5.5 | 8/8 | 8/8 | 100% | 0 | $0.358 | 2.4 min | 18.2 min |
| Sonnet 5.5 | 8/8 | 8/8 | 100% | 0 | $0.131 | 1.3 min | 10.6 min |
| Haiku 5.5 | 8/8 | 7/8 | 100% | 0 | $0.013 | 2.1 min | 16.7 min |

Reports with a full trace per task are in [reports/](reports/model_comparison.md) (open a run's `index.html`).
Cost is what the Claude Agent SDK reports at API prices.

This task set is easy: all three models solve all of it, so it separates them only on cost and time. A useful
comparison needs a few harder tasks, such as a click-to-upgrade LV1 → LV2 tower with price and UI, a bug report
with no hint about where the bug is, or a task with conflicting requirements.

## How it works

- Agents run on the Claude Agent SDK. Each role has its own system prompt, tool set and JSON schema for its
  answer, so the orchestrator gets the plan, the artist's and coder's reports and the QA verdict as data.
- Agents reach the outside world only through three MCP servers of this repo: `unity`
  ([tdagents/mcp_server.py](tdagents/mcp_server.py): game data, edits, prefab preview, playtest with a bot, Unity
  tests, git diff), `art` ([tdagents/art_server.py](tdagents/art_server.py): image generation) and `memory`
  ([tdagents/memory_server.py](tdagents/memory_server.py): semantic search). Tools a role does not have are removed
  with `disallowed_tools`, and a `PreToolUse` hook keeps file tools inside the working copy and away from
  `.unity`/`.prefab` text and the test harness.
- The orchestrator ([tdagents/orchestrator.py](tdagents/orchestrator.py)) is about 150 lines of plain Python:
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

## Running it

macOS on Apple Silicon, Python 3.11+, Unity 6 (tested with 6000.6.2f1), a Claude subscription or an API key,
and [mflux](https://github.com/filipstrand/mflux) or a local ComfyUI server (`TD_ART_BACKEND=comfyui`) for the artist.

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev,memory]"
```

```bash
scripts/login.sh && scripts/setup_workspace.sh /path/to/UnityProject
```

```bash
.venv/bin/python -m tdagents.eval --model claude-sonnet-5-5 --label sonnet-5-5
```

```bash
.venv/bin/python -m tdagents.taskqueue add --eval ice_cheaper,wave3_tanks && .venv/bin/python -m tdagents.taskqueue work -n 2
```

Tests run without Unity, models or network access, the same way they run in GitHub Actions and in the Docker image:

```bash
TD_BACKEND=fake .venv/bin/python -m pytest -q
```

## Limitations

- Small tasks on one game that I made myself; the prompts know its structure.
- One run per model, so run-to-run variance is not measured.
- The bot plays a simple strategy. It checks that the game does not break and new content shows up, not balance.
- The artist makes textures and materials, not 3D models. For seamless tiling the model draws a slightly larger
  image and the extra margin is cross-faded into the opposite edge, so the pattern can look doubled in that strip.
- The artist, the queue and the memory came after the three-model eval runs; the full eval has not been re-run
  with them yet. They were tested live on Haiku with single tasks (see above).
