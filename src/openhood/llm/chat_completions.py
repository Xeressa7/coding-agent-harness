"""OpenAI uyumlu Chat Completions adaptörü.

httpx ile doğrudan HTTP konuşur; modele giden ve modelden gelen JSON gizlenmez.
Aynı biçimi konuşan her sağlayıcıyla çalışır: OpenAI, OpenRouter, DeepSeek,
Ollama, LM Studio. Uç nokta, anahtar ve model adı sağlayıcı tanımından gelir
(llm/providers.py).

`ChatCompletionsLLM` akışsızdır (`complete()`); `StreamingChatCompletionsLLM`
aynı isteği akış olarak ister, metni parça parça verir ve ilk metne kadar geçen
süreyi ölçer.

Bazı sağlayıcılar düşünceyi açık metin olarak döner (DeepSeek `reasoning_content`,
OpenRouter `reasoning`). Bu metin `AssistantMessage.reasoning`'e yazılır; DeepSeek
araçlı turda onu geri ister, bu yüzden aynı uç noktaya geri gönderilir.

Akışta bitiş sinyali (`finish_reason`) zorunludur: gelmeden kesilen akış geçici hata, `length` /
`content_filter` ile biten yanıt hata sayılır; yarım araç argümanı hiçbir zaman çalıştırılmaz.
"""

import json
from collections.abc import AsyncGenerator, AsyncIterator, Mapping, Sequence
from contextlib import aclosing
from time import perf_counter
from typing import Any, Literal, cast

import httpx

from openhood.llm.base import (
    NO_TOOL_CALLS,
    Effort,
    LLMError,
    ModelInfo,
    ReplyCutOff,
    default_effort,
    error_message,
    retry_after_from_headers,
    stream_error_fields,
)
from openhood.llm.images import data_url, missing_note
from openhood.messages import (
    AssistantMessage,
    Message,
    ReasoningDelta,
    SystemMessage,
    TextDelta,
    TokenUsage,
    ToolCall,
    ToolResult,
    ToolSpec,
    UserMessage,
)

# Effort'un istekte nasıl yazıldığı sağlayıcıya göre değişir.
EffortStyle = Literal["reasoning_effort", "reasoning_object", "none"]


def user_content(message: UserMessage) -> str | list[dict[str, Any]]:
    """Görselsiz mesaj düz metindir; görsel varsa `text` + `image_url` parçaları."""
    if not message.images:
        return message.text
    parts: list[dict[str, Any]] = [{"type": "text", "text": message.text}]
    for image in message.images:
        url = data_url(image)
        parts.append(
            {"type": "image_url", "image_url": {"url": url}}
            if url is not None
            else {"type": "text", "text": missing_note(image)}
        )
    return parts


class ChatCompletionsError(LLMError):
    """Model isteği başarısız; mesaj kullanıcıya gösterilebilir."""


class ChatCompletionsLLM:
    """`{base_url}/chat/completions` ile konuşan model adaptörü."""

    def __init__(
        self,
        base_url: str,
        model: str,
        http: httpx.AsyncClient,
        api_key: str | None = None,
        effort: str | None = None,
        effort_style: EffortStyle = "reasoning_effort",
        *,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._extra_headers = dict(headers or {})
        self._model = model
        self._http = http
        self._api_key = api_key
        self._effort = effort
        self._effort_style: EffortStyle = effort_style
        # Set once the endpoint said the model has no thinking mode: later requests omit effort
        # instead of paying a failed request first on every step.
        self._effort_off = False

    def _headers(self) -> dict[str, str]:
        auth = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        return {**self._extra_headers, **auth}

    def _body(self, history: Sequence[Message], tools: Sequence[ToolSpec]) -> dict[str, Any]:
        return build_request(
            self._model,
            history,
            tools,
            effort=None if self._effort_off else self._effort,
            effort_style=self._effort_style,
            source=self._base_url,
        )

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        url = f"{self._base_url}/chat/completions"
        try:
            response = await self._http.post(
                url, json=self._body(history, tools), headers=self._headers()
            )
        except httpx.TransportError as e:
            raise _unreachable(self._base_url, e) from e
        if response.status_code != 200:
            error = _http_error(response)
            if not (self._effort and not self._effort_off and _thinking_unsupported(error)):
                raise error
            self._effort_off = True
            retry_body = self._body(history, tools)
            try:
                response = await self._http.post(url, json=retry_body, headers=self._headers())
            except httpx.TransportError as e:
                raise _unreachable(self._base_url, e) from e
            if response.status_code != 200:
                raise _http_error(response)
        return parse_response(response.json(), source=self._base_url)


class StreamingChatCompletionsLLM(ChatCompletionsLLM):
    """Aynı adaptör, cevabı akış (SSE) olarak okur."""

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        async with aclosing(self.stream(history, tools)) as parts:
            async for part in parts:
                if isinstance(part, AssistantMessage):
                    return part
        raise ChatCompletionsError("Akış, cevap tamamlanmadan kesildi.", transient=True)

    async def stream(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AsyncGenerator[TextDelta | ReasoningDelta | AssistantMessage, None]:
        """Düşünme desteklemeyen modelde (Ollama 400 "does not support thinking") `effort`
        olmadan bir kez sessizce yeniden dener; hiçbir parça henüz akmadan oluşan bir hata
        olduğu için yarım yanıt tekrarlanmaz."""
        yielded = False
        try:
            async with aclosing(self._stream_with_body(self._body(history, tools))) as items:
                async for item in items:
                    yielded = True
                    yield item
            return
        except ChatCompletionsError as e:
            if yielded or not (self._effort and not self._effort_off and _thinking_unsupported(e)):
                raise
        self._effort_off = True
        async with aclosing(self._stream_with_body(self._body(history, tools))) as items:
            async for item in items:
                yield item

    async def _stream_with_body(
        self, body: dict[str, Any]
    ) -> AsyncGenerator[TextDelta | ReasoningDelta | AssistantMessage, None]:
        started = perf_counter()
        first_text_seconds: float | None = None
        body = {**body, "stream": True, "stream_options": {"include_usage": True}}
        texts: list[str] = []
        reasoning: list[str] = []
        calls: list[dict[str, str]] = []
        call_slots: dict[int, dict[str, str]] = {}
        usage: TokenUsage | None = None
        finish: str | None = None
        received = False
        url = f"{self._base_url}/chat/completions"
        try:
            async with self._http.stream(
                "POST", url, json=body, headers=self._headers()
            ) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise _http_error(response)
                async for chunk in _events(response):
                    received = True
                    if chunk.get("error"):
                        raise _stream_error(chunk["error"])
                    if chunk.get("usage"):
                        usage = _usage(chunk["usage"])
                    choices: list[dict[str, Any]] = chunk.get("choices") or []
                    for choice in choices:
                        finish = choice.get("finish_reason") or finish
                        delta: dict[str, Any] = choice.get("delta") or {}
                        if piece := _reasoning_of(delta):
                            reasoning.append(piece)
                            yield ReasoningDelta(text=piece)
                        text: str = delta.get("content") or ""
                        if text:
                            if first_text_seconds is None:
                                first_text_seconds = perf_counter() - started
                            texts.append(text)
                            yield TextDelta(text=text)
                        raw_calls: list[dict[str, Any]] = delta.get("tool_calls") or []
                        for raw in raw_calls:
                            _merge_tool_call(calls, call_slots, raw)
        except httpx.TransportError as e:
            raise _unreachable(self._base_url, e) from e
        if not received:
            raise ChatCompletionsError("Akış, cevap gelmeden kapandı.", transient=True)
        if finish is None:
            raise ChatCompletionsError(
                "The stream ended without a finish_reason (reply cut off).", transient=True
            )
        _check_finish(finish)
        thought = "".join(reasoning)
        yield AssistantMessage(
            text="".join(texts),
            tool_calls=tuple(
                ToolCall(
                    id=c["id"] or f"call_{i}", name=c["name"], arguments=c["arguments"] or "{}"
                )
                for i, c in enumerate(calls)
            ),
            usage=usage,
            first_text_seconds=first_text_seconds,
            reasoning=thought,
            provider_data=_echo(self._base_url, thought),
        )


def build_request(
    model: str,
    history: Sequence[Message],
    tools: Sequence[ToolSpec] = (),
    *,
    effort: str | None = None,
    effort_style: EffortStyle = "reasoning_effort",
    source: str | None = None,
) -> dict[str, Any]:
    """messages.py geçmişini Chat Completions istek gövdesine çevirir.

    `source`: bu isteğin gideceği uç nokta. Bir mesajın `provider_data`'sı yalnız
    aynı uç noktadan geldiyse geri gönderilir; başka sağlayıcı o alanı tanımayabilir.
    """
    messages: list[dict[str, Any]] = []
    for message in history:
        match message:
            case SystemMessage():
                messages.append({"role": "system", "content": message.text})
            case UserMessage():
                messages.append({"role": "user", "content": user_content(message)})
            case AssistantMessage():
                entry: dict[str, Any] = {"role": "assistant", "content": message.text or None}
                if message.tool_calls:
                    entry["tool_calls"] = [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {"name": call.name, "arguments": call.arguments},
                        }
                        for call in message.tool_calls
                    ]
                if not message.text and not message.tool_calls:
                    continue  # `content: null` without tool calls is a 400
                data = message.provider_data or {}
                if source is not None and data.get("source") == source:
                    entry.update(data.get("fields") or {})
                messages.append(entry)
            case ToolResult():
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": message.tool_call_id,
                        "content": message.content,
                    }
                )
    body: dict[str, Any] = {"model": model, "messages": messages}
    if effort and effort_style == "reasoning_effort":
        body["reasoning_effort"] = effort
    elif effort and effort_style == "reasoning_object":
        body["reasoning"] = {"effort": effort}
    if tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in tools
        ]
        if NO_TOOL_CALLS.get():
            body["tool_choice"] = "none"
    return body


def parse_response(payload: dict[str, Any], source: str | None = None) -> AssistantMessage:
    """Tamamlanan cevabı tek bir AssistantMessage'a çevirir."""
    choices: list[dict[str, Any]] = payload.get("choices") or []
    if not choices:
        raise ChatCompletionsError(f"Yanıtta 'choices' yok: {payload}")
    # Streaming requires finish_reason (a cut stream is an error); a non-streaming body
    # arrives complete, so a provider that omits it there is accepted.
    if choices[0].get("finish_reason"):
        _check_finish(choices[0]["finish_reason"])
    message: dict[str, Any] = choices[0].get("message") or {}
    raw_calls: list[dict[str, Any]] = message.get("tool_calls") or []
    calls = [
        ToolCall(
            id=call["id"],
            name=call["function"]["name"],
            arguments=call["function"]["arguments"],
        )
        for call in raw_calls
    ]
    raw_usage: dict[str, Any] | None = payload.get("usage")
    thought = _reasoning_of(message)
    return AssistantMessage(
        text=message.get("content") or "",
        tool_calls=tuple(calls),
        usage=_usage(raw_usage) if raw_usage is not None else None,
        reasoning=thought,
        provider_data=_echo(source, thought) if source else None,
    )


async def list_chat_models(
    base_url: str,
    http: httpx.AsyncClient,
    api_key: str | None = None,
    efforts: Sequence[str] = (),
    *,
    provider: str | None = None,
) -> list[ModelInfo]:
    """`{base_url}/models`: OpenAI uyumlu sağlayıcıların ortak model listesi.

    Effort desteğini söyleyen sağlayıcı (ör. DeepSeek `effort.supported_levels`) kendi
    listesini verir; söylemeyende sağlayıcı tanımındaki liste her modele verilir.
    """
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    response = await http.get(f"{base_url.rstrip('/')}/models", headers=headers)
    if response.status_code != 200:
        raise ChatCompletionsError(
            f"HTTP {response.status_code}: {response.text[:500]}", status=response.status_code
        )
    entries: list[dict[str, Any]] = response.json().get("data") or []
    models: list[ModelInfo] = []
    for entry in entries:
        if not entry.get("id"):
            continue
        declared: dict[str, Any] = entry.get("effort") or {}
        # OpenRouter giriş türlerini `architecture` altında bildirir; bildirmeyen: bilinmiyor.
        architecture: dict[str, Any] = entry.get("architecture") or {}
        modalities: list[str] | None = architecture.get("input_modalities")
        levels: list[str] = declared.get("supported_levels") or list(efforts)
        top: dict[str, Any] = entry.get("top_provider") or {}
        models.append(
            ModelInfo(
                slug=str(entry["id"]),
                display_name=str(entry.get("name") or entry["id"]),
                description=str(entry.get("description") or "")[:120],
                default_effort=default_effort(
                    str(entry["id"]), levels, declared.get("default_level"), provider=provider
                ),
                efforts=[Effort(name=name) for name in levels],
                images=None if modalities is None else "image" in modalities,
                # OpenRouter `context_length`, DeepSeek `context_window` (ikisi de isteğe bağlı)
                context_window=_tokens(entry.get("context_length") or entry.get("context_window")),
                max_output=_tokens(
                    top.get("max_completion_tokens") or entry.get("max_output_tokens")
                ),
            )
        )
    return models


def _tokens(value: Any) -> int | None:
    return int(value) if isinstance(value, (int, float)) and value > 0 else None


def _http_error(response: httpx.Response) -> ChatCompletionsError:
    """Sağlayıcının hata mesajı varsa onu, yoksa gövdenin başını gösterir."""
    try:
        body: object = response.json()
    except ValueError:
        body = None
    detail = error_message(body) or response.text[:500]
    return ChatCompletionsError(
        f"HTTP {response.status_code}: {detail}",
        status=response.status_code,
        retry_after=retry_after_from_headers(response.headers),
    )


def _thinking_unsupported(error: ChatCompletionsError) -> bool:
    """Ollama gibi yerel sağlayıcıların "düşünme" desteklemeyen modelde verdiği 400.

    DeepSeek's 400 "reasoning_content in the thinking mode must be passed back" also names
    thinking but is a history fault: dropping effort would not fix it."""
    text = str(error).lower()
    if error.status != 400 or "thinking" not in text:
        return False
    if "reasoning_content" in text or "passed back" in text:
        return False
    return any(word in text for word in ("not support", "unsupported", "not supported"))


def _stream_error(error: object) -> ChatCompletionsError:
    """An `error` chunk inside the stream (HTTP 200): overload and rate limits are transient."""
    detail = error_message({"error": error}) or str(error)
    fields: dict[str, Any] = {}
    if isinstance(error, dict):
        body = cast(dict[str, Any], error)
        fields = stream_error_fields(body.get("code"), body.get("type"), detail)
    return ChatCompletionsError(f"Akış hatası: {detail}", **fields)


# finish_reason values that are not a clean ending.
_TRANSIENT_FINISH = ("error", "insufficient_system_resource")
_CUT_FINISH = ("length", "max_tokens", "content_filter")


def _check_finish(reason: str) -> None:
    """A reply that did not stop on its own is never returned: its tool arguments may be cut."""
    if reason in _TRANSIENT_FINISH:
        raise ChatCompletionsError(f"The stream ended with finish_reason={reason}.", transient=True)
    if reason in _CUT_FINISH:
        kind = "content_filter" if reason == "content_filter" else "output_limit"
        raise ReplyCutOff(kind, f"finish_reason {reason}")


def _merge_tool_call(
    calls: list[dict[str, str]], slots: dict[int, dict[str, str]], raw: dict[str, Any]
) -> None:
    """Folds one streamed tool-call fragment into `calls`.

    A call arrives in pieces tied together by `index`; some providers reuse one `index` for
    parallel calls (a new non-empty `id` then starts a new call) or omit it (the `id`, or the
    latest call, ties the pieces). The name is appended only while the arguments have not
    started and the piece is not a resend of the whole name."""
    index = raw.get("index")
    call_id: str = raw.get("id") or ""
    function: dict[str, Any] = raw.get("function") or {}
    slot: dict[str, str] | None
    if isinstance(index, int):
        slot = slots.get(index)
    elif call_id:
        slot = next((c for c in calls if c["id"] == call_id), None)
    else:
        slot = calls[-1] if calls else None
    if slot is not None and call_id and slot["id"] and slot["id"] != call_id:
        slot = None
    if slot is None:
        slot = {"id": "", "name": "", "arguments": ""}
        calls.append(slot)
        if isinstance(index, int):
            slots[index] = slot
    slot["id"] = call_id or slot["id"]
    name: str = function.get("name") or ""
    if name and not slot["arguments"] and name != slot["name"]:
        slot["name"] += name
    slot["arguments"] += function.get("arguments") or ""


def _unreachable(base_url: str, error: httpx.TransportError) -> ChatCompletionsError:
    return ChatCompletionsError(
        f"{base_url} bağlantı hatası ({type(error).__name__}: {error}). Sunucu çalışıyor mu?",
        transient=True,
    )


def _usage(raw: dict[str, Any]) -> TokenUsage:
    prompt_details: dict[str, Any] = raw.get("prompt_tokens_details") or {}
    completion_details: dict[str, Any] = raw.get("completion_tokens_details") or {}
    cached = prompt_details.get("cached_tokens")
    if cached is None:
        cached = raw.get("prompt_cache_hit_tokens")  # DeepSeek kendi adını kullanır
    return TokenUsage(
        input_tokens=raw.get("prompt_tokens"),
        output_tokens=raw.get("completion_tokens"),
        cached_tokens=cached,
        reasoning_tokens=completion_details.get("reasoning_tokens"),
    )


def _reasoning_of(part: dict[str, Any]) -> str:
    value = part.get("reasoning_content") or part.get("reasoning")
    return value if isinstance(value, str) else ""


def _echo(source: str | None, thought: str) -> dict[str, Any] | None:
    """DeepSeek araçlı turda düşünceyi geri ister; yalnız aynı uç noktaya gider."""
    if not source or not thought:
        return None
    return {"source": source, "fields": {"reasoning_content": thought}}


async def _events(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        data = line.removeprefix("data:").strip()
        if data and data != "[DONE]":
            try:
                chunk: dict[str, Any] = json.loads(data)
            except ValueError as e:
                raise ChatCompletionsError(
                    "The stream held a malformed chunk (reply cut off).", transient=True
                ) from e
            yield chunk
