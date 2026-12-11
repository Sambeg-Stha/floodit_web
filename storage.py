# CSV schema, metadata storage and concurrency-safe file helpers for
# Flood-It session logs.
#
# The current session CSV format is:
#
#     session_id, step, timestamp, board, moves_left, action, next_board,
#     next_moves_left, reward, was_solved, action_classification,
#     cumulative_reward, time, dt_ms, noops_before, cells_flooded,
#     flooded, next_flooded
#
# The first twelve columns match the original schema (step was added after
# session_id); all later columns are additive.  reward is the reward received
# for that action (derived from its classification).  cumulative_reward is the
# running total up to and including that timestep.  time is the elapsed
# milliseconds since the session started (the frontend t_ms value).
#
# dt_ms is the time since the previous move, noops_before records how many
# no-op clicks preceded the move, cells_flooded is the client's count of newly
# flooded cells, and flooded/next_flooded are the encoded flooded masks before
# and after the move.  For legacy files these columns are absent and are
# normalised to blank/zero values.

from __future__ import annotations

import csv
import json
import threading
import time
from pathlib import Path

from reward import CLASSIFICATION_SEPARATOR, classify_transition, reward_for_classification

STEP_FIELDS = [
    "session_id",
    "step",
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
    "dt_ms",
    "noops_before",
    "cells_flooded",
    "flooded",
    "next_flooded",
]

# Writers can hit PermissionError on Windows while a reader has the file open.
# Retry briefly before giving up; the server also serialises access per session.
IO_RETRY_ATTEMPTS = 20
IO_RETRY_BASE_DELAY = 0.02

_path_locks: dict[str, threading.RLock] = {}
_path_locks_guard = threading.Lock()


def _lock_for_path(path: Path) -> threading.RLock:
    key = str(path.absolute())
    with _path_locks_guard:
        lock = _path_locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _path_locks[key] = lock
        return lock


def _retry_io(action, attempts: int = IO_RETRY_ATTEMPTS, base_delay: float = IO_RETRY_BASE_DELAY):
    # Run action(), retrying only transient Windows sharing violations.
    last_error: PermissionError | None = None
    for attempt in range(attempts):
        try:
            return action()
        except PermissionError as exc:
            last_error = exc
            if attempt == attempts - 1:
                break
            time.sleep(min(0.5, base_delay * (attempt + 1)))
    if last_error is not None:
        raise last_error
    raise RuntimeError("I/O retry failed without an error")


def to_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# Return the session-relative time in milliseconds for a CSV row.
def row_time(row: dict, fallback: int = 0) -> int:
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


def _row_step(row: dict, index: int) -> int:
    raw = row.get("step")
    if raw in (None, ""):
        return index
    try:
        return int(raw)
    except (TypeError, ValueError):
        return index


# Return a row in the current schema, classifying it if necessary.
#
# reward is derived from the (stored or computed) classification using the
# current reward configuration, so reward tuning applies to old data too.
# cumulative_reward is preserved when present; use apply_cumulative_rewards to
# recompute it for an ordered row list.
def normalise_row(row: dict, index: int = 0) -> dict:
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
        "step": _row_step(row, index),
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
        "dt_ms": to_int(row.get("dt_ms"), 0),
        "noops_before": to_int(row.get("noops_before"), 0),
        "cells_flooded": to_int(row.get("cells_flooded"), 0),
        "flooded": row.get("flooded", "") or "",
        "next_flooded": row.get("next_flooded", "") or "",
    }


# Sort key that prefers the persisted step number, then elapsed time.
def row_sort_key(row: dict) -> tuple[int, int]:
    return (to_int(row.get("step"), 0), row_time(row))


# Fill cumulative_reward as a running total over ordered rows.
def apply_cumulative_rewards(rows: list[dict]) -> list[dict]:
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
    def _read():
        with path.open("r", newline="", encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))

    with _lock_for_path(path):
        return _retry_io(_read)


def _write_rows_once(path: Path, rows: list[dict]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=STEP_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def write_rows(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock_for_path(path):
        _retry_io(lambda: _write_rows_once(path, rows))


def append_row(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    def _append():
        if path.exists() and path.stat().st_size > 0:
            # If this is a legacy file (or an older header), rewrite it in the
            # current schema before appending so the new row cannot misalign.
            legacy_rows = None
            with path.open("r", newline="", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                fieldnames = reader.fieldnames or []
                if fieldnames != STEP_FIELDS:
                    legacy_rows = [normalise_row(item, index) for index, item in enumerate(reader)]
            # The handle is closed before replacing the file (Windows).
            if legacy_rows is not None:
                _write_rows_once(path, legacy_rows)

        new_file = not path.exists() or path.stat().st_size == 0
        if new_file:
            with path.open("w", newline="", encoding="utf-8-sig") as f:
                csv.DictWriter(f, fieldnames=STEP_FIELDS, extrasaction="ignore").writeheader()
        with path.open("a", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=STEP_FIELDS, extrasaction="ignore").writerow(row)

    with _lock_for_path(path):
        _retry_io(_append)


# Read a JSON document, returning default when it is missing or unreadable.
def read_json(path: Path, default=None):
    def _read():
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)

    if not path.exists():
        return default
    with _lock_for_path(path):
        try:
            return _retry_io(_read)
        except (OSError, ValueError):
            return default


# Atomically write a JSON document (temp file + replace).
def write_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    encoded = json.dumps(data, indent=2, sort_keys=True) + "\n"

    def _write():
        with tmp.open("w", encoding="utf-8", newline="\n") as f:
            f.write(encoded)

    with _lock_for_path(path):
        _retry_io(_write)
        _retry_io(lambda: tmp.replace(path))


def collect_classification_counts(rows: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        value = row.get("action_classification") or ""
        for label in value.split(CLASSIFICATION_SEPARATOR):
            label = label.strip()
            if label:
                counts[label] = counts.get(label, 0) + 1
    return counts
