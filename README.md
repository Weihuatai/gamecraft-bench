# Replay-Guided Specialist Repair for AI-Generated Games

**CSC5051 · Track A2 · Group 112**

Huatai Wei and Zhengkang Hu

We compare four ways of turning a game brief into a playable Godot project. The central question is whether two specialists can improve a game when they must preserve its recorded player inputs.

| Workflow | Starting point | What the agent does |
|---|---|---|
| A · Direct build | Game brief | Builds a game and records input traces. |
| B · Plan then build | Same brief | Writes a plan before building and recording traces. |
| C · Replay-guided repair | Matching B game | Reviews the plan and replay frames, edits once, and checks the original traces. |
| D · Specialist repair | Matching A game | Edits separate copies for content and art (DA) and mechanics and visual feedback (MV), then merges compatible changes and selects a build. |

D compares the original against DA and MV against the merge. The two winners meet in the final. The selector sees anonymous replay pairs. Ties are broken at random. A separate judge scores the selected game. Failed candidates are excluded, and the bracket records each decision.

## Try it offline

This branch uses the base benchmark files from commit `649465f`. If you received the code-only ZIP, extract its contents over that checkout first.

Run from the repository root on Linux or macOS with Python 3.12, Bash and rsync. The dry run lists each job and its prerequisite. The tests use local stand-ins for the external services.

```bash
./scripts/run_abcd.sh -p strategy-skirmish --dry-run
./scripts/run_abcd.sh --full --dry-run
python3 -B -m unittest discover -s scripts/auto_research -v
```

The [task split](splits/a2_split_v1.json) contains 17 strategy and 7 shooter tasks. The full run schedules 24 tasks × 2 attempts × 4 workflows, for 192 final evaluations. The default pilot covers four tasks once.

## Set up a live run

Live runs consume paid model calls. Use an isolated machine or VM with no unrelated credentials. The build agents need Docker access and some launchers use the Codex full-access sandbox mode. Install Docker, Codex CLI, uv and Godot 4.6.2. Make sure the Docker daemon can mount the checkout. Set `GODOT_BIN` to the executable if Godot is outside your PATH.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python3 -m pip install 'openai>=1.55,<3'
codex login
export GAMECRAFT_BENCH_DOCKER_CONTEXT=default
export GAMECRAFT_BENCH_DOCKER_IMAGE=gamecraft-a2:local
docker --context "$GAMECRAFT_BENCH_DOCKER_CONTEXT" build \
  -f scripts/auto_research/Dockerfile.abc -t "$GAMECRAFT_BENCH_DOCKER_IMAGE" .
python3 scripts/fetch_assets.py
python3 scripts/fetch_oga_assets.py --license CC0
```

The default coding model is `gpt-6.1-terra` with high reasoning effort. Your Codex account needs access to this model. Use an OpenAI-compatible endpoint that serves both `qwen3.8-flash` (merge advice and selection) and `qwen4-max` (final scoring). Set the following shell variables in a local, ignored `.env` file. Replace the example values with your provider settings.

```bash
GAMECRAFT_BENCH_JUDGE=openai
GAMECRAFT_BENCH_JUDGE_MODEL=qwen4-max
GAMECRAFT_BENCH_JUDGE_OPENAI_BASE_URL='https://your-provider.example/v1'
GAMECRAFT_BENCH_JUDGE_OPENAI_API_KEY='your-key'
```

## Run the comparison

Start with one task and one worker. Keep the same Docker image and environment across a matched comparison.

```bash
./scripts/run_abcd.sh -p strategy-skirmish -j 1
```

To run all four methods on the full split, use the following command.

```bash
./scripts/run_abcd.sh --full -j 4
```

You can also run each workflow separately. Use the same task and repeat index for each pair. C requires B, and D requires A. The C and ABCD entry points enable screenshots during repair.

```bash
./scripts/run_group_a.sh -p strategy-skirmish --repeat 1
./scripts/run_group_b.sh -p strategy-skirmish --repeat 1
./scripts/run_group_c.sh -p strategy-skirmish --repeat 1
./scripts/run_group_d.sh -p strategy-skirmish --repeat 1
```

Use `--repeat 2` for the second attempt or `--repeat both` for both attempts. Add `--dry-run` to preview any of these commands. The scheduler validates completed jobs before reuse and preserves incomplete generations for inspection. Use a fresh checkout for a new study after changing a prompt or model.

## Inspect the outputs

The runner prints the mean score for each workflow and writes one row per evaluation to `jobs/compare24/abcd.csv`. Scores use a 100-point scale. Compare C with B and D with A for the same task and attempt. The combined token columns include the parent build once. These workflows use different amounts of computation.

| Path relative to `jobs/manual/<job>/` | Contents |
|---|---|
| `game/` | Godot project, with recorded inputs in `demo_outputs/` |
| `verify/replay-preview/` | Preview frames and replay manifest |
| `verifier/` | Final replay manifest and score breakdown |
| `work/rtv/tournament_bracket.json` | D's pairings, votes and selected builds |

The anonymous labels use seed `8 + match index`. Random tie draws are independent of this label shuffle. Inspect the recorded winner to audit a particular run. Generation and scoring can vary across runs.

## Implementation

- [Scheduler and validation](scripts/auto_research/abc_runner.py)
- [Direct generation](scripts/run_codex_gpt_6_2.sh) and [planning](scripts/auto_research/run_idea1_contract_plan.sh)
- [Replay-guided edit](scripts/auto_research/compare_c.py) and [screenshot renderer](scripts/auto_research/shot_renderer.py)
- [Specialist branches and merge](scripts/auto_research/run_idea8_pareto_pdr.sh) and [blind selection](gamecraft_bench/auto_research/idea8_pareto_pdr.py)
- [Replay verification](gamecraft_bench/verifier/evidence.py)

This project builds on [GameCraft-Bench](https://github.com/FreedomIntelligence/GameCraft-Bench) by Luo et al. See the [benchmark paper](https://arxiv.org/abs/2606.17861) and the [Apache 2.0 license](LICENSE). Downloaded game assets retain their individual licenses.
