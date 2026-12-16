"""Learned plan budgets that outlive the session: USD a provider's window holds at 100%.

One sample per window period (the window's reset time), measured from usage the provider
reported (`LimitWindow.percent`) against what the session spent. Samples are kept per provider
and plan type (ChatGPT Plus and Pro hold different amounts). The stored value of a window is the
median of its samples once there are `MIN_SAMPLES` periods; a sample far from the median is an
outlier and not stored, unless `RESET_AFTER` different periods in a row are all "outliers": the
plan changed, so the series starts over. A private file (0600) under `~/.openhood`; an unreadable
file is treated as empty, never an error.
"""

import contextlib
import json
import os
import statistics
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from openhood.core.capacity import MIN_SAMPLES
from openhood.core.private_files import write_private_bytes

MAX_SAMPLES = 30  # periods kept per window
OUTLIER_FACTOR = 3.0  # a sample beyond median x or / this is not a measurement of the budget
RESET_AFTER = 3  # periods in a row beyond the factor that mean the plan itself changed


def _key(provider: str, plan: str) -> str:
    return f"{provider}@{plan}" if plan else provider


class BudgetStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._data: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self._rejected: dict[str, dict[str, list[str]]] = {}  # periods that did not fit
        self._read()

    def _read(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            data = {
                str(p): {
                    str(label): [
                        {"period": str(s["period"]), "usd": float(s["usd"]), "at": str(s["at"])}
                        for s in items
                        if float(s["usd"]) > 0
                    ]
                    for label, items in windows.items()
                }
                for p, windows in raw["samples"].items()
            }
            rejected: dict[str, dict[str, list[str]]] = {}
            stored = cast(dict[str, Any], raw.get("rejected") or {})
            for p, windows_ in stored.items():
                rejected[str(p)] = {
                    str(label): [str(x) for x in cast(list[Any], periods)]
                    for label, periods in cast(dict[str, Any], windows_).items()
                }
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return
        self._data, self._rejected = data, rejected

    def _kept(self, key: str, label: str) -> list[float]:
        values = [s["usd"] for s in self._data.get(key, {}).get(label, ())]
        if len(values) < MIN_SAMPLES:
            return values
        middle = statistics.median(values)
        return [v for v in values if middle / OUTLIER_FACTOR <= v <= middle * OUTLIER_FACTOR]

    def rates(self, provider: str, plan: str = "") -> dict[str, float]:
        """USD per 100% by window label, only for windows with `MIN_SAMPLES` usable periods."""
        key = _key(provider, plan)
        out: dict[str, float] = {}
        for label in self._data.get(key, {}):
            kept = self._kept(key, label)
            if len(kept) >= MIN_SAMPLES:
                out[label] = statistics.median(kept)
        return out

    def record(
        self,
        provider: str,
        label: str,
        period: str,
        usd_per_100: float,
        now: datetime,
        plan: str = "",
    ) -> bool:
        """Stores the sample of a window period (replacing the same period's earlier one).
        Returns whether the file changed."""
        if usd_per_100 <= 0:
            return False
        key = _key(provider, plan)
        items = self._data.setdefault(key, {}).setdefault(label, [])
        others = [s["usd"] for s in items if s["period"] != period]
        if len(others) >= MIN_SAMPLES:
            middle = statistics.median(others)
            if not middle / OUTLIER_FACTOR <= usd_per_100 <= middle * OUTLIER_FACTOR:
                return self._reject(key, label, period, items)
        if self._rejected.get(key, {}).pop(label, None) is not None:
            self._write()  # a sample that fits again ends the run of misfits
        same = next((s for s in items if s["period"] == period), None)
        if same is not None and abs(same["usd"] - usd_per_100) < 1e-9:
            return False
        if same is not None:
            items.remove(same)
        items.append(
            {
                "period": period,
                "usd": usd_per_100,
                "at": now.astimezone(UTC).isoformat(timespec="minutes"),
            }
        )
        del items[:-MAX_SAMPLES]
        self._write()
        return True

    def _reject(self, key: str, label: str, period: str, items: list[dict[str, Any]]) -> bool:
        """A misfit period. After `RESET_AFTER` different ones in a row the series is dropped:
        the plan changed, and the next sample starts the new one."""
        periods = self._rejected.setdefault(key, {}).setdefault(label, [])
        if period not in periods:
            periods.append(period)
        if len(periods) >= RESET_AFTER:
            items.clear()
            del self._rejected[key][label]
        self._write()
        return False

    def _write(self) -> None:
        payload = json.dumps(
            {"version": 1, "samples": self._data, "rejected": self._rejected},
            ensure_ascii=False,
            indent=1,
        )
        tmp = self.path.with_name(self.path.name + ".tmp")
        with contextlib.suppress(OSError):  # a read-only home: the session still learns
            write_private_bytes(tmp, payload.encode("utf-8"))
            os.replace(tmp, self.path)
