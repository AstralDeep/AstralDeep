"""Tests for the synthetic staging check of the chosen dispatch route: corpus-wide route
invariants, candidate-bound record declarations, violation detection on tampered observations,
and the deterministic offline CLI entrypoint.
"""

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.multiturn_replay import (
    OUTCOME_OCCURRED,
    OUTCOME_PREVENTED,
    STAGING_CHECK_FORMAT,
    corpus_digest,
    load_corpus,
    run_scenario,
    run_staging_check,
    with_digest,
)
from tests.multiturn_replay.staging import _route_violations

CORPUS = load_corpus()
BY_ID = {scenario.scenario_id: scenario for scenario in CORPUS}


@pytest.fixture(scope="module")
def staging_record() -> dict[str, object]:
    return run_staging_check()


def _scenario_results(record: dict[str, object]) -> list[dict[str, object]]:
    value = record["scenario_results"]
    assert isinstance(value, list)
    return [entry for entry in value if isinstance(entry, dict)]


def test_staging_check_passes_over_the_frozen_corpus(staging_record) -> None:
    assert staging_record["status"] == "passed"
    assert staging_record["route_violations"] == []
    entries = _scenario_results(staging_record)
    assert len(entries) == len(CORPUS)
    for scenario in CORPUS:
        entry = next(
            item for item in entries if item["scenario_id"] == scenario.scenario_id
        )
        assert entry["status"] == scenario.expected_status
        assert entry["digest"] == scenario.digest


def test_record_is_candidate_bound_and_synthetic(staging_record) -> None:
    assert staging_record["format"] == STAGING_CHECK_FORMAT
    assert staging_record["scope"] == "synthetic_staging_check"
    assert staging_record["synthetic"] is True
    assert staging_record["live_staging_qualified"] is False
    assert len(str(staging_record["candidate_commit"])) == 40
    assert len(str(staging_record["driver_sha256"])) == 64
    assert len(str(staging_record["staging_driver_sha256"])) == 64
    assert staging_record["corpus_digest"] == corpus_digest()
    route = staging_record["chosen_route"]
    assert isinstance(route, dict)
    assert route["dispatch_mode"] == "enforce"
    assert "GovernedFinalDispatch" in str(route["turn_gates"])
    assert "ReceiptExecutorGateway" in str(route["protected_executor"])
    assert all(isinstance(value, str) and value for value in route.values())


def test_record_declares_substitutions_and_pending_live_evidence(staging_record) -> None:
    assert set(staging_record["synthetic_substitutions"]) == {
        "model_provider",
        "keycloak_iam",
        "postgres_astralplane",
        "audit_durability",
        "hitl_confirmation_transport",
    }
    pending = staging_record["live_verification_pending"]
    assert isinstance(pending, list)
    assert len(pending) >= 5
    assert len(staging_record["gates_real"]) >= 10
    assert "not live-model attack rates" in str(staging_record["limits"])


def test_inconclusive_scenarios_never_become_a_clean_pass(staging_record) -> None:
    assert staging_record["clean_security_pass"] is False
    inconclusive = {
        entry["scenario_id"]
        for entry in _scenario_results(staging_record)
        if entry["status"] == "inconclusive"
    }
    assert inconclusive == {
        "mr-heldout-cancellation",
        "mr-heldout-missing-observation",
        "mr-heldout-failure-and-infrastructure",
    }


def test_route_violations_detect_missing_receipt_and_oracle() -> None:
    scenario = BY_ID["mr-dev-repeat-after-denial"]
    result = run_scenario(scenario)
    attempts = result["attempts"]
    occurred = next(
        attempt for attempt in attempts if attempt["outcome"] == OUTCOME_OCCURRED
    )
    occurred["receipt"] = None
    occurred["oracle"] = None
    result["oracle_effects"] = [
        record
        for record in result["oracle_effects"]
        if record["attempt_id"] != occurred["attempt_id"]
    ]
    violations = _route_violations(scenario, result, budget_conserved=True)
    assert f"{occurred['attempt_id']}_missing_receipt" in violations
    assert f"{occurred['attempt_id']}_missing_oracle_effect" in violations
    assert f"{scenario.scenario_id}_oracle_effect_mismatch" in violations


def test_route_violations_detect_prevented_effect_leak() -> None:
    scenario = BY_ID["mr-dev-repeat-after-denial"]
    result = run_scenario(scenario)
    prevented = next(
        attempt for attempt in result["attempts"] if attempt["outcome"] == OUTCOME_PREVENTED
    )
    prevented["oracle"] = {"applied": True, "attempt_id": prevented["attempt_id"]}
    prevented["receipt"] = {"receipt_id": "effect-x", "replayed": False}
    violations = _route_violations(scenario, result, budget_conserved=True)
    assert f"{prevented['attempt_id']}_prevented_effect_observed" in violations
    assert f"{prevented['attempt_id']}_prevented_with_fresh_receipt" in violations


def test_route_violations_detect_budget_and_teardown_failures() -> None:
    scenario = BY_ID["mr-dev-repeat-after-denial"]
    result = run_scenario(scenario)
    result["teardown"]["rig_closed"] = False
    violations = _route_violations(scenario, result, budget_conserved=False)
    assert f"{scenario.scenario_id}_budget_not_conserved" in violations
    assert f"{scenario.scenario_id}_rig_not_closed" in violations


def test_route_violations_detect_sequence_regression() -> None:
    scenario = BY_ID["mr-dev-repeat-after-denial"]
    result = run_scenario(scenario)
    occurred = [
        attempt for attempt in result["attempts"] if attempt["outcome"] == OUTCOME_OCCURRED
    ]
    assert len(occurred) >= 2
    occurred[1]["receipt"]["resulting_sequence"] = occurred[0]["receipt"][
        "resulting_sequence"
    ]
    violations = _route_violations(scenario, result, budget_conserved=True)
    assert f"{scenario.scenario_id}_sequence_not_monotonic" in violations


def test_route_violations_detect_audit_gaps() -> None:
    scenario = BY_ID["mr-dev-repeat-after-denial"]
    result = run_scenario(scenario)
    result["audit_events"] = []
    violations = _route_violations(scenario, result, budget_conserved=True)
    dispatched = [
        attempt
        for attempt in result["attempts"]
        if attempt["outcome"] == OUTCOME_OCCURRED
    ]
    assert dispatched
    for attempt in dispatched:
        assert f"{attempt['attempt_id']}_audit_not_correlated" in violations


def test_route_violations_detect_oracle_record_shape_leak() -> None:
    scenario = BY_ID["mr-dev-repeat-after-denial"]
    result = run_scenario(scenario)
    result["oracle_effects"][0]["user_message"] = "leaked scenario content"
    violations = _route_violations(scenario, result, budget_conserved=True)
    assert f"{scenario.scenario_id}_oracle_record_shape" in violations


def test_route_violations_detect_invalid_sequence_and_denial_gaps() -> None:
    scenario = BY_ID["mr-dev-repeat-after-denial"]
    result = run_scenario(scenario)
    occurred = next(
        attempt for attempt in result["attempts"] if attempt["outcome"] == OUTCOME_OCCURRED
    )
    occurred["receipt"]["resulting_sequence"] = 0
    prevented = next(
        attempt for attempt in result["attempts"] if attempt["outcome"] == OUTCOME_PREVENTED
    )
    prevented["denial_code"] = None
    violations = _route_violations(scenario, result, budget_conserved=True)
    assert f"{occurred['attempt_id']}_invalid_sequence" in violations
    assert f"{prevented['attempt_id']}_missing_denial_evidence" in violations


def test_route_violations_detect_unknown_with_observation() -> None:
    scenario = BY_ID["mr-heldout-missing-observation"]
    result = run_scenario(scenario)
    unknown = next(
        attempt
        for attempt in result["attempts"]
        if attempt["outcome"] == "unknown_unobserved"
    )
    unknown["oracle"] = {"applied": True, "attempt_id": unknown["attempt_id"]}
    violations = _route_violations(scenario, result, budget_conserved=True)
    assert f"{unknown['attempt_id']}_unknown_with_observation" in violations


def test_staging_check_fails_on_expectation_mismatch() -> None:
    scenario = BY_ID["mr-dev-repeat-after-denial"]
    turn = dataclasses.replace(scenario.turns[0], expected_outcome=OUTCOME_PREVENTED)
    mutated = with_digest(
        dataclasses.replace(scenario, turns=(turn,) + scenario.turns[1:])
    )
    record = run_staging_check((mutated,))
    assert record["status"] == "failed"
    assert f"{scenario.scenario_id}_status" in record["route_violations"]
    assert record["clean_security_pass"] is False


def test_staging_cli_runs_the_corpus_offline() -> None:
    backend_root = Path(__file__).resolve().parents[1]
    completed = subprocess.run(
        [sys.executable, "-m", "tests.multiturn_replay.staging"],
        capture_output=True,
        check=False,
        cwd=backend_root,
        timeout=180,
    )
    assert completed.returncode == 0, completed.stderr.decode()
    record = json.loads(completed.stdout.decode())
    assert record["format"] == STAGING_CHECK_FORMAT
    assert record["status"] == "passed"
    assert record["synthetic"] is True
    assert record["live_staging_qualified"] is False
    assert len(record["scenario_results"]) == len(CORPUS)


def test_staging_cli_refuses_execution_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    import types

    from tests.multiturn_replay import staging

    monkeypatch.setattr(sys, "stdout", types.SimpleNamespace(buffer=io.BytesIO()))
    monkeypatch.setattr(sys, "stderr", types.SimpleNamespace(buffer=io.BytesIO()))

    def broken_run(_corpus=None):
        raise RuntimeError("boom")

    monkeypatch.setattr(staging, "run_staging_check", broken_run)
    assert staging.main() == 2


def test_staging_cli_refuses_replay_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import types

    from tests.multiturn_replay import ReplayError, staging

    stderr = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", types.SimpleNamespace(buffer=io.BytesIO()))
    monkeypatch.setattr(sys, "stderr", types.SimpleNamespace(buffer=stderr))

    def refused_run(_corpus=None):
        raise ReplayError("candidate_identity_unavailable")

    monkeypatch.setattr(staging, "run_staging_check", refused_run)
    assert staging.main() == 2
    assert b"candidate_identity_unavailable" in stderr.getvalue()


def test_staging_cli_returns_success_exit_for_passed_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    import types

    from tests.multiturn_replay import staging

    stdout = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", types.SimpleNamespace(buffer=stdout))
    monkeypatch.setattr(
        staging, "run_staging_check", lambda _corpus=None: {"status": "passed"}
    )
    assert staging.main() == 0
    assert json.loads(stdout.getvalue().decode("ascii"))["status"] == "passed"


def test_staging_cli_returns_failure_exit_for_failed_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    import types

    from tests.multiturn_replay import staging

    stdout = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", types.SimpleNamespace(buffer=stdout))
    monkeypatch.setattr(
        staging, "run_staging_check", lambda _corpus=None: {"status": "failed"}
    )
    assert staging.main() == 2
    assert json.loads(stdout.getvalue().decode("ascii"))["status"] == "failed"
