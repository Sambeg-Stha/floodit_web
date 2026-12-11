# Tests for legacy CSV migration.

from __future__ import annotations

import csv
import sys

import pytest

import migrate_data
from migrate_data import migrate_file
from storage import STEP_FIELDS


LEGACY_HEADER = [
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


def _write_legacy(path):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=LEGACY_HEADER)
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
        writer.writerow({
            "session_id": "legacy",
            "timestamp": "2026-01-01T00:00:01+00:00",
            "board": "112120201",
            "moves_left": 24,
            "action": 2,
            "next_board": "222220201",
            "next_moves_left": 23,
            "was_solved": "False",
            "action_classification": "flooding 1 or 2 cells",
            "time": 1000,
        })


def test_dry_run_does_not_modify_file(tmp_path):
    path = tmp_path / "legacy.csv"
    _write_legacy(path)
    original = path.read_bytes()

    migrate_file(path, dry_run=True)

    assert path.read_bytes() == original


def test_cli_refuses_to_rewrite_real_data_without_backup(monkeypatch, capsys):
    # The guard runs before any file is read or written, so invoking it on the
    # real default directory is safe and must abort with a usage error.
    monkeypatch.setattr(sys, "argv", ["migrate_data.py"])

    with pytest.raises(SystemExit) as excinfo:
        migrate_data.main()

    assert excinfo.value.code == 2
    assert "--backup" in capsys.readouterr().err


def test_migration_adds_new_columns_and_backup(tmp_path):
    path = tmp_path / "legacy.csv"
    _write_legacy(path)

    migrate_file(path, backup=True)

    backup = path.with_suffix(".csv.bak")
    assert backup.exists()

    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames == STEP_FIELDS
        rows = list(reader)

    assert len(rows) == 2
    assert [row["step"] for row in rows] == ["0", "1"]
    assert rows[0]["dt_ms"] == "0"
    assert rows[0]["noops_before"] == "0"
    assert rows[0]["cells_flooded"] == "0"
    assert rows[0]["flooded"] == ""
    assert rows[1]["time"] == "1000"
