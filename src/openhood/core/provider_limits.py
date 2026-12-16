"""Providers that refused for a used-up allowance or an empty balance, kept across sessions.

ChatGPT never reports its plan quota, so the only signal is the refusal itself: it is stored
(provider, time, reset time when the provider said one) so the advisor and the pickers stop
offering that provider until it is likely open again. Without a reset time a default wait
applies; after it the record no longer counts ("maybe open again") and any successful reply
removes it. A private file (0600) under `~/.openhood`; an unreadable file is treated as empty.
"""

import contextlib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from openhood.core.private_files import write_private_bytes
from openhood.llm.base import LimitKind, UsageLimitError

DEFAULT_WAIT = {"quota": timedelta(hours=1), "balance": timedelta(hours=24)}


@dataclass(frozen=True)
class ProviderLimit:
    provider: str
    kind: LimitKind
    code: str
    hit_at: datetime
    resets_at: datetime | None = None  # None: the provider did not say
    plan: str = ""

    @property
    def expected_open(self) -> datetime:
        """When it is likely usable again: the reported reset, else a default wait."""
        return self.resets_at or self.hit_at + DEFAULT_WAIT[self.kind]

    def active(self, now: datetime) -> bool:
        return now < self.expected_open


class LimitStore:
    """Satisfies `llm.retry.LimitObserver`: the retry wrapper reports into it."""

    def __init__(self, path: Path, clock: Callable[[], datetime] | None = None) -> None:
        self.path = path
        self._now = clock or (lambda: datetime.now(UTC))
        self._items: dict[str, ProviderLimit] = {}
        self._read()

    def _read(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            items = cast(dict[str, Any], raw["limits"])
            found: dict[str, ProviderLimit] = {}
            for name, entry in items.items():
                kind: LimitKind = "balance" if entry["kind"] == "balance" else "quota"
                resets = entry.get("resets_at")
                found[str(name)] = ProviderLimit(
                    str(name),
                    kind,
                    str(entry["code"]),
                    datetime.fromisoformat(entry["hit_at"]),
                    datetime.fromisoformat(resets) if resets else None,
                    str(entry.get("plan") or ""),
                )
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return
        self._items = found

    def active(self, now: datetime | None = None) -> dict[str, ProviderLimit]:
        """Records still in force; an expired one stays in the file until a reply clears it."""
        now = now or self._now()
        return {n: r for n, r in self._items.items() if r.active(now)}

    def get(self, provider: str, now: datetime | None = None) -> ProviderLimit | None:
        return self.active(now).get(provider)

    def limit_hit(self, provider: str, error: UsageLimitError) -> None:
        self._items[provider] = ProviderLimit(
            provider, error.kind, error.code, self._now(), error.resets_at, error.plan
        )
        self._write()

    def reply_ok(self, provider: str) -> None:
        if self._items.pop(provider, None) is not None:
            self._write()

    def _write(self) -> None:
        data = {
            name: {
                "kind": r.kind,
                "code": r.code,
                "hit_at": r.hit_at.isoformat(timespec="seconds"),
                "resets_at": r.resets_at.isoformat(timespec="seconds") if r.resets_at else None,
                "plan": r.plan,
            }
            for name, r in self._items.items()
        }
        payload = json.dumps({"version": 1, "limits": data}, ensure_ascii=False, indent=1)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with contextlib.suppress(OSError):  # a read-only home: this run still knows
            write_private_bytes(tmp, payload.encode("utf-8"))
            os.replace(tmp, self.path)
