# Shared pytest fixtures and payload builders.
#
# Every test runs against a temporary data directory; the real data/sessions
# files are never touched.

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server as server_module
from game import encode_flooded, is_solved, simulate_move
from reward import count_cells, decode_board, flooded_mask


BOARD = "012120201"
SOLVE_BOARD = "011111111"
OUT_OF_MOVES_BOARD = "012012012"


def start_payload(
    session_id: str = "session-1",
    board: str = BOARD,
    num_colors: int = 6,
    max_moves: int = 25,
    seed: int | None = 123,
    size: int | None = None,
) -> dict:
    return {
        "session_id": session_id,
        "size": size if size is not None else int(len(board) ** 0.5),
        "num_colors": num_colors,
        "max_moves": max_moves,
        "board": board,
        "seed": seed,
    }


def step_payload(
    session_id: str,
    board: str,
    action: int,
    moves_left: int,
    step: int = 0,
    num_colors: int = 6,
    next_board: str | None = None,
    done: bool | None = None,
    solved: bool | None = None,
    t_ms: int | None = None,
    **overrides,
) -> dict:
    if next_board is None:
        next_board = simulate_move(board, action, num_colors)

    computed_solved = is_solved(next_board, num_colors)
    next_moves_left = moves_left - 1
    computed_done = computed_solved or next_moves_left == 0

    before_mask = flooded_mask(decode_board(board))
    after_mask = flooded_mask(decode_board(next_board))
    cells_flooded = count_cells(after_mask) - count_cells(before_mask)

    payload = {
        "session_id": session_id,
        "step": step,
        "t_ms": (step * 1000) if t_ms is None else t_ms,
        "dt_ms": 1000 if step else 0,
        "noops_before": 0,
        "moves_left": moves_left,
        "action": action,
        "state": board,
        "flooded": encode_flooded(board),
        "next_state": next_board,
        "next_flooded": encode_flooded(next_board),
        "cells_flooded": cells_flooded,
        "next_moves_left": next_moves_left,
        "done": computed_done if done is None else done,
        "solved": computed_solved if solved is None else solved,
    }
    payload.update(overrides)
    return payload


def read_csv_rows(path: Path) -> list[dict]:
    import csv

    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


@pytest.fixture()
def flood_server(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    sessions_dir = data_dir / "sessions"
    rejected_dir = data_dir / "rejected"
    sessions_dir.mkdir(parents=True)
    rejected_dir.mkdir(parents=True)

    monkeypatch.setattr(server_module, "DATA_DIR", data_dir)
    monkeypatch.setattr(server_module, "SESSIONS_DIR", sessions_dir)
    monkeypatch.setattr(server_module, "REJECTED_DIR", rejected_dir)

    with server_module._sessions_lock:
        server_module.session.clear()
        server_module._session_locks.clear()

    yield server_module

    with server_module._sessions_lock:
        server_module.session.clear()
        server_module._session_locks.clear()


@pytest.fixture()
def client(flood_server):
    from fastapi.testclient import TestClient

    with TestClient(flood_server.app) as test_client:
        yield test_client
