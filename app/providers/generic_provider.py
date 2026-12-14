from __future__ import annotations

from app.providers.base import BaseProvider
from app.schemas.llm_response import LLMResponse


class GenericOpenAICompatibleProvider(BaseProvider):
    """Provider adapter for arbitrary OpenAI-compatible text APIs."""

    def __init__(self, client, provider_name: str | None = None) -> None:
        super().__init__(client)
        if provider_name is not None:
            self.name = provider_name
        if not self.name:
            raise ValueError("A provider name is required")

    def chat(
        self,
        messages: list[dict],
        model: str | None = None,
        **kwargs,
    ) -> LLMResponse:
        response = self.client.chat(messages=messages, model=model, **kwargs)

        if not isinstance(response, LLMResponse):
            raise TypeError("Client must return LLMResponse")

        response.provider = response.provider or self.name
        return response


class DeepSeekProvider(GenericOpenAICompatibleProvider):
    name = "deepseek"


class OpenAIProvider(GenericOpenAICompatibleProvider):
    name = "openai"


__all__ = ["GenericOpenAICompatibleProvider", "DeepSeekProvider", "OpenAIProvider"]
