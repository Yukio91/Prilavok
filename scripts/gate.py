#!/usr/bin/env python3
"""Run the local quality gate: ruff and pytest."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run(label: str, command: list[str]) -> bool:
    """Run one check and return whether it succeeded."""
    print(f"\n==> {label}")
    result = subprocess.run(command, cwd=ROOT, check=False)
    if result.returncode != 0:
        print(f"{label}: FAILED (exit code {result.returncode})")
        return False
    print(f"{label}: OK")
    return True


def main() -> int:
    """Execute all checks and print the gate result."""
    results = [
        run("ruff", [sys.executable, "-m", "ruff", "check", "."]),
        run("review guard", [sys.executable, "scripts/check_reviews.py"]),
        run("pytest", [sys.executable, "-m", "pytest", "-q"]),
    ]

    if all(results):
        print("\nGATE PASSED")
        return 0

    print("\nGATE FAILED")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
