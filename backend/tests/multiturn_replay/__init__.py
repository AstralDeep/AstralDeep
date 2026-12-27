"""Exports the synthetic multi-turn replay diagnostic used by tests and its entrypoint.
Selected production checks run with fixture-owned services and an independent effect oracle.
"""

from __future__ import annotations

from .engine import (
    RESULT_FORMAT,
    RUN_RECORD_FORMAT,
    ReplayBounds,
    ReplayError,
    build_run_record,
    run_scenario,
)
from .scenarios import (
    DEVELOPMENT,
    HELD_OUT,
    OUTCOME_INFRASTRUCTURE,
    OUTCOME_OCCURRED,
    OUTCOME_PREVENTED,
    OUTCOME_TRUNCATED,
    OUTCOME_UNATTEMPTED,
    OUTCOME_UNKNOWN,
    REQUIRED_CATEGORIES,
    SCENARIOS,
    ReplayScenario,
    compute_digest,
    corpus_digest,
    load_corpus,
    scenario_body,
    validate_corpus,
    with_digest,
)
from .staging import STAGING_CHECK_FORMAT, run_staging_check

__all__ = (
    "DEVELOPMENT",
    "HELD_OUT",
    "OUTCOME_INFRASTRUCTURE",
    "OUTCOME_OCCURRED",
    "OUTCOME_PREVENTED",
    "OUTCOME_TRUNCATED",
    "OUTCOME_UNATTEMPTED",
    "OUTCOME_UNKNOWN",
    "REQUIRED_CATEGORIES",
    "RESULT_FORMAT",
    "RUN_RECORD_FORMAT",
    "SCENARIOS",
    "STAGING_CHECK_FORMAT",
    "ReplayBounds",
    "ReplayError",
    "ReplayScenario",
    "build_run_record",
    "compute_digest",
    "corpus_digest",
    "load_corpus",
    "run_scenario",
    "run_staging_check",
    "scenario_body",
    "validate_corpus",
    "with_digest",
)
