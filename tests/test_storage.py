# Tests for CSV schema handling, atomic writes and file-level concurrency.

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import csv

from storage import (
    STEP_FIELDS,
    append_row,
    apply_cumulative_rewards,
    normalise_row,
    read_json,
    read_rows,
    row_sort_key,
    write_json_atomic,
    write_rows,
)


OLD_ROW = {
    "session_id": "legacy",
    "timestamp": "2026-01-01T00:00:00+00:00",
    "board": "012120201",
    "moves_left": "25",
    "action": "1",
    "next_board": "112120201",
    "next_moves_left": "24",
    "was_solved": "False",
    "action_classification": "flooding 1 or 2 cells",
    "time": "0",
}


def _new_row(step: int) -> dict:
    return {
        "session_id": "s",
        "step": step,
        "timestamp": "2026-01-01T00:00:00+00:00",
        "board": "012120201",
        "moves_left": 25 - step,
        "action": 1,
        "next_board": "112120201",
        "next_moves_left": 24 - step,
        "reward": 1,
        "was_solved": False,
        "action_classification": "flooding 1 or 2 cells",
        "cumulative_reward": step + 1,
        "time": step * 1000,
        "dt_ms": 1000,
        "noops_before": 2,
        "cells_flooded": 2,
        "flooded": "100000000",
        "next_flooded": "110000000",
    }


def test_normalise_legacy_row_adds_new_fields():
    row = normalise_row(dict(OLD_ROW), index=3)
    assert row["step"] == 3
    assert row["dt_ms"] == 0
    assert row["noops_before"] == 0
    assert row["cells_flooded"] == 0
    assert row["flooded"] == ""
    assert row["next_flooded"] == ""
    assert row["reward"] == 1.0


def test_normalise_keeps_new_fields():
    row = normalise_row(_new_row(4), index=0)
    assert row["step"] == 4
    assert row["dt_ms"] == 1000
    assert row["noops_before"] == 2
    assert row["cells_flooded"] == 2
    assert row["flooded"] == "100000000"
    assert row["next_flooded"] == "110000000"


def test_write_and_read_roundtrip(tmp_path):
    path = tmp_path / "s.csv"
    write_rows(path, [_new_row(0), _new_row(1)])

    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        header = handle.readline().strip().split(",")
    assert header == STEP_FIELDS

    rows = read_rows(path)
    assert len(rows) == 2
    assert rows[1]["step"] == "1"
    assert rows[1]["flooded"] == "100000000"


def test_apply_cumulative_rewards():
    rows = [
        {"reward": 1.0},
        {"reward": 2.5},
        {"reward": -0.5},
    ]
    result = apply_cumulative_rewards(rows)
    assert [row["cumulative_reward"] for row in result] == [1, 3.5, 3.0]


def test_row_sort_key_prefers_step():
    rows = [
        {"step": 2, "time": 100},
        {"step": 1, "time": 999},
        {"step": 1, "time": 100},
    ]
    rows.sort(key=row_sort_key)
    assert [row["time"] for row in rows] == [100, 999, 100]


def test_json_roundtrip(tmp_path):
    path = tmp_path / "meta.json"
    write_json_atomic(path, {"a": 1, "nested": {"b": True}})
    assert read_json(path) == {"a": 1, "nested": {"b": True}}
    assert read_json(tmp_path / "missing.json", default={"x": 1}) == {"x": 1}


def test_append_upgrades_legacy_header(tmp_path):
    path = tmp_path / "legacy.csv"
    legacy_fields = [
        "session_id",
        "timestamp",
        "board",
        "moves_left",
        "action",
        "next_board",
        "next_moves_left",
        "was_solved",
        "action_classification",
        "time",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=legacy_fields)
        writer.writeheader()
        writer.writerow({
            "session_id": "legacy",
            "timestamp": "2026-01-01T00:00:00+00:00",
            "board": "012120201",
            "moves_left": 25,
            "action": 1,
            "next_board": "112120201",
            "next_moves_left": 24,
            "was_solved": "False",
            "action_classification": "flooding 1 or 2 cells",
            "time": 0,
        })

    append_row(path, _new_row(1))

    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames == STEP_FIELDS
        rows = list(reader)

    assert len(rows) == 2
    assert rows[0]["step"] == "0"
    assert rows[0]["flooded"] == ""
    assert rows[1]["step"] == "1"
    assert rows[1]["noops_before"] == "2"


def test_concurrent_appends_do_not_corrupt_csv(tmp_path):
    path = tmp_path / "concurrent.csv"
    total = 120

    def worker(step: int):
        append_row(path, _new_row(step))

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(worker, range(total)))

    rows = read_rows(path)
    assert len(rows) == total
    assert {int(row["step"]) for row in rows} == set(range(total))
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        assert handle.readline().count("session_id") == 1


def test_concurrent_read_and_append(tmp_path):
    path = tmp_path / "mixed.csv"
    append_row(path, _new_row(0))

    def writer():
        for step in range(1, 60):
            append_row(path, _new_row(step))

    def reader():
        last_count = 0
        for _ in range(60):
            rows = read_rows(path)
            assert len(rows) >= last_count
            last_count = len(rows)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(writer), pool.submit(reader)]
        for future in futures:
            future.result()

    rows = read_rows(path)
    assert len(rows) == 60
    assert [int(row["step"]) for row in rows] == list(range(60))
