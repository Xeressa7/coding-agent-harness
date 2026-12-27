"""Plan table: what each provider's plan looks like, as data.

A built-in table ships in `data/plans.toml`; the user's own file overrides it field by field per
provider. A broken user file never breaks the chat: the built-in table stays in force and the
problems are listed for the advisor to show. Pure data and parsing, no model or network call.
"""

import re
import tomllib
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

BUILTIN_PATH = Path(__file__).parent / "data" / "plans.toml"
Kind = Literal["subscription", "metered", "local"]
_SPAN = re.compile(r"^\d+(?:\.\d+)?[hdw]$")  # 5h, 7d, 4w
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Window(_Strict):
    label: str = Field(min_length=1)  # as the provider's usage endpoint names it
    span: str  # length: 5h, 7d, 4w
    share: float | None = Field(default=None, gt=0, le=1)  # fraction of the monthly allowance

    @field_validator("span")
    @classmethod
    def _span(cls, value: str) -> str:
        if not _SPAN.match(value):
            raise ValueError("expected a length like 5h, 7d or 4w")
        return value


class Allowance(_Strict):
    usd: float | None = Field(default=None, gt=0)  # monthly allowance at list price
    pct: float | None = Field(default=None, gt=0, le=100)  # percent of the plan's `monthly_usd`

    @model_validator(mode="after")
    def _one(self) -> "Allowance":
        if (self.usd is None) == (self.pct is None):
            raise ValueError("give exactly one of usd or pct")
        return self


class Tiers(_Strict):
    strong: str = Field(min_length=1)
    balanced: str = Field(min_length=1)
    cheap: str = Field(min_length=1)

    def as_dict(self) -> dict[str, str]:
        return {"strong": self.strong, "balanced": self.balanced, "cheap": self.cheap}


class ProviderPlan(_Strict):
    kind: Kind
    monthly_usd: float | None = Field(default=None, gt=0)
    windows: tuple[Window, ...] = ()
    models: dict[str, Allowance] = {}
    tiers: Tiers | None = None
    notes: str = ""

    @model_validator(mode="after")
    def _consistent(self) -> "ProviderPlan":
        if self.monthly_usd is None and any(a.pct is not None for a in self.models.values()):
            raise ValueError("a pct allowance needs monthly_usd")
        labels = [w.label for w in self.windows]
        if len(set(labels)) != len(labels):
            raise ValueError("window labels must be unique")
        return self

    def allowances(self) -> dict[str, float]:
        """Monthly allowance per model in USD."""
        return {
            m: a.usd if a.usd is not None else (self.monthly_usd or 0.0) * (a.pct or 0.0) / 100
            for m, a in self.models.items()
        }


class PlanTable(_Strict):
    updated: str  # date of the built-in tables, YYYY-MM-DD
    leader_order: tuple[str, ...] = ()
    providers: dict[str, ProviderPlan] = {}

    @field_validator("updated")
    @classmethod
    def _date(cls, value: str) -> str:
        if not _DATE.match(value):
            raise ValueError("expected YYYY-MM-DD")
        return value

    def allowances(self) -> dict[str, dict[str, float]]:
        return {p: plan.allowances() for p, plan in self.providers.items() if plan.models}

    def window_fractions(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for plan in self.providers.values():
            if plan.models:
                out.update({w.label: w.share for w in plan.windows if w.share is not None})
        return out

    def subscriptions(self) -> tuple[str, ...]:
        return tuple(p for p, plan in self.providers.items() if plan.kind == "subscription")

    def kind_of(self, provider: str) -> Kind | None:
        plan = self.providers.get(provider)
        return plan.kind if plan else None


@dataclass(frozen=True)
class Loaded:
    table: PlanTable
    problems: tuple[str, ...] = ()
    leader_order_is_user: bool = False
    user_providers: frozenset[str] = field(default_factory=lambda: frozenset())
    # provider -> models whose allowance the user's file sets: these win over live data
    user_models: dict[str, frozenset[str]] = field(default_factory=lambda: {})


def _builtin_raw() -> dict[str, Any]:
    return tomllib.loads(BUILTIN_PATH.read_text(encoding="utf-8"))


def load_builtin() -> PlanTable:
    return PlanTable.model_validate(_builtin_raw())


def _table(value: Any) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _merge(base: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
    """User fields win per provider; `models` and `tiers` merge entry by entry."""
    merged = deepcopy(base)
    if "leader_order" in user:
        merged["leader_order"] = user["leader_order"]
    given = _table(user.get("providers"))
    for name, raw in given.items():
        mine: dict[str, Any] = merged.setdefault("providers", {}).setdefault(name, {})
        if not isinstance(raw, dict):
            mine["kind"] = raw  # fails validation with a clear message
            continue
        for key, value in _table(raw).items():
            if key in ("models", "tiers") and isinstance(value, dict):
                mine[key] = {**mine.get(key, {}), **value}
            else:
                mine[key] = value
    return merged


def _where(error: ValidationError) -> list[str]:
    return [f"{'.'.join(str(p) for p in e['loc']) or 'file'}: {e['msg']}" for e in error.errors()]


def load(user_path: Path | None = None) -> Loaded:
    """Built-in table with the user's file on top. Never raises: a file that cannot be read or
    does not validate is ignored as a whole and listed in `problems`."""
    builtin = load_builtin()
    if user_path is None or not user_path.is_file():
        return Loaded(builtin)
    try:
        user = tomllib.loads(user_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return Loaded(builtin, (f"{user_path.name}: {exc}",))
    user.pop("updated", None)  # the date describes the built-in tables only
    try:
        table = PlanTable.model_validate(_merge(_builtin_raw(), user))
    except ValidationError as exc:
        return Loaded(builtin, tuple(f"{user_path.name} {line}" for line in _where(exc)))
    given = _table(user.get("providers"))
    models = {p: frozenset(_table(_table(raw).get("models"))) for p, raw in given.items()}
    return Loaded(table, (), "leader_order" in user, frozenset(given), models)


_active = Loaded(load_builtin())


def active() -> Loaded:
    return _active


def activate(loaded: Loaded) -> None:
    global _active
    _active = loaded
