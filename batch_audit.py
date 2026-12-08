#!/usr/bin/env python3
"""Batch Local SEO Auditor: ranks leads.csv weakest-to-strongest and audits the weakest 8."""

import argparse
import csv
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Tuple


def count_weaknesses(raw_weaknesses: str) -> int:
    """Count flagged weaknesses in the Weaknesses column."""
    cleaned = (raw_weaknesses or "").strip()
    if not cleaned or cleaned.lower() == "none":
        return 0
    return len([item for item in cleaned.split(";") if item.strip()])


def parse_review_count(raw_count: str) -> int:
    """Parse Review Count as an integer, defaulting to 0."""
    try:
        return int(str(raw_count).strip())
    except (TypeError, ValueError):
        return 0


def parse_rating(raw_rating: str) -> float:
    """Parse Rating as a float; missing ratings sort weakest (-1.0)."""
    cleaned = str(raw_rating or "").strip()
    if not cleaned:
        return -1.0
    try:
        return float(cleaned)
    except ValueError:
        return -1.0


def extract_city_state(address: str) -> str:
    """Extract 'City, ST' from a formatted street address when possible."""
    parts = [p.strip() for p in (address or "").split(",") if p.strip()]
    for idx in range(len(parts) - 1, 0, -1):
        match = re.match(r"^([A-Z]{2})(?:\s+\d{5}(?:-\d{4})?)?$", parts[idx])
        if match:
            city = parts[idx - 1]
            state = match.group(1)
            return f"{city}, {state}"
    return (address or "").strip()


def rank_key(row: Dict[str, str]) -> Tuple[int, int, float]:
    """Sort weakest to strongest: most weaknesses, lowest review count, lowest rating."""
    return (
        -count_weaknesses(row.get("Weaknesses", "")),
        parse_review_count(row.get("Review Count", "")),
        parse_rating(row.get("Rating", "")),
    )


def load_and_rank_leads(csv_path: Path) -> List[Dict[str, str]]:
    """Read leads.csv and sort all businesses from weakest to strongest."""
    if not csv_path.exists():
        raise FileNotFoundError(f"Could not find {csv_path}. Run find_leads.py first.")

    with csv_path.open("r", newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    return sorted(rows, key=rank_key)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Rank leads.csv weakest-to-strongest and run audit.py on the weakest N."
    )
    parser.add_argument(
        "--count",
        type=int,
        default=8,
        help="Number of weakest businesses to audit (default: 8).",
    )
    args = parser.parse_args()

    base_dir = Path(__file__).resolve().parent
    csv_path = base_dir / "leads.csv"
    audit_script = base_dir / "audit.py"
    venv_python = base_dir / ".venv" / "bin" / "python"

    if not venv_python.exists():
        raise FileNotFoundError(f"Expected .venv Python interpreter at {venv_python}")

    ranked = load_and_rank_leads(csv_path)
    targets = ranked[: max(0, args.count)]

    print(f"Ranked {len(ranked)} businesses from leads.csv. Auditing weakest {len(targets)}:\n")

    failures = 0
    for idx, row in enumerate(targets, start=1):
        name = (row.get("Business Name") or "").strip()
        city_state = extract_city_state(row.get("Address", ""))
        weak_count = count_weaknesses(row.get("Weaknesses", ""))
        reviews = parse_review_count(row.get("Review Count", ""))
        rating = row.get("Rating") or "none"

        print(
            f"[{idx}/{len(targets)}] {name} ({city_state}) — "
            f"{weak_count} weaknesses | {reviews} reviews | rating {rating}"
        )

        proc = subprocess.run(
            [str(venv_python), str(audit_script), name, city_state],
            cwd=str(base_dir),
            check=False,
        )
        if proc.returncode != 0:
            failures += 1
            print(f"    ERROR: audit.py exited with code {proc.returncode} for {name}\n")
        else:
            print()

    print(f"Batch audit finished: {len(targets) - failures}/{len(targets)} succeeded.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
