from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def configure_logging(log_file: str | None = None) -> logging.Logger:
    logger = logging.getLogger("timon_agents")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(stream_handler)

    if log_file:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(path)
        file_handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(file_handler)

    return logger


def log_event(logger: logging.Logger | None, event: str, **payload: Any) -> None:
    if logger is None:
        return
    logger.info(
        json.dumps(
            {
                "ts_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                "event": event,
                **payload,
            },
            sort_keys=True,
        )
    )
