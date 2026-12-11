"""CSV schema and helpers for Flood-It session logs.

The session CSV format is:

    session_id, timestamp, board, moves_left, action, next_board,
    next_moves_left, reward, was_solved, action_classification,
    cumulative_reward, time

``reward`` is the reward received for that action (derived from its
classification). ``cumulative_reward`` is the running total up to and
including that timestep. ``time`` is the elapsed milliseconds since the
session started (the frontend ``t_ms`` value).  For legacy files it is
reconstructed from the wall-clock timestamps during migration.
"""

from __future__ import annotations

import csv
from pathlib import Path

from reward import CLASSIFICATION_SEPARATOR, classify_transition, reward_for_classification

STEP_FIELDS = [
    "session_id",
    "timestamp",
    "board",
    "moves_left",
    "action",
    "next_board",
    "next_moves_left",
    "reward",
    "was_solved",
    "action_classification",
    "cumulative_reward",
    "time",
]


def to_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def row_time(row: dict, fallback: int = 0) -> int:
    """Return the session-relative time in milliseconds for a CSV row."""
    for key in ("time", "t_ms", "timestep"):
        raw = row.get(key)
        if raw in (None, ""):
            continue
        try:
            return int(float(raw))
        except (TypeError, ValueError):
            continue
    return fallback


def _to_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def normalise_row(row: dict, index: int = 0) -> dict:
    """Return a row in the current schema, classifying it if necessary.

    ``reward`` is derived from the (stored or computed) classification using the
    current reward configuration, so reward tuning applies to old data too.
    ``cumulative_reward`` is preserved when present; use
    :func:`apply_cumulative_rewards` to recompute it for an ordered row list.
    """
    board = row.get("board") or ""
    next_board = row.get("next_board") or ""

    next_moves_raw = row.get("next_moves_left")
    next_moves = None
    if next_moves_raw not in (None, ""):
        try:
            next_moves = int(next_moves_raw)
        except (TypeError, ValueError):
            next_moves = None

    analysis = classify_transition(board, next_board, next_moves)
    stored = (row.get("action_classification") or "").strip()
    action_classification = stored or analysis["action_classification"]

    # Reward is always derived from the classification + current config so
    # tuning REWARD_VALUES updates old data on read/migration.
    reward = reward_for_classification(action_classification)

    cumulative_raw = row.get("cumulative_reward")
    cumulative_reward = "" if cumulative_raw in (None, "") else _to_float(cumulative_raw)

    return {
        "session_id": row.get("session_id", ""),
        "timestamp": row.get("timestamp", ""),
        "board": board,
        "moves_left": row.get("moves_left", ""),
        "action": row.get("action", ""),
        "next_board": next_board,
        "next_moves_left": row.get("next_moves_left", ""),
        "reward": reward,
        "was_solved": row.get("was_solved", ""),
        "action_classification": action_classification,
        "cumulative_reward": cumulative_reward,
        "time": row_time(row, fallback=index),
    }


def apply_cumulative_rewards(rows: list[dict]) -> list[dict]:
    """Fill ``cumulative_reward`` as a running total over ordered rows."""
    total = 0.0
    for row in rows:
        total += _to_float(row.get("reward"), 0.0)
        # Store as int when it's a whole number for cleaner CSVs.
        row["cumulative_reward"] = int(total) if total.is_integer() else total
        row["reward"] = (
            int(_to_float(row.get("reward"), 0.0))
            if _to_float(row.get("reward"), 0.0).is_integer()
            else _to_float(row.get("reward"), 0.0)
        )
    return rows


def read_rows(path: Path) -> list[dict]:
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def write_rows(path: Path, rows: list[dict]) -> None:
    tmp = path.with_suffix(".csv.tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=STEP_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def append_row(path: Path, row: dict) -> None:
    new_file = not path.exists() or path.stat().st_size == 0
    if new_file:
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            csv.DictWriter(f, fieldnames=STEP_FIELDS).writeheader()
    with path.open("a", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=STEP_FIELDS).writerow(row)


def collect_classification_counts(rows: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        value = row.get("action_classification") or ""
        for label in value.split(CLASSIFICATION_SEPARATOR):
            label = label.strip()
            if label:
                counts[label] = counts.get(label, 0) + 1
    return counts
