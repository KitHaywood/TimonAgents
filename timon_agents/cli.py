from __future__ import annotations

import argparse
import json
from pathlib import Path

import yaml

from .kernel import AgentKernel
from .policy import PolicyBundle
from .state_store import StateStore


def build_kernel(policy_dir: Path) -> AgentKernel:
    policy = PolicyBundle.from_dir(policy_dir)
    store = StateStore(policy.workspace_root / "agent_lab.db")
    return AgentKernel(policy=policy, state_store=store)


def main() -> None:
    parser = argparse.ArgumentParser(description="Timon agent harness CLI")
    parser.add_argument("--policy-dir", default="policy")
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create-candidate")
    create.add_argument("baseline_id")
    create.add_argument("patch_file")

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

    if args.command == "request-data":
        with open(args.payload_file) as handle:
            payload = yaml.safe_load(handle) or {}
        record = kernel.request_new_data(payload)
        print(json.dumps(record.to_dict(), indent=2))
        return


if __name__ == "__main__":
    main()
