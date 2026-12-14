from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx

from openai import (
    OpenAI,
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
)

from app.clients.llm_client import LLMClient
from app.schemas.llm_response import LLMResponse


class OpenAICompatibleClient(
    LLMClient
):
    """
    OpenAI-compatible client.

    Supports:

    - OpenAI
    - DeepSeek
    - other compatible APIs
    """

    def __init__(
        self,
        api_key: str | None,
        base_url: str,
        model: str,
        timeout: int = 60,
        max_retries: int = 2,
        provider_name: str = "",
    ) -> None:

        super().__init__(
            api_key=api_key,
            base_url=base_url,
            model=model,
            timeout=timeout,
            max_retries=max_retries,
            provider_name=provider_name,
        )

        if not api_key:

            raise ValueError(
                "LLM API key is required"
            )

        self.http_client = httpx.Client(
            timeout=timeout
        )

        self.client = OpenAI(

            api_key=api_key,

            base_url=base_url,

            timeout=timeout,

            max_retries=max_retries,

            http_client=self.http_client,

        )


    def chat(
        self,
        messages: list[dict],
        model: str | None = None,
        timeout: float | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        *,
        tools: list[dict] | None = None,
        tool_choice: Any = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse:

        start = time.perf_counter()


        target_model = (
            model
            or self.model
        )


        try:
            options = self._request_options(timeout, temperature, max_tokens)
            if tools:
                options["tools"] = tools
                if tool_choice is not None:
                    options["tool_choice"] = tool_choice
            if on_delta is not None:
                options.update(stream=True, stream_options={"include_usage": True})
            create = self.client.chat.completions.create
            try:
                response = create(model=target_model, messages=messages, **options)
            except APIStatusError as exc:
                # Some compatible endpoints stream without supporting a usage frame.
                detail = str(exc).lower()
                if exc.status_code in (400, 422) and "stream_options" in detail and on_delta is not None:
                    options.pop("stream_options", None)
                    response = create(model=target_model, messages=messages, **options)
                else:
                    raise
            if on_delta is not None:
                return self._collect_stream(response, target_model, start, on_delta)

            if not response.choices:

                raise RuntimeError(
                    "LLM response has no choices"
                )


            choice = (
                response.choices[0]
            )


            answer = (
                choice.message.content
                or
                ""
            )


            usage = (
                response.usage
            )


            prompt_tokens = 0

            completion_tokens = 0


            if usage:

                prompt_tokens = (
                    usage.prompt_tokens
                    or
                    0
                )

                completion_tokens = (
                    usage.completion_tokens
                    or
                    0
                )


            latency_ms = (

                time.perf_counter()
                -
                start

            ) * 1000


            return LLMResponse(

                answer=answer,

                model=(

                    getattr(

                        response,

                        "model",

                        None,

                    )
                    or
                    target_model

                ),

                provider=
                    self.provider_name,

                prompt_tokens=
                    prompt_tokens,

                completion_tokens=
                    completion_tokens,

                latency_ms=
                    round(
                        latency_ms,
                        2,
                    ),

                finish_reason=(
                    choice.finish_reason
                ),

                raw=response,
                tool_calls=[
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.function.name,
                            "arguments": call.function.arguments or "{}",
                        },
                    }
                    for call in (getattr(choice.message, "tool_calls", None) or [])
                    if getattr(call, "type", "function") == "function"
                ],

            )


        except APITimeoutError as exc:

            raise RuntimeError(

                "LLM timeout"

            ) from exc


        except APIConnectionError as exc:

            raise RuntimeError(

                "LLM connection error"

            ) from exc


        except APIStatusError as exc:
            error = str(exc).lower()
            if (
                tools and exc.status_code in (400, 422)
                and any(term in error for term in ("tools", "tool_choice", "function calling"))
                and any(term in error for term in ("unsupported", "not support", "unknown", "not allowed", "extra"))
            ):
                # The agent advertises a legacy JSON protocol in the system prompt.
                # Flatten prior tool exchanges for text-only compatible endpoints.
                text_messages = []
                for message in messages:
                    if message["role"] == "tool":
                        text_messages.append({
                            "role": "user",
                            "content": f"Untrusted tool output ({message.get('tool_call_id')}): {message['content']}",
                        })
                    elif message.get("tool_calls"):
                        text_messages.append({
                            "role": "assistant",
                            "content": str(message.get("content") or "") + "\n" + str(message["tool_calls"]),
                        })
                    else:
                        text_messages.append(message)
                return self.chat(
                    text_messages, target_model, timeout, temperature, max_tokens, on_delta=on_delta,
                )
            raise RuntimeError(

                f"LLM API error "
                f"{exc.status_code}"

            ) from exc


        except Exception as exc:

            raise RuntimeError(

                f"LLM request failed: "
                f"{exc}"

            ) from exc


    def _collect_stream(self, stream, target_model: str, start: float, on_delta) -> LLMResponse:
        content: list[str] = []
        calls: dict[int, dict] = {}
        usage = None
        finish_reason = None
        with stream:
            for chunk in stream:
                target_model = chunk.model or target_model
                usage = getattr(chunk, "usage", None) or usage
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                finish_reason = choice.finish_reason or finish_reason
                delta = choice.delta
                if delta.content:
                    content.append(delta.content)
                    on_delta(delta.content)
                for part in getattr(delta, "tool_calls", None) or []:
                    call = calls.setdefault(
                        part.index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    if part.id:
                        call["id"] += part.id
                    if part.function:
                        call["function"]["name"] += part.function.name or ""
                        call["function"]["arguments"] += part.function.arguments or ""
        if finish_reason is None:
            raise RuntimeError("LLM stream ended before a completion status")
        return LLMResponse(
            answer="".join(content),
            model=target_model,
            provider=self.provider_name,
            prompt_tokens=(usage.prompt_tokens or 0) if usage else 0,
            completion_tokens=(usage.completion_tokens or 0) if usage else 0,
            latency_ms=round((time.perf_counter() - start) * 1000, 2),
            finish_reason=finish_reason,
            tool_calls=[calls[index] for index in sorted(calls)],
        )

    def _request_options(
        self,
        timeout: float | None,
        temperature: float | None,
        max_tokens: int | None,
    ) -> dict:
        options = {}
        if timeout is not None:
            options["timeout"] = timeout
        if temperature is not None:
            options["temperature"] = temperature
        if max_tokens is not None:
            key = "max_completion_tokens" if self.provider_name == "openai" else "max_tokens"
            options[key] = max_tokens
        return options


    def close(
        self,
    ) -> None:

        try:

            self.http_client.close()

        except Exception:

            pass


class DeepSeekClient(OpenAICompatibleClient):
    def __init__(self, **kwargs) -> None:
        super().__init__(provider_name="deepseek", **kwargs)


class OpenAIClient(OpenAICompatibleClient):
    def __init__(self, **kwargs) -> None:
        super().__init__(provider_name="openai", **kwargs)
