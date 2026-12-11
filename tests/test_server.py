# API tests for validation, ordering/idempotency and metadata persistence.

from __future__ import annotations

import csv
import json

from conftest import (
    BOARD,
    OUT_OF_MOVES_BOARD,
    SOLVE_BOARD,
    read_csv_rows,
    start_payload,
    step_payload,
)


def _path(server, session_id):
    return server.SESSIONS_DIR / f"{session_id}.csv"


def _meta_path(server, session_id):
    return server.SESSIONS_DIR / f"{session_id}.meta.json"


def _start(client, **kwargs):
    return client.post("/api/session/start", json=start_payload(**kwargs))


def _step(client, payload):
    return client.post("/api/session/step", json=payload)


def test_valid_move_appends_row(client, flood_server):
    assert _start(client).status_code == 200
    payload = step_payload("session-1", BOARD, 1, 25, step=0)

    response = _step(client, payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["reward"] == 1.0
    assert body["action_classification"]

    rows = read_csv_rows(_path(flood_server, "session-1"))
    assert len(rows) == 1
    assert rows[0]["step"] == "0"
    assert rows[0]["dt_ms"] == "0"
    assert rows[0]["noops_before"] == "0"
    assert rows[0]["cells_flooded"] == "2"
    assert rows[0]["flooded"] == payload["flooded"]
    assert rows[0]["next_flooded"] == payload["next_flooded"]


def test_wrong_next_state_returns_400_and_appends_nothing(client, flood_server):
    assert _start(client).status_code == 200
    payload = step_payload("session-1", BOARD, 1, 25, step=0)
    payload["next_state"] = BOARD

    response = _step(client, payload)
    assert response.status_code == 400
    assert "NEXT STATE" in response.json()["detail"]
    assert not _path(flood_server, "session-1").exists()


def test_invalid_action_returns_400(client):
    assert _start(client).status_code == 200
    payload = step_payload("session-1", BOARD, 1, 25, step=0)
    payload["action"] = 99
    response = _step(client, payload)
    assert response.status_code == 400


def test_non_integer_action_returns_400(client):
    assert _start(client).status_code == 200
    payload = step_payload("session-1", BOARD, 1, 25, step=0)
    payload["action"] = "not-an-int"
    response = _step(client, payload)
    assert response.status_code == 400


def test_non_square_board_start_returns_400(client):
    response = _start(client, board="01234")
    assert response.status_code == 400
    assert "NOT SQUARE" in response.json()["detail"]


def test_oversized_board_start_returns_400(client):
    board = "0" * (21 * 21)
    response = _start(client, board=board, num_colors=6)
    assert response.status_code == 400
    assert "TOO LARGE" in response.json()["detail"]


def test_noop_move_returns_400(client):
    assert _start(client).status_code == 200
    payload = step_payload(
        "session-1",
        BOARD,
        0,
        25,
        step=0,
        next_board=BOARD,
    )
    response = _step(client, payload)
    assert response.status_code == 400
    assert "NO-OP" in response.json()["detail"]


def test_solved_board_updates_metadata(client, flood_server):
    assert _start(client, board=SOLVE_BOARD, max_moves=1).status_code == 200
    payload = step_payload("session-1", SOLVE_BOARD, 1, 1, step=0)
    assert payload["solved"] is True and payload["done"] is True

    response = _step(client, payload)
    assert response.status_code == 200, response.text

    meta = json.loads(_meta_path(flood_server, "session-1").read_text(encoding="utf-8"))
    assert meta["status"] == "solved"
    assert meta["finished_at"]
    rows = read_csv_rows(_path(flood_server, "session-1"))
    assert rows[0]["was_solved"] == "True"


def test_out_of_moves_board_updates_metadata(client, flood_server):
    assert _start(client, board=OUT_OF_MOVES_BOARD, max_moves=1).status_code == 200
    payload = step_payload("session-1", OUT_OF_MOVES_BOARD, 1, 1, step=0)
    assert payload["solved"] is False and payload["done"] is True

    response = _step(client, payload)
    assert response.status_code == 200, response.text

    meta = json.loads(_meta_path(flood_server, "session-1").read_text(encoding="utf-8"))
    assert meta["status"] == "out_of_moves"
    assert meta["finished_at"]


def test_oversized_step_board_returns_400(client):
    assert _start(client).status_code == 200
    payload = step_payload("session-1", BOARD, 1, 25, step=0)
    payload["next_state"] = "0" * (21 * 21)
    response = _step(client, payload)
    assert response.status_code == 400
    assert "TOO LARGE" in response.json()["detail"]


def test_done_flag_mismatch_returns_400(client):
    assert _start(client).status_code == 200
    payload = step_payload("session-1", BOARD, 1, 25, step=0)
    payload["done"] = True
    response = _step(client, payload)
    assert response.status_code == 400
    assert "DONE" in response.json()["detail"]


def test_step_before_start_returns_404(client):
    payload = step_payload("never-started", BOARD, 1, 25, step=0)
    response = _step(client, payload)
    assert response.status_code == 404


def test_duplicate_step_is_idempotent(client, flood_server):
    assert _start(client).status_code == 200
    payload = step_payload("session-1", BOARD, 1, 25, step=0)

    first = _step(client, payload)
    assert first.status_code == 200
    second = _step(client, payload)
    assert second.status_code == 200

    assert second.json()["duplicate"] is True
    assert second.json()["reward"] == first.json()["reward"]
    assert second.json()["cumulative_reward"] == first.json()["cumulative_reward"]
    assert len(read_csv_rows(_path(flood_server, "session-1"))) == 1


def test_conflicting_duplicate_returns_409(client, flood_server):
    assert _start(client).status_code == 200
    payload = step_payload("session-1", BOARD, 1, 25, step=0)
    assert _step(client, payload).status_code == 200

    conflicting = dict(payload)
    conflicting["action"] = 2
    response = _step(client, conflicting)
    assert response.status_code == 409
    assert len(read_csv_rows(_path(flood_server, "session-1"))) == 1


def test_out_of_order_step_returns_409(client):
    assert _start(client).status_code == 200
    payload = step_payload("session-1", BOARD, 1, 25, step=1)
    response = _step(client, payload)
    assert response.status_code == 409


def test_state_mismatch_returns_400(client):
    assert _start(client).status_code == 200
    payload = step_payload("session-1", BOARD, 1, 25, step=0)
    payload["state"] = "111111111"
    response = _step(client, payload)
    assert response.status_code == 400
    assert "STATE DOES NOT MATCH" in response.json()["detail"]


def test_server_restart_recovers_and_duplicate_still_idempotent(client, flood_server):
    assert _start(client).status_code == 200
    first_payload = step_payload("session-1", BOARD, 1, 25, step=0)
    assert _step(client, first_payload).status_code == 200

    # Simulate a process restart: runtime state disappears, files remain.
    with flood_server._sessions_lock:
        flood_server.session.clear()
        flood_server._session_locks.clear()

    second_payload = step_payload(
        "session-1",
        first_payload["next_state"],
        2,
        24,
        step=1,
    )
    second = _step(client, second_payload)
    assert second.status_code == 200, second.text

    duplicate = _step(client, first_payload)
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True
    assert len(read_csv_rows(_path(flood_server, "session-1"))) == 2


def test_zero_move_session_recovers_after_restart(client, flood_server):
    assert _start(client).status_code == 200
    with flood_server._sessions_lock:
        flood_server.session.clear()
        flood_server._session_locks.clear()

    payload = step_payload("session-1", BOARD, 1, 25, step=0)
    response = _step(client, payload)
    assert response.status_code == 200, response.text
    assert len(read_csv_rows(_path(flood_server, "session-1"))) == 1


def test_start_retry_does_not_reset_session(client, flood_server):
    assert _start(client).status_code == 200
    first_payload = step_payload("session-1", BOARD, 1, 25, step=0)
    assert _step(client, first_payload).status_code == 200

    retry = _start(client)
    assert retry.status_code == 200
    assert retry.json()["resumed"] is True

    second_payload = step_payload(
        "session-1",
        first_payload["next_state"],
        2,
        24,
        step=1,
    )
    assert _step(client, second_payload).status_code == 200


def test_metadata_created_on_start(client, flood_server):
    assert _start(client, seed=42).status_code == 200
    meta = json.loads(_meta_path(flood_server, "session-1").read_text(encoding="utf-8"))

    assert meta["schema_version"] == 1
    assert meta["session_id"] == "session-1"
    assert meta["seed"] == 42
    assert meta["board_size"] == 3
    assert meta["num_colors"] == 6
    assert meta["max_moves"] == 25
    assert meta["initial_board"] == BOARD
    assert meta["status"] == "active"
    assert meta["started_at"]
    assert meta["finished_at"] is None


def test_zero_move_session_appears_in_sessions(client, flood_server):
    assert _start(client).status_code == 200
    assert not _path(flood_server, "session-1").exists()

    listing = client.get("/api/sessions")
    assert listing.status_code == 200
    sessions = {item["session_id"]: item for item in listing.json()["sessions"]}
    assert "session-1" in sessions
    assert sessions["session-1"]["steps"] == 0
    assert sessions["session-1"]["status"] == "active"

    detail = client.get("/api/sessions/session-1")
    assert detail.status_code == 200
    assert detail.json()["rows"] == []


def test_abandoned_session_updates_metadata(client, flood_server, monkeypatch):
    assert _start(client).status_code == 200
    monkeypatch.setattr(flood_server, "ACTIVE_TIMEOUT_SECONDS", 0)

    listing = client.get("/api/sessions")
    assert listing.status_code == 200
    meta = json.loads(_meta_path(flood_server, "session-1").read_text(encoding="utf-8"))
    assert meta["status"] == "abandoned"
    assert meta["finished_at"]


def test_legacy_csv_still_loads(client, flood_server):
    path = _path(flood_server, "legacy-session")
    fieldnames = [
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
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerow({
            "session_id": "legacy-session",
            "timestamp": "2026-01-01T00:00:00+00:00",
            "board": BOARD,
            "moves_left": 25,
            "action": 1,
            "next_board": "112120201",
            "next_moves_left": 24,
            "was_solved": "False",
            "action_classification": "flooding 1 or 2 cells",
            "time": 0,
        })

    listing = client.get("/api/sessions")
    assert listing.status_code == 200
    sessions = {item["session_id"]: item for item in listing.json()["sessions"]}
    assert sessions["legacy-session"]["steps"] == 1

    detail = client.get("/api/sessions/legacy-session")
    assert detail.status_code == 200
    rows = detail.json()["rows"]
    assert len(rows) == 1
    assert rows[0]["step"] == 0
    assert rows[0]["dt_ms"] == 0
    assert rows[0]["flooded"] == ""


def test_step_can_continue_legacy_csv_and_upgrades_schema(client, flood_server):
    path = _path(flood_server, "legacy-live")
    fieldnames = [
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
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerow({
            "session_id": "legacy-live",
            "timestamp": "2026-01-01T00:00:00+00:00",
            "board": BOARD,
            "moves_left": 25,
            "action": 1,
            "next_board": "112120201",
            "next_moves_left": 24,
            "was_solved": "False",
            "action_classification": "flooding 1 or 2 cells",
            "time": 0,
        })

    payload = step_payload(
        "legacy-live",
        "112120201",
        2,
        24,
        step=1,
        num_colors=3,
    )
    response = _step(client, payload)
    assert response.status_code == 200, response.text

    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        from storage import STEP_FIELDS

        assert reader.fieldnames == STEP_FIELDS
        rows = list(reader)
    assert len(rows) == 2
    assert rows[0]["step"] == "0"
    assert rows[1]["step"] == "1"


def test_request_body_too_large_returns_413(client):
    response = client.post(
        "/api/session/step",
        content=b"x" * (70 * 1024),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413


def test_invalid_json_returns_400(client):
    response = client.post(
        "/api/session/start",
        content=b"{",
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 400
