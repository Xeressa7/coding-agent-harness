"""update_plan: modelin iş planını yazdığı araç (Codex'teki update_plan, Claude Code'daki todo).

Plan dışarıda hiçbir şeyi değiştirmez; modelin "ne yapacağım, neredeyim" diye
düşündüğünü görünür kılar. Her çağrı planın tamamını yeniden yazar; araç son
hâlini tutar ve ölçüm olarak kayda geçirir. Zaman çizelgesi planın adım adım
nasıl ilerlediğini buradan çizer.
"""

import json
from typing import Any, Literal, cast

from pydantic import BaseModel, Field, model_validator

from openhood.tools.base import StrictParams, Tool, ToolOutput

StepStatus = Literal["pending", "in_progress", "completed"]
_MARK = {"pending": "[ ]", "in_progress": "[>]", "completed": "[x]"}


class PlanStep(BaseModel):
    step: str = Field(min_length=1, description="Short description of the step")
    status: StepStatus = Field(description="pending, in_progress or completed")


class UpdatePlanParams(StrictParams):
    steps: list[PlanStep] = Field(min_length=1, description="The whole plan, in order")
    explanation: str | None = Field(default=None, description="Why it changed (optional)")

    @model_validator(mode="before")
    @classmethod
    def accept_aliases(cls, data: Any) -> Any:
        """Models send the steps as `plan`/`todos`/`items` or as a JSON string."""
        if not isinstance(data, dict):
            return data
        data = dict(cast(dict[str, Any], data))
        if "steps" not in data:
            for alias in ("plan", "todos", "items"):
                if alias in data:
                    data["steps"] = data.pop(alias)
                    break
        if isinstance(data.get("steps"), str):
            try:
                data["steps"] = json.loads(data["steps"])
            except json.JSONDecodeError as e:
                raise ValueError(f"steps is not a valid JSON list: {e.msg}") from e
        return data

    @model_validator(mode="after")
    def one_step_at_a_time(self) -> "UpdatePlanParams":
        if sum(s.status == "in_progress" for s in self.steps) > 1:
            raise ValueError("At most one step can be in_progress at a time.")
        return self


class UpdatePlan(Tool[UpdatePlanParams]):
    name = "update_plan"
    description = (
        "Writes or updates your plan for multi-step work: each step is pending, in_progress "
        "or completed. Send the whole plan every time; keep exactly one step in_progress "
        "at a time. Do not use it for simple single-step work."
    )
    params_model = UpdatePlanParams
    category = "plan"

    def __init__(self) -> None:
        self.steps: list[PlanStep] = []

    def describe(self, params: UpdatePlanParams) -> str:
        done = sum(s.status == "completed" for s in params.steps)
        return f"{done}/{len(params.steps)} adım tamam"

    async def run(self, params: UpdatePlanParams) -> ToolOutput:
        self.steps = list(params.steps)
        done = sum(s.status == "completed" for s in self.steps)
        current = next((s.step for s in self.steps if s.status == "in_progress"), None)
        lines = [f"{_MARK[s.status]} {s.step}" for s in self.steps]
        if params.explanation:
            lines.insert(0, f"Note: {params.explanation}")
        summary = f"{done}/{len(self.steps)} tamam" + (f" · şimdi: {current}" if current else "")
        return ToolOutput(
            "Plan updated.\n" + "\n".join(lines),
            summary=summary,
            details={
                "steps": [s.model_dump() for s in self.steps],
                "completed": done,
                "total": len(self.steps),
                "current": current,
            },
        )
