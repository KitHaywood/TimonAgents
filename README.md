# TimonAgents

`TimonAgents` is the research sandbox for agent-driven strategy exploration. Agents can write here. They must not write directly into `TimonSignalEngine`, which is treated as production and promoted into only by human review.

## Capability roadmap

The mission is staged. We do not jump from manifest search to autonomous repo mutation.

### Phase 1: `FOX`

Manifest-grid-only worker.

- allowed to mutate manifest parameters inside policy bounds
- allowed to backtest, stress, compare, critique, and propose promotion bundles
- not allowed to edit research code
- not allowed to introduce new data
- not allowed to write to production

This is the current live phase. It has two modes:

- `FOX-BOOT`: finite bootstrap grid
- `FOX-CONTINUOUS`: novelty-seeking bounded sampler on daily snapshots

### Phase 2: `WOLF`

Strategy-aware research worker.

- learns from prior runs and existing research artifacts
- may edit bounded research-only code inside `TimonAgents`
- must pass invariant tests and open a review artifact for every code change
- still no production writes

### Phase 3: `PANTHER`

Data and feature scout.

- can propose new inputs and feature pipelines
- must go through structured data RFC review
- no automatic production data adoption

### Phase 4: `TIGER`

Multi-lane research pod.

- planner, tuner, critic, data scout, gatekeeper as coordinated roles
- deeper strategy understanding and code mutation in the sandbox
- still human-gated promotion into `TimonSignalEngine`

Danger increases with each phase. Authority only expands after the lower phase is reliable.

## Operating model

- `TimonAgents` = sandboxed research, candidate manifests, AI loops, RFCs, promotion bundles
- `TimonSignalEngine` = production execution repo, read-only from the agent point of view
- SQLite in `workspace/agent_lab.db` = canonical audit ledger
- AI operates only through bounded tool calls and policy constraints
- human review gates any promotion into production

## Repository layout

```text
TimonAgents/
├── policy/                         # Immutable research policy and promotion gates
├── patches/                        # Starter manifest patch files
├── timon_agents/                   # Python package: kernel, CLI, providers, analytics
├── tests/                          # Harness tests
├── workspace/
│   ├── agent_lab.db                # Canonical SQLite ledger
│   ├── candidates/                 # Generated candidate manifests
│   └── research/
│       ├── evaluations/            # Backtest, stress, comparison, critic artifacts
│       ├── promotion/              # Promotion bundles + memos
│       ├── ai_batch_runs/          # AI batch search outputs
│       ├── research_state.yaml     # Structured current state
│       └── research_summary.md     # Human-readable summary
├── .env.litellm.example            # LiteLLM SDK env template
└── docs_litellm.md                 # Short LiteLLM notes
```

## Boundary and safety

- Agents write only inside `workspace/`
- `TimonSignalEngine` is an external dependency and production target
- promotion is artifact-based, not direct mutation
- candidate changes are constrained to allowed manifest sections:
  - `description`
  - `generation`
  - `signal`
  - `allocator`
  - `risk`
  - `engine`
  - `regime`

Policy lives in:
- [constitution.yaml](/home/kit/TimonAgents/policy/constitution.yaml)
- [allowed_tools.yaml](/home/kit/TimonAgents/policy/allowed_tools.yaml)
- [data_allowlist.yaml](/home/kit/TimonAgents/policy/data_allowlist.yaml)
- [promotion_gates.yaml](/home/kit/TimonAgents/policy/promotion_gates.yaml)

## Environment setup

Use the existing SignalLab virtualenv:

```bash
cd /home/kit/TimonAgents
source /home/kit/TimonSignalEngine/.venv/bin/activate
```

Install the package and LiteLLM SDK:

```bash
pip install -e .
pip install litellm
```

Configure model access:

```bash
cp .env.litellm.example .env.litellm
```

Set at minimum:

```bash
OPENAI_API_KEY=...
TIMON_AGENT_MODEL=openai/gpt-4o-mini
```

Load the env when running AI commands:

```bash
set -a
source .env.litellm
set +a
```

Do not use the LiteLLM proxy server for this MVP. The harness uses LiteLLM in-process.

## CLI overview

All commands run through:

```bash
python -m timon_agents.cli <command> ...
```

Add `--log-file` to any CLI command to write structured JSON logs to disk as well as stdout.

Logging behavior:

- harness logs are JSON lines emitted by `TimonAgents`
- underlying `TimonSignalEngine` stdout/stderr is captured and summarized instead of streamed directly
- long-running commands emit progress events for each candidate and major step
- warning floods are condensed into `diagnostics` summaries with counts by ticker
- AI runs also log token usage and estimated/actual cost when the provider returns usage metadata

Available commands:

- `create-candidate <baseline_id> <patch_file>`
  Creates a paper candidate manifest under `workspace/candidates/`.

- `trial-run <baseline_id> <patch_file>`
  Creates a candidate, runs backtest, stress, comparison, and updates research state.

- `batch-trial <baseline_id> <patch_dir>`
  Runs all YAML patches in a directory and writes a ranked batch summary.

- `ai-trial-run <baseline_id> <seed_patch_file> [--provider litellm|static] [--model ...]`
  Uses the model once to propose one bounded patch near the seed region, then evaluates it.

- `ai-batch-run <baseline_id> <seed_patch_file> [--iterations N] [--provider litellm|static] [--model ...]`
  Repeats the AI loop multiple times around a seed region and writes a batch result file.

- `grid-run-once <plan_file>`
  Runs one deterministic bootstrap manifest-grid sweep. Evaluates all grid combinations from the lattice. Local CPU only, no budget cap.

- `grid-run-loop <plan_file> [--sleep-seconds N] [--max-cycles N]`
  Repeats the deterministic bootstrap sweep loop. This is mostly for controlled reruns, not true continuous discovery.

- `fox-run-once <plan_file> [--provider litellm|static] [--model ...]`
  Runs one true continuous `FOX` cycle: one novel bounded manifest candidate on the current daily snapshot, budget permitting.

- `fox-run-loop <plan_file> [--sleep-seconds N] [--max-cycles N] [--provider litellm|static] [--model ...]`
  Runs the true continuous `FOX` worker in the background.

- `evaluate-candidate <candidate_id>`
  Re-runs backtest, stress, and baseline comparison for an existing candidate.

- `critic-review <candidate_id>`
  Produces a qualitative/robustness verdict for a candidate using current evaluation artifacts.

- `open-promotion <candidate_id>`
  Produces the final promotion bundle and policy verdict.

- `request-data <payload_file>`
  Opens a structured data RFC for manual review.

- `taxus-tool-session --role FOX|WOLF|PANTHER|TIGER --objective "..." [--taxus-root ...] [--agent-run-root ...]`
  Starts a deterministic Taxus-facing tool session from TimonAgents. TimonAgents writes the
  task envelope, tool-call transcript, operation audit log, and closeout under
  `--agent-run-root`; Taxus is called as the research tool provider and writes
  validated research evidence through its own APIs.

- `taxus-agent-session --role FOX|WOLF|PANTHER|TIGER --objective "..." [--provider openai|static] [--model ...]`
  Runs the TimonAgents-owned model/tool loop against Taxus tools. Use `--provider
  static` for smoke tests and `--provider openai` for a live OpenAI API-backed
  session. Operational state stays under `--agent-run-root`; Taxus remains the
  research harness and tool provider. The OpenAI key is read from `OPEN_AI_API_KEY`
  or `OPENAI_API_KEY`; the default model is `gpt-4o-mini`.

  First live proof should be bounded: ask FOX or WOLF to call
  `read_related_research_context`, `list_available_configs`, and
  `get_experiment_manifest`, and explicitly tell it not to run sweeps or write
  configs until the provider loop is verified.

## Standard workflows

### 1. Manual patch workflow

Use a starter patch from `patches/`:

```bash
python -m timon_agents.cli trial-run gen32 patches/risk_tighter_stop.yaml
```

Typical output:

- candidate manifest created in `workspace/candidates/...`
- backtest metrics JSON
- stress suite JSON
- baseline comparison JSON
- updated `research_state.yaml`

### 2. Manual patch batch

Run all starter patches:

```bash
python -m timon_agents.cli batch-trial gen32 patches
```

Outputs:

- `workspace/research/batch_trials/gen32_batch_summary.json`
- `workspace/research/batch_trials/gen32_batch_summary.csv`

### 3. AI-assisted single candidate

```bash
set -a
source .env.litellm
set +a
python -m timon_agents.cli ai-trial-run gen32 patches/risk_tighter_stop.yaml --provider litellm --model "${TIMON_AGENT_MODEL:-openai/gpt-4o-mini}"
```

This does:

1. Reads the baseline manifest
2. Uses the model to propose one bounded JSON patch
3. Creates a paper candidate
4. Runs backtest
5. Runs stress suite
6. Compares candidate to baseline
7. Updates research state

### 4. AI-assisted bounded search

```bash
set -a
source .env.litellm
set +a
python -m timon_agents.cli ai-batch-run gen32 patches/risk_tighter_stop.yaml --provider litellm --iterations 3 --model "${TIMON_AGENT_MODEL:-openai/gpt-4o-mini}"
```

Output:

- `workspace/research/ai_batch_runs/gen32_ai_batch.json`

### 5. FOX bootstrap sweep

The coarse finite seed sweep is now `FOX-BOOT`.

Plan file:
- [phase1_fox_boot.yaml](/home/kit/TimonAgents/plans/phase1_fox_boot.yaml)

Run one cycle:

```bash
python -m timon_agents.cli --log-file workspace/research/fox_boot.log grid-run-once plans/phase1_fox_boot.yaml
```

This plan is finite and exhaustible. It is not the true continuous runner.

### 6. FOX continuous runner

The real always-on Phase 1 worker is `FOX-CONTINUOUS`.

Plan file:
- [phase1_fox_continuous.yaml](/home/kit/TimonAgents/plans/phase1_fox_continuous.yaml)

What it does:

1. works on a single daily snapshot id, for example `prices_2026-03-13_close`
2. asks the model for one bounded manifest patch
3. rejects duplicate patch hashes already seen on that same snapshot
4. evaluates exactly one novel candidate
5. debits the estimated GBP cost from the daily LLM budget
6. stops when budget is exhausted and idles until the next run window

Run one cycle:

```bash
set -a
source .env.litellm
set +a
python -m timon_agents.cli --log-file workspace/research/fox_runner.log fox-run-once plans/phase1_fox_continuous.yaml --provider litellm --model "${TIMON_AGENT_MODEL:-openai/gpt-4o-mini}"
```

Run continuously in the background:

```bash
nohup /home/kit/TimonSignalEngine/.venv/bin/python -m timon_agents.cli fox-run-loop plans/phase1_fox_continuous.yaml --sleep-seconds 1800 --provider litellm --model "${TIMON_AGENT_MODEL:-openai/gpt-4o-mini}" > workspace/research/fox_runner.log 2>&1 &
```

Recommended background form with structured log file:

```bash
nohup /home/kit/TimonSignalEngine/.venv/bin/python -m timon_agents.cli --log-file workspace/research/fox_runner.log fox-run-loop plans/phase1_fox_continuous.yaml --sleep-seconds 1800 --provider litellm --model "${TIMON_AGENT_MODEL:-openai/gpt-4o-mini}" > workspace/research/fox_runner.stdout 2>&1 &
```

This will:

1. read the continuous `FOX` plan
2. create exactly one novel candidate per cycle
3. tag it with a `data_snapshot_id`
4. backtest it
5. run the stress suite
6. compare to baseline
7. stop spending once the daily GBP budget is exhausted

Results are written under:

- `workspace/research/grid_runs/`
- `workspace/research/fox_runner.log`
- `workspace/agent_lab.db`

### Cost model

The system uses a two-tier cost model:

**Local CPU work (free, uncapped):**

- `grid-run-once`, `grid-run-loop`, `batch-trial`, `evaluate-candidate`, `critic-review`, `open-promotion`
- These run backtests, stress suites, and comparisons using local compute only
- No artificial daily cap — run as many as you want, as quickly as possible

**External LLM calls (budgeted):**

- `fox-run-once`, `fox-run-loop`, `ai-trial-run`, `ai-batch-run`
- These call an external model (e.g. `openai/gpt-4o-mini`) which costs real money
- Subject to explicit daily GBP budget accounting

Current LLM budget policy:

```yaml
budget:
  max_daily_llm_gbp: 3.0
```

Current runner estimate:

```yaml
runner:
  estimated_llm_call_gbp: 0.06
```

Meaning:

- roughly 50 model calls/day max at the current estimate
- each successful cycle consumes one estimated call cost
- once the remaining budget is below the next estimated call cost, the worker idles

When LiteLLM returns usage metadata, the runner records:

- `prompt_tokens`
- `completion_tokens`
- `total_tokens`
- `actual_cost_usd`
- `actual_cost_gbp` using the configured FX rate

Budget reconciliation rule:

- prefer actual cost when available
- fall back to estimated cost when actual usage/cost is missing

This is estimated cost, not post-hoc reconciled provider billing. That is acceptable for Phase 1.

### Data creep policy

`FOX-CONTINUOUS` does not run on a permanently static dataset and it does not evaluate against a continuously drifting intraday stream.

It uses a daily snapshot model:

- one daily research snapshot id per day
- all runs on a given day share the same `data_snapshot_id`
- for example: `prices_2026-03-13_close`
- the same patch on the same snapshot is treated as duplicate knowledge
- the same patch on a later snapshot is allowed as a fresh evaluation

This is the current answer to data creep:

- fair within-day comparisons
- fresh day-on-day learning
- explicit snapshot provenance

### Workspace growth and cleanup

Phase 1 cleanup policy is conservative: archive by review status later, do not auto-delete now.

What will grow quickly:

- `workspace/candidates/`
- `workspace/research/evaluations/`
- `workspace/research/grid_runs/`
- `workspace/research/ai_batch_runs/`

How to keep it organized in Phase 1:

- treat SQLite as the source of truth, not the directory listing
- keep only human-approved promotion bundles as long-term artifacts
- treat losing candidates as disposable research artifacts
- avoid moving candidate folders until an archive layer exists, because their manifest paths are referenced in the ledger

Planned cleanup strategy for the next increment:

1. add candidate archival status in SQLite
2. move stale rejected candidates to `workspace/archive/`
3. retain only promoted/shadow candidates and recent batch results in the hot workspace
4. periodically rebuild compact summaries from SQLite instead of relying on raw file sprawl

## Evaluation artifacts

For each candidate, the harness can write:

- `backtest_metrics.json`
- `stress_suite.json`
- `baseline_comparison.json`
- `critic_review.json`
- `promotion_bundle.json`

These are stored under:

```text
workspace/research/evaluations/<candidate_id>/
workspace/research/promotion/<candidate_id>/
```

## Decision layers

There are two separate decisions:

### `critic-review`

This is the research/robustness verdict.

It answers:
- did the candidate improve baseline on key metrics?
- did it pass walk-forward?
- is it locally stable under small parameter changes?
- is it not just a near-duplicate of the baseline?

Possible outcomes:
- `promote_candidate`
- `hold_for_review`

### `open-promotion`

This is the final policy decision.

It evaluates the explicit promotion gates and writes:
- final `decision`
- `rejection_reasons`
- full gate report

If `critic-review` and `open-promotion` ever disagree, check the hard gate fields in the promotion bundle. The final bundle is authoritative.

## Current approved sandbox promotion candidate

Current winner:
- `gen32_cand_3d81bb0e`

Approved patch:

```yaml
risk:
  stop: -0.028
  trail: -0.022
```

Promotion artifact:
- [promotion_bundle.json](/home/kit/TimonAgents/workspace/research/promotion/gen32_cand_3d81bb0e/promotion_bundle.json)

Human-readable memo:
- [PROMOTION_MEMO.md](/home/kit/TimonAgents/workspace/research/promotion/gen32_cand_3d81bb0e/PROMOTION_MEMO.md)

To regenerate the bundle:

```bash
python -m timon_agents.cli critic-review gen32_cand_3d81bb0e
python -m timon_agents.cli open-promotion gen32_cand_3d81bb0e
```

## Promotion into TimonSignalEngine

Promotion is manual and human-gated.

Process:

1. Review the candidate bundle in `TimonAgents`
2. Review the approved patch
3. Manually apply the approved manifest diff in `TimonSignalEngine`
4. Re-run production validation in `TimonSignalEngine`
5. Commit and promote by normal human release process

The agent must not directly edit production manifests.

## Development notes

- Run tests with:

```bash
/home/kit/TimonSignalEngine/.venv/bin/python -m pytest -q
```

- LiteLLM is used as an SDK, not a proxy
- W&B and Temporal are optional later integrations, not required for the current sandbox flow
- SQLite remains the canonical ledger even if richer external tracking is added later
