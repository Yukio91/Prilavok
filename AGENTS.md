# Prilavok — working agreement

«Прилавок» is a single-player shop simulator: from a street stall to a retail chain.
Stack: Python 3.12, FastAPI, Jinja2, HTMX, SQLite without an ORM, one CSS file.
Deployment: PythonAnywhere ASGI site (uvicorn on a Unix socket, SQLite on persistent disk).

## Roles

### Supervisor
- Owns scope, priorities, and the `docs/TASKS.md` board.
- Defines acceptance criteria and splits work into small tasks.
- Reviews the demo scenario and the external impression.
- Does not write code directly.

### Developer
- Picks a task from `docs/TASKS.md`, moves it to `doing`, creates a `feat/Txx-slug` branch.
- Writes code, tests, and updates documentation.
- Runs `python scripts/gate.py` until it is green.
- Launches the Reviewer as a separate subagent call and records the returned
  session ID in `docs/ai/REVIEWS.md`.
- Does not merge their own work.

### Reviewer
- Works from a clean context: reads the task, diff, and acceptance criteria.
- Runs the gate independently and checks SQL, tests, and UI behavior.
- Returns the task for rework or approves the merge.
- Does not rewrite code during review.

## Task cycle

1. `todo` → `doing`, branch `feat/Txx-slug`.
2. Implementation + tests + `docs/TASKS.md` update.
3. `python scripts/gate.py` → `GATE PASSED`.
4. Launch the Reviewer as a separate subagent; record the branch, commit, and
   returned `ses_...` session ID in `docs/ai/REVIEWS.md`, then set the task to `review`.
5. `python scripts/gate.py` again: the review guard must see the session ID.
6. Reviewer returns `APPROVE` or `CHANGES REQUESTED`; record the verdict in
   `docs/ai/REVIEWS.md`. Changes go back to `doing`.
7. Merge into `main`, set status to `done`, keep the approved review row.
8. Write a short session export to `docs/ai/` and update `docs/ai/INDEX.md`.

Exception: the initial bootstrap commit may go directly to `main` so the
repository does not start from an empty branch.

## Mandatory rules

- Code, comments, and commit messages are in English.
- README and the user interface are in Russian.
- Conventional Commits: `feat:`, `fix:`, `test:`, `docs:`, `chore:`.
- No npm, frontend build step, SPA, ORM, authentication, Docker,
  external APIs, or paid services.
- Game state lives only in SQLite, never in process memory.
- Never commit `.venv/`, `data/*.db`, caches, or secrets.
- Every user action leaves a trace in the operations journal.
- A review claim is valid only with a real Reviewer subagent session ID in
  `docs/ai/REVIEWS.md`. Never report "sent to review" before the call returns one.

## Definition of Done

- The task meets its acceptance criteria in `docs/TASKS.md`.
- `scripts/gate.py` prints `GATE PASSED`.
- New domain logic is covered by tests.
- The UI action produces a visible result: numbers, a journal entry, and an explanation.
- State survives a process restart (within the available SQLite lifetime).
- `docs/TASKS.md` is updated, and README is updated when needed.
- `docs/ai/REVIEWS.md` contains an approved row with the Reviewer session ID.
