import hashlib
import json
import os
import re
import sys
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from game import (
    GameValidationError,
    board_side,
    infer_num_colors,
    validate_action,
    validate_board,
    validate_transition,
)
from reward import CLASSIFICATION_SEPARATOR, classify_transition, reward_for_labels
from storage import (
    append_row,
    apply_cumulative_rewards,
    collect_classification_counts,
    normalise_row,
    read_json,
    read_rows,
    row_sort_key,
    row_time,
    to_int,
    write_json_atomic,
    write_rows,
)

BASE = Path(__file__).parent
DATA_DIR = Path(os.environ.get("FLOODIT_DATA_DIR", str(BASE / "data")))

# One CSV file (and one metadata file) per session, named by session id.
SESSIONS_DIR = DATA_DIR / "sessions"
REJECTED_DIR = DATA_DIR / "rejected"
SESSIONS_DIR.mkdir(parents=True, exist_ok=True)

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
META_SUFFIX = ".meta.json"

META_SCHEMA_VERSION = 1
ACTIVE_TIMEOUT_SECONDS = 10 * 60
MAX_STEPS = 100000
MAX_BODY_BYTES = 64 * 1024

@asynccontextmanager
async def _lifespan(_app):
    # _startup_check is defined below; it is resolved when the app starts.
    _startup_check()
    yield


app = FastAPI(lifespan=_lifespan)

# Runtime state is process-local.  Single-worker deployment is required; see
# README.md and _detect_worker_count() below.
session: dict[str, dict] = {}

# Guards the session dictionary itself.  Per-session locks guard that
# session's runtime state, CSV reads/writes and metadata writes.  The global
# lock is never held while classifying a move or doing file I/O.
_sessions_lock = threading.RLock()
_session_locks: dict[str, threading.RLock] = {}


class StartResponse(BaseModel):
    session_id : str
    size : int
    num_colors : int
    max_moves : int
    board : str
    seed : int | None = None

class StepRequest(BaseModel):
    session_id : str
    step : int
    t_ms : int
    dt_ms : int = 0
    noops_before : int = 0
    moves_left : int
    action : int
    state : str
    flooded : str = ""
    next_state : str
    next_flooded : str = ""
    cells_flooded : int = 0
    next_moves_left : int
    done : bool
    solved : bool = False


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _monotonic() -> float:
    return time.monotonic()


def _csv_path(session_id: str) -> Path:
    return SESSIONS_DIR / f"{session_id}.csv"


def _meta_path(session_id: str) -> Path:
    return SESSIONS_DIR / f"{session_id}{META_SUFFIX}"


def _lock_for(session_id: str) -> threading.RLock:
    with _sessions_lock:
        lock = _session_locks.get(session_id)
        if lock is None:
            lock = threading.RLock()
            _session_locks[session_id] = lock
        return lock


def _append_row(session_id: str, row: dict) -> None:
    append_row(_csv_path(session_id), row)


def _read_meta(session_id: str) -> dict | None:
    data = read_json(_meta_path(session_id), default=None)
    return data if isinstance(data, dict) else None


def _meta_document(meta: dict) -> dict:
    next_step = to_int(meta.get("next_step"), 0)
    return {
        "schema_version": META_SCHEMA_VERSION,
        "session_id": meta.get("session_id"),
        "seed": meta.get("seed"),
        "board_size": to_int(meta.get("board_size", meta.get("size")), 0),
        "num_colors": to_int(meta.get("num_colors"), 0),
        "max_moves": to_int(meta.get("max_moves"), 0),
        "initial_board": meta.get("initial_board") or "",
        "started_at": meta.get("started_at"),
        "status": meta.get("status") or "active",
        "finished_at": meta.get("finished_at"),
        "updated_at": _now_iso(),
        "last_step": next_step - 1 if next_step > 0 else None,
        "current_board": meta.get("current_board") or meta.get("initial_board") or "",
        "moves_left": to_int(meta.get("moves_left"), 0),
        "cumulative_reward": float(meta.get("cumulative_reward", 0.0)),
    }


def _write_meta(session_id: str, meta: dict) -> None:
    write_json_atomic(_meta_path(session_id), _meta_document(meta))


def _record_rejection(session_id: str, payload: dict, message: str) -> None:
    # Best-effort debug trail for rejected submissions; never fail the request.
    try:
        safe_id = session_id if SESSION_ID_RE.match(session_id) else "unknown"
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        name = f"{safe_id}-{stamp}-{threading.get_ident()}.json"
        REJECTED_DIR.mkdir(parents=True, exist_ok=True)
        write_json_atomic(
            REJECTED_DIR / name,
            {
                "timestamp": _now_iso(),
                "session_id": session_id,
                "reason": message,
                "payload": payload,
            },
        )
    except OSError:
        pass


def _fingerprint(payload: dict) -> str:
    # done/solved are deliberately excluded: was_solved is a session-level flag
    # that is backfilled across all rows once a board is solved, so it is not a
    # stable per-step value after a restart.
    fields = (
        "step",
        "action",
        "state",
        "next_state",
        "moves_left",
        "next_moves_left",
        "t_ms",
        "dt_ms",
        "noops_before",
        "cells_flooded",
        "flooded",
        "next_flooded",
    )
    int_fields = {
        "step",
        "action",
        "moves_left",
        "next_moves_left",
        "t_ms",
        "dt_ms",
        "noops_before",
        "cells_flooded",
    }
    normalised = {}
    for field in fields:
        value = payload.get(field, "")
        if field in int_fields:
            normalised[field] = to_int(value, 0)
        else:
            normalised[field] = "" if value is None else str(value)
    encoded = json.dumps(normalised, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _request_fingerprint(req: StepRequest) -> str:
    return _fingerprint({
        "step": req.step,
        "action": req.action,
        "state": req.state,
        "next_state": req.next_state,
        "moves_left": req.moves_left,
        "next_moves_left": req.next_moves_left,
        "t_ms": req.t_ms,
        "dt_ms": req.dt_ms,
        "noops_before": req.noops_before,
        "cells_flooded": req.cells_flooded,
        "flooded": req.flooded,
        "next_flooded": req.next_flooded,
    })


def _row_fingerprint(row: dict, step: int) -> str:
    return _fingerprint({
        "step": step,
        "action": row.get("action"),
        "state": row.get("board"),
        "next_state": row.get("next_board"),
        "moves_left": row.get("moves_left"),
        "next_moves_left": row.get("next_moves_left"),
        "t_ms": row_time(row),
        "dt_ms": row.get("dt_ms"),
        "noops_before": row.get("noops_before"),
        "cells_flooded": row.get("cells_flooded"),
        "flooded": row.get("flooded"),
        "next_flooded": row.get("next_flooded"),
    })


# Best-effort cumulative reward for an existing session CSV.
def _current_cumulative_reward(session_id: str) -> float:
    path = _csv_path(session_id)
    if not path.exists():
        return 0.0
    try:
        rows = read_rows(path)
    except OSError:
        return 0.0
    if not rows:
        return 0.0
    last = rows[-1]
    raw = last.get("cumulative_reward")
    if raw not in (None, ""):
        try:
            return float(raw)
        except (TypeError, ValueError):
            pass
    total = 0.0
    for row in rows:
        stored = (row.get("action_classification") or "").strip()
        if stored:
            total += reward_for_labels([
                label.strip() for label in stored.split(CLASSIFICATION_SEPARATOR) if label.strip()
            ])
        else:
            try:
                analysis = classify_transition(
                    row.get("board") or "",
                    row.get("next_board") or "",
                    to_int(row.get("next_moves_left")) if row.get("next_moves_left") not in (None, "") else None,
                )
                total += float(analysis.get("reward", 0.0))
            except Exception:
                pass
    return total


def _derive_status(rows: list[dict]) -> str:
    if any(str(row.get("was_solved", "")).lower() == "true" for row in rows):
        return "solved"
    if rows and to_int(rows[-1].get("next_moves_left"), -1) == 0:
        return "out_of_moves"
    return "active"


def _effective_status(meta_doc: dict | None, rows: list[dict]) -> str:
    status = str((meta_doc or {}).get("status") or "")
    derived = _derive_status(rows)
    if not status:
        return derived
    if status == "active" and derived != "active":
        return derived
    return status


def _runtime_from_rows(session_id: str, meta_doc: dict | None, raw_rows: list[dict]) -> dict:
    rows = [normalise_row(row, index) for index, row in enumerate(raw_rows)]
    rows.sort(key=row_sort_key)

    meta_doc = meta_doc or {}
    initial_board = meta_doc.get("initial_board") or (rows[0]["board"] if rows else "")
    board_size = to_int(meta_doc.get("board_size"), 0)
    if not board_size and initial_board:
        try:
            board_size = board_side(initial_board)
        except GameValidationError:
            board_size = 0

    num_colors = to_int(meta_doc.get("num_colors"), 0)
    if not num_colors and initial_board:
        try:
            num_colors = infer_num_colors(initial_board)
        except GameValidationError:
            num_colors = 0
    if not num_colors:
        num_colors = 6

    max_moves = to_int(meta_doc.get("max_moves"), 0)
    if not max_moves and rows:
        max_moves = to_int(rows[0].get("moves_left"), 0)

    last_row = rows[-1] if rows else None
    if last_row is not None:
        # The CSV is the authoritative progress record; metadata progress fields
        # are only needed for zero-move sessions.
        current_board = last_row["next_board"]
        moves_left = to_int(last_row.get("next_moves_left"), max_moves)
    else:
        current_board = str(meta_doc.get("current_board") or initial_board)
        moves_left = to_int(meta_doc.get("moves_left"), max_moves)

    next_step = max((to_int(row.get("step"), 0) for row in rows), default=-1) + 1

    steps: dict[int, dict] = {}
    for row in rows:
        step = to_int(row.get("step"), 0)
        reward = float(row.get("reward", 0.0))
        cumulative = row.get("cumulative_reward")
        if cumulative in (None, ""):
            cumulative = 0.0
        response = {
            "ok": True,
            "reward": int(reward) if reward.is_integer() else reward,
            "cumulative_reward": (
                int(float(cumulative)) if float(cumulative).is_integer() else float(cumulative)
            ),
            "action_classification": row.get("action_classification") or "",
        }
        steps[step] = {"fingerprint": _row_fingerprint(row, step), "response": response}

    status = _effective_status(meta_doc, rows)
    if not status:
        status = "active"

    solved = status == "solved"
    done = status in ("solved", "out_of_moves", "abandoned")
    started_at = meta_doc.get("started_at") or (rows[0].get("timestamp") if rows else None) or _now_iso()
    finished_at = meta_doc.get("finished_at")

    return {
        "session_id": session_id,
        "started": _monotonic(),
        "last_seen": _monotonic(),
        "done": done,
        "solved": solved,
        "status": status,
        "started_at": started_at,
        "finished_at": finished_at,
        "seed": meta_doc.get("seed"),
        "board_size": board_size,
        "size": board_size,
        "num_colors": num_colors,
        "max_moves": max_moves,
        "initial_board": initial_board,
        "current_board": current_board,
        "moves_left": moves_left,
        "next_step": next_step,
        "cumulative_reward": _current_cumulative_reward(session_id),
        "steps": steps,
    }


def _rehydrate_session(session_id: str) -> dict | None:
    meta_doc = _read_meta(session_id)
    path = _csv_path(session_id)
    raw_rows: list[dict] = []
    if path.exists():
        try:
            raw_rows = read_rows(path)
        except OSError:
            raw_rows = []
    if meta_doc is None and not raw_rows and not path.exists():
        return None
    return _runtime_from_rows(session_id, meta_doc, raw_rows)


def _sort_session(session_id: str, solved: bool | None = None) -> None:
    path = _csv_path(session_id)
    if not path.exists():
        return

    rows = read_rows(path)
    if not rows:
        return

    rows = [normalise_row(row, index) for index, row in enumerate(rows)]
    rows.sort(key=row_sort_key)
    if solved is not None:
        for row in rows:
            row["was_solved"] = str(solved)
    rows = apply_cumulative_rewards(rows)

    write_rows(path, rows)


def _has_active_players(now: float) -> bool:
    with _sessions_lock:
        metas = list(session.values())
    for meta in metas:
        if meta.get("done"):
            continue
        if now - meta.get("last_seen", 0.0) < ACTIVE_TIMEOUT_SECONDS:
            return True
    return False


def _sweep_abandoned(now: float | None = None) -> None:
    now = _monotonic() if now is None else now
    with _sessions_lock:
        candidates = [
            session_id
            for session_id, meta in session.items()
            if not meta.get("done")
            and now - meta.get("last_seen", 0.0) >= ACTIVE_TIMEOUT_SECONDS
        ]

    for session_id in candidates:
        lock = _lock_for(session_id)
        with lock:
            with _sessions_lock:
                meta = session.get(session_id)
                if meta is None or meta.get("done"):
                    continue
                if now - meta.get("last_seen", 0.0) < ACTIVE_TIMEOUT_SECONDS:
                    continue
                meta["done"] = True
                meta["status"] = "abandoned"
                meta["finished_at"] = _now_iso()
                snapshot = dict(meta)
            try:
                _write_meta(session_id, snapshot)
            except OSError:
                pass


def _validate_session_id(session_id: str) -> None:
    if not SESSION_ID_RE.match(session_id):
        raise HTTPException(status_code=400, detail="INVALID SESSION ID")


def _validate_step_number(step: int) -> None:
    if isinstance(step, bool) or not isinstance(step, int):
        raise HTTPException(status_code=400, detail="STEP MUST BE AN INTEGER")
    if step < 0 or step > MAX_STEPS:
        raise HTTPException(status_code=400, detail="STEP OUT OF RANGE")


@app.post("/api/session/start")
def start(req : StartResponse):
    _validate_session_id(req.session_id)
    _sweep_abandoned()

    try:
        side = validate_board(req.board, req.num_colors)
    except GameValidationError as exc:
        _record_rejection(req.session_id, req.model_dump(), str(exc))
        raise HTTPException(status_code=400, detail=str(exc))

    if req.size != side:
        _record_rejection(req.session_id, req.model_dump(), "SIZE DOES NOT MATCH BOARD")
        raise HTTPException(status_code=400, detail="SIZE DOES NOT MATCH BOARD")
    if req.max_moves <= 0 or req.max_moves > MAX_STEPS:
        _record_rejection(req.session_id, req.model_dump(), "MAX MOVES OUT OF RANGE")
        raise HTTPException(status_code=400, detail="MAX MOVES OUT OF RANGE")
    if req.seed is not None and (not isinstance(req.seed, int) or req.seed < 0 or req.seed > 0xFFFFFFFF):
        _record_rejection(req.session_id, req.model_dump(), "SEED OUT OF RANGE")
        raise HTTPException(status_code=400, detail="SEED OUT OF RANGE")

    lock = _lock_for(req.session_id)
    with lock:
        with _sessions_lock:
            existing = session.get(req.session_id)

        if existing is None and (
            _meta_path(req.session_id).exists() or _csv_path(req.session_id).exists()
        ):
            existing = _rehydrate_session(req.session_id)

        if existing is not None:
            # Start is idempotent for retries of the same session.  A different
            # board/seed with an existing id is a conflict, not a reset.
            if (
                existing.get("initial_board") == req.board
                and to_int(existing.get("max_moves"), 0) == req.max_moves
                and existing.get("seed") in (None, req.seed)
            ):
                return {"ok": True, "resumed": True}
            _record_rejection(req.session_id, req.model_dump(), "SESSION ALREADY EXISTS")
            raise HTTPException(status_code=409, detail="SESSION ALREADY EXISTS")

        now = _monotonic()
        meta = {
            "session_id": req.session_id,
            "started": now,
            "last_seen": now,
            "done": False,
            "solved": False,
            "status": "active",
            "started_at": _now_iso(),
            "finished_at": None,
            "seed": req.seed,
            "board_size": side,
            "size": side,
            "num_colors": req.num_colors,
            "max_moves": req.max_moves,
            "initial_board": req.board,
            "current_board": req.board,
            "moves_left": req.max_moves,
            "next_step": 0,
            "cumulative_reward": 0.0,
            "steps": {},
        }
        _write_meta(req.session_id, meta)
        with _sessions_lock:
            session[req.session_id] = meta

    print(f"[start] {req.session_id[:8]} size={req.size} colors={req.num_colors} "
          f"moves={req.max_moves} seed={req.seed} board={req.board}")
    return {"ok" : True}

@app.post("/api/session/step")
def step(req : StepRequest):
    _validate_session_id(req.session_id)
    _validate_step_number(req.step)

    lock = _lock_for(req.session_id)
    with lock:
        with _sessions_lock:
            meta = session.get(req.session_id)
        if meta is None:
            meta = _rehydrate_session(req.session_id)
            if meta is None:
                _record_rejection(req.session_id, req.model_dump(), "UNKNOWN SESSION")
                raise HTTPException(status_code=404, detail="UNKNOWN SESSION")
            with _sessions_lock:
                session[req.session_id] = meta

        meta.setdefault("steps", {})
        next_step = to_int(meta.get("next_step"), 0)
        steps = meta["steps"]

        if req.step < next_step:
            existing_step = steps.get(req.step)
            if existing_step is None:
                _record_rejection(req.session_id, req.model_dump(), "STEP ALREADY RECORDED")
                raise HTTPException(status_code=409, detail="STEP ALREADY RECORDED")
            if existing_step.get("fingerprint") != _request_fingerprint(req):
                _record_rejection(req.session_id, req.model_dump(), "STEP CONFLICT")
                raise HTTPException(
                    status_code=409,
                    detail="STEP CONFLICT: THIS STEP WAS ALREADY RECORDED WITH DIFFERENT DATA",
                )
            result = dict(existing_step.get("response", {}))
            result["duplicate"] = True
            return result

        if req.step > next_step:
            _record_rejection(
                req.session_id,
                req.model_dump(),
                f"OUT OF ORDER STEP: EXPECTED {next_step}",
            )
            raise HTTPException(
                status_code=409,
                detail=f"OUT OF ORDER STEP: EXPECTED {next_step}",
            )

        if meta.get("done"):
            _record_rejection(req.session_id, req.model_dump(), "SESSION COMPLETE")
            raise HTTPException(status_code=409, detail="SESSION COMPLETE")

        num_colors = to_int(meta.get("num_colors"), 0)
        try:
            validate_board(req.state, num_colors)
            validate_board(req.next_state, num_colors)
            validate_action(req.action, num_colors)
        except GameValidationError as exc:
            _record_rejection(req.session_id, req.model_dump(), str(exc))
            raise HTTPException(status_code=400, detail=str(exc))

        if req.state != meta.get("current_board"):
            _record_rejection(req.session_id, req.model_dump(), "STATE DOES NOT MATCH SESSION")
            raise HTTPException(status_code=400, detail="STATE DOES NOT MATCH SESSION")
        if req.moves_left != to_int(meta.get("moves_left"), -1):
            _record_rejection(req.session_id, req.model_dump(), "MOVES LEFT DOES NOT MATCH SESSION")
            raise HTTPException(status_code=400, detail="MOVES LEFT DOES NOT MATCH SESSION")

        try:
            validated = validate_transition(
                req.state,
                req.action,
                req.next_state,
                req.moves_left,
                req.next_moves_left,
                req.done,
                req.solved,
                num_colors,
            )
        except GameValidationError as exc:
            _record_rejection(req.session_id, req.model_dump(), str(exc))
            raise HTTPException(status_code=400, detail=str(exc))

        analysis = classify_transition(
            req.state,
            validated["next_state"],
            req.next_moves_left,
        )

        prev_cum = float(meta.get("cumulative_reward", 0.0))
        reward = float(analysis["reward"])
        cumulative_reward = prev_cum + reward
        reward_out = int(reward) if reward.is_integer() else reward
        cumulative_out = int(cumulative_reward) if cumulative_reward.is_integer() else cumulative_reward

        row = {
            "session_id": req.session_id,
            "step": req.step,
            "timestamp": _now_iso(),
            "board": req.state,
            "moves_left": req.moves_left,
            "action": req.action,
            "next_board": validated["next_state"],
            "next_moves_left": req.next_moves_left,
            "reward": reward_out,
            "was_solved": validated["solved"],
            "action_classification": analysis["action_classification"],
            "cumulative_reward": cumulative_out,
            "time": req.t_ms,
            "dt_ms": req.dt_ms,
            "noops_before": req.noops_before,
            "cells_flooded": req.cells_flooded,
            "flooded": req.flooded,
            "next_flooded": req.next_flooded,
        }

        try:
            _append_row(req.session_id, row)
        except OSError as exc:
            _record_rejection(req.session_id, req.model_dump(), f"CSV WRITE FAILED: {exc}")
            raise HTTPException(status_code=500, detail="COULD NOT WRITE SESSION")

        response = {
            "ok": True,
            "reward": reward_out,
            "cumulative_reward": cumulative_out,
            "action_classification": analysis["action_classification"],
        }

        meta["last_seen"] = _monotonic()
        meta["current_board"] = validated["next_state"]
        meta["moves_left"] = req.next_moves_left
        meta["next_step"] = req.step + 1
        meta["cumulative_reward"] = cumulative_reward
        steps[req.step] = {
            "fingerprint": _request_fingerprint(req),
            "response": response,
        }

        if validated["solved"]:
            meta["solved"] = True
            meta["done"] = True
            meta["status"] = "solved"
            meta["finished_at"] = _now_iso()
        elif validated["done"]:
            meta["done"] = True
            meta["status"] = "out_of_moves"
            meta["finished_at"] = _now_iso()
        else:
            meta["status"] = "active"

        if validated["done"]:
            try:
                _write_meta(req.session_id, meta)
            except OSError:
                pass
            try:
                _sort_session(req.session_id, solved=True if validated["solved"] else None)
            except OSError:
                pass

    print(f"[{req.session_id[:8]} step {req.step}] t={req.t_ms}ms (+{req.dt_ms}ms) "
          f"noops={req.noops_before} moves {req.moves_left}->{req.next_moves_left} "
          f"action={req.action} flooded +{analysis['new_cells']} done={req.done} "
          f"reward={analysis['reward']} class={analysis['action_classification']}")
    print(f"    before: {req.state} / {req.flooded}")
    print(f"    after : {validated['next_state']} / {req.next_flooded}")
    return response

@app.get("/api/ping")
def ping():
    return {"ok": True}


@app.get("/api/sessions")
def list_sessions():
    _sweep_abandoned()

    session_ids = set()
    for path in SESSIONS_DIR.glob("*.csv"):
        if SESSION_ID_RE.match(path.stem):
            session_ids.add(path.stem)
    for path in SESSIONS_DIR.glob(f"*{META_SUFFIX}"):
        session_id = path.name[:-len(META_SUFFIX)]
        if SESSION_ID_RE.match(session_id):
            session_ids.add(session_id)

    entries = []
    for session_id in session_ids:
        lock = _lock_for(session_id)
        with lock:
            path = _csv_path(session_id)
            meta_doc = _read_meta(session_id)
            raw_rows: list[dict] = []
            if path.exists():
                try:
                    raw_rows = read_rows(path)
                except OSError:
                    raw_rows = []

            rows = [normalise_row(row, index) for index, row in enumerate(raw_rows)]
            rows.sort(key=row_sort_key)

            status = _effective_status(meta_doc, rows)
            was_solved = status == "solved" or any(
                str(row.get("was_solved", "")).lower() == "true" for row in rows
            )
            last_timestamp = rows[-1].get("timestamp") if rows else None
            if not last_timestamp and meta_doc:
                last_timestamp = meta_doc.get("started_at")

            mtimes = [meta_path.stat().st_mtime for meta_path in (path, _meta_path(session_id)) if meta_path.exists()]
            mtime = max(mtimes) if mtimes else 0.0

            entries.append({
                "session_id": session_id,
                "steps": len(rows),
                "was_solved": was_solved,
                "status": status,
                "last_timestamp": last_timestamp,
                "classification_counts": collect_classification_counts(rows),
                "mtime": mtime,
            })

    entries.sort(key=lambda item: (item["mtime"], item["session_id"]), reverse=True)
    for entry in entries:
        entry.pop("mtime", None)
    return {"sessions": entries}


@app.get("/api/sessions/{session_id}")
def session_rows(session_id: str):
    _validate_session_id(session_id)
    lock = _lock_for(session_id)
    with lock:
        path = _csv_path(session_id)
        meta_doc = _read_meta(session_id)
        if not path.exists() and meta_doc is None:
            raise HTTPException(status_code=404, detail="UNKNOWN SESSION")

        raw_rows = read_rows(path) if path.exists() else []
        rows = [normalise_row(row, index) for index, row in enumerate(raw_rows)]
        rows.sort(key=row_sort_key)

        result_rows = []
        previous_time: int | None = None
        cumulative_reward = 0.0
        for row in rows:
            elapsed = row_time(row)
            derived_move_time = elapsed if previous_time is None else max(0, elapsed - previous_time)
            stored_dt = to_int(row.get("dt_ms"), 0)
            move_time = stored_dt if stored_dt > 0 else derived_move_time
            previous_time = elapsed

            analysis = classify_transition(
                row["board"],
                row["next_board"],
                to_int(row["next_moves_left"]),
            )
            stored = (row.get("action_classification") or "").strip()
            labels = [
                label.strip()
                for label in stored.split(CLASSIFICATION_SEPARATOR)
                if label.strip()
            ]
            if labels:
                reward = reward_for_labels(labels)
            else:
                labels = analysis["labels"]
                reward = analysis["reward"]

            cumulative_reward += float(reward)
            reward_out = int(reward) if float(reward).is_integer() else float(reward)
            cumulative_out = int(cumulative_reward) if float(cumulative_reward).is_integer() else float(cumulative_reward)

            result_rows.append({
                "session_id": row.get("session_id"),
                "step": to_int(row.get("step"), 0),
                "time": elapsed,
                "move_time": move_time,
                "dt_ms": to_int(row.get("dt_ms"), 0),
                "noops_before": to_int(row.get("noops_before"), 0),
                "cells_flooded": to_int(row.get("cells_flooded"), 0),
                "timestamp": row.get("timestamp"),
                "board": row.get("board"),
                "moves_left": to_int(row.get("moves_left")),
                "action": to_int(row.get("action")),
                "next_board": row.get("next_board"),
                "next_moves_left": to_int(row.get("next_moves_left")),
                "reward": reward_out,
                "was_solved": str(row.get("was_solved", "")).lower() == "true",
                "action_classification": stored or analysis["action_classification"],
                "labels": labels,
                "cumulative_reward": cumulative_out,
                "flooded_before": analysis["flooded_before"],
                "flooded_after": analysis["flooded_after"],
                "new_cells": analysis["new_cells"],
                "boundary_cells": analysis["boundary_cells"],
                "flooded": row.get("flooded"),
                "next_flooded": row.get("next_flooded"),
            })

        status = _effective_status(meta_doc, rows)
        return {
            "session_id": session_id,
            "status": status,
            "meta": meta_doc,
            "rows": result_rows,
        }


NO_CACHE_HEADERS = {"Cache-Control": "no-cache"}


@app.middleware("http")
async def limit_request_body(request: Request, call_next):
    if request.url.path.startswith("/api/"):
        raw_length = request.headers.get("content-length")
        if raw_length is not None:
            try:
                if int(raw_length) > MAX_BODY_BYTES:
                    return JSONResponse(
                        status_code=413,
                        content={"detail": "REQUEST BODY TOO LARGE"},
                    )
            except ValueError:
                pass
    return await call_next(request)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    if request.url.path.startswith("/api/"):
        parts = []
        for error in exc.errors():
            location = ".".join(str(part) for part in error.get("loc", ()))
            message = str(error.get("msg", "invalid value"))
            parts.append(f"{location}: {message}" if location else message)
        detail = "INVALID REQUEST BODY"
        if parts:
            detail = f"{detail}: {'; '.join(parts)}"
        return JSONResponse(status_code=400, content={"detail": detail})
    return JSONResponse(status_code=400, content={"detail": "INVALID REQUEST"})


@app.exception_handler(404)
async def not_found_handler(request: Request, exc: HTTPException):
    # Return the themed 404 page for browser routes, JSON for API routes.
    path = request.url.path
    if path == "/api" or path.startswith("/api/"):
        return JSONResponse(
            status_code=404,
            content={"detail": getattr(exc, "detail", "NOT FOUND")},
        )
    return FileResponse(
        BASE / "404.html",
        status_code=404,
        headers=NO_CACHE_HEADERS,
    )


def _detect_worker_count() -> int:
    for env_name in ("WEB_CONCURRENCY", "UVICORN_WORKERS"):
        raw = os.environ.get(env_name)
        if raw:
            try:
                return max(1, int(raw))
            except ValueError:
                pass
    for index, arg in enumerate(sys.argv):
        if arg == "--workers" and index + 1 < len(sys.argv):
            try:
                return max(1, int(sys.argv[index + 1]))
            except ValueError:
                pass
        if arg.startswith("--workers="):
            try:
                return max(1, int(arg.split("=", 1)[1]))
            except ValueError:
                pass
    return 1


def _startup_check():
    workers = _detect_worker_count()
    if workers > 1:
        print(
            "[warning] FloodIt Web is single-worker only. "
            f"Detected {workers} workers; run uvicorn WITHOUT --workers.",
            file=sys.stderr,
        )


@app.get("/dataanalysis")
@app.get("/dataanalysis.html")
def dataanalysis():
    return FileResponse(BASE / "dataanalysis.html", headers=NO_CACHE_HEADERS)


@app.get("/dataanalysis.js")
def dataanalysis_js():
    return FileResponse(BASE / "dataanalysis.js", media_type="application/javascript", headers=NO_CACHE_HEADERS)


@app.get("/")
def index():
    return FileResponse(BASE / "index.html", headers=NO_CACHE_HEADERS)

@app.get("/style.css")
def css():
    return FileResponse(BASE / "style.css", media_type="text/css", headers=NO_CACHE_HEADERS)

@app.get("/script.js")
def js():
    return FileResponse(BASE / "script.js", media_type="application/javascript", headers=NO_CACHE_HEADERS)
