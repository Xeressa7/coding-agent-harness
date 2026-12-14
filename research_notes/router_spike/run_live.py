"""Router'ı GERÇEK bir modelle dener (Ollama, yerel — ücretsiz; OpenCode/ChatGPT kota
sınırlarına hiç takılmaz, çünkü uzak bir sağlayıcıya hiç çıkmaz).

PRICES tablosunda ollama için fiyat olmadığından core/router.py'deki
`escalate_after_first_edit` burada no-op kalırdı (cheapest_model(...) None döner) —
bu yüzden bu script kendi basit politikasını kurar: keşifte küçük/hızlı model
(qwen2.5-coder:3b), ilk başarılı düzenlemeden sonra büyük modele (qwen2.5-coder:7b)
bir kez geçer. Amaç gerçek maliyet kanıtlamak değil — Agent'ın router/llm_factory
tellerinin GERÇEK bir modelle (ScriptedLLM değil) uçtan uca çalıştığını göstermek.

Kullanım: uv run python research_notes/router_spike/run_live.py
"""

import asyncio
from pathlib import Path

import httpx

from openhood.core.anatomy import get_preset
from openhood.core.evaluation import Variant, run_matrix
from openhood.core.instructions import build_instructions
from openhood.core.router import ModelChoice, Phase
from openhood.llm.providers import PROVIDERS, Provider, make_llm

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TASK = PROJECT_ROOT / "tasks" / "001-divide-by-zero"
OUT = Path(__file__).resolve().parent / "results"

SMALL, BIG = "qwen2.5-coder:3b", "qwen2.5-coder:7b"


def small_then_big(
    step: int, phase: Phase, context_tokens: int, provider: Provider
) -> ModelChoice | None:
    return ModelChoice(provider.name, SMALL if phase == "keşif" else BIG)


async def main() -> None:
    ollama = PROVIDERS["ollama"]
    # Yerel/zayıf modeller araç çağrısını çoğu zaman metne düz JSON olarak yazıyor
    # (bkz. sonuç log'u) — tool_call_fallback olmadan bu sessizce yok sayılır.
    anatomy = get_preset("files+tool_call_fallback")
    system_prompt = build_instructions(anatomy)
    async with httpx.AsyncClient(timeout=120) as http:

        def factory(provider: Provider, model: str, effort: str | None):
            return make_llm(provider, model, effort, http)

        variants = [
            Variant(
                "routing'siz (7b)",
                anatomy,
                lambda: make_llm(ollama, BIG, None, http),
                system_prompt,
                provider="ollama",
                model=BIG,
            ),
            Variant(
                "faz-sınırlı routing (3b -> 7b)",
                anatomy,
                lambda: make_llm(ollama, SMALL, None, http),  # router ilk adımda değiştirir
                system_prompt,
                provider="ollama",
                model=BIG,
                router=small_then_big,
                llm_factory=factory,
            ),
        ]

        results = await run_matrix([TASK], variants, OUT, max_steps=15)

    for result in results:
        print(
            f"{result.variant:35} geçti={result.passed!s:5} adım={result.steps:2} "
            f"süre={result.duration_seconds:6.1f}s model_usage={result.model_usage}"
        )


if __name__ == "__main__":
    asyncio.run(main())
