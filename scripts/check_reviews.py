#!/usr/bin/env python3
"""Verify that every reviewed task has a recorded reviewer subagent session."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TASKS_PATH = ROOT / "docs" / "TASKS.md"
REVIEWS_PATH = ROOT / "docs" / "ai" / "REVIEWS.md"

LEGACY_TASKS = frozenset(f"T{number:02d}" for number in range(1, 7))
TASK_STATUSES = frozenset({"todo", "doing", "review", "done", "cut"})
REVIEW_STATUSES = frozenset({"pending", "changes", "approved", "legacy"})
TASK_ID_PATTERN = re.compile(r"^T\d{2}$")
SESSION_PATTERN = re.compile(r"^ses_[A-Za-z0-9]{8,}$")
COMMIT_PATTERN = re.compile(r"^[0-9a-f]{7,40}$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class Task:
    """One row of the task board."""

    task_id: str
    status: str
    branch: str


@dataclass(frozen=True)
class Review:
    """One row of the peer review log."""

    task_id: str
    branch: str
    commit: str
    session: str
    status: str
    verdict: str
    date: str


def cells(line: str) -> list[str]:
    """Split a Markdown table row into stripped cells."""
    stripped = line.strip()
    if not stripped.startswith("|"):
        return []
    return [cell.strip() for cell in stripped.strip("|").split("|")]


def parse_tasks(text: str) -> dict[str, Task]:
    """Read task IDs, statuses, and branches from the task board."""
    tasks: dict[str, Task] = {}
    for line in text.splitlines():
        row = cells(line)
        if len(row) < 5 or not TASK_ID_PATTERN.fullmatch(row[0]):
            continue
        task_id, _, _, status, branch = row[:5]
        if status not in TASK_STATUSES:
            continue
        tasks[task_id] = Task(task_id, status, branch.strip("`"))
    return tasks


def parse_reviews(text: str) -> tuple[dict[str, Review], list[str]]:
    """Read the review log and report duplicate task rows."""
    reviews: dict[str, Review] = {}
    errors: list[str] = []
    for line in text.splitlines():
        row = cells(line)
        if len(row) != 7 or not TASK_ID_PATTERN.fullmatch(row[0]):
            continue
        task_id, branch, commit, session, status, verdict, date = row
        if task_id in reviews:
            errors.append(f"{task_id}: duplicate review row")
            continue
        reviews[task_id] = Review(
            task_id=task_id,
            branch=branch.strip("`"),
            commit=commit.strip("`"),
            session=session.strip("`"),
            status=status,
            verdict=verdict,
            date=date,
        )
    return reviews, errors


def validate(
    tasks: dict[str, Task],
    reviews: dict[str, Review],
    *,
    existing_errors: list[str] | None = None,
) -> list[str]:
    """Check that review rows prove a real subagent session and verdict."""
    errors = list(existing_errors or [])

    for task_id, review in reviews.items():
        task = tasks.get(task_id)
        if task is None:
            errors.append(f"{task_id}: review row for an unknown task")
            continue
        if review.status not in REVIEW_STATUSES:
            errors.append(f"{task_id}: unknown review status '{review.status}'")
            continue

        if review.status == "legacy":
            if task_id not in LEGACY_TASKS:
                errors.append(f"{task_id}: legacy status is only allowed for T01-T06")
            if review.session != "—" or review.commit != "—":
                errors.append(f"{task_id}: legacy review must not claim a session or commit")
            if review.verdict != "legacy":
                errors.append(f"{task_id}: legacy review must use verdict 'legacy'")
            continue

        if not SESSION_PATTERN.fullmatch(review.session):
            errors.append(
                f"{task_id}: reviewer session must be a real subagent id like ses_..., "
                f"got '{review.session}'"
            )
        if not COMMIT_PATTERN.fullmatch(review.commit):
            errors.append(f"{task_id}: commit must be a 7-40 character hex hash")
        if not DATE_PATTERN.fullmatch(review.date):
            errors.append(f"{task_id}: date must be YYYY-MM-DD")

        if review.status == "pending" and review.verdict != "—":
            errors.append(f"{task_id}: pending review must use verdict '—'")
        if review.status == "changes" and not review.verdict.startswith("CHANGES REQUESTED"):
            errors.append(f"{task_id}: changes review requires a 'CHANGES REQUESTED' verdict")
        if review.status == "approved" and not review.verdict.startswith("APPROVE"):
            errors.append(f"{task_id}: approved review requires an 'APPROVE' verdict")

        if task.status in {"review", "done"} and review.branch != task.branch:
            errors.append(
                f"{task_id}: review branch '{review.branch}' does not match "
                f"task branch '{task.branch}'"
            )

    for task in tasks.values():
        if task.status == "review":
            review = reviews.get(task.task_id)
            if review is None:
                errors.append(
                    f"{task.task_id}: status review requires a row in docs/ai/REVIEWS.md"
                )
            elif review.status == "legacy":
                errors.append(f"{task.task_id}: legacy review cannot justify an active review")

        if task.status == "done" and task.task_id not in LEGACY_TASKS:
            review = reviews.get(task.task_id)
            if review is None:
                errors.append(f"{task.task_id}: done requires an approved review row")
            elif review.status != "approved":
                errors.append(
                    f"{task.task_id}: done requires an approved review, got '{review.status}'"
                )

    return errors


def main() -> int:
    """Run the review log check for the repository gate."""
    if not TASKS_PATH.is_file():
        print("review guard: docs/TASKS.md not found")
        return 1
    if not REVIEWS_PATH.is_file():
        print("review guard: docs/ai/REVIEWS.md not found")
        return 1

    tasks = parse_tasks(TASKS_PATH.read_text(encoding="utf-8"))
    reviews, errors = parse_reviews(REVIEWS_PATH.read_text(encoding="utf-8"))
    errors = validate(tasks, reviews, existing_errors=errors)

    if errors:
        print("review guard: FAILED")
        for error in errors:
            print(f"  - {error}")
        return 1

    active = sum(1 for task in tasks.values() if task.status in {"review", "done"})
    print(f"review guard: OK ({len(reviews)} reviews, {active} active tasks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
