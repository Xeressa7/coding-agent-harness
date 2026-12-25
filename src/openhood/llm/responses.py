"""OpenAI Responses API adaptörü (ChatGPT planı üzerinden).

LLMClient sözleşmesine uyar: mesaj geçmişini Responses biçimine çevirir,
akış (streaming) olarak gelen cevabı okur ve messages.py tiplerine geri
çevirir. Çekirdek, karşısında sahte model yerine bunun olduğunu bilmez.

ChatGPT planıyla kullanımın kuralları (developers.openai.com/siwc):
`store: false` ve `stream: true` zorunlu; sistem mesajı `input` içinde
gönderilemez, `instructions` alanına yazılır; cevap ancak
`response.completed` olayı geldiyse tamamdır.

Akış içi hatalar (`response.failed`, `error` olayı, `completed` gelmeden kesilme) sunucu/hız
sınırı türündeyse geçici sayılır; yeniden deneme katmanı bekleyip dener. `store: false` iken
düşünce öğeleri (`reasoning.encrypted_content`) bir sonraki istekte aynı sırayla geri yazılır,
yoksa model her adımda baştan düşünür.
"""

import json
from collections.abc import AsyncGenerator, AsyncIterator, Mapping, Sequence
from contextlib import aclosing
from time import perf_counter
from typing import Any, Protocol, cast

import httpx

from openhood.llm.base import (
    NO_TOOL_CALLS,
    Effort,
    LLMError,
    ModelInfo,
    ReplyCutOff,
    error_message,
    retry_after_from_headers,
    stream_error_fields,
)
from openhood.llm.images import data_url, missing_note
from openhood.llm.limits import LimitWindow, codex_limits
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

API_URL = "https://api.openai.com/v1"

# ChatGPT planıyla kullanımda fonksiyon araçları bir "namespace" içinde verilmeli.
TOOL_NAMESPACE = "harness"


# "ultra" listede görünür ama API reddeder: Codex'e özgü otomatik görev devri (2026-10-13).
_UNSUPPORTED_EFFORTS = {"ultra"}


class ResponsesError(LLMError):
    """Model isteği başarısız; mesaj kullanıcıya gösterilebilir."""


class TokenSource(Protocol):
    """Her istekte geçerli bir erişim belirteci verebilen nesne (bkz. chatgpt_auth.py)."""

    async def access_token(self) -> str: ...


class ResponsesLLM:
    """Responses API ile konuşan model adaptörü."""

    def __init__(
        self,
        tokens: TokenSource,
        model: str,
        http: httpx.AsyncClient,
        effort: str | None = None,
        *,
        base_url: str = API_URL,
        headers: Mapping[str, str] | None = None,
        namespace: str | None = TOOL_NAMESPACE,
    ) -> None:
        self._tokens = tokens
        self._model = model
        self._http = http
        self._effort = effort
        self._base_url = base_url.rstrip("/")
        self._extra_headers = dict(headers or {})
        self._namespace = namespace  # None: araçlar düz liste (ChatGPT planı dışı)
        self.rate_limits: list[LimitWindow] = []  # son yanıtın limit başlıkları

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        async with aclosing(self.stream(history, tools)) as parts:
            async for part in parts:
                if isinstance(part, AssistantMessage):
                    return part
        raise ResponsesError("Akış, cevap tamamlanmadan kesildi.")

    async def stream(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AsyncGenerator[TextDelta | ReasoningDelta | AssistantMessage, None]:
        started = perf_counter()
        first_text_seconds: float | None = None
        replay_key = f"{self._base_url}|{self._model}"
        body = build_request(
            self._model, history, tools, self._effort, self._namespace, replay_key=replay_key
        )
        headers = {
            **self._extra_headers,
            "Authorization": f"Bearer {await self._tokens.access_token()}",
        }
        try:
            async with self._http.stream(
                "POST", f"{self._base_url}/responses", json=body, headers=headers
            ) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise _http_error(response)
                # ChatGPT planı limitleri her yanıtın başlığında (Codex'in "5h limit" göstergesi).
                self.rate_limits = codex_limits(response.headers)
                # store: false iken response.completed'ın `output`'u boş gelir (2026-10-13
                # gözlemi); cevabın parçaları akış sırasında output_item.done ile gelir. İki
                # kaynak da doluysa uzlaştırılır: completed'daki öğe eksilmez, çelişkide o kazanır.
                items: list[tuple[int | None, dict[str, Any]]] = []
                summary_part: tuple[object, object] | None = None
                async for event in _events(response):
                    kind = event.get("type")
                    if kind == "response.output_item.done":
                        index = event.get("output_index")
                        items.append((index if isinstance(index, int) else None, event["item"]))
                    if kind == "response.reasoning_summary_text.delta" and event.get("delta"):
                        # Özet birkaç paragraf (part) olarak gelir; tamamında "\n\n" ile birleşir.
                        part = (event.get("item_id"), event.get("summary_index"))
                        gap = "\n\n" if summary_part is not None and part != summary_part else ""
                        summary_part = part
                        yield ReasoningDelta(text=gap + event["delta"])
                    if kind in (
                        "response.output_text.delta",
                        "response.refusal.delta",
                    ) and event.get("delta"):
                        if first_text_seconds is None:
                            first_text_seconds = perf_counter() - started
                        yield TextDelta(text=event["delta"])
                    if kind == "response.completed":
                        response_data = event["response"]
                        reply = parse_output(
                            _merge_items(items, response_data.get("output") or []),
                            replay_key=replay_key,
                        )
                        yield reply.model_copy(
                            update={
                                "usage": _usage(response_data.get("usage")),
                                "first_text_seconds": first_text_seconds,
                            }
                        )
                        return
                    if kind == "response.failed":
                        error: dict[str, Any] = event["response"].get("error") or {}
                        raise _failure("Model hata verdi", error)
                    if kind == "response.incomplete":
                        details = event["response"].get("incomplete_details")
                        why = (
                            cast(dict[str, Any], details).get("reason")
                            if isinstance(details, dict)
                            else None
                        )
                        if why in ("max_output_tokens", "content_filter"):
                            raise ReplyCutOff(
                                "content_filter" if why == "content_filter" else "output_limit",
                                f"incomplete_details {why}",
                            )
                        raise ResponsesError(f"Cevap yarım kaldı: {details}")
                    if kind == "error":
                        nested = event.get("error")
                        raise _failure(
                            "Akış hatası",
                            cast(dict[str, Any], nested) if isinstance(nested, dict) else event,
                        )
        except httpx.TransportError as e:
            raise ResponsesError(
                f"{self._base_url} bağlantı hatası ({type(e).__name__}: {e}).", transient=True
            ) from e
        raise ResponsesError("Akış, cevap tamamlanmadan kesildi.", transient=True)


def _usage(raw: dict[str, Any] | None) -> TokenUsage | None:
    if raw is None:
        return None
    input_details: dict[str, Any] = raw.get("input_tokens_details") or {}
    output_details: dict[str, Any] = raw.get("output_tokens_details") or {}
    return TokenUsage(
        input_tokens=raw.get("input_tokens"),
        output_tokens=raw.get("output_tokens"),
        cached_tokens=input_details.get("cached_tokens"),
        reasoning_tokens=output_details.get("reasoning_tokens"),
    )


def _failure(prefix: str, error: dict[str, Any]) -> ResponsesError:
    """A failure reported inside the stream; server faults and rate limits are transient."""
    message = str(error.get("message") or "")
    fields = stream_error_fields(error.get("code"), error.get("type"), message)
    return ResponsesError(f"{prefix}: {error.get('code')}: {error}", **fields)


def build_request(
    model: str,
    history: Sequence[Message],
    tools: Sequence[ToolSpec] = (),
    effort: str | None = None,
    namespace: str | None = TOOL_NAMESPACE,
    *,
    replay_key: str | None = None,
) -> dict[str, Any]:
    """messages.py geçmişini Responses API istek gövdesine çevirir.

    `replay_key` (adres + model): bir cevabın düşünce öğeleri yalnız aynı anahtarla gelmişse
    geri yazılır; şifreli düşünce başka modelde ya da başka uç noktada geçersizdir.

    ChatGPT planı araçları bir `namespace` içinde ister; düz Responses API'sinde
    (ör. OpenCode üzerinden) `namespace=None` ile araçlar düz liste olarak gider.
    """
    instructions: list[str] = []
    items: list[dict[str, Any]] = []
    for message in history:
        match message:
            case SystemMessage():
                instructions.append(message.text)
            case UserMessage():
                items.append({"role": "user", "content": user_content(message)})
            case AssistantMessage():
                items.extend(_assistant_items(message, namespace, replay_key))
            case ToolResult():
                items.append(
                    {
                        "type": "function_call_output",
                        "call_id": message.tool_call_id,
                        "output": message.content,
                    }
                )
    body: dict[str, Any] = {
        "model": model,
        "input": items,
        "store": False,
        "stream": True,
        # store=false keeps nothing server-side: the encrypted reasoning comes back to us.
        "include": ["reasoning.encrypted_content"],
    }
    if instructions:
        body["instructions"] = "\n\n".join(instructions)
    # Düşüncenin kendisi gizlidir; "summary" okunabilir bir özetini ister (zaman çizelgesinde
    # modelin neden o aracı çağırdığı buradan görünür). Effort verilmezse modelin varsayılanı.
    body["reasoning"] = {"summary": "auto", **({"effort": effort} if effort else {})}
    if tools:
        functions = [
            {
                "type": "function",
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
                "strict": False,  # the default is True for some models: our schemas are not strict
            }
            for tool in tools
        ]
        body["tools"] = (
            [
                {
                    "type": "namespace",
                    "name": namespace,
                    "description": "Harness'in çalışma dizini üzerinde kullanılan araçları",
                    "tools": functions,
                }
            ]
            if namespace
            else functions
        )
        if NO_TOOL_CALLS.get():
            body["tool_choice"] = "none"
    return body


def _assistant_items(
    message: AssistantMessage, namespace: str | None, replay_key: str | None
) -> list[dict[str, Any]]:
    """One assistant message as input items; with a matching replay record the reasoning items
    come back in the order the model produced them."""
    calls = {call.id: call for call in message.tool_calls}
    data = message.provider_data or {}
    plan: list[dict[str, Any]] = (
        data.get("items") or [] if replay_key and data.get("replay_key") == replay_key else []
    )
    out: list[dict[str, Any]] = []
    text_done = not message.text

    def add_text() -> None:
        nonlocal text_done
        if not text_done:
            out.append({"role": "assistant", "content": message.text})
            text_done = True

    def add_call(call_id: str) -> None:
        call = calls.pop(call_id, None)
        if call is None:
            return
        item = {
            "type": "function_call",
            "call_id": call.id,
            "name": call.name,
            "arguments": call.arguments,
        }
        out.append({**item, "namespace": namespace} if namespace else item)

    for entry in plan:
        match entry.get("type"):
            case "reasoning":
                out.append(dict(entry))
            case "message":
                add_text()
            case "function_call":
                add_call(str(entry.get("call_id")))
            case _:
                pass
    add_text()
    for call_id in list(calls):
        add_call(call_id)
    return out


def _item_ids(item: Mapping[str, Any]) -> set[str]:
    """Stable keys of one output item: its `id` and a tool call's `call_id`."""
    found: set[str] = set()
    for key in ("id", "call_id"):
        value = item.get(key)
        if isinstance(value, str) and value:
            found.add(f"{key}:{value}")
    return found


def _merge_items(
    done: Sequence[tuple[int | None, dict[str, Any]]], final: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Streamed `output_item.done` items and the completed response's output, reconciled.

    Neither side is dropped: the completed output keeps every item it has, in its own list order,
    and a streamed item whose id/call_id is already there gives way to the completed copy.
    Streamed items the completed output lacks (e.g. reasoning) are kept at their real
    `output_index` order; at an equal index the streamed item sorts before the completed copy.
    """
    if not final:
        return [item for _, item in done]
    if not done:
        return list(final)
    final_ids = {key for item in final for key in _item_ids(item)}
    final_types = {item.get("type") for item in final}

    # (output_index, tie_order, item): completed items take their completed-list position;
    # streamed items sort before a same-index completed copy.
    merged: list[tuple[int, int, dict[str, Any]]] = [
        (position, 1, item) for position, item in enumerate(final)
    ]
    tail: list[dict[str, Any]] = []
    streamed_indices: list[int] = []
    for index, item in done:
        if _item_ids(item) & final_ids:
            continue  # the completed copy decides
        if item in final:
            continue
        if index is None:
            if not _item_ids(item) and item.get("type") in final_types:
                continue  # unkeyed duplicate of a kind the completed output already carries
            tail.append(item)
            continue
        streamed_indices.append(index)
        merged.append((index, 0, item))
    next_tail = max([len(final) - 1, *streamed_indices], default=-1) + 1
    merged.extend((next_tail + offset, 1, item) for offset, item in enumerate(tail))
    merged.sort(key=lambda entry: (entry[0], entry[1]))
    return [item for _, _, item in merged]


def parse_output(output: list[dict[str, Any]], replay_key: str | None = None) -> AssistantMessage:
    """Tamamlanan cevabın çıktı parçalarını tek bir AssistantMessage'a çevirir."""
    texts: list[str] = []
    calls: list[ToolCall] = []
    summaries: list[str] = []
    plan: list[dict[str, Any]] = []
    for item in output:
        if item.get("type") == "reasoning":
            parts: list[dict[str, Any]] = item.get("summary") or []
            summaries.extend(
                str(part["text"])
                for part in parts
                if part.get("type") == "summary_text" and part.get("text")
            )
            if item.get("encrypted_content"):
                # `id` is left out: with store=false the server holds no item to refer to.
                plan.append(
                    {
                        "type": "reasoning",
                        "summary": parts,
                        "encrypted_content": item["encrypted_content"],
                    }
                )
        elif item.get("type") == "message":
            plan.append({"type": "message"})
            for part in item.get("content", []):
                if part.get("type") == "output_text":
                    texts.append(part["text"])
                elif part.get("type") == "refusal" and part.get("refusal"):
                    texts.append(str(part["refusal"]))  # shown as the reply, not an empty turn
        elif item.get("type") == "function_call":
            plan.append({"type": "function_call", "call_id": item["call_id"]})
            calls.append(
                ToolCall(id=item["call_id"], name=item["name"], arguments=item["arguments"])
            )
    return AssistantMessage(
        text="".join(texts),
        tool_calls=tuple(calls),
        reasoning="\n\n".join(summaries),
        provider_data=(
            {"replay_key": replay_key, "items": plan}
            if replay_key and any(entry["type"] == "reasoning" for entry in plan)
            else None
        ),
    )


async def _events(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """Sunucunun gönderdiği olay akışını (SSE) satır satır okuyup JSON olarak verir."""
    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        data = line.removeprefix("data:").strip()
        if data and data != "[DONE]":
            try:
                event: dict[str, Any] = json.loads(data)
            except ValueError as e:
                raise ResponsesError(
                    "The stream held a malformed event (reply cut off).", transient=True
                ) from e
            yield event


def _http_error(response: httpx.Response) -> ResponsesError:
    try:
        body: object = response.json()
    except ValueError:
        body = None
    detail = error_message(body) or response.text[:500]
    return ResponsesError(
        f"HTTP {response.status_code}: {detail}",
        status=response.status_code,
        retry_after=retry_after_from_headers(response.headers),
    )


async def list_models(tokens: TokenSource, http: httpx.AsyncClient) -> list[ModelInfo]:
    """Giriş yapan hesabın kullanabildiği modeller, OpenAI'ın verdiği sırayla."""
    headers = {"Authorization": f"Bearer {await tokens.access_token()}"}
    response = await http.get(f"{API_URL}/models", headers=headers)
    if response.status_code != 200:
        raise _http_error(response)
    payload: dict[str, Any] = response.json()
    entries: list[dict[str, Any]] = payload.get("data") or payload.get("models") or []
    return [_model_info(entry) for entry in entries if entry.get("visibility", "list") == "list"]


def user_content(message: UserMessage) -> str | list[dict[str, Any]]:
    """Görselsiz mesaj düz metindir; görsel varsa `input_text` + `input_image` parçaları."""
    if not message.images:
        return message.text
    parts: list[dict[str, Any]] = [{"type": "input_text", "text": message.text}]
    for image in message.images:
        url = data_url(image)
        parts.append(
            {"type": "input_image", "image_url": url}
            if url is not None
            else {"type": "input_text", "text": missing_note(image)}
        )
    return parts


def _model_info(entry: dict[str, Any]) -> ModelInfo:
    slug = str(entry.get("slug") or entry.get("id"))
    levels: list[dict[str, Any]] = entry.get("supported_reasoning_levels") or []
    modalities: list[str] | None = entry.get("input_modalities")
    return ModelInfo(
        slug=slug,
        display_name=str(entry.get("display_name") or slug),
        images=None if modalities is None else "image" in modalities,
        description=str(entry.get("description") or ""),
        default_effort=entry.get("default_reasoning_level"),
        context_window=entry.get("context_window") or None,
        efforts=[
            Effort(name=level["effort"], description=level.get("description", ""))
            for level in levels
            if level["effort"] not in _UNSUPPORTED_EFFORTS
        ],
    )
