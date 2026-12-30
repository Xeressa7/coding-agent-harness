"""PR-3 protocol and frozen manifest compliance tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from openhood.core import crew_tradeoff
from openhood.core.capability import CapabilityFacts
from openhood.core.crew_proposal import PROPOSAL_ROLES
from openhood.scenario.schema import list_scenarios, load_models, load_providers
from openhood.scenario.snapshot import load_snapshot
from openhood.scenario.synthetic import manifest as m

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL_PATH = ROOT / "reports" / "crew-optimizer-pr3-2026-12-30" / "protokol.md"
PROTOCOL_V11_PATH = ROOT / "reports" / "crew-optimizer-pr3-2026-12-30" / "protokol-v1.1.md"
GAP_PATH = ROOT / "reports" / "crew-optimizer-pr3-2026-12-30" / "gap-envanteri.md"

EXPECTED_FACTORIAL_IDS = (
    "syn-f01-nar-shd-low-loose",
    "syn-f02-nar-shd-low-constr",
    "syn-f03-nar-shd-high-loose",
    "syn-f04-nar-shd-high-constr",
    "syn-f05-nar-dst-low-loose",
    "syn-f06-nar-dst-low-constr",
    "syn-f07-nar-dst-high-loose",
    "syn-f08-nar-dst-high-constr",
    "syn-f09-walt-shd-low-loose",
    "syn-f10-walt-shd-low-constr",
    "syn-f11-walt-shd-high-loose",
    "syn-f12-walt-shd-high-constr",
    "syn-f13-walt-dst-low-loose",
    "syn-f14-walt-dst-low-constr",
    "syn-f15-walt-dst-high-loose",
    "syn-f16-walt-dst-high-constr",
    "syn-f17-calt-shd-low-loose",
    "syn-f18-calt-shd-low-constr",
    "syn-f19-calt-shd-high-loose",
    "syn-f20-calt-shd-high-constr",
    "syn-f21-calt-dst-low-loose",
    "syn-f22-calt-dst-low-constr",
    "syn-f23-calt-dst-high-loose",
    "syn-f24-calt-dst-high-constr",
)
EXPECTED_PAIR_IDS = (
    "syn-e1-control",
    "syn-e1-intervention",
    "syn-e2-control",
    "syn-e2-intervention",
    "syn-e3-control",
    "syn-e3-intervention",
    "syn-e4-control",
    "syn-e4-intervention",
)

EXPECTED_PROFILE_DIGESTS = {
    "L": "d05457e95f74605d85fcdedd915abe57b6049516e01fde090be9d8613c8da862",
    "K": "397ee214343fab557621fa8472baaa95253134e72a711a906903a8a6c4f05f9f",
    "W": "38afc8a63efee69ba6d7f0c3e9027d70f1e80dd4df81298c78354b1208a74173",
    "A(2000)": "587871e54d453959caa62e9dca558aa2be7163bc71d3d0e2b89a0542e1f60418",
    "A(4000)": "a3677487f5c8130a5f186b317a14290e3951abf12b9339981098fda9ce59a3af",
    "A(6000)": "c5d4de60015bfa1427f33c6c9684b6bcd28aed1b552ceec7c0392337ba021329",
    "A(8000)": "ba14cff787164d77fb73228cca1807fd6178327a98fe50008560505df9a255f2",
    "A(10000)": "f6f6dae45d0e191be2eb068e0c67263bbc9d4b819d8c04d3453f96d64c0dc943",
    "R(2000)": "4a2565cebb192082fe65de4900e56aee57f55ed07b2ca97459abb6eb55523547",
    "R(4000)": "13c6e1538d85e7bdf93173129bd89ca33f55572f4c1fcf2b54c91accce53d2a9",
    "R(6000)": "444627c624d52d6dd1b60dc21d48efe246fef390c3e6b97345cd4b944cec4bb8",
    "R(8000)": "86f5570f1a6aad1458cb0d8cb4c1bf572e4a2180cc684c97bfabdfad1132bb4f",
}
EXPECTED_AXIS_CODES = {
    ("narrow", "shared", "lower", "loose"): "nar-shd-low-loose",
    ("narrow", "shared", "lower", "constrained"): "nar-shd-low-constr",
    ("narrow", "shared", "higher", "loose"): "nar-shd-high-loose",
    ("narrow", "shared", "higher", "constrained"): "nar-shd-high-constr",
    ("narrow", "distinct", "lower", "loose"): "nar-dst-low-loose",
    ("narrow", "distinct", "lower", "constrained"): "nar-dst-low-constr",
    ("narrow", "distinct", "higher", "loose"): "nar-dst-high-loose",
    ("narrow", "distinct", "higher", "constrained"): "nar-dst-high-constr",
    ("worker_alternative", "shared", "lower", "loose"): "walt-shd-low-loose",
    ("worker_alternative", "shared", "lower", "constrained"): "walt-shd-low-constr",
    ("worker_alternative", "shared", "higher", "loose"): "walt-shd-high-loose",
    ("worker_alternative", "shared", "higher", "constrained"): "walt-shd-high-constr",
    ("worker_alternative", "distinct", "lower", "loose"): "walt-dst-low-loose",
    ("worker_alternative", "distinct", "lower", "constrained"): "walt-dst-low-constr",
    ("worker_alternative", "distinct", "higher", "loose"): "walt-dst-high-loose",
    ("worker_alternative", "distinct", "higher", "constrained"): "walt-dst-high-constr",
    ("other_critical_alternative", "shared", "lower", "loose"): "calt-shd-low-loose",
    ("other_critical_alternative", "shared", "lower", "constrained"): "calt-shd-low-constr",
    ("other_critical_alternative", "shared", "higher", "loose"): "calt-shd-high-loose",
    ("other_critical_alternative", "shared", "higher", "constrained"): "calt-shd-high-constr",
    ("other_critical_alternative", "distinct", "lower", "loose"): "calt-dst-low-loose",
    ("other_critical_alternative", "distinct", "lower", "constrained"): "calt-dst-low-constr",
    ("other_critical_alternative", "distinct", "higher", "loose"): "calt-dst-high-loose",
    ("other_critical_alternative", "distinct", "higher", "constrained"): "calt-dst-high-constr",
}


@pytest.fixture(scope="module")
def suite() -> m.SyntheticSuite:
    return m.load_suite()


def test_manifest_file_is_explicit_and_protocol_frozen(suite: m.SyntheticSuite) -> None:
    assert m.SUITE_FILE.is_file()
    assert m.SUITE_FILE.name == "suite.json"
    raw = json.loads(m.SUITE_FILE.read_text(encoding="utf-8"))
    assert raw["suite_id"] == "synthetic-suite-v1"
    assert raw["suite_version"] == "synthetic-suite-v1"
    assert raw["suite_schema_version"] == "synthetic-suite-schema-v1"
    assert raw["protocol_version"] == "crew-optimizer-pr3-protocol-v1.1"
    assert raw["protocol_commit"] == "6c7efe0"
    assert raw["protocol_sha256"] == hashlib.sha256(PROTOCOL_V11_PATH.read_bytes()).hexdigest()
    assert raw["protocol_v1_version"] == "crew-optimizer-pr3-protocol-v1"
    assert raw["protocol_v1_commit"] == "3fda3c9"
    assert raw["protocol_v1_sha256"] == hashlib.sha256(PROTOCOL_PATH.read_bytes()).hexdigest()
    assert raw["suite_label"] == (
        "Independently constructed, protocol-frozen synthetic evaluation suite."
    )
    assert raw["manifest_sha256"] == m.manifest_hash(suite)
    assert raw["result_fingerprint"] is None
    assert len(raw["scenarios"]) == 32
    assert raw["profile_definitions"] and len(raw["profile_definitions"]) == 12


def test_protocol_documents_required_statements() -> None:
    text = PROTOCOL_PATH.read_text(encoding="utf-8")
    assert "Independently constructed, protocol-frozen synthetic evaluation suite." in text
    assert (
        "Worker role-fit is a declared scoring proxy, not an empirically calibrated measure of "
        "task success or output quality."
    ) in text
    assert "synthetic-suite-v1" in text
    assert "crew-optimizer-pr3-protocol-v1" in text
    assert "2500" in text and "4141" in text and "4000" in text  # documented as forbidden inputs
    assert GAP_PATH.read_text(encoding="utf-8").count("ASSURANCE_GAP_ORDER") >= 1
    errata = PROTOCOL_V11_PATH.read_text(encoding="utf-8")
    assert "protokol v1.1" in errata
    assert "3fda3c9" in errata
    assert "ZERO_FIT_LOSS" in errata and "FIT_IMPROVEMENT_AVAILABLE" in errata
    assert "unexplained_exclusions" in errata
    assert "not_a_new_golden" in errata
    assert "designated_candidates_note" in errata


def test_scenario_id_set_and_count(suite: m.SyntheticSuite) -> None:
    ids = {record.scenario_id for record in suite.records}
    expected = set(EXPECTED_FACTORIAL_IDS) | set(EXPECTED_PAIR_IDS)
    assert ids == expected
    assert len(ids) == 32
    assert tuple(suite.manifest["scenario_ids"]) == tuple(sorted(expected))
    assert [record.scenario_id for record in suite.records] == sorted(expected)
    assert set(m.FACTORIAL_IDS) == set(EXPECTED_FACTORIAL_IDS)
    assert set(m.PAIR_IDS) == set(EXPECTED_PAIR_IDS)


def test_factorial_grid_is_complete_3x2x2x2(suite: m.SyntheticSuite) -> None:
    expected_grid = {
        (topology, identity, fit, resource)
        for topology in ("narrow", "worker_alternative", "other_critical_alternative")
        for identity in ("shared", "distinct")
        for fit in ("lower", "higher")
        for resource in ("loose", "constrained")
    }
    seen: set[tuple[str, str, str, str]] = set()
    factorial_entries = [
        record for record in suite.records if record.scenario_family == "factorial"
    ]
    assert len(factorial_entries) == 24
    for record in factorial_entries:
        axes = record.axis_values
        assert set(axes) == {
            "candidate_topology",
            "critical_role_identity",
            "worker_fit_input",
            "resource_pressure",
        }
        key = (
            axes["candidate_topology"],
            axes["critical_role_identity"],
            axes["worker_fit_input"],
            axes["resource_pressure"],
        )
        seen.add(key)
        suffix = EXPECTED_AXIS_CODES[key]
        assert record.scenario_id == f"syn-f{len(seen):02d}-{suffix}"
        assert record.source_template_id == "factorial-template-v1"
    assert seen == expected_grid
    assert len(seen) == 24


def test_factorial_input_side_axes_match_protocol_table(suite: m.SyntheticSuite) -> None:
    for record in suite.records:
        if record.scenario_family != "factorial":
            continue
        axes = record.axis_values
        model_ids = set(record.models)
        declared = record.declared_candidates
        worker_id = declared["worker_candidate"]
        main_id = declared["main_candidate"]
        assert declared["reviewer_candidate"] == "vega-review"
        if axes["critical_role_identity"] == "shared":
            assert main_id == worker_id
            assert (
                worker_id
                == f"solaris-shared-{'low' if axes['worker_fit_input'] == 'lower' else 'high'}"
            )
            assert declared["critical_identity_relation"] == "same_id"
        else:
            assert main_id == "solaris-main-1"
            assert (
                worker_id
                == f"solaris-worker-{'low' if axes['worker_fit_input'] == 'lower' else 'high'}"
            )
            assert main_id != worker_id
            assert declared["critical_identity_relation"] == "distinct_ids"
        assert set(record.declared_candidates) == {
            "main_candidate",
            "worker_candidate",
            "reviewer_candidate",
            "critical_identity_relation",
        }
        assert record.designated_candidates_note == m.DESIGNATED_CANDIDATES_NOTE
        assert "eligible" in record.designated_candidates_note.lower()
        assert "may differ" in record.designated_candidates_note.lower()
        expected_models = {main_id, worker_id, "vega-review"}
        if axes["candidate_topology"] == "worker_alternative":
            expected_models.add("solaris-worker-alt")
        if axes["candidate_topology"] == "other_critical_alternative":
            expected_models.add("orion-review")
        assert model_ids == expected_models
        assert set(record.providers) == {"synlab-meter"}
        provider = record.providers["synlab-meter"]
        assert provider.kind == "metered"
        assert set(provider.models) == model_ids
        # Resource pressure changes only the designated worker row price.
        worker_model = record.models[worker_id]
        if axes["resource_pressure"] == "constrained":
            assert worker_model.price == (5.0, 0.5, 25.0)
        else:
            assert worker_model.price == (1.0, 0.1, 4.0)
        if main_id != worker_id:
            assert record.models[main_id].price == (2.0, 0.2, 10.0)
        # Documented bench vectors are explicit input-side model facts.
        expected_vector = None
        if worker_id.endswith("low") or main_id.endswith("low"):
            expected_vector = (55.0, 55.0, 50.0)
        if worker_id.endswith("high") or main_id.endswith("high"):
            expected_vector = (59.75, 34.75, 74.75)
        assert expected_vector is not None
        bench = record.models[worker_id].bench
        assert bench is not None
        assert (
            bench["aa_intelligence"],
            bench["aa_coding_agent"],
            bench["terminal_bench"],
        ) == expected_vector
        assert bench["design_arena_elo"] == 1330.0
        assert bench["design_arena_categories"] == 10
        assert record.interaction_notes


def test_pair_metadata_and_axis_values(suite: m.SyntheticSuite) -> None:
    pairs = [record for record in suite.records if record.scenario_family == "evidence_pair"]
    assert len(pairs) == 8
    expected = {
        "syn-e1-control": ("E1", "control", "cost_known", True, "models.aster-worker.price"),
        "syn-e1-intervention": (
            "E1",
            "intervention",
            "cost_known",
            False,
            "models.aster-worker.price",
        ),
        "syn-e2-control": ("E2", "control", "worker_scored", True, "models.brine-worker.bench"),
        "syn-e2-intervention": (
            "E2",
            "intervention",
            "worker_scored",
            False,
            "models.brine-worker.bench",
        ),
        "syn-e3-control": (
            "E3",
            "control",
            "quota_readable",
            True,
            "scenario.providers.px-e3-sub.windows",
        ),
        "syn-e3-intervention": (
            "E3",
            "intervention",
            "quota_readable",
            False,
            "scenario.providers.px-e3-sub.windows",
        ),
        "syn-e4-control": (
            "E4",
            "control",
            "reviewer_admissible",
            True,
            "models.zephyr-review.bench",
        ),
        "syn-e4-intervention": (
            "E4",
            "intervention",
            "reviewer_admissible",
            False,
            "models.zephyr-review.bench",
        ),
    }
    for record in pairs:
        pair_id, role, axis, state, path = expected[record.scenario_id]
        assert record.axis_values == {
            "pair_id": pair_id,
            "role": role,
            "evidence_axis": axis,
            "evidence_state": state,
        }
        assert record.source_template_id == f"pair-template-{pair_id}-v1"
        assert record.declared_candidates["critical_identity_relation"] == "distinct_ids"
        assert record.matched_pair is not None
        assert record.matched_pair.pair_id == pair_id
        assert record.matched_pair.role == role
        assert record.matched_pair.changed_input_path == path
        assert record.scenario_body["capability_mode"] == "synthetic"
        assert record.scenario_body["web"] is False
        assert record.scenario_body["held"] == []
        assert record.scenario_body["handover_stage"] == "none"
        assert record.scenario_body["fallbacks"] == {}
        assert record.scenario_body["roles"] == {}
        assert record.scenario_body["fallback_policy"] == {}
        assert record.scenario_body["now"] == "2026-12-30T12:00:00Z"


def test_manifest_mandatory_fields_and_provenance(suite: m.SyntheticSuite) -> None:
    required = {
        "scenario_id",
        "suite_id",
        "suite_version",
        "suite_schema_version",
        "scenario_family",
        "axis_values",
        "source_template_id",
        "declared_candidates",
        "designated_candidates_note",
        "models",
        "providers",
        "evidence_availability",
        "matched_pair",
        "interaction_notes",
        "input_fingerprint",
        "structural_fingerprint",
        "synthetic_provenance",
    }
    for record in suite.records:
        assert required <= set(record.raw)
        assert len(record.input_fingerprint) == 64
        assert len(record.structural_fingerprint) == 64
        assert record.designated_candidates_note == m.DESIGNATED_CANDIDATES_NOTE
        assert set(record.evidence_availability) == {
            "cost_known",
            "worker_scored",
            "quota_readable",
            "reviewer_admissible",
        }
        provenance = record.synthetic_provenance
        assert provenance["source"] == "synthetic-protocol-v1"
        assert provenance["no_production_records"] is True
        assert provenance["no_frozen_scenario_copy"] is True
        assert provenance["regret_values_not_inputs"] is True
        assert provenance["generator_version"] == "synthetic-suite-v1"
        assert provenance["protocol_version"] == "crew-optimizer-pr3-protocol-v1.1"
        assert provenance["protocol_commit"] == "6c7efe0"
        assert provenance["protocol_v1_commit"] == "3fda3c9"
        for model in record.models.values():
            assert model.synthetic is True
            assert model.bench_source == "synthetic-scenario"
            assert model.context == 200000
            assert model.inputs == ("text", "image")
            assert model.efforts == ("low", "medium", "high")
            assert model.training is False
            assert (
                model.raw.get("synthetic_provenance", {}).get("source") == "synthetic-protocol-v1"
            )


def test_profile_digests_exact_12_and_drift_free(suite: m.SyntheticSuite) -> None:
    digests = m.profile_definition_digests()
    assert digests == EXPECTED_PROFILE_DIGESTS
    assert len(digests) == 12
    assert len(crew_tradeoff.UNIQUE_PROFILES) == 12
    declared = {
        item["profile_id"]: item["profile_digest"] for item in suite.manifest["profile_definitions"]
    }
    assert declared == EXPECTED_PROFILE_DIGESTS
    for profile in crew_tradeoff.UNIQUE_PROFILES:
        assert crew_tradeoff.profile_digest(profile) == EXPECTED_PROFILE_DIGESTS[profile.profile_id]


def test_regret_centi_levels_are_not_fixture_inputs(suite: m.SyntheticSuite) -> None:
    forbidden = {2500, 4141, 4000}
    scores: set[int] = set()
    seen_models: set[str] = set()
    for record in suite.records:
        for model_id, model in record.models.items():
            if model_id in seen_models:
                continue
            seen_models.add(model_id)
            assert model.bench is not None
            bench = model.bench
            facts = CapabilityFacts(
                model=model_id,
                aa_intelligence=bench["aa_intelligence"],
                aa_coding_agent=bench["aa_coding_agent"],
                terminal_bench=bench["terminal_bench"],
            )
            for role in PROPOSAL_ROLES:
                score = facts.role_score(role)
                if score is not None:
                    scores.add(int(round(score * 100)))
            core = facts.core_score()
            if core is not None:
                scores.add(int(round(core * 100)))
    assert not scores.intersection(forbidden)
    # No raw manifest model bench or price vector uses those centi values as direct numbers.
    for record in suite.records:
        for model in record.models.values():
            if model.bench is not None:
                for value in model.bench.values():
                    assert float(value) not in {2500.0, 4141.0, 4000.0}
            if model.price is not None:
                for value in model.price:
                    assert value not in {2500.0, 41.41, 40.0}


def test_manifest_rejects_production_collisions_and_tampering(suite: m.SyntheticSuite) -> None:
    production_models = set(load_models())
    snapshot_models = set(load_snapshot().models)
    production_providers = set(load_providers())
    frozen_scenarios = set(list_scenarios())
    manifest_models = {model_id for record in suite.records for model_id in record.models}
    manifest_providers = {
        provider_id for record in suite.records for provider_id in record.providers
    }
    manifest_scenarios = {record.scenario_id for record in suite.records}
    assert not manifest_models.intersection(production_models)
    assert not manifest_models.intersection(snapshot_models)
    assert not manifest_providers.intersection(production_providers)
    assert not manifest_scenarios.intersection(frozen_scenarios)

    tampered: dict[str, Any] = json.loads(m.SUITE_FILE.read_text(encoding="utf-8"))
    tampered["manifest_sha256"] = "0" * 64
    with pytest.raises(m.ManifestError):
        m.validate_manifest(tampered)

    cloned: dict[str, Any] = json.loads(m.SUITE_FILE.read_text(encoding="utf-8"))
    cloned["scenarios"][0]["scenario_id"] = "syn-tampered"
    with pytest.raises(m.ManifestError):
        m.validate_manifest(cloned)

    duplicate: dict[str, Any] = json.loads(m.SUITE_FILE.read_text(encoding="utf-8"))
    duplicate["scenarios"][1]["structural_fingerprint"] = duplicate["scenarios"][0][
        "structural_fingerprint"
    ]
    with pytest.raises(m.ManifestError):
        m.validate_manifest(duplicate)


def test_synthetic_scenarios_invisible_to_default_lab_loaders(suite: m.SyntheticSuite) -> None:
    assert not set(list_scenarios()).intersection({record.scenario_id for record in suite.records})
    assert all(
        provider_id not in load_providers()
        for provider_id in {
            provider_id for record in suite.records for provider_id in record.providers
        }
    )
