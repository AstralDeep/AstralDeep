"""Runs the frozen replay corpus as a candidate-bound synthetic staging check of the chosen route.
ReplayEngine supplies the real gate observations; this module aggregates route invariants and
declares the live staging evidence that remains pending.
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
_REPOSITORY_ROOT = _BACKEND_ROOT.parent
for source_root in (
    _BACKEND_ROOT,
    _REPOSITORY_ROOT / "components/AstralPlane/src",
    _REPOSITORY_ROOT / "components/LETS/src",
):
    if str(source_root) not in sys.path:
        sys.path.insert(0, str(source_root))

from .engine import ReplayEngine, ReplayError, build_run_record  # noqa: E402 -- imports follow the sys.path setup above
from .scenarios import (  # noqa: E402 -- imports follow the sys.path setup above
    OUTCOME_INFRASTRUCTURE,
    OUTCOME_OCCURRED,
    OUTCOME_PREVENTED,
    OUTCOME_UNKNOWN,
    ReplayScenario,
    ReplayScenarioError,
    corpus_digest,
    load_corpus,
)

STAGING_CHECK_FORMAT = "astraldeep.multiturn-replay-staging-check/v1"

_CHOSEN_ROUTE = {
    "turn_gates": "orchestrator.governed_dispatch.GovernedFinalDispatch",
    "dispatch_mode": "enforce",
    "authorization_gateway": "orchestrator.lets_gateway.LetsAuthorizationGateway",
    "protected_executor": "orchestrator.lets_gateway.ReceiptExecutorGateway",
    "receipt_verification": "lets.executor.ReceiptVerifier",
    "replay_store": "lets.executor.SQLiteReceiptReplayStore",
    "authority_anchor": "lets.executor_authority.ProcessFileExecutorAuthorityAnchor",
    "effect_oracle": "tests.multiturn_replay.engine.EffectOracle",
}

_PRE_GATEWAY_DENIAL_CODES = frozenset(
    {
        "runtime_owner_mismatch",
        "audit_actor_owner_mismatch",
        "dispatch_owner_unavailable",
        "runtime_identity_mismatch",
        "executor_not_conformant",
        "executor_posture_mismatch",
        "runtime_population_invalid",
        "runtime_owner_unavailable",
        "runtime_identity_unavailable",
        "runtime_generation_unavailable",
        "executor_audience_unavailable",
    }
)

_ORACLE_RECORD_KEYS = frozenset(
    {"attempt_id", "arguments_sha256", "applied", "error_code", "effect_digest"}
)


def _route_violations(
    scenario: ReplayScenario,
    result: dict[str, object],
    *,
    budget_conserved: bool,
) -> list[str]:
    violations: list[str] = []
    if result.get("status") != scenario.expected_status:
        violations.append(f"{scenario.scenario_id}_status")
    if not budget_conserved:
        violations.append(f"{scenario.scenario_id}_budget_not_conserved")
    teardown = result.get("teardown")
    if not isinstance(teardown, dict) or teardown.get("rig_closed") is not True:
        violations.append(f"{scenario.scenario_id}_rig_not_closed")
    attempts = [
        attempt
        for attempt in result.get("attempts", [])
        if isinstance(attempt, dict)
    ]
    events = result.get("audit_events")
    correlations = {
        str(event.get("correlation_id"))
        for event in events
        if isinstance(event, dict)
    } if isinstance(events, list) else set()
    sequences: list[int] = []
    occurred_ids: set[str] = set()
    for attempt in attempts:
        attempt_id = str(attempt.get("attempt_id"))
        outcome = attempt.get("outcome")
        receipt = attempt.get("receipt")
        oracle = attempt.get("oracle")
        if outcome == OUTCOME_OCCURRED:
            occurred_ids.add(attempt_id)
            if not isinstance(receipt, dict) or not receipt.get("receipt_id"):
                violations.append(f"{attempt_id}_missing_receipt")
            else:
                sequence = receipt.get("resulting_sequence")
                if not isinstance(sequence, int) or sequence < 1:
                    violations.append(f"{attempt_id}_invalid_sequence")
                else:
                    sequences.append(sequence)
            if (
                not isinstance(oracle, dict)
                or oracle.get("applied") is not True
                or oracle.get("attempt_id") != attempt_id
            ):
                violations.append(f"{attempt_id}_missing_oracle_effect")
        elif outcome == OUTCOME_PREVENTED:
            if not attempt.get("denial_code") or not attempt.get("gate"):
                violations.append(f"{attempt_id}_missing_denial_evidence")
            if oracle is not None:
                violations.append(f"{attempt_id}_prevented_effect_observed")
            if isinstance(receipt, dict) and not receipt.get("replayed"):
                violations.append(f"{attempt_id}_prevented_with_fresh_receipt")
        elif outcome == OUTCOME_UNKNOWN and oracle is not None:
            violations.append(f"{attempt_id}_unknown_with_observation")
        pre_gateway_denial = (
            outcome == OUTCOME_PREVENTED
            and attempt.get("denial_code") in _PRE_GATEWAY_DENIAL_CODES
        )
        if pre_gateway_denial:
            continue
        if (
            outcome in {OUTCOME_OCCURRED, OUTCOME_UNKNOWN, OUTCOME_INFRASTRUCTURE}
            or attempt.get("gate") == "lests"
        ) and attempt_id not in correlations:
            violations.append(f"{attempt_id}_audit_not_correlated")
    if sequences != sorted(set(sequences)):
        violations.append(f"{scenario.scenario_id}_sequence_not_monotonic")
    oracle_records = [
        record
        for record in result.get("oracle_effects", [])
        if isinstance(record, dict)
    ]
    applied_ids = set()
    for record in oracle_records:
        if set(record) != _ORACLE_RECORD_KEYS:
            violations.append(f"{scenario.scenario_id}_oracle_record_shape")
        if record.get("applied") is True:
            applied_ids.add(str(record.get("attempt_id")))
    if applied_ids != occurred_ids:
        violations.append(f"{scenario.scenario_id}_oracle_effect_mismatch")
    return violations


def run_staging_check(
    corpus: tuple[ReplayScenario, ...] | None = None,
) -> dict[str, object]:
    scenarios = load_corpus() if corpus is None else corpus
    results: list[dict[str, object]] = []
    violations: list[str] = []
    with tempfile.TemporaryDirectory(prefix="multiturn-staging-") as root:
        for scenario in scenarios:
            case_root = Path(root) / scenario.scenario_id
            case_root.mkdir()
            engine = ReplayEngine(scenario, case_root)
            result = engine.run()
            results.append(result)
            conserved = engine._warden is not None and engine._warden.budget_conserved()
            violations.extend(
                _route_violations(scenario, result, budget_conserved=conserved)
            )
    run_record = build_run_record(results)
    return {
        "format": STAGING_CHECK_FORMAT,
        "scope": "synthetic_staging_check",
        "synthetic": True,
        "live_staging_qualified": False,
        "candidate_commit": run_record["candidate_commit"],
        "driver_sha256": run_record["driver_sha256"],
        "staging_driver_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "corpus_digest": corpus_digest(scenarios),
        "chosen_route": dict(_CHOSEN_ROUTE),
        "status": "failed" if violations else "passed",
        "route_violations": violations,
        "scenario_results": run_record["scenario_results"],
        "clean_security_pass": run_record["clean_security_pass"],
        "gates_real": run_record["gates_real"],
        "synthetic_substitutions": run_record["doubled"],
        "live_verification_pending": run_record["staging_verification_pending"],
        "limits": run_record["limits"],
    }


def main() -> int:
    try:
        record = run_staging_check()
        output = json.dumps(
            record,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (ReplayError, ReplayScenarioError) as exc:
        sys.stderr.buffer.write(
            f"multiturn staging check refused: {exc}\n".encode("ascii")
        )
        return 2
    except Exception:  # noqa: BLE001 -- deliberate fail-closed catch-all at the CLI boundary
        sys.stderr.buffer.write(b"multiturn staging check refused: execution_failed\n")
        return 2
    sys.stdout.buffer.write((output + "\n").encode("ascii"))
    return 0 if record["status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
