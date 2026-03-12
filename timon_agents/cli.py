from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path

import yaml

from .agent import ai_batch_run, ai_trial_run, load_dotenv
from .kernel import AgentKernel
from .policy import PolicyBundle
from .providers import LiteLLMGateway, StaticGateway
from .state_store import StateStore


def build_kernel(policy_dir: Path) -> AgentKernel:
    policy = PolicyBundle.from_dir(policy_dir)
    store = StateStore(policy.workspace_root / "agent_lab.db")
    return AgentKernel(policy=policy, state_store=store)


def main() -> None:
    load_dotenv(".env")
    parser = argparse.ArgumentParser(description="Timon agent harness CLI")
    parser.add_argument("--policy-dir", default="policy")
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

    evaluate = sub.add_parser("evaluate-candidate")
    evaluate.add_argument("candidate_id")
    evaluate.add_argument("--end", default="2099-12-31")

    critic = sub.add_parser("critic-review")
    critic.add_argument("candidate_id")

    promote = sub.add_parser("open-promotion")
    promote.add_argument("candidate_id")

    data_rfc = sub.add_parser("request-data")
    data_rfc.add_argument("payload_file")

    args = parser.parse_args()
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


if __name__ == "__main__":
    main()
