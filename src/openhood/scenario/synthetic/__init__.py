"""Lab-only PR-3 synthetic evaluation suite package (never imported by production)."""

from __future__ import annotations

from openhood.scenario.synthetic.manifest import (
    CREATED_AT,
    DESIGNATED_CANDIDATES_NOTE,
    FIXED_NOW,
    PROTOCOL_COMMIT,
    PROTOCOL_SHA256,
    PROTOCOL_V1_COMMIT,
    PROTOCOL_V1_SHA256,
    PROTOCOL_V1_VERSION,
    PROTOCOL_VERSION,
    SUITE_ID,
    SUITE_SCHEMA_VERSION,
    SUITE_VERSION,
    SyntheticSuite,
    load_suite,
)

__all__ = [
    "CREATED_AT",
    "DESIGNATED_CANDIDATES_NOTE",
    "FIXED_NOW",
    "PROTOCOL_COMMIT",
    "PROTOCOL_SHA256",
    "PROTOCOL_V1_COMMIT",
    "PROTOCOL_V1_SHA256",
    "PROTOCOL_V1_VERSION",
    "PROTOCOL_VERSION",
    "SUITE_ID",
    "SUITE_SCHEMA_VERSION",
    "SUITE_VERSION",
    "SyntheticSuite",
    "load_suite",
]
