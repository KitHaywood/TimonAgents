from __future__ import annotations

from dataclasses import dataclass
import json
import os
from typing import Any, Protocol
from urllib import request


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


@dataclass(slots=True)
class OpenAICompatibleGateway:
    """Minimal OpenAI-compatible chat-completions gateway using the standard library."""

    api_key_env: str = "OPENAI_API_KEY"
    api_url: str = "https://api.openai.com/v1/chat/completions"
    timeout_seconds: int = 120

    def complete(self, *, model: str, messages: list[dict[str, str]], metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        api_key = os.environ.get(self.api_key_env)
        if not api_key:
            raise RuntimeError(f"Missing API key in environment variable {self.api_key_env}")

        payload = json.dumps(
            {
                "model": model,
                "messages": messages,
                "temperature": 0.2,
                "metadata": metadata or {},
                "response_format": {"type": "json_object"},
            }
        ).encode("utf-8")
        req = request.Request(
            self.api_url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        with request.urlopen(req, timeout=self.timeout_seconds) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        content = body["choices"][0]["message"]["content"]
        return {
            "provider": "openai-compatible",
            "model": model,
            "content": content,
            "raw": body,
        }
