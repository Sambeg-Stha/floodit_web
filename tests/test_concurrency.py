# Concurrency tests: sessions, CSV access and dictionary iteration.

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from conftest import BOARD, read_csv_rows, start_payload, step_payload


def _play_session(app, session_id: str, steps: int = 5) -> None:
    with TestClient(app) as client:
        assert client.post("/api/session/start", json=start_payload(session_id)).status_code == 200
        board = BOARD
        moves = 25
        for step in range(steps):
            current = int(board[0])
            action = (current + 1) % 6
            payload = step_payload(session_id, board, action, moves, step=step)
            response = client.post("/api/session/step", json=payload)
            assert response.status_code == 200, response.text
            board = payload["next_state"]
            moves -= 1


def test_two_concurrent_sessions_do_not_corrupt_csv(flood_server):
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(_play_session, flood_server.app, "parallel-a", 5),
            pool.submit(_play_session, flood_server.app, "parallel-b", 5),
        ]
        for future in futures:
            future.result()

    for session_id in ("parallel-a", "parallel-b"):
        path = flood_server.SESSIONS_DIR / f"{session_id}.csv"
        rows = read_csv_rows(path)
        assert len(rows) == 5
        assert [int(row["step"]) for row in rows] == [0, 1, 2, 3, 4]
        assert all(row["session_id"] == session_id for row in rows)


def test_concurrent_duplicate_step_appends_once(flood_server):
    with TestClient(flood_server.app) as setup_client:
        assert setup_client.post("/api/session/start", json=start_payload("dup-session")).status_code == 200

    payload = step_payload("dup-session", BOARD, 1, 25, step=0)

    def send():
        with TestClient(flood_server.app) as client:
            response = client.post("/api/session/step", json=payload)
            return response.status_code, response.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: send(), range(2)))

    assert [status for status, _ in results] == [200, 200]
    rows = read_csv_rows(flood_server.SESSIONS_DIR / "dup-session.csv")
    assert len(rows) == 1


def test_has_active_players_safe_while_starting(flood_server):
    server = flood_server

    def start_many(offset: int):
        for index in range(offset, offset + 25):
            payload = start_payload(f"iter-{index}")
            server.start(server.StartResponse(**payload))

    def read_many():
        for _ in range(400):
            server._has_active_players(time.monotonic())

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [
            pool.submit(start_many, 0),
            pool.submit(start_many, 25),
            pool.submit(read_many),
        ]
        for future in futures:
            future.result()


def test_concurrent_read_and_step(flood_server):
    with TestClient(flood_server.app) as setup_client:
        assert setup_client.post("/api/session/start", json=start_payload("read-write")).status_code == 200

    total_steps = 6
    payloads = []
    board = BOARD
    moves = 25
    for step in range(total_steps):
        current = int(board[0])
        action = (current + 1) % 6
        payload = step_payload("read-write", board, action, moves, step=step)
        payloads.append(payload)
        board = payload["next_state"]
        moves -= 1

    def write_steps():
        with TestClient(flood_server.app) as client:
            for payload in payloads:
                response = client.post("/api/session/step", json=payload)
                assert response.status_code == 200, response.text

    def read_steps():
        with TestClient(flood_server.app) as client:
            for _ in range(40):
                response = client.get("/api/sessions/read-write")
                assert response.status_code == 200
                assert isinstance(response.json()["rows"], list)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(write_steps), pool.submit(read_steps)]
        for future in futures:
            future.result()

    rows = read_csv_rows(flood_server.SESSIONS_DIR / "read-write.csv")
    assert len(rows) == total_steps
    assert [int(row["step"]) for row in rows] == list(range(total_steps))


def test_concurrent_start_and_step_never_500(flood_server):
    payload = start_payload("racing-session")
    step = step_payload("racing-session", BOARD, 1, 25, step=0)

    def do_start():
        with TestClient(flood_server.app) as client:
            return client.post("/api/session/start", json=payload).status_code

    def do_step():
        with TestClient(flood_server.app) as client:
            return client.post("/api/session/step", json=step).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        start_future = pool.submit(do_start)
        step_future = pool.submit(do_step)
        start_status = start_future.result()
        step_status = step_future.result()

    assert start_status == 200
    assert step_status in (200, 404)
    path = flood_server.SESSIONS_DIR / "racing-session.csv"
    if step_status == 200:
        rows = read_csv_rows(path)
        assert len(rows) == 1
    else:
        assert not path.exists()
