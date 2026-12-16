# Sağlayıcı JSON'u tipsiz gelir; alanlar okunurken sınanır. Bu dosyada yalnız "bilinmeyen tip"
# denetimleri kapalı.
# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false
# pyright: reportUnknownArgumentType=false
"""Kullanım limitleri: aboneliğin ya da hesabın ne kadarı kullanıldı, ne zaman sıfırlanır.

Her sağlayıcı bunu farklı yerden verir (araştırma: `.memory/facts/marka-arastirmasi.md` yanında
2026-11-29 bağlam/limit araştırması):

- OpenCode Go: `GET {go}/v1/usage` → `rolling` (5 saat), `weekly`, `monthly`; her biri
  `percent` ve `resetsAt` (canlı doğrulandı).
- ChatGPT planı: her yanıtın `x-codex-{primary,secondary}-{used-percent,window-minutes,reset-at}`
  başlıkları (Codex CLI'nin "5h limit" göstergesi); adaptör son yanıttan okur (`codex_limits`).
  Canlı gözlem (2026-12-16, `chatgpt.tokens.use.direct` girişi, api.openai.com): yanıtta
  bu başlıklar da, akışta kota olayı da yok; chatgpt.com uç noktaları bu belirteci reddeder (401).
  Kota gelmezse liste boş kalır, hiçbir şey tahmin edilmez.
- OpenRouter: `GET /api/v1/key` → `limit`, `limit_remaining`, `usage` (kredi).
- DeepSeek: `GET /user/balance` → `balance_infos[].total_balance`.

Bilinmeyen sağlayıcıda boş liste döner; hiçbir şey tahmin edilmez. Yalnız kullanıcının zaten
bağlı olduğu sağlayıcıya, kendi anahtarıyla istek gider.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from openhood.llm.credentials import environment

if TYPE_CHECKING:  # providers → opencode → responses → limits döngüsü olmasın
    from openhood.llm.providers import Provider

USAGE_TIMEOUT = 10.0


@dataclass(frozen=True)
class LimitWindow:
    label: str  # "5 saat", "hafta", "ay", "kredi"
    percent: float | None = None  # kullanılan yüzde (100'ü aşabilir)
    resets_at: datetime | None = None
    detail: str = ""  # yüzde yoksa gösterilecek metin (ör. "$4.20 kaldı")


def window_label(minutes: int | None) -> str:
    if not minutes:
        return "limit"
    if minutes % 10080 == 0:
        weeks = minutes // 10080
        return "hafta" if weeks == 1 else f"{weeks} hafta"
    if minutes % 1440 == 0:
        days = minutes // 1440
        return "gün" if days == 1 else f"{days} gün"
    if minutes % 60 == 0:
        return f"{minutes // 60} saat"
    return f"{minutes} dk"


def _number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _time(value: Any) -> datetime | None:
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        return datetime.fromtimestamp(float(value), UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        # No offset in the text: UTC, so it can be compared with aware times.
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


def codex_limits(headers: Mapping[str, str]) -> list[LimitWindow]:
    """ChatGPT planı yanıt başlıkları → limit pencereleri (başlık yoksa boş)."""
    found: list[LimitWindow] = []
    for slot in ("primary", "secondary"):
        percent = _number(headers.get(f"x-codex-{slot}-used-percent"))
        if percent is None:
            continue
        minutes = _number(headers.get(f"x-codex-{slot}-window-minutes"))
        found.append(
            LimitWindow(
                label=window_label(int(minutes) if minutes else None),
                percent=percent,
                resets_at=_time(headers.get(f"x-codex-{slot}-reset-at")),
            )
        )
    return found


_GO_WINDOWS = (("rolling", "5 saat"), ("weekly", "hafta"), ("monthly", "ay"))


async def fetch_limits(
    provider: "Provider", http: httpx.AsyncClient, env: Mapping[str, str] | None = None
) -> list[LimitWindow]:
    """Sağlayıcının limit uç noktası varsa güncel durum; yoksa ya da ulaşılamazsa boş liste."""
    env = environment() if env is None else env
    key = provider.api_key(env)
    if not key:
        return []
    headers = {"Authorization": f"Bearer {key}", "User-Agent": "openhood/0.1"}
    try:
        if provider.name == "opencode-go":
            url = f"{provider.url(env).rstrip('/')}/v1/usage"
            data = (await _get(http, url, headers)).get("usage") or {}
            return [
                LimitWindow(label, _number(w.get("percent")), _time(w.get("resetsAt")))
                for name, label in _GO_WINDOWS
                if isinstance(w := data.get(name), dict)
            ]
        if provider.name == "openrouter":
            data = (await _get(http, "https://openrouter.ai/api/v1/key", headers)).get("data")
            if not isinstance(data, dict):
                return []
            limit, remaining = _number(data.get("limit")), _number(data.get("limit_remaining"))
            if limit and remaining is not None:
                used = 100 * (limit - remaining) / limit
                return [LimitWindow("kredi", used, detail=f"${remaining:.2f} kaldı")]
            usage = _number(data.get("usage"))
            return [LimitWindow("kredi", detail=f"${usage:.2f} harcandı")] if usage else []
        if provider.name == "deepseek":
            data = await _get(http, f"{provider.url(env).rstrip('/')}/user/balance", headers)
            infos = data.get("balance_infos") or []
            return [
                LimitWindow("bakiye", detail=f"{info.get('total_balance')} {info.get('currency')}")
                for info in infos[:1]
                if isinstance(info, dict)
            ]
    except (httpx.HTTPError, ValueError):
        return []
    return []


async def _get(http: httpx.AsyncClient, url: str, headers: Mapping[str, str]) -> dict[str, Any]:
    response = await http.get(url, headers=dict(headers), timeout=USAGE_TIMEOUT)
    response.raise_for_status()
    data = response.json()
    return data if isinstance(data, dict) else {}
