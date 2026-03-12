from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(slots=True)
class RayTuneConfig:
    enabled: bool = False
    num_samples: int = 10
    metric: str = "ann_return_pct"
    mode: str = "max"


def validate_ray_tune_available() -> None:
    try:
        import ray  # noqa: F401
        import ray.tune  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("Ray Tune is not installed in this environment") from exc


@dataclass(slots=True)
class TemporalConfig:
    enabled: bool = False
    task_queue: str = "timon-agent-lab"
    namespace: str = "default"


def validate_temporal_available() -> None:
    try:
        import temporalio  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("Temporal SDK is not installed in this environment") from exc


@dataclass(slots=True)
class WandbConfig:
    enabled: bool = False
    project: str = "timon-agent-lab"
    entity: str | None = "timon"


def track_wandb_run(config: WandbConfig, payload: dict[str, Any]) -> None:
    if not config.enabled:
        return
    try:
        import wandb
    except ImportError as exc:
        raise RuntimeError("Weights & Biases is not installed in this environment") from exc

    run = wandb.init(project=config.project, entity=config.entity, reinit=True)
    try:
        wandb.log(payload)
    finally:
        run.finish()
