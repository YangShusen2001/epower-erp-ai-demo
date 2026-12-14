from __future__ import annotations

import time
from typing import Any, Literal, Protocol, runtime_checkable

import httpx
from pydantic import BaseModel, Field


class LLMError(Exception):
    """Base error raised by LLMProvider implementations."""


class LLMTimeoutError(LLMError):
    """Raised when an LLM request exceeds the configured timeout."""


class LLMProviderUnavailableError(LLMError):
    """Raised when an LLM provider is unconfigured or returns a non-recoverable error."""


class LLMMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    name: str | None = None
    tool_call_id: str | None = None
    tool_calls: list[LLMToolCall] | None = None


class LLMToolCall(BaseModel):
    id: str
    name: str
    arguments_json: str = "{}"


class LLMRequestOptions(BaseModel):
    temperature: float = 0.1
    max_tokens: int = 2048
    json_mode: bool = False
    tools: list[dict[str, Any]] | None = None


class LLMResponse(BaseModel):
    content: str = ""
    tool_calls: list[LLMToolCall] = Field(default_factory=list)
    provider: str
    model: str
    is_local: bool = False
    latency_ms: int = 0


@runtime_checkable
class LLMProvider(Protocol):
    """Pluggable LLM abstraction supporting DeepSeek / Gemini / OpenAI / local Ollama."""

    provider_name: str
    model_name: str
    is_local: bool

    def complete(
        self,
        messages: list[LLMMessage],
        *,
        options: LLMRequestOptions | None = None,
    ) -> LLMResponse: ...


def _infer_provider_label(base_url: str, *, is_local: bool) -> str:
    if is_local:
        return "ollama"
    lowered = base_url.lower()
    if "deepseek" in lowered:
        return "deepseek"
    if "generativelanguage.googleapis.com" in lowered or "gemini" in lowered:
        return "gemini"
    return "openai_compatible"


class OpenAICompatibleLLMProvider:
    """OpenAI-compatible chat completions client (DeepSeek / Gemini / OpenAI / Ollama)."""

    def __init__(
        self,
        *,
        base_url: str,
        model_name: str,
        api_key: str = "",
        timeout_seconds: float = 30.0,
        is_local: bool = False,
        provider_name: str | None = None,
        max_retries: int = 1,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model_name = model_name
        self.api_key = api_key
        self.timeout_seconds = max(1.0, timeout_seconds)
        self.is_local = is_local
        self.provider_name = provider_name or _infer_provider_label(base_url, is_local=is_local)
        self.max_retries = max(0, max_retries)
        self._transport = transport

    def complete(
        self,
        messages: list[LLMMessage],
        *,
        options: LLMRequestOptions | None = None,
    ) -> LLMResponse:
        opts = options or LLMRequestOptions()
        if not self.is_local and not self.api_key:
            raise LLMProviderUnavailableError(
                f"模型提供方 {self.provider_name} 尚未配置 LLM_API_KEY，可配置密钥或切换本地 Ollama"
            )

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        serialized_messages: list[dict[str, Any]] = []
        for msg in messages:
            item: dict[str, Any] = {"role": msg.role, "content": msg.content}
            if msg.name is not None:
                item["name"] = msg.name
            if msg.tool_call_id is not None:
                item["tool_call_id"] = msg.tool_call_id
            if msg.tool_calls:
                item["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": tc.arguments_json},
                    }
                    for tc in msg.tool_calls
                ]
            serialized_messages.append(item)

        payload: dict[str, Any] = {
            "model": self.model_name,
            "messages": serialized_messages,
            "temperature": opts.temperature,
            "max_tokens": opts.max_tokens,
        }
        if opts.json_mode:
            payload["response_format"] = {"type": "json_object"}
        if opts.tools:
            payload["tools"] = opts.tools

        url = f"{self.base_url}/chat/completions"
        start = time.perf_counter()
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            try:
                with httpx.Client(
                    timeout=self.timeout_seconds,
                    transport=self._transport,
                ) as client:
                    resp = client.post(url, headers=headers, json=payload)

                if resp.status_code >= 500 and attempt < self.max_retries:
                    last_error = LLMProviderUnavailableError(
                        f"上游模型服务返回 {resp.status_code}"
                    )
                    continue

                if resp.status_code >= 400:
                    raise LLMProviderUnavailableError(
                        f"模型请求失败（HTTP {resp.status_code}）"
                    )

                data = resp.json()
                return self._parse_response(
                    data, latency_ms=int((time.perf_counter() - start) * 1000)
                )
            except httpx.TimeoutException as exc:
                last_error = LLMTimeoutError(f"模型请求超时（>{self.timeout_seconds}s）")
                if attempt >= self.max_retries:
                    raise last_error from exc
            except httpx.HTTPError as exc:
                last_error = LLMProviderUnavailableError(f"无法连接模型服务：{exc}")
                if attempt >= self.max_retries:
                    raise last_error from exc

        assert last_error is not None
        raise last_error

    def _parse_response(self, data: dict[str, Any], *, latency_ms: int) -> LLMResponse:
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMProviderUnavailableError("模型返回缺少 choices 字段")

        raw_msg = choices[0].get("message") if isinstance(choices[0], dict) else None
        if not isinstance(raw_msg, dict):
            raise LLMProviderUnavailableError("模型返回缺少 message 对象")
        message: dict[str, Any] = raw_msg

        raw_content = message.get("content")
        content = raw_content if isinstance(raw_content, str) else ""

        parsed_tool_calls: list[LLMToolCall] = []
        raw_calls = message.get("tool_calls") or []
        if isinstance(raw_calls, list):
            for idx, item in enumerate(raw_calls):
                if not isinstance(item, dict):
                    continue
                raw_fn = item.get("function")
                fn: dict[str, Any] = raw_fn if isinstance(raw_fn, dict) else {}
                name = str(fn.get("name") or "")
                args = fn.get("arguments")
                args_str = args if isinstance(args, str) else "{}"
                if name:
                    parsed_tool_calls.append(
                        LLMToolCall(
                            id=str(item.get("id") or f"call_{idx}"),
                            name=name,
                            arguments_json=args_str,
                        )
                    )

        return LLMResponse(
            content=content,
            tool_calls=parsed_tool_calls,
            provider=self.provider_name,
            model=self.model_name,
            is_local=self.is_local,
            latency_ms=latency_ms,
        )


RequestedProviderMode = Literal["default", "openai_compatible", "ollama"]


class LLMProviderRouter:
    """Switches seamlessly between configured remote provider and local Ollama."""

    def __init__(
        self,
        *,
        primary: LLMProvider,
        ollama: LLMProvider,
        default_mode: Literal["openai_compatible", "ollama"] = "openai_compatible",
    ) -> None:
        self.primary = primary
        self.ollama = ollama
        self.default_mode = default_mode

    def resolve(self, provider_mode: RequestedProviderMode = "default") -> LLMProvider:
        effective = self.default_mode if provider_mode == "default" else provider_mode
        if effective == "ollama":
            return self.ollama
        return self.primary

    def describe(self) -> dict[str, Any]:
        default_provider = self.resolve("default")
        return {
            "default_mode": self.default_mode,
            "active_provider": default_provider.provider_name,
            "active_model": default_provider.model_name,
            "active_is_local": default_provider.is_local,
            "providers": {
                "openai_compatible": {
                    "provider": self.primary.provider_name,
                    "model": self.primary.model_name,
                    "is_local": self.primary.is_local,
                },
                "ollama": {
                    "provider": self.ollama.provider_name,
                    "model": self.ollama.model_name,
                    "is_local": True,
                },
            },
        }
