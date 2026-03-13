# TimonAgents

`TimonAgents` is the research sandbox for agent-driven strategy exploration. Agents can write here. They must not write directly into `TimonSignalLab`, which is treated as production and promoted into only by human review.

## Operating model

- `TimonAgents` = sandboxed research, candidate manifests, AI loops, RFCs, promotion bundles
- `TimonSignalLab` = production execution repo, read-only from the agent point of view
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
- `TimonSignalLab` is an external dependency and production target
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
source /home/kit/TimonSignalLab/.venv/bin/activate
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

- `evaluate-candidate <candidate_id>`
  Re-runs backtest, stress, and baseline comparison for an existing candidate.

- `critic-review <candidate_id>`
  Produces a qualitative/robustness verdict for a candidate using current evaluation artifacts.

- `open-promotion <candidate_id>`
  Produces the final promotion bundle and policy verdict.

- `request-data <payload_file>`
  Opens a structured data RFC for manual review.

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

## Promotion into TimonSignalLab

Promotion is manual and human-gated.

Process:

1. Review the candidate bundle in `TimonAgents`
2. Review the approved patch
3. Manually apply the approved manifest diff in `TimonSignalLab`
4. Re-run production validation in `TimonSignalLab`
5. Commit and promote by normal human release process

The agent must not directly edit production manifests.

## Development notes

- Run tests with:

```bash
/home/kit/TimonSignalLab/.venv/bin/python -m pytest -q
```

- LiteLLM is used as an SDK, not a proxy
- W&B and Temporal are optional later integrations, not required for the current sandbox flow
- SQLite remains the canonical ledger even if richer external tracking is added later
