#!/usr/bin/env python3
# Migrate/normalize collected session CSVs to the current schema.
#
# The script rewrites every data/sessions/*.csv file in the current schema:
#
#     session_id, step, timestamp, board, moves_left, action, next_board,
#     next_moves_left, reward, was_solved, action_classification,
#     cumulative_reward, time, dt_ms, noops_before, cells_flooded,
#     flooded, next_flooded
#
# Missing legacy columns are filled with safe defaults: step falls back to the
# row index and the behavioural columns default to zero/blank.  Existing
# values are preserved.
#
# It (re)computes reward from the action classification using the current
# reward.py config, and recomputes cumulative_reward as the running total up to
# each timestep. Existing classifications are preserved unless --recompute is
# passed. For legacy rows that only have a timestep/timestamp, time is
# reconstructed as milliseconds elapsed since the session's first timestamp.
#
# Usage
# -----
#     ./venv/bin/python migrate_data.py                 # normalize + add reward cols
#     ./venv/bin/python migrate_data.py --recompute     # reclassify + recompute rewards
#     ./venv/bin/python migrate_data.py --dry-run       # show what would change
#     ./venv/bin/python migrate_data.py --backup        # keep *.csv.bak copies

from __future__ import annotations

import argparse
import shutil
from datetime import datetime
from pathlib import Path

from reward import CLASSIFICATION_SEPARATOR
from storage import apply_cumulative_rewards, normalise_row, read_rows, row_sort_key, write_rows

BASE = Path(__file__).parent
DEFAULT_DATA_DIR = BASE / "data" / "sessions"

DESCRIPTION = "Migrate/normalize collected session CSVs to the current schema."


def parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def migrate_file(
    path: Path,
    *,
    recompute: bool = False,
    dry_run: bool = False,
    backup: bool = False,
) -> dict[str, int]:
    rows = read_rows(path)
    if not rows:
        return {}

    first_timestamp: datetime | None = None
    prepared: list[dict] = []

    for index, row in enumerate(rows):
        row = dict(row)

        if recompute:
            row.pop("action_classification", None)

        # Legacy rows have no session-relative time.  Reconstruct it from the
        # wall-clock timestamps so rows stay in their original order.  A legacy
        # ``timestep`` is a step index, not milliseconds, so it does not count
        # as an existing ``time`` value.
        has_time = any(
            row.get(key) not in (None, "") for key in ("time", "t_ms")
        )
        timestamp = parse_timestamp(row.get("timestamp"))
        if not has_time and timestamp is not None:
            if first_timestamp is None:
                first_timestamp = timestamp
            row["time"] = int((timestamp - first_timestamp).total_seconds() * 1000)

        prepared.append(normalise_row(row, index))

    # Stable sort by persisted step number, then time; equal keys keep their
    # original order.  Legacy rows get their original index as the step.
    prepared.sort(key=row_sort_key)
    prepared = apply_cumulative_rewards(prepared)

    counts: dict[str, int] = {}
    for row in prepared:
        for label in (row.get("action_classification") or "").split(
            CLASSIFICATION_SEPARATOR
        ):
            label = label.strip()
            if label:
                counts[label] = counts.get(label, 0) + 1

    if not dry_run:
        if backup:
            backup_path = path.with_suffix(".csv.bak")
            if not backup_path.exists():
                shutil.copy2(path, backup_path)
        write_rows(path, prepared)

    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=DESCRIPTION)
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="CSV files to migrate (default: data/sessions/*.csv)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        help="directory containing session CSVs",
    )
    parser.add_argument(
        "--recompute",
        action="store_true",
        help="recompute classifications even when the column is already filled",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="classify and report without writing files",
    )
    parser.add_argument(
        "--backup",
        action="store_true",
        help="write a .csv.bak copy before rewriting",
    )
    args = parser.parse_args()

    if (
        not args.dry_run
        and not args.backup
        and args.data_dir.resolve() == DEFAULT_DATA_DIR.resolve()
    ):
        parser.error(
            "refusing to rewrite real data without --backup; "
            "use --dry-run or pass --backup"
        )

    paths = args.paths or sorted(args.data_dir.glob("*.csv"))
    if not paths:
        print(f"No CSV files found in {args.data_dir}")
        return

    grand_total: dict[str, int] = {}
    for path in paths:
        counts = migrate_file(
            path,
            recompute=args.recompute,
            dry_run=args.dry_run,
            backup=args.backup,
        )
        action = "would classify" if args.dry_run else "classified"
        print(f"{action} {path.name}: {sum(counts.values())} label hits")
        for label in sorted(counts):
            print(f"  {label}: {counts[label]}")
            grand_total[label] = grand_total.get(label, 0) + counts[label]

    print("\nTotals")
    for label in sorted(grand_total):
        print(f"  {label}: {grand_total[label]}")


if __name__ == "__main__":
    main()
