# Timon Agent Harness

This repository is the governed control plane for agentic TimonSignalLab research workers. It is intentionally separate from `/home/kit/TimonSignalLab` so workers can curate candidates, state, and RFC artifacts without direct write access to live manifests or production outputs.

## Design choices

- Immutable policy lives in `policy/`.
- Worker memory is structured first: SQLite ledger plus `workspace/research/research_state.yaml`.
- The deterministic tool kernel exposes a narrow surface:
  - `create_candidate`
  - `run_backtest`
  - `run_stress_suite`
  - `compare_to_baseline`
  - `record_result`
  - `request_new_data`
  - `open_promotion_pr`
- LLM access is abstracted behind a gateway interface. `LiteLLMGateway` is the intended production path, but the base harness does not hard-depend on LiteLLM.
- The recommended local setup uses LiteLLM as an in-process SDK, not the proxy server.
- Temporal, Ray Tune, and W&B are modeled as optional integrations so the harness remains testable without forcing those packages into the base environment.

## How it fits TimonSignalLab

- Safe mutation surface: portfolio YAML semantics already live in `TimonSignalLab/portfolio.py`.
- Execution substrate: candidate backtests call the existing TimonSignalLab portfolio loader, universe builder, and `run_portfolio`.
- Production boundary: live manifests and report outputs are treated as immutable from this harness. Promotion creates a bundle for human review instead of mutating `TimonSignalLab` directly.

## Key files

- `policy/constitution.yaml`: hard boundaries, budget, mutation permissions, and approval rules.
- `policy/promotion_gates.yaml`: objective thresholds for promotion bundles.
- `patches/`: starter YAML patch files for manual candidate creation.
- `timon_agents/kernel.py`: deterministic agent tool surface.
- `timon_agents/state_store.py`: SQLite ledger and append-only journal.
- `workspace/`: candidate manifests, RFCs, research state, and promotion bundles.

## Repository boundary

- Today: `TimonSignalLab` is treated as an external read-only dependency.
- Agent writes stay inside `TimonAgents/workspace`.
- The path contract is centralized in `policy/constitution.yaml`, so moving research into this repo later should be mostly a root-path migration, not a tool redesign.

## Assumptions

- `TimonSignalLab` remains the execution repo at `/home/kit/TimonSignalLab`.
- Workers mutate manifests and RFC artifacts first. Repo-wide code mutation is deferred until you choose a bounded code-edit phase.
- W&B is the experiment dashboard, not the sole source of truth. The SQLite ledger and YAML state stay canonical.

## Open decisions

- Temporal deployment target and namespace.
- W&B project/entity naming and whether self-hosted tracking is also required.
- When phase 2 starts, which research code paths may be edited automatically inside `TimonSignalLab`.
