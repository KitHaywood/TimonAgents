from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol


class LLMGateway(Protocol):
    def complete(self, *, model: str, messages: list[dict[str, str]], metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        ...


@dataclass(slots=True)
class StaticGateway:
    """Test double that returns a canned response."""

    content: str = "No-op response"

    def complete(self, *, model: str, messages: list[dict[str, str]], metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "provider": "static",
            "model": model,
            "content": self.content,
            "metadata": metadata or {},
        }


class LiteLLMGateway:
    """LiteLLM-backed gateway used in-process by the agent harness."""

    def __init__(self, **default_kwargs: Any):
        self.default_kwargs = default_kwargs

    def complete(self, *, model: str, messages: list[dict[str, str]], metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            import litellm
        except ImportError as exc:
            raise RuntimeError("LiteLLM is not installed; add it before using the production gateway") from exc

        response = litellm.completion(model=model, messages=messages, metadata=metadata, **self.default_kwargs)
        choice = response["choices"][0]["message"]["content"]
        usage = response.get("usage", {}) or {}
        prompt_tokens = int(usage.get("prompt_tokens", 0) or 0)
        completion_tokens = int(usage.get("completion_tokens", 0) or 0)
        total_tokens = int(usage.get("total_tokens", 0) or (prompt_tokens + completion_tokens))
        actual_cost_usd = None
        try:
            actual_cost_usd = float(
                litellm.completion_cost(completion_response=response, model=model)
            )
        except Exception:
            actual_cost_usd = None
        return {
            "provider": "litellm",
            "model": model,
            "content": choice,
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
            },
            "actual_cost_usd": None if actual_cost_usd is None else float(Decimal(str(actual_cost_usd))),
            "raw": response,
        }
