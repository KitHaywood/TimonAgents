from __future__ import annotations

import copy
import io
import re
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

import yaml


WARNING_RE = re.compile(r"^\s*⚠\s+([^:]+):\s+(.*)$")


def deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


class SignalLabProject:
    """Thin adapter over the TimonSignalEngine repo."""

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.portfolios_dir = self.root / "portfolios"
        if str(self.root) not in sys.path:
            sys.path.insert(0, str(self.root))

    def manifest_path(self, manifest_id: str, portfolios_dir: Path | None = None) -> Path:
        root = portfolios_dir or self.portfolios_dir
        path = root / f"{manifest_id}.yaml"
        if not path.exists():
            raise FileNotFoundError(f"Manifest not found: {path}")
        return path

    def load_manifest_raw(self, manifest_id: str, portfolios_dir: Path | None = None) -> dict[str, Any]:
        path = self.manifest_path(manifest_id, portfolios_dir)
        with path.open() as handle:
            return yaml.safe_load(handle) or {}

    def load_portfolio(self, manifest_id: str, portfolios_dir: Path | None = None) -> Any:
        from portfolio import load_portfolio

        return load_portfolio(manifest_id, portfolios_dir=portfolios_dir)

    def build_candidate_manifest(self, baseline_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        base = self.load_manifest_raw(baseline_id)
        merged = deep_merge(base, patch)
        merged["status"] = "paper"
        return merged

    def write_candidate_manifest(self, candidate_id: str, manifest: dict[str, Any], out_dir: Path) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{candidate_id}.yaml"
        with path.open("w") as handle:
            yaml.safe_dump(manifest, handle, sort_keys=False)
        return path

    def run_manifest(self, manifest: dict[str, Any], end: str = "2099-12-31") -> dict[str, Any]:
        manifest_id = manifest["id"]
        with tempfile.TemporaryDirectory(prefix="timon_agents_manifest_") as tmpdir:
            out_dir = Path(tmpdir)
            self.write_candidate_manifest(manifest_id, manifest, out_dir)
            return self.run_portfolio(manifest_id, portfolios_dir=out_dir, end=end)

    def _capture_diagnostics(self, stdout_text: str, stderr_text: str) -> dict[str, Any]:
        warning_counts: dict[str, int] = {}
        suppressed_lines = 0
        for stream_text in (stdout_text, stderr_text):
            for line in stream_text.splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                suppressed_lines += 1
                match = WARNING_RE.match(stripped)
                if match:
                    ticker = match.group(1).strip()
                    warning_counts[ticker] = warning_counts.get(ticker, 0) + 1
        return {
            "warning_counts": warning_counts,
            "warning_total": sum(warning_counts.values()),
            "suppressed_output_lines": suppressed_lines,
        }

    def run_portfolio(self, manifest_id: str, portfolios_dir: Path | None = None, end: str = "2099-12-31") -> dict[str, Any]:
        from engine import PriceStore
        from portfolio import build_universe, run_portfolio
        from signals import load_price_data, precompute_indicators

        cfg = self.load_portfolio(manifest_id, portfolios_dir=portfolios_dir)
        universe = build_universe(cfg)
        tickers = universe.all_tickers_ever()
        stdout_buffer = io.StringIO()
        stderr_buffer = io.StringIO()
        with redirect_stdout(stdout_buffer), redirect_stderr(stderr_buffer):
            price_data = load_price_data(tickers, start_date=cfg.engine.start, end_date=end)
            indicator_data = precompute_indicators(price_data, verbose=False)
            store = PriceStore(price_data)
            result = run_portfolio(cfg, store, indicator_data, universe, end=end)
        result = dict(result)
        result["_agent_diagnostics"] = self._capture_diagnostics(stdout_buffer.getvalue(), stderr_buffer.getvalue())
        return result


def dataclass_to_dict(value: Any) -> Any:
    if is_dataclass(value):
        return asdict(value)
    return value
