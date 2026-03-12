from __future__ import annotations

from dataclasses import dataclass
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
    """Optional LiteLLM-backed gateway. Imported lazily to keep the base harness light."""

    def __init__(self, **default_kwargs: Any):
        self.default_kwargs = default_kwargs

    def complete(self, *, model: str, messages: list[dict[str, str]], metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            import litellm
        except ImportError as exc:
            raise RuntimeError("LiteLLM is not installed; add it before using the production gateway") from exc

        response = litellm.completion(model=model, messages=messages, metadata=metadata, **self.default_kwargs)
        choice = response["choices"][0]["message"]["content"]
        return {
            "provider": "litellm",
            "model": model,
            "content": choice,
            "raw": response,
        }
