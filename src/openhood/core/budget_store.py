"""Learned plan budgets that outlive the session: USD a provider's window holds at 100%.

One sample per window period (the window's reset time), measured from usage the provider
reported (`LimitWindow.percent`) against what the session spent. The stored value of a window is
the median of its samples once there are `MIN_SAMPLES` periods; a sample far from the median is
an outlier and neither stored nor counted. A private file (0600) under `~/.openhood`; an
unreadable file is treated as empty, never an error.
"""

import contextlib
import json
import os
import statistics
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openhood.core.capacity import MIN_SAMPLES
from openhood.core.private_files import write_private_bytes

MAX_SAMPLES = 30  # periods kept per window
OUTLIER_FACTOR = 3.0  # a sample beyond median x or / this is not a measurement of the budget


class BudgetStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._data: dict[str, dict[str, list[dict[str, Any]]]] = self._read()

    def _read(self) -> dict[str, dict[str, list[dict[str, Any]]]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            samples = raw["samples"]
            return {
                str(p): {
                    str(label): [
                        {"period": str(s["period"]), "usd": float(s["usd"]), "at": str(s["at"])}
                        for s in items
                        if float(s["usd"]) > 0
                    ]
                    for label, items in windows.items()
                }
                for p, windows in samples.items()
            }
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    def _kept(self, provider: str, label: str) -> list[float]:
        values = [s["usd"] for s in self._data.get(provider, {}).get(label, ())]
        if len(values) < MIN_SAMPLES:
            return values
        middle = statistics.median(values)
        return [v for v in values if middle / OUTLIER_FACTOR <= v <= middle * OUTLIER_FACTOR]

    def rates(self, provider: str) -> dict[str, float]:
        """USD per 100% by window label, only for windows with `MIN_SAMPLES` usable periods."""
        out: dict[str, float] = {}
        for label in self._data.get(provider, {}):
            kept = self._kept(provider, label)
            if len(kept) >= MIN_SAMPLES:
                out[label] = statistics.median(kept)
        return out

    def record(
        self, provider: str, label: str, period: str, usd_per_100: float, now: datetime
    ) -> bool:
        """Stores the sample of a window period (replacing the same period's earlier one).
        Returns whether the file changed."""
        if usd_per_100 <= 0:
            return False
        items = self._data.setdefault(provider, {}).setdefault(label, [])
        others = [s["usd"] for s in items if s["period"] != period]
        if len(others) >= MIN_SAMPLES:
            middle = statistics.median(others)
            if not middle / OUTLIER_FACTOR <= usd_per_100 <= middle * OUTLIER_FACTOR:
                return False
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

    def _write(self) -> None:
        payload = json.dumps({"version": 1, "samples": self._data}, ensure_ascii=False, indent=1)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with contextlib.suppress(OSError):  # a read-only home: the session still learns
            write_private_bytes(tmp, payload.encode("utf-8"))
            os.replace(tmp, self.path)
