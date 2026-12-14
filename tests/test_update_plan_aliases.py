import json

import pytest
from pydantic import ValidationError

from openhood.tools.update_plan import UpdatePlanParams

STEPS = [{"step": "a", "status": "pending"}, {"step": "b", "status": "in_progress"}]


@pytest.mark.parametrize("key", ["steps", "plan", "todos", "items"])
def test_aliases_and_json_string_are_accepted(key: str) -> None:
    for value in (STEPS, json.dumps(STEPS)):
        params = UpdatePlanParams.model_validate({key: value})
        assert [s.step for s in params.steps] == ["a", "b"]


def test_invalid_json_string_gives_a_clear_error() -> None:
    with pytest.raises(ValidationError, match="not a valid JSON list"):
        UpdatePlanParams.model_validate({"plan": "not json"})
