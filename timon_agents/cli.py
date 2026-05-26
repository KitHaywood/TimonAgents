from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

from .agent import ai_batch_run, ai_trial_run, load_dotenv
from .continuous_runner import run_continuous_cycle, run_continuous_loop
from .grid_runner import run_grid_loop, run_grid_once
from .kernel import AgentKernel
from .logging_utils import configure_logging
from .policy import PolicyBundle
from .providers import LiteLLMGateway, StaticGateway
from .state_store import StateStore
from .session_reader import list_sessions, show_session
from .taxus_orchestrator import (
    OpenAITaxusToolGateway,
    StaticTaxusToolGateway,
    TaxusAgentTurn,
    TaxusSessionRequest,
    TaxusToolCall,
    run_taxus_agent_session,
    run_taxus_tool_session,
)


def build_kernel(policy_dir: Path) -> AgentKernel:
    policy = PolicyBundle.from_dir(policy_dir)
    store = StateStore(policy.workspace_root / "agent_lab.db")
    return AgentKernel(policy=policy, state_store=store)


def main() -> None:
    load_dotenv(".env")
    parser = argparse.ArgumentParser(description="Timon agent harness CLI")
    parser.add_argument("--policy-dir", default="policy")
    parser.add_argument("--log-file", default=None)
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create-candidate")
    create.add_argument("baseline_id")
    create.add_argument("patch_file")

    trial = sub.add_parser("trial-run")
    trial.add_argument("baseline_id")
    trial.add_argument("patch_file")
    trial.add_argument("--end", default="2099-12-31")

    batch = sub.add_parser("batch-trial")
    batch.add_argument("baseline_id")
    batch.add_argument("patch_dir")
    batch.add_argument("--end", default="2099-12-31")

    ai_trial = sub.add_parser("ai-trial-run")
    ai_trial.add_argument("baseline_id")
    ai_trial.add_argument("seed_patch_file")
    ai_trial.add_argument("--model", default=os.environ.get("TIMON_AGENT_MODEL", "openai/gpt-4o-mini"))
    ai_trial.add_argument("--provider", choices=["litellm", "static"], default="litellm")

    ai_batch = sub.add_parser("ai-batch-run")
    ai_batch.add_argument("baseline_id")
    ai_batch.add_argument("seed_patch_file")
    ai_batch.add_argument("--iterations", type=int, default=3)
    ai_batch.add_argument("--model", default=os.environ.get("TIMON_AGENT_MODEL", "openai/gpt-4o-mini"))
    ai_batch.add_argument("--provider", choices=["litellm", "static"], default="litellm")

    grid_once = sub.add_parser("grid-run-once")
    grid_once.add_argument("plan_file")

    grid_loop = sub.add_parser("grid-run-loop")
    grid_loop.add_argument("plan_file")
    grid_loop.add_argument("--sleep-seconds", type=int, default=1800)
    grid_loop.add_argument("--max-cycles", type=int, default=0)

    fox_once = sub.add_parser("fox-run-once")
    fox_once.add_argument("plan_file")
    fox_once.add_argument("--model", default=os.environ.get("TIMON_AGENT_MODEL", "openai/gpt-4o-mini"))
    fox_once.add_argument("--provider", choices=["litellm", "static"], default="litellm")

    fox_loop = sub.add_parser("fox-run-loop")
    fox_loop.add_argument("plan_file")
    fox_loop.add_argument("--sleep-seconds", type=int, default=1800)
    fox_loop.add_argument("--max-cycles", type=int, default=0)
    fox_loop.add_argument("--model", default=os.environ.get("TIMON_AGENT_MODEL", "openai/gpt-4o-mini"))
    fox_loop.add_argument("--provider", choices=["litellm", "static"], default="litellm")

    budget = sub.add_parser("budget-status")
    budget.add_argument("--date", default=None, help="UTC date in YYYY-MM-DD format. Defaults to today.")
    budget.add_argument("--limit", type=int, default=5, help="How many recent llm.call journal events to show.")

    evaluate = sub.add_parser("evaluate-candidate")
    evaluate.add_argument("candidate_id")
    evaluate.add_argument("--end", default="2099-12-31")

    critic = sub.add_parser("critic-review")
    critic.add_argument("candidate_id")

    promote = sub.add_parser("open-promotion")
    promote.add_argument("candidate_id")

    data_rfc = sub.add_parser("request-data")
    data_rfc.add_argument("payload_file")

    taxus_session = sub.add_parser("taxus-tool-session")
    taxus_session.add_argument("--role", choices=["FOX", "WOLF", "PANTHER", "TIGER"], required=True)
    taxus_session.add_argument("--objective", required=True)
    taxus_session.add_argument("--repo-root", default="/home/kit/TimonResearchLab")
    taxus_session.add_argument("--taxus-root", default="/home/kit/TimonResearchLab/Taxus")
    taxus_session.add_argument("--agent-run-root", default="/home/kit/TimonAgents/runs")
    taxus_session.add_argument("--task-id", default=None)
    taxus_session.add_argument("--author", default="timon_agents")
    taxus_session.add_argument(
        "--tool-call-file",
        default=None,
        help="Optional YAML/JSON list of {name, arguments} Taxus tool calls to dispatch after manifest creation.",
    )

    taxus_agent = sub.add_parser("taxus-agent-session")
    taxus_agent.add_argument("--role", choices=["FOX", "WOLF", "PANTHER", "TIGER"], required=True)
    taxus_agent.add_argument("--objective", required=True)
    taxus_agent.add_argument("--repo-root", default="/home/kit/TimonResearchLab")
    taxus_agent.add_argument("--taxus-root", default="/home/kit/TimonResearchLab/Taxus")
    taxus_agent.add_argument("--agent-run-root", default="/home/kit/TimonAgents/runs")
    taxus_agent.add_argument("--task-id", default=None)
    taxus_agent.add_argument("--author", default="timon_agents")
    taxus_agent.add_argument("--model", default=os.environ.get("TIMON_TAXUS_AGENT_MODEL", "gpt-4o-mini"))
    taxus_agent.add_argument("--provider", choices=["openai", "static"], default="openai")
    taxus_agent.add_argument("--max-turns", type=int, default=12)

    sessions_list = sub.add_parser("taxus-sessions-list")
    sessions_list.add_argument("--agent-run-root", default="/home/kit/TimonAgents/runs")
    sessions_list.add_argument("--role", default=None, help="Filter by role (FOX, WOLF, …)")
    sessions_list.add_argument("--status", default=None, help="Filter by status (completed, budget_exhausted, failed)")
    sessions_list.add_argument("--limit", type=int, default=20)

    sessions_show = sub.add_parser("taxus-sessions-show")
    sessions_show.add_argument("session_id")
    sessions_show.add_argument("--agent-run-root", default="/home/kit/TimonAgents/runs")

    args = parser.parse_args()

    if args.command == "taxus-sessions-list":
        results = list_sessions(
            Path(args.agent_run_root),
            role=args.role,
            status=args.status,
            limit=args.limit,
        )
        print(json.dumps(results, indent=2))
        return

    if args.command == "taxus-sessions-show":
        result = show_session(Path(args.agent_run_root), args.session_id)
        if result is None:
            raise SystemExit(f"session not found: {args.session_id}")
        print(json.dumps(result, indent=2, default=str))
        return

    logger = configure_logging(args.log_file)
    kernel = build_kernel(Path(args.policy_dir))

    if args.command == "create-candidate":
        with open(args.patch_file) as handle:
            patch = yaml.safe_load(handle) or {}
        record = kernel.create_candidate(args.baseline_id, patch)
        print(json.dumps(record.to_dict(), indent=2))
        return

    if args.command == "trial-run":
        with open(args.patch_file) as handle:
            patch = yaml.safe_load(handle) or {}
        candidate = kernel.create_candidate(args.baseline_id, patch)
        backtest = kernel.run_backtest(candidate.candidate_id, end=args.end)
        stress = kernel.run_stress_suite(candidate.candidate_id)
        comparison = kernel.compare_to_baseline(candidate.candidate_id)
        state = kernel.record_result(
            candidate.candidate_id,
            thesis={
                "statement": f"Trial run for {candidate.candidate_id} from baseline {args.baseline_id}",
                "confidence": 0.5,
                "evidence_runs": [backtest.evaluation_id, stress.evaluation_id, comparison.evaluation_id],
            },
            next_actions=[
                {"type": "review_results", "candidate_id": candidate.candidate_id},
                {"type": "promotion_gate_check", "candidate_id": candidate.candidate_id},
            ],
        )
        print(
            json.dumps(
                {
                    "candidate": candidate.to_dict(),
                    "backtest": backtest.to_dict(),
                    "stress": stress.to_dict(),
                    "comparison": comparison.to_dict(),
                    "research_state": state.to_dict(),
                },
                indent=2,
            )
        )
        return

    if args.command == "batch-trial":
        patch_dir = Path(args.patch_dir)
        patch_files = sorted(patch_dir.glob("*.yaml"))
        if not patch_files:
            raise SystemExit(f"No patch files found in {patch_dir}")

        summaries = []
        for patch_file in patch_files:
            with patch_file.open() as handle:
                patch = yaml.safe_load(handle) or {}
            candidate = kernel.create_candidate(args.baseline_id, patch, metadata={"patch_file": str(patch_file)})
            backtest = kernel.run_backtest(candidate.candidate_id, end=args.end)
            stress = kernel.run_stress_suite(candidate.candidate_id)
            comparison = kernel.compare_to_baseline(candidate.candidate_id)
            summaries.append(
                {
                    "patch_file": str(patch_file),
                    "candidate_id": candidate.candidate_id,
                    "ann_return_delta_pct": comparison.metrics.get("ann_return_delta_pct"),
                    "sharpe_delta": comparison.metrics.get("sharpe_delta"),
                    "calmar_delta": comparison.metrics.get("calmar_delta"),
                    "mdd_delta_pct": comparison.metrics.get("mdd_delta_pct"),
                    "stress_pass_rate": stress.metrics.get("stress_pass_rate"),
                    "artifact_path": comparison.artifact_path,
                }
            )

        # Higher ann/sharpe first, then risk improvements.
        summaries.sort(
            key=lambda row: (
                row["ann_return_delta_pct"],
                row["sharpe_delta"],
                row["calmar_delta"],
                row["mdd_delta_pct"],
            ),
            reverse=True,
        )
        out_dir = kernel.policy.workspace_root / "research" / "batch_trials"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_json = out_dir / f"{args.baseline_id}_batch_summary.json"
        out_csv = out_dir / f"{args.baseline_id}_batch_summary.csv"
        with out_json.open("w") as handle:
            json.dump(summaries, handle, indent=2)
        with out_csv.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(summaries[0].keys()))
            writer.writeheader()
            writer.writerows(summaries)
        print(json.dumps({"summary_json": str(out_json), "summary_csv": str(out_csv), "results": summaries}, indent=2))
        return

    if args.command == "ai-trial-run":
        if args.provider == "static":
            gateway = StaticGateway(
                content=json.dumps(
                    {
                        "patch": {"risk": {"stop": -0.0375, "trail": -0.0275}},
                        "rationale": "Refine the strongest batch winner with a midpoint between baseline and the tighter stop candidate.",
                    }
                )
            )
        else:
            gateway = LiteLLMGateway(temperature=0.2, response_format={"type": "json_object"})
        result = ai_trial_run(
            kernel=kernel,
            gateway=gateway,
            model=args.model,
            baseline_id=args.baseline_id,
            seed_patch_file=args.seed_patch_file,
        )
        print(json.dumps(result, indent=2))
        return

    if args.command == "ai-batch-run":
        if args.provider == "static":
            gateway = StaticGateway(
                content=json.dumps(
                    {
                        "patch": {"risk": {"stop": -0.034, "trail": -0.024}},
                        "rationale": "Refine the winning risk region conservatively.",
                    }
                )
            )
        else:
            gateway = LiteLLMGateway(temperature=0.2, response_format={"type": "json_object"})
        results = list(
            ai_batch_run(
                kernel=kernel,
                gateway=gateway,
                model=args.model,
                baseline_id=args.baseline_id,
                seed_patch_file=args.seed_patch_file,
                iterations=args.iterations,
            )
        )
        out_dir = kernel.policy.workspace_root / "research" / "ai_batch_runs"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{args.baseline_id}_ai_batch.json"
        with out_path.open("w") as handle:
            json.dump(results, handle, indent=2)
        print(json.dumps({"results_path": str(out_path), "results": results}, indent=2))
        return

    if args.command == "grid-run-once":
        result = run_grid_once(kernel, args.plan_file, logger=logger)
        print(json.dumps(result, indent=2))
        return

    if args.command == "grid-run-loop":
        run_grid_loop(kernel, args.plan_file, sleep_seconds=args.sleep_seconds, max_cycles=args.max_cycles, logger=logger)
        return

    if args.command in {"fox-run-once", "fox-run-loop"}:
        if args.provider == "static":
            gateway = StaticGateway(
                content=json.dumps(
                    {
                        "patch": {"risk": {"stop": -0.029, "trail": -0.0225}},
                        "rationale": "Novel bounded refinement inside the approved FOX region.",
                    }
                )
            )
        else:
            gateway = LiteLLMGateway(temperature=0.2, response_format={"type": "json_object"})
        if args.command == "fox-run-once":
            result = run_continuous_cycle(kernel, gateway, args.model, args.plan_file, logger=logger)
            print(json.dumps(result, indent=2))
            return
        run_continuous_loop(
            kernel,
            gateway,
            args.model,
            args.plan_file,
            sleep_seconds=args.sleep_seconds,
            max_cycles=args.max_cycles,
            logger=logger,
        )
        return

    if args.command == "budget-status":
        date_prefix = args.date or datetime.now(timezone.utc).date().isoformat()
        actual_gbp = kernel.state_store.sum_journal_field("llm.call", date_prefix, "actual_cost_gbp")
        estimated_gbp = kernel.state_store.sum_journal_field("llm.call", date_prefix, "estimated_cost_gbp")
        total_tokens = kernel.state_store.sum_journal_field("llm.call", date_prefix, "total_tokens")
        call_count = kernel.state_store.count_journal_events("llm.call", date_prefix)
        recent_calls = kernel.state_store.list_journal_events("llm.call", date_prefix, limit=args.limit)
        daily_budget_gbp = float(kernel.policy.constitution["budget"].get("max_daily_llm_gbp", 3.0))
        spend_gbp = actual_gbp if actual_gbp > 0 else estimated_gbp
        print(
            json.dumps(
                {
                    "date_utc": date_prefix,
                    "daily_llm_budget_gbp": daily_budget_gbp,
                    "actual_spend_gbp": round(actual_gbp, 6),
                    "estimated_spend_gbp": round(estimated_gbp, 6),
                    "effective_spend_gbp": round(spend_gbp, 6),
                    "remaining_budget_gbp": round(max(daily_budget_gbp - spend_gbp, 0.0), 6),
                    "llm_call_count": call_count,
                    "total_tokens": int(total_tokens),
                    "recent_llm_calls": recent_calls,
                },
                indent=2,
            )
        )
        return

    if args.command == "evaluate-candidate":
        backtest = kernel.run_backtest(args.candidate_id, end=args.end)
        stress = kernel.run_stress_suite(args.candidate_id)
        comparison = kernel.compare_to_baseline(args.candidate_id)
        print(
            json.dumps(
                {
                    "backtest": backtest.to_dict(),
                    "stress": stress.to_dict(),
                    "comparison": comparison.to_dict(),
                },
                indent=2,
            )
        )
        return

    if args.command == "critic-review":
        critic = kernel.run_critic(args.candidate_id)
        print(json.dumps(critic.to_dict(), indent=2))
        return

    if args.command == "open-promotion":
        bundle = kernel.open_promotion_pr(args.candidate_id)
        print(json.dumps(bundle.to_dict(), indent=2))
        return

    if args.command == "request-data":
        with open(args.payload_file) as handle:
            payload = yaml.safe_load(handle) or {}
        record = kernel.request_new_data(payload)
        print(json.dumps(record.to_dict(), indent=2))
        return

    if args.command == "taxus-tool-session":
        tool_calls: list[TaxusToolCall] = []
        if args.tool_call_file:
            with open(args.tool_call_file, encoding="utf-8") as handle:
                raw_calls = yaml.safe_load(handle) or []
            if not isinstance(raw_calls, list):
                raise SystemExit("--tool-call-file must contain a list")
            for idx, raw in enumerate(raw_calls):
                if not isinstance(raw, dict):
                    raise SystemExit(f"tool call {idx} must be a mapping")
                name = str(raw.get("name") or "").strip()
                arguments = raw.get("arguments") or {}
                if not name or not isinstance(arguments, dict):
                    raise SystemExit(f"tool call {idx} requires name and mapping arguments")
                tool_calls.append(TaxusToolCall(name=name, arguments=arguments))

        result = run_taxus_tool_session(
            TaxusSessionRequest(
                role=args.role,
                objective=args.objective,
                repo_root=Path(args.repo_root),
                taxus_root=Path(args.taxus_root),
                agent_run_root=Path(args.agent_run_root),
                task_id=args.task_id or f"{args.role.lower()}_taxus_tool_session",
                author=args.author,
                tool_calls=tuple(tool_calls),
            )
        )
        print(json.dumps(result.as_dict(), indent=2))
        return

    if args.command == "taxus-agent-session":
        if args.provider == "static":
            gateway = StaticTaxusToolGateway((TaxusAgentTurn(final_response="Static Taxus agent session complete."),))
        else:
            gateway = OpenAITaxusToolGateway(temperature=0.2, max_tokens=1024)
        result = run_taxus_agent_session(
            TaxusSessionRequest(
                role=args.role,
                objective=args.objective,
                repo_root=Path(args.repo_root),
                taxus_root=Path(args.taxus_root),
                agent_run_root=Path(args.agent_run_root),
                task_id=args.task_id or f"{args.role.lower()}_taxus_agent_session",
                author=args.author,
            ),
            gateway=gateway,
            model=args.model,
            max_turns=args.max_turns,
            stdout=sys.stderr,
        )
        print(json.dumps(result.as_dict(), indent=2))
        return


if __name__ == "__main__":
    main()
