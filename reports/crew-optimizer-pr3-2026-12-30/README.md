# PR-3 — Independently constructed, protocol-frozen synthetic evaluation suite (lab-only evidence report)

**Status:** lab-only evaluation and evidence framework; not production policy, threshold selection or a task-quality validation  
**Suite:** `Independently constructed, protocol-frozen synthetic evaluation suite.`  
**Protocol:** `crew-optimizer-pr3-protocol-v1.1`  
**Protocol commit:** `6c7efe0`  
**Protocol SHA-256:** `e535d3e0a7124d3503e783136815462b580742d2334f598ab4a9833255182872`  
**Superseded protocol (v1):** `crew-optimizer-pr3-protocol-v1` at `3fda3c9` (`7aefbe6f582325213c3db34fe009f3231a4411d5ffc872e98a40462c5c7de240`)  
**Manifest SHA-256:** `491d101013f3f874fc8a1730c9b0dd0bd8c117a7b806a8d297f647b12ac5bc14`  
**Profile definitions SHA-256:** `122e9c5aba6279e014e5617f5c0cc035e5c8c42b24a769f98951e83f5c435570`  
**Result fingerprint:** `48e456f288d48edc55110728f38c529214caac60ab617fa17ed2ec0cd5bf45b5`  
**Evaluation code revision:** `7f549bb`

## 1. Scope and non-goals

This report is the lab-only PR-3 evaluation of the **Independently constructed, protocol-frozen synthetic evaluation suite.** (32 frozen scenarios × 12 frozen unique profiles = 384 evaluations). It measures profile behavior and gap-specific worker-fit opportunity cost within the frozen declared domain.

Required limitation sentence: **Worker role-fit is a declared scoring proxy, not an empirically calibrated measure of task success or output quality.**

Non-goals: no production policy, no new threshold grid or threshold recommendation, no new objective or profile grid, no assurance-gap severity weighting/ranking, no composite utility, no task-type policy, no real task-quality claim, no production config/flag/fallback/schema/API change, and no change to frozen PR-1/PR-2 public contracts. The frozen 17-scenario PR-2 suite and the 32-scenario synthetic suite are reported separately and are never combined into a single success ratio.

## 2. Frozen baseline verification

Canonical full-output comparison against the frozen PR-2 golden artifact: `src/openhood/scenario/data/synthetic/frozen_pr2_golden.json` (source commit `69ac163`). Verification snapshot derived from frozen PR-2 at source commit 69ac163; it is not a new golden artifact.

- Artifact is a verification snapshot, not a new golden: **true** (source commit `69ac163`)
- Canonical full-output SHA-256 match: **true** (`9a6e2887e1a3fc42c2c7455ec5481f4c63e12a811a5c309ca0c7fa6b2b6a5c5e`)
- Per-scenario analysis canonical hash match: **true** (mismatches: -)
- Selection/guardrail canonical hash match: **true** (mismatches: -)
- All frozen invariants match: **true**
- Frozen suite unchanged: **true**

| Invariant | Expected | Actual | Match |
| --- | --- | --- | --- |
| frozen_scenarios | 17 | 17 | true |
| unique_profiles | 12 | 12 | true |
| visible_alias_profiles | 3 | 3 | true |
| frozen_unique_evaluations | 204 | 204 | true |
| legacy_reference | {'FEASIBLE': 6, 'DEGRADED': 10, 'INFEASIBLE': 1, 'INVALID': 0} | {'FEASIBLE': 6, 'DEGRADED': 10, 'INFEASIBLE': 1, 'INVALID': 0} | true |
| legacy_optimizer_L | {'FEASIBLE': 11, 'DEGRADED': 5, 'INFEASIBLE': 1, 'INVALID': 0} | {'FEASIBLE': 11, 'DEGRADED': 5, 'INFEASIBLE': 1, 'INVALID': 0} | true |
| complete_enumeration | 17 | 17 | true |
| optimality_proven | 17 | 17 | true |
| total_admissible_assignments | 2056 | 2056 | true |
| total_known_worker_fit_assignments | 1768 | 1768 | true |
| total_unknown_worker_fit_assignments | 288 | 288 | true |
| scenarios_with_unknown_worker_fit | 4 | 4 | true |
| unknown_worker_fit_scenarios | ['claude-api-local-ollama', 'goat-plus', 'google-ultra-opencode-go', 'plus-google-ultra-claude-api'] | ['claude-api-local-ollama', 'goat-plus', 'google-ultra-opencode-go', 'plus-google-ultra-claude-api'] | true |
| transitions_degraded_to_feasible | 5 | 5 | true |
| transition_scenarios | ['claude-api-opencode-go', 'goat-opencode-go-claude-api', 'plus-opencode-go-cold', 'plus-opencode-go-tight-quota', 'pro200-opencode-go'] | ['claude-api-opencode-go', 'goat-opencode-go-claude-api', 'plus-opencode-go-cold', 'plus-opencode-go-tight-quota', 'pro200-opencode-go'] | true |
| transition_min_regret_centi | {'claude-api-opencode-go': 2500, 'goat-opencode-go-claude-api': 2500, 'plus-opencode-go-cold': 4141, 'plus-opencode-go-tight-quota': 4141, 'pro200-opencode-go': 4141} | {'claude-api-opencode-go': 2500, 'goat-opencode-go-claude-api': 2500, 'plus-opencode-go-cold': 4141, 'plus-opencode-go-tight-quota': 4141, 'pro200-opencode-go': 4141} | true |
| positive_exact_minimum_regret | 5/5 | 5/5 | true |
| regret_2500_cases | 2 | 2 | true |
| regret_4141_cases | 3 | 3 | true |
| L_reaches_best_known_feasible | 11/11 | 11/11 | true |
| objective_selection_gap | 0/11 | 0/11 | true |
| L_vs_K_selection_difference_scenarios | 1 | 1 | true |
| L_vs_K_difference_scenario_names | ['google-ultra-opencode-go'] | ['google-ultra-opencode-go'] | true |
| L_reaches_Fs_star_feasible_selections | 11 | 11 | true |
| total_feasible_assignments | 988 | 988 | true |
| total_degraded_assignments | 1068 | 1068 | true |
| total_known_feasible_assignments | 940 | 940 | true |
| total_unknown_feasible_assignments | 48 | 48 | true |
| total_comparable_cost_assignments | 1448 | 1448 | true |
| total_incomparable_cost_assignments | 608 | 608 | true |

Frozen PR-2 remains 17 scenarios / 204 unique evaluations (plus 3 visible alias profiles) and is reported only as baseline verification; it is not merged with the synthetic 384.

## 3. Synthetic protocol and provenance

- Suite version / schema: `synthetic-suite-v1` / `synthetic-suite-schema-v1`
- Protocol: `crew-optimizer-pr3-protocol-v1.1` at commit `6c7efe0` (`e535d3e0a7124d3503e783136815462b580742d2334f598ab4a9833255182872`). Protocol v1.1 is a corrected protocol frozen after internal evaluation and before publication; it is not an independent preregistration and does not claim that no results were seen before the correction.
- Protocol v1.1 errata supersedes v1: v1 was `crew-optimizer-pr3-protocol-v1` at commit `3fda3c9` (`7aefbe6f582325213c3db34fe009f3231a4411d5ffc872e98a40462c5c7de240`). v1 internal results are superseded and invalid; v1.1 is a corrected protocol frozen before publication after internal evaluation, not an independent preregistration.
- Candidate semantics (v1.1): `candidate_topology` is pool composition, not role admissibility; every row in the attached provider pool is eligible for main, worker and reviewer roles. `declared_candidates` names designated seed rows only; selected roles may differ from the designated seeds.
- Designated-candidate note carried by every manifest record: All rows in the attached provider pool are eligible candidates for the critical roles main, worker and reviewer. declared_candidates names designated seed rows only; selected main, worker and reviewer roles may differ from the designated seeds.
- Manifest SHA-256: `491d101013f3f874fc8a1730c9b0dd0bd8c117a7b806a8d297f647b12ac5bc14`; profile definitions SHA-256: `122e9c5aba6279e014e5617f5c0cc035e5c8c42b24a769f98951e83f5c435570`
- Result fingerprint: `48e456f288d48edc55110728f38c529214caac60ab617fa17ed2ec0cd5bf45b5`; evaluation code revision: `7f549bb`; evaluation code dirty at run: `false`
- Manifest is an explicit repository JSON file with 24 factorial cells (`factorial-template-v1`: 3×2×2×2 axes) and 4 matched evidence pairs (`pair-template-E1-v1`…`E4-v1`, 8 scenarios). No random sampling or seed is used.
- Levels are input-side definitions only: candidate pool composition, model id/family relationship, documented bench vectors, price/list input, scenario window usage, subscription allowances and provider model lists. PR-2 regret values are not fixture inputs.
- All 32 scenarios use `capability_mode=synthetic`, `web=false`, empty held/roles/fallbacks/fallback policy, `handover_stage=none`, and fixed `now=2026-12-30T12:00:00Z`.
- Synthetic model IDs use a separate family prefix namespace and are materialized directly as `ModelSpec(synthetic=True, bench_source='synthetic-scenario', evidence=(...))`; production providers/models/snapshot/lab records are not used and default `scenario list/run` do not see them.
- Provenance flags: `no_production_records=true`, `no_frozen_scenario_copy=true`, `regret_values_not_inputs=true`, generator version `synthetic-suite-v1`.

## 4. Structural coverage

- Manifest size: **32**; unique IDs: **32**; factorial cells: **24/24**; matched pairs: **4** (**8** scenarios)
- Synthetic structural fingerprints: unique **32/32**; intra-suite exact duplicates: **0**
- Frozen 17 structural fingerprints: unique **17/17**; exact duplicates vs frozen suite: **0**
- Zero exact structural duplicate gate: **true**
- Profile count: **12**; profile definition drift: **0** (mismatched profile ids: -; compared manifest-declared digests against current profile_definition_digests())
- Input fingerprint count (unique): **True/32**; input fingerprint count value: **32**
- Zero exact structural duplicates is required. Structural similarity is not required to be zero; descriptive feature distributions are reported below without claiming independence from frozen designs.
- Synthetic model-count distribution: {'2': 4, '3': 20, '4': 8}; frozen model-count distribution: {'1': 1, '2': 1, '3': 1, '4': 1, '6': 5, '9': 2, '10': 6}
- Synthetic provider-count distribution: {'1': 30, '2': 2}

## 5. Profile-by-profile results

Layer A reports each of the 12 frozen unique profiles separately; no profile ranking or composite success ratio is produced. Every delta/comparison record carries target, explicit `reference_type`/`reference_id` (`legacy_reference`, `profile:L`, `profile:K`, or the named boundary/constraint), `suite`, `scenario_set`, eligible denominator, exclusions, direction and unit.

| Profile | Sel F | Sel D | Base I | Evidence blocked | Guardrail blocked | Blocked total | Min fit | Median fit | Max fit | Diff vs L | Positive regret | Regret denom | PROVEN | NOT_APPLICABLE | NOT_PROVEN |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `L` | 20 | 12 | 0 | 0 | 0 | 0 | 5050 | 5290 | 5775 | 0 | 8 | 31 | 32 | 0 | 0 |
| `K` | 20 | 12 | 0 | 0 | 0 | 0 | 5050 | 5290 | 5775 | 1 | 8 | 32 | 32 | 0 | 0 |
| `W` | 12 | 20 | 0 | 0 | 0 | 0 | 5050 | 5310 | 5775 | 9 | 0 | 32 | 32 | 0 | 0 |
| `A(2000)` | 20 | 12 | 0 | 0 | 0 | 0 | 5050 | 5290 | 5775 | 1 | 8 | 32 | 32 | 0 | 0 |
| `A(4000)` | 20 | 12 | 0 | 0 | 0 | 0 | 5050 | 5290 | 5775 | 1 | 8 | 32 | 32 | 0 | 0 |
| `A(6000)` | 0 | 0 | 0 | 0 | 32 | 32 | null | null | null | 0 | 0 | 0 | 32 | 0 | 0 |
| `A(8000)` | 0 | 0 | 0 | 0 | 32 | 32 | null | null | null | 0 | 0 | 0 | 32 | 0 | 0 |
| `A(10000)` | 0 | 0 | 0 | 0 | 32 | 32 | null | null | null | 0 | 0 | 0 | 32 | 0 | 0 |
| `R(2000)` | 20 | 12 | 0 | 0 | 0 | 0 | 5050 | 5290 | 5775 | 1 | 8 | 32 | 32 | 0 | 0 |
| `R(4000)` | 20 | 12 | 0 | 0 | 0 | 0 | 5050 | 5290 | 5775 | 1 | 8 | 32 | 32 | 0 | 0 |
| `R(6000)` | 20 | 12 | 0 | 0 | 0 | 0 | 5050 | 5290 | 5775 | 1 | 8 | 32 | 32 | 0 | 0 |
| `R(8000)` | 20 | 12 | 0 | 0 | 0 | 0 | 5050 | 5290 | 5775 | 1 | 8 | 32 | 32 | 0 | 0 |

Raw selected worker-fit and worker-fit regret distributions (centi; worst = maximum):

| Profile | Raw selected worker-fit centi | Fit min | Fit median | Fit max | Raw regret centi | Regret min | Regret median | Worst regret (max) | Positive regret / denom | Unknown selected fit |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `L` | 5290, 5290, 5330, 5190, 5190, 5280, 5280, 5275, 5050, 5775, 5050, 5275, 5050, 5775, 5050, 5290, 5290, 5775, 5290, 5290, 5290, 5775, 5775, 5170, 5170, 5775, 5050, 5275, 5275, 5775, 5775 | 5050 | 5290 | 5775 | 60, 60, 0, 150, 150, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 485, 0, 0, 0, 0, 105, 105, 0, 725, 0, 0, 0, 0 | 0 | 0 | 725 | 8/31 | 1 |
| `K` | 5290, 5290, 5330, 5330, 5190, 5190, 5280, 5280, 5275, 5050, 5775, 5050, 5275, 5050, 5775, 5050, 5290, 5290, 5775, 5290, 5290, 5290, 5775, 5775, 5170, 5170, 5775, 5050, 5275, 5275, 5775, 5775 | 5050 | 5290 | 5775 | 60, 60, 0, 0, 150, 150, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 485, 0, 0, 0, 0, 105, 105, 0, 725, 0, 0, 0, 0 | 0 | 0 | 725 | 8/32 | 0 |
| `W` | 5350, 5350, 5330, 5330, 5340, 5340, 5280, 5280, 5275, 5050, 5775, 5050, 5275, 5050, 5775, 5050, 5290, 5290, 5775, 5775, 5290, 5290, 5775, 5775, 5275, 5275, 5775, 5775, 5275, 5275, 5775, 5775 | 5050 | 5310 | 5775 | 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0 | 0 | 0 | 0 | 0/32 | 0 |
| `A(2000)` | 5290, 5290, 5330, 5330, 5190, 5190, 5280, 5280, 5275, 5050, 5775, 5050, 5275, 5050, 5775, 5050, 5290, 5290, 5775, 5290, 5290, 5290, 5775, 5775, 5170, 5170, 5775, 5050, 5275, 5275, 5775, 5775 | 5050 | 5290 | 5775 | 60, 60, 0, 0, 150, 150, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 485, 0, 0, 0, 0, 105, 105, 0, 725, 0, 0, 0, 0 | 0 | 0 | 725 | 8/32 | 0 |
| `A(4000)` | 5290, 5290, 5330, 5330, 5190, 5190, 5280, 5280, 5275, 5050, 5775, 5050, 5275, 5050, 5775, 5050, 5290, 5290, 5775, 5290, 5290, 5290, 5775, 5775, 5170, 5170, 5775, 5050, 5275, 5275, 5775, 5775 | 5050 | 5290 | 5775 | 60, 60, 0, 0, 150, 150, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 485, 0, 0, 0, 0, 105, 105, 0, 725, 0, 0, 0, 0 | 0 | 0 | 725 | 8/32 | 0 |
| `A(6000)` | - | null | null | null | - | null | null | null | 0/0 | 0 |
| `A(8000)` | - | null | null | null | - | null | null | null | 0/0 | 0 |
| `A(10000)` | - | null | null | null | - | null | null | null | 0/0 | 0 |
| `R(2000)` | 5290, 5290, 5330, 5330, 5190, 5190, 5280, 5280, 5275, 5050, 5775, 5050, 5275, 5050, 5775, 5050, 5290, 5290, 5775, 5290, 5290, 5290, 5775, 5775, 5170, 5170, 5775, 5050, 5275, 5275, 5775, 5775 | 5050 | 5290 | 5775 | 60, 60, 0, 0, 150, 150, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 485, 0, 0, 0, 0, 105, 105, 0, 725, 0, 0, 0, 0 | 0 | 0 | 725 | 8/32 | 0 |
| `R(4000)` | 5290, 5290, 5330, 5330, 5190, 5190, 5280, 5280, 5275, 5050, 5775, 5050, 5275, 5050, 5775, 5050, 5290, 5290, 5775, 5290, 5290, 5290, 5775, 5775, 5170, 5170, 5775, 5050, 5275, 5275, 5775, 5775 | 5050 | 5290 | 5775 | 60, 60, 0, 0, 150, 150, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 485, 0, 0, 0, 0, 105, 105, 0, 725, 0, 0, 0, 0 | 0 | 0 | 725 | 8/32 | 0 |
| `R(6000)` | 5290, 5290, 5330, 5330, 5190, 5190, 5280, 5280, 5275, 5050, 5775, 5050, 5275, 5050, 5775, 5050, 5290, 5290, 5775, 5290, 5290, 5290, 5775, 5775, 5170, 5170, 5775, 5050, 5275, 5275, 5775, 5775 | 5050 | 5290 | 5775 | 60, 60, 0, 0, 150, 150, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 485, 0, 0, 0, 0, 105, 105, 0, 725, 0, 0, 0, 0 | 0 | 0 | 725 | 8/32 | 0 |
| `R(8000)` | 5290, 5290, 5330, 5330, 5190, 5190, 5280, 5280, 5275, 5050, 5775, 5050, 5275, 5050, 5775, 5050, 5290, 5290, 5775, 5290, 5290, 5290, 5775, 5775, 5170, 5170, 5775, 5050, 5275, 5275, 5775, 5775 | 5050 | 5290 | 5775 | 60, 60, 0, 0, 150, 150, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 485, 0, 0, 0, 0, 105, 105, 0, 725, 0, 0, 0, 0 | 0 | 0 | 725 | 8/32 | 0 |

- Global synthetic counts: expected evaluations **384**, present **384**, missing **0**, errors **0**, unexplained exclusions **0** (derived from expected-vs-record/error ledger; exclusion reasons/counts: {})
- Total admissible assignments (experiment output, not preset): **820**; search-complete scenarios: **32/32**; base-infeasible scenarios: **0**
- Optimality status (derived; existing `optimality_proven` field preserved): {'PROVEN': 384, 'NOT_APPLICABLE': 0, 'NOT_PROVEN': 0}
- Strict UNKNOWN→PASS violations: **0**; unregistered emitted gap codes: **0**; profile definition drift: **0**
- Worker-fit regret is reported as exact when search is complete and evidence known, otherwise best-known; null is never zero. Selected assignment difference is a descriptive change count, not a success metric. The raw, minimum, median, maximum and worst values above are small synthetic groups; no statistical significance or population estimate is claimed.
- Profile comparison interpretation (required): Equal outcome counts across profiles do not prove profile equivalence; W selecting fewer FEASIBLE outcomes is not by itself proof of a worse optimizer; A(6000+) blocking is a negative boundary result for this synthetic pool (known worker-fit maximum 5775 centi < 6000), not a production threshold recommendation.

## 6. Gap-specific opportunity costs

Reference: `profile:W` — Reference assignment is the frozen profile W (worker_fit_first) selected assignment: under known_required evidence it maximizes known worker role-fit, with the legacy objective tuple and canonical tie-break breaking ties. It is not assumed to be a global maximum over the whole domain and carries the known/unknown evidence constraint.

- Records: **66** across cost scopes `unconstrained` and `non_increasing`; exact=true **15**, exact=false **51**; witness validation all valid: **true**
- Outcome classes per cost scope: {'unconstrained': {'NOT_APPLICABLE': 12, 'INCOMPLETE_DOMAIN': 0, 'UNKNOWN_EVIDENCE': 0, 'NO_COMPARABLE_ALTERNATIVE': 13, 'FIT_IMPROVEMENT_AVAILABLE': 0, 'ZERO_FIT_LOSS': 0, 'POSITIVE_FIT_LOSS': 8}, 'non_increasing': {'NOT_APPLICABLE': 12, 'INCOMPLETE_DOMAIN': 0, 'UNKNOWN_EVIDENCE': 3, 'NO_COMPARABLE_ALTERNATIVE': 11, 'FIT_IMPROVEMENT_AVAILABLE': 0, 'ZERO_FIT_LOSS': 0, 'POSITIVE_FIT_LOSS': 7}}
- Gap-code × scope counts: {'same_model_critical_roles': {'unconstrained': 18, 'non_increasing': 18}, 'reviewer_not_independent': {'unconstrained': 2, 'non_increasing': 2}, 'missing_reviewer': {'unconstrained': 1, 'non_increasing': 1}, 'NONE_NO_TARGET_GAP': {'unconstrained': 12, 'non_increasing': 12}}
- `same_model_critical_roles` by scope/outcome: {'unconstrained': {'NO_COMPARABLE_ALTERNATIVE': 10, 'POSITIVE_FIT_LOSS': 8}, 'non_increasing': {'NO_COMPARABLE_ALTERNATIVE': 9, 'POSITIVE_FIT_LOSS': 7, 'UNKNOWN_EVIDENCE': 2}}
- Signed delta distributions (centi, reference minus best alternative): {'unconstrained:FIT_IMPROVEMENT_AVAILABLE': {'raw': [], 'count': 0, 'min': None, 'median': None, 'max': None}, 'unconstrained:ZERO_FIT_LOSS': {'raw': [], 'count': 0, 'min': None, 'median': None, 'max': None}, 'unconstrained:POSITIVE_FIT_LOSS': {'raw': [60, 60, 150, 150, 485, 105, 105, 605], 'count': 8, 'min': 60, 'median': 127.5, 'max': 605}, 'non_increasing:FIT_IMPROVEMENT_AVAILABLE': {'raw': [], 'count': 0, 'min': None, 'median': None, 'max': None}, 'non_increasing:ZERO_FIT_LOSS': {'raw': [], 'count': 0, 'min': None, 'median': None, 'max': None}, 'non_increasing:POSITIVE_FIT_LOSS': {'raw': [60, 150, 150, 485, 105, 105, 605], 'count': 7, 'min': 60, 'median': 150, 'max': 605}}
- Measurement scope note: This is a gap-specific opportunity-cost measurement inside the frozen declared domain in worker-fit centi units; it is not the real-world value of an assurance gap.
- Interpretation limit (required): The 66 opportunity-cost records are scenario x target-gap x cost-scope records, not 66 independent comparisons; one assignment comparison may appear under both cost scopes. NOT_APPLICABLE, NO_COMPARABLE_ALTERNATIVE and UNKNOWN_EVIDENCE are not zero-cost results. Only 15 records are exact witness-backed comparisons; 51 non-exact records materially limit generalization.
- Structural unreachability note (required): Structural unreachability: for frozen reference profile W (max known worker-fit, then legacy objective and canonical tie-break), ZERO_FIT_LOSS and FIT_IMPROVEMENT_AVAILABLE are structurally unreachable for a target gap. An equal-or-higher worker-fit alternative that removes the target gap without adding a gap would already have outranked W's selected assignment. Zero observed counts for these two classes are therefore a theorem about the W reference, not an empirical finding. Both classes remain contract-defined and are verified by independent oracle fixture tests; the 32-scenario suite is not modified to produce them.
- Structurally unreachable classes for reference W: ['ZERO_FIT_LOSS', 'FIT_IMPROVEMENT_AVAILABLE']; observed zero counts for these classes are a theorem, not an empirical finding; both classes remain contract-defined and oracle-tested.

| Scenario | Gap | Cost scope | Outcome class | Delta centi | Best alt fit | Exact | Witness kind |
| --- | --- | --- | --- | --- | --- | --- | --- |
| syn-e1-control | same_model_critical_roles | unconstrained | POSITIVE_FIT_LOSS | 60 | 5290 | true | exact |
| syn-e1-control | same_model_critical_roles | non_increasing | POSITIVE_FIT_LOSS | 60 | 5290 | true | exact |
| syn-e1-intervention | same_model_critical_roles | unconstrained | POSITIVE_FIT_LOSS | 60 | 5290 | true | exact |
| syn-e3-control | same_model_critical_roles | unconstrained | POSITIVE_FIT_LOSS | 150 | 5190 | true | exact |
| syn-e3-control | same_model_critical_roles | non_increasing | POSITIVE_FIT_LOSS | 150 | 5190 | true | exact |

Alternative exclusions add up to reported counts: target gap present, added gap, unknown worker-fit evidence, unknown/incomparable cost, cost above reference, and incomplete domain. No alternative means no comparable alternative (not infinite regret); unknown evidence never becomes zero loss; added gaps are never free improvement; cost scopes are never mixed.

## 7. Unknown evidence and blocking

| Profile | Blocked total | Base infeasible | Evidence blocked | Guardrail blocked | Incomplete | Selected unknown fit | Unknown fit assignments | Guardrail PASS | Guardrail FAIL | Guardrail UNKNOWN |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `L` | 0 | 0 | 0 | 0 | 0 | 1 | 6 | null | null | null |
| `K` | 0 | 0 | 0 | 0 | 0 | 0 | 6 | null | null | null |
| `W` | 0 | 0 | 0 | 0 | 0 | 0 | 6 | null | null | null |
| `A(2000)` | 0 | 0 | 0 | 0 | 0 | 0 | 6 | 814 | 0 | 6 |
| `A(4000)` | 0 | 0 | 0 | 0 | 0 | 0 | 6 | 814 | 0 | 6 |
| `A(6000)` | 32 | 0 | 0 | 32 | 0 | 0 | 6 | 0 | 814 | 6 |
| `A(8000)` | 32 | 0 | 0 | 32 | 0 | 0 | 6 | 0 | 814 | 6 |
| `A(10000)` | 32 | 0 | 0 | 32 | 0 | 0 | 6 | 0 | 814 | 6 |
| `R(2000)` | 0 | 0 | 0 | 0 | 0 | 0 | 6 | 814 | 0 | 6 |
| `R(4000)` | 0 | 0 | 0 | 0 | 0 | 0 | 6 | 814 | 0 | 6 |
| `R(6000)` | 0 | 0 | 0 | 0 | 0 | 0 | 6 | 814 | 0 | 6 |
| `R(8000)` | 0 | 0 | 0 | 0 | 0 | 0 | 6 | 814 | 0 | 6 |

- Synthetic scenarios with unknown worker-fit assignments: **1/32**; total unknown worker-fit assignments: **6**; unknown cost assignments: **7**; incomparable cost assignments: **10**
- Guardrail decisions are three-valued PASS/FAIL/UNKNOWN; UNKNOWN is never silently promoted to PASS, and blocking is reported separately from outcome and is not selection success.
- Decision-level interpretation (required): Guardrail PASS/FAIL/UNKNOWN counts are assignment-level decisions across each profile's evaluated admissible assignments (for example A(6000+): 0 PASS / 814 FAIL / 6 UNKNOWN per profile). Guardrail-blocking certificates are scenario x profile selection-level records when no known assignment passes the guardrail (A(6000+): 32 scenario blocks per profile x 3 profiles = 96 certificates). They are different evaluation levels and predicates, not contradictory counts.
- `quota_unreadable` is a listed-row evidence flag, not a gap code; `unknown_cost_roles` and `unscored_required_roles` are objective counters, not gap codes.

## 8. Matched-pair analysis

Each pair changes exactly one atomic evaluation-relevant input path; cosmetic labels and derived evidence are separate. Derived effects listed in the manifest are report metadata.

| Pair | Control | Intervention | Changed path | Diff paths | Single-path match | Control evidence | Intervention evidence | Outcome-changed profiles | Worker-fit-changed profiles |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| E1 | syn-e1-control | syn-e1-intervention | models.aster-worker.price | ['models.aster-worker.price'] | true | {'cost_known': True, 'worker_scored': True, 'quota_readable': True, 'reviewer_admissible': True} | {'cost_known': False, 'worker_scored': True, 'quota_readable': True, 'reviewer_admissible': True} | 0 | 0 |
| E2 | syn-e2-control | syn-e2-intervention | models.brine-worker.bench | ['models.brine-worker.bench'] | true | {'cost_known': True, 'worker_scored': True, 'quota_readable': True, 'reviewer_admissible': True} | {'cost_known': True, 'worker_scored': False, 'quota_readable': True, 'reviewer_admissible': True} | 0 | 1 |
| E3 | syn-e3-control | syn-e3-intervention | scenario.providers.px-e3-sub.windows | ['scenario.providers.px-e3-sub.windows'] | true | {'cost_known': True, 'worker_scored': True, 'quota_readable': True, 'reviewer_admissible': True} | {'cost_known': True, 'worker_scored': True, 'quota_readable': False, 'reviewer_admissible': True} | 0 | 0 |
| E4 | syn-e4-control | syn-e4-intervention | models.zephyr-review.bench | ['models.zephyr-review.bench'] | true | {'cost_known': True, 'worker_scored': True, 'quota_readable': True, 'reviewer_admissible': True} | {'cost_known': True, 'worker_scored': True, 'quota_readable': True, 'reviewer_admissible': False} | 0 | 0 |

- `E1` atomic scope: presence/absence of the designated worker row price block (present in control, absent in intervention)
  Derived effects: designated worker cost_band becomes unknown; relative provider median cost-band labels of other rows may shift; unknown_cost_roles and cost_comparable are derived from cost-band input

- `E2` atomic scope: presence/absence of the designated worker model bench block (all three signals are one atomic block)
  Derived effects: worker core_score and role scores become null; worker role-fit evidence becomes unknown; unscored_required_roles and known/unknown assignment counts derived

- `E3` atomic scope: readable scenario window list vs empty scenario window list for the worker subscription provider; provider profile windows are unchanged
  Derived effects: worker row quota_unreadable becomes true; provider quota readability state becomes unreadable; check fallback obligation and worker cost rules derived from quota state

- `E4` atomic scope: reviewer bench block above vs below the documented capability floor (atomic block; model id/family stay fixed)
  Derived effects: reviewer role-fit and core score drop below worker_core - 12; reviewer admissibility becomes false and natural reviewer omission path yields missing_reviewer assessment

## 9. Comparison with frozen observations

Frozen PR-2 (17 scenarios / 204 unique evaluations) and synthetic suite v1 (32 scenarios / 384 evaluations) are separate suites; no combined success ratio or pooled rate is computed. This side-by-side table is descriptive only, not a replication claim.

| Observation | Frozen PR-2 (17 scenarios) | Synthetic v1 (32 scenarios) |
| --- | --- | --- |
| Suite | frozen-pr2-17 | synthetic-suite-v1 |
| Scenarios | 17 | 32 |
| Unique evaluations | 204 | 384 |
| Legacy reference outcomes | {'FEASIBLE': 6, 'DEGRADED': 10, 'INFEASIBLE': 1, 'INVALID': 0} | null |
| L outcomes | {'FEASIBLE': 11, 'DEGRADED': 5, 'INFEASIBLE': 1, 'INVALID': 0} | {'FEASIBLE': 20, 'DEGRADED': 12, 'BASE_INFEASIBLE': 0} |
| Complete enumeration | 17 | 32 |
| Total admissible assignments | 2056 | 820 |
| Unknown worker-fit assignments | 288 | 6 |
| DEGRADED→FEASIBLE transitions (L vs legacy reference) | 5 | {'DEGRADED->DEGRADED': 11, 'DEGRADED->FEASIBLE': 11, 'FEASIBLE->FEASIBLE': 9, 'INVALID->DEGRADED': 1} |
| L positive regret count / denominator | 5/5 | 8/31 |
| L reaches best-known feasible | 11/11 | 19/20 |
| Objective-selection gap | 0/11 | 1/20 |
| L vs K selection differences | 1 | null |

These suites differ in scenario count and design; side-by-side values are descriptive only, not a paired delta, not a replication claim, and not a combined success rate. Frozen results are baseline verification only; the new results are the separate 384 synthetic evaluations.

## 10. Evidence limitations

**Worker role-fit is a declared scoring proxy, not an empirically calibrated measure of task success or output quality.**

- This is an independently constructed, protocol-frozen synthetic evaluation suite, not a real-task validation set and not a population-valid sample.
- Worker role-fit is a declared scoring proxy; higher worker role-fit is not measured task success or output quality. Synthetic model facts are illustrative, not third-party verified.
- Task-type policies, task-type labels and heuristic minimum worker-fit thresholds are deferred; no task-success calibration data is available in PR-3.
- Opportunity cost is a measurement inside the frozen declared domain in centi units, not the real-world assurance benefit or a monetary/quality equivalent.
- Small synthetic groups do not support statistical significance or population estimates; raw, minimum, median and maximum values are reported together without hiding worst cases.
- Unknown/null values are never zero, free, floor, PASS or FAIL. Evidence map decisions remain Undecided because they require product risk tolerance and real task-outcome evidence.
- No production threshold or default policy is recommended; no promotional conclusion is drawn for any profile, including A(4000).

## 11. Open product decisions

Version: `synthetic-evidence-map-v1`. Decision status remains `Undecided` (an open decision is not a failure):

| Product question | Current evidence | Missing evidence | Decision status |
| --- | --- | --- | --- |
| What worker-fit loss is model independence worth? | Synthetic gap-specific opportunity cost | Real assurance benefit | Undecided |
| Is a missing reviewer a hard requirement? | Existing outcome semantics and E4 matched pair | Product risk policy | Undecided |
| How should unknown evidence be treated? | Frozen guardrail behavior and E1-E3 matched pairs | Product risk tolerance | Undecided |
| Does task type require a different threshold? | Worker-fit sensitivity (no task-type axis in PR-3) | Task-success calibration | Undecided |
| Is blocking acceptable? | Profile blocking and selection-status count distribution | User and operational cost | Undecided |
| Is a cost increase acceptable? | Known cost deltas and cost-rank comparisons | Product cost budget | Undecided |

Current evidence describes measured behavior in the frozen declared domain; it does not decide product preferences or thresholds. An Undecided decision status is not a failure.
No weighted score, composite utility, policy ranking, threshold recommendation, default policy candidate, Pareto winner claim or automatic GO/NO-GO is produced.

## 12. Production compatibility considerations

PR-3 makes no production behavior, config, flag, default, fallback, import-chain, schema or API change. The ten checklist topics are:

| Topic | PR-3 delivery | Current behavior / reference |
| --- | --- | --- |
| Default behavior | Documentation and lab-only evidence only. Existing crew_proposal/reference_answer lab reference and production proposal flow are unchanged; optimizer and synthetic modules are not on any production selection path. | Default scenario run/list and production proposal behavior remain the frozen PR-1/PR-2 baseline. |
| Policy opt-in | PR-3 defines only the future opt-in boundary; there is no production opt-in config or feature flag. | Existing behavior is always the production path. |
| Configuration absence | No new config key is added. When legacy config/plan files are absent the existing default behavior is preserved. | Missing plans/settings fall back exactly as before PR-3. |
| Unknown evidence | Unknown worker-fit and cost evidence remain open product questions; existing behavior never converts unknown to zero, free, floor, PASS or FAIL. | Frozen tri-state evidence semantics: known_required restricts to known evidence; strict guardrails select only PASS; UNKNOWN stays reported separately. |
| Guardrail blocking | Blocking is reported separately as NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT, not as success or failure; PR-3 adds no production fallback. | No production guardrail or new fallback behavior exists. |
| No admissible assignment | Lab/base infeasible and no-guardrail-admissible cases are separate statuses; PR-3 adds no production behavior for an absent valid proposal. | Existing lab behavior and production proposal validation are unchanged. |
| Cost unknown | Cost unknown is reported separately and is never free; relative cost-band behavior and unknown semantics are unchanged. | Existing relative cost-band mechanism remains production behavior. |
| Existing API/schema | No production API or schema change. Frozen PR-1/PR-2 lab public APIs and existing CLI outputs remain unchanged; synthetic commands are lab-only additions. | Existing public contracts remain frozen. |
| Rollback | Lab-only artifacts can be removed without production migration; future production rollback requirements are documented for later decisions. | No production state is written by PR-3. |
| Observability | PR-3 adds no production telemetry; it lists the future evidence needed for a production decision. | Existing production observability is unchanged. |

Additional requirements: no new config key, no production feature flag, no new default, no new fallback, no production import of lab modules, no production schema change, and no unused production abstraction. Rollback and observability needs are recorded per topic.

## 13. Reproduction instructions

Run from the repository root (all commands are lab-only and require no network, no LLM and no writes under `~/.openhood`):

```bash
uv run openhood scenario synthetic run --json
uv run openhood scenario synthetic report --json
uv run openhood scenario synthetic report
uv run openhood scenario synthetic manifest --json
```

Targeted tests: `uv run pytest tests/test_synthetic_protocol.py tests/test_synthetic_suite.py tests/test_synthetic_gap_registry.py tests/test_synthetic_opportunity_cost.py tests/test_synthetic_metamorphic.py tests/test_synthetic_report.py tests/test_synthetic_isolation.py`

Expected identity: protocol commit `6c7efe0`, protocol SHA-256 `e535d3e0a7124d3503e783136815462b580742d2334f598ab4a9833255182872`, manifest SHA-256 `491d101013f3f874fc8a1730c9b0dd0bd8c117a7b806a8d297f647b12ac5bc14`, profile definitions SHA-256 `122e9c5aba6279e014e5617f5c0cc035e5c8c42b24a769f98951e83f5c435570`, result fingerprint `48e456f288d48edc55110728f38c529214caac60ab617fa17ed2ec0cd5bf45b5`. Running the same frozen inputs twice produces the same canonical evaluation and result fingerprint.

Frozen PR-2 remains separately reproducible with `uv run openhood scenario tradeoff --json`; default `openhood scenario list/run` outputs are unchanged.

