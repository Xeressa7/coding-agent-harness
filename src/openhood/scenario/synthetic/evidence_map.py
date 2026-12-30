# ruff: noqa: E501
"""Layer C versioned evidence map: open product questions remain `Undecided`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

EVIDENCE_MAP_VERSION = "synthetic-evidence-map-v1"
UNDECIDED = "Undecided"

_EVIDENCE_ROWS: tuple[dict[str, Any], ...] = (
    {
        "row_id": "model_independence_worker_fit_loss",
        "question": "What worker-fit loss is model independence worth?",
        "current_evidence": "Synthetic gap-specific opportunity cost",
        "missing_evidence": "Real assurance benefit",
        "decision_status": UNDECIDED,
    },
    {
        "row_id": "missing_reviewer_requirement",
        "question": "Is a missing reviewer a hard requirement?",
        "current_evidence": "Existing outcome semantics and E4 matched pair",
        "missing_evidence": "Product risk policy",
        "decision_status": UNDECIDED,
    },
    {
        "row_id": "unknown_evidence_policy",
        "question": "How should unknown evidence be treated?",
        "current_evidence": "Frozen guardrail behavior and E1-E3 matched pairs",
        "missing_evidence": "Product risk tolerance",
        "decision_status": UNDECIDED,
    },
    {
        "row_id": "task_type_threshold",
        "question": "Does task type require a different threshold?",
        "current_evidence": "Worker-fit sensitivity (no task-type axis in PR-3)",
        "missing_evidence": "Task-success calibration",
        "decision_status": UNDECIDED,
    },
    {
        "row_id": "blocking_acceptability",
        "question": "Is blocking acceptable?",
        "current_evidence": "Profile blocking and selection-status count distribution",
        "missing_evidence": "User and operational cost",
        "decision_status": UNDECIDED,
    },
    {
        "row_id": "cost_increase_acceptability",
        "question": "Is a cost increase acceptable?",
        "current_evidence": "Known cost deltas and cost-rank comparisons",
        "missing_evidence": "Product cost budget",
        "decision_status": UNDECIDED,
    },
)


def build_evidence_map(context: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Return the versioned 6+ row evidence map; never produces a recommendation/ranking."""
    rows = [
        {
            **row,
            "version": EVIDENCE_MAP_VERSION,
        }
        for row in _EVIDENCE_ROWS
    ]
    return {
        "version": EVIDENCE_MAP_VERSION,
        "decision_status_values": [UNDECIDED],
        "row_count": len(rows),
        "rows": rows,
        "evidence_vs_preference_boundary": (
            "Current evidence describes measured behavior in the frozen declared domain; it does "
            "not decide product preferences or thresholds. An Undecided decision status is not a failure."
        ),
        "ranking_or_utility": None,
        "recommended_threshold": None,
    }


__all__ = [
    "EVIDENCE_MAP_VERSION",
    "UNDECIDED",
    "build_evidence_map",
]
