"""Phase 1 task verifier tests: fail before any work, pass after reference solutions."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from bench.reference_solutions import REFERENCE_SOLUTIONS
from bench.seed import reset_db
from bench.tasks import (
    EXPECTED_T17_PAIRS,
    TASKS,
    TASKS_BY_ID,
)
from tests.helpers import make_caller, mock_session

MUTATION_TASKS_WITH_ANSWERS = {
    "T06_lead_issue_note_and_deal_advance": "{}",
    "T07_create_lead_deal_and_qualify": "{}",
    "T08_issue_triage_chain": "{}",
    "T09_billing_credit_refund_chain": "{}",
    "T10_merge_duplicate_leads": "{}",
    "T11_overage_workspace_fanout": "{}",
    "T12_stale_issue_relabel_batch": "{}",
    "T13_reassign_outgoing_rep_deals": "{}",
    "T14_oncall_escalation_fanout": "{}",
    "T15_large_pr_review_issues": "{}",
    "T17_escalation_join_fanout": json.dumps({"pairs": EXPECTED_T17_PAIRS, "count": 12}),
    "T19_missing_records_error_recovery": (
        '{"recovered": true, "missing_ids": ["DL-9999", "LD-8888"]}'
    ),
    "T20_invalid_transition_error_recovery": '{"rejected": true, "deal_id": "DL-002"}',
}


def test_20_tasks_four_tiers_of_five() -> None:
    assert len(TASKS) == 20
    assert len(TASKS_BY_ID) == 20
    assert set(REFERENCE_SOLUTIONS) == set(TASKS_BY_ID)
    for tier in ("filter_agg", "chained_crud", "batch_fanout", "cross_domain_error"):
        assert sum(1 for task in TASKS if task.tier == tier) == 5
    for task in TASKS:
        assert task.prompt.strip()
        assert callable(task.verify)


def test_all_verifiers_fail_on_fresh_seeded_db(tmp_path: Path) -> None:
    db = tmp_path / "fresh.db"
    for task in TASKS:
        reset_db(db)
        with sqlite3.connect(db) as conn:
            for answer in ("", "{}"):
                passed, detail = task.verify(conn, answer)
                assert passed is False, f"{task.id} unexpectedly passed on fresh DB with {answer!r}"
                assert detail


def test_mutation_verifiers_reject_correct_answers_on_untouched_db(tmp_path: Path) -> None:
    """Mutation tasks must fail based on DB state, not merely because the answer is empty."""
    db = tmp_path / "fresh.db"
    for task_id, answer in MUTATION_TASKS_WITH_ANSWERS.items():
        reset_db(db)
        with sqlite3.connect(db) as conn:
            passed, detail = TASKS_BY_ID[task_id].verify(conn, answer)
            assert passed is False, f"{task_id} passed on untouched DB with a plausible answer"
            assert detail


async def test_reference_solutions_pass_all_verifiers(tmp_path: Path) -> None:
    db = tmp_path / "reference.db"
    reset_db(db)
    async with mock_session(db) as session:
        call = make_caller(session)
        for task in TASKS:
            reset_db(db)
            final_answer = await REFERENCE_SOLUTIONS[task.id](call)
            with sqlite3.connect(db) as conn:
                passed, detail = task.verify(conn, final_answer)
            assert passed is True, f"{task.id} failed after reference solution: {detail}"
            assert detail
