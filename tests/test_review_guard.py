"""Tests for the reviewer session guard."""


TASKS = """
| ID | Задача | P | Статус | Ветка |
|---|---|---|---|---|
| T06 | Demand | P0 | done | `feat/T06-demand` |
| T07 | Adaptation | P0 | review | `feat/T07-adaptation` |
| T08 | Simulation | P0 | done | `feat/T08-simulation` |
"""

REVIEWS = """
| Task | Branch | Commit | Session | Status | Verdict | Date |
|---|---|---|---|---|---|---|
| T06 | feat/T06-demand | — | — | legacy | legacy | 2026-12-12 |
| T07 | feat/T07-adaptation | 338e7c1 | ses_d95c7a301ffePqoD5dUOkvAgEH | pending | — | 2026-12-12 |
| T08 | feat/T08-simulation | abcdef1 | ses_12345678abcdefgh | approved | APPROVE | 2026-12-12 |
"""


def parse_documents(
    tasks_text: str = TASKS,
    reviews_text: str = REVIEWS,
) -> tuple[dict, dict, list[str]]:
    """Parse sample documents the same way the gate script does."""
    from scripts.check_reviews import parse_reviews, parse_tasks

    tasks = parse_tasks(tasks_text)
    reviews, errors = parse_reviews(reviews_text)
    return tasks, reviews, errors


def errors_for(tasks_text: str = TASKS, reviews_text: str = REVIEWS) -> list[str]:
    """Return guard errors for the sample documents."""
    from scripts.check_reviews import validate

    tasks, reviews, errors = parse_documents(tasks_text, reviews_text)
    return validate(tasks, reviews, existing_errors=errors)


def test_accepts_recorded_reviews() -> None:
    assert errors_for() == []


def test_rejects_review_without_record() -> None:
    reviews = REVIEWS.replace(
        "| T07 | feat/T07-adaptation | 338e7c1 | "
        "ses_d95c7a301ffePqoD5dUOkvAgEH | pending | — | 2026-12-12 |\n",
        "",
    )
    errors = errors_for(reviews_text=reviews)
    assert any("T07" in error and "requires a row" in error for error in errors)


def test_rejects_placeholder_session() -> None:
    reviews = REVIEWS.replace("ses_d95c7a301ffePqoD5dUOkvAgEH", "pending")
    errors = errors_for(reviews_text=reviews)
    assert any("T07" in error and "real subagent id" in error for error in errors)


def test_rejects_done_without_approval() -> None:
    reviews = REVIEWS.replace(
        "| T08 | feat/T08-simulation | abcdef1 | ses_12345678abcdefgh | approved | APPROVE |",
        "| T08 | feat/T08-simulation | abcdef1 | ses_12345678abcdefgh | "
        "changes | CHANGES REQUESTED |",
    )
    errors = errors_for(reviews_text=reviews)
    assert any("T08" in error and "approved review" in error for error in errors)


def test_rejects_legacy_for_new_task() -> None:
    reviews = REVIEWS.replace(
        "| T07 | feat/T07-adaptation | 338e7c1 | "
        "ses_d95c7a301ffePqoD5dUOkvAgEH | pending | — |",
        "| T07 | feat/T07-adaptation | — | — | legacy | legacy |",
    )
    errors = errors_for(reviews_text=reviews)
    assert any("T07" in error and "only allowed for T01-T06" in error for error in errors)


def test_rejects_branch_mismatch() -> None:
    reviews = REVIEWS.replace("| T07 | feat/T07-adaptation |", "| T07 | feat/wrong-branch |")
    errors = errors_for(reviews_text=reviews)
    assert any("T07" in error and "does not match" in error for error in errors)


def test_rejects_duplicate_review_rows() -> None:
    row = (
        "| T07 | feat/T07-adaptation | 338e7c1 | "
        "ses_d95c7a301ffePqoD5dUOkvAgEH | pending | — | 2026-12-12 |\n"
    )
    tasks, reviews, errors = parse_documents(reviews_text=REVIEWS + row)
    assert any("T07" in error and "duplicate" in error for error in errors)
