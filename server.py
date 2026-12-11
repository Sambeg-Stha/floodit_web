import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from reward import CLASSIFICATION_SEPARATOR, classify_transition, reward_for_labels
from storage import (
    append_row,
    apply_cumulative_rewards,
    collect_classification_counts,
    normalise_row,
    read_rows,
    row_time,
    to_int,
    write_rows,
)

BASE = Path(__file__).parent
DATA_DIR = BASE / "data"
DATA_DIR.mkdir(exist_ok=True)

# One CSV file per session, named by session id
SESSIONS_DIR = DATA_DIR / "sessions"
SESSIONS_DIR.mkdir(exist_ok=True)

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

ACTIVE_TIMEOUT_SECONDS = 10 * 60

app = FastAPI()
session: dict[str, dict] = {}
_csv_lock = threading.Lock()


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
    flooded : str
    next_state : str
    next_flooded : str
    cells_flooded : int
    next_moves_left : int
    done : bool
    solved : bool = False


def _csv_path(session_id: str) -> Path:
    return SESSIONS_DIR / f"{session_id}.csv"


def _append_row(session_id: str, row: dict) -> None:
    append_row(_csv_path(session_id), row)


def _sort_session(session_id: str, solved: bool | None = None) -> None:
    path = _csv_path(session_id)
    if not path.exists():
        return

    rows = read_rows(path)
    if not rows:
        return

    rows = [normalise_row(row, index) for index, row in enumerate(rows)]
    rows.sort(key=row_time)
    if solved is not None:
        for row in rows:
            row["was_solved"] = str(solved)
    rows = apply_cumulative_rewards(rows)

    write_rows(path, rows)


def _has_active_players(now: float) -> bool:
    for meta in session.values():
        if meta.get("done"):
            continue
        if now - meta.get("last_seen", 0.0) < ACTIVE_TIMEOUT_SECONDS:
            return True
    return False


def _current_cumulative_reward(session_id: str) -> float:
    """Best-effort cumulative reward for an existing session CSV."""
    path = _csv_path(session_id)
    if not path.exists():
        return 0.0
    try:
        rows = read_rows(path)
    except OSError:
        return 0.0
    if not rows:
        return 0.0
    # If rows already have cumulative_reward, use the last one.
    last = rows[-1]
    raw = last.get("cumulative_reward")
    if raw not in (None, ""):
        try:
            return float(raw)
        except (TypeError, ValueError):
            pass
    # Fallback: derive from classifications.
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


def _record_step(req: StepRequest) -> dict:
    now = time.monotonic()
    meta = session.get(req.session_id)
    solved = req.solved or bool(meta and meta.get("solved"))

    analysis = classify_transition(
        req.state,
        req.next_state,
        req.next_moves_left,
    )

    with _csv_lock:
        if meta is None:
            prev_cum = _current_cumulative_reward(req.session_id)
        else:
            if "cumulative_reward" not in meta:
                meta["cumulative_reward"] = _current_cumulative_reward(req.session_id)
            prev_cum = float(meta.get("cumulative_reward", 0.0))

        reward = float(analysis["reward"])
        cumulative_reward = prev_cum + reward
        # Keep CSV clean for whole numbers.
        reward_out = int(reward) if reward.is_integer() else reward
        cumulative_out = int(cumulative_reward) if float(cumulative_reward).is_integer() else cumulative_reward

        row = {
            "session_id": req.session_id,
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "board": req.state,
            "moves_left": req.moves_left,
            "action": req.action,
            "next_board": req.next_state,
            "next_moves_left": req.next_moves_left,
            "reward": reward_out,
            "was_solved": solved,
            "action_classification": analysis["action_classification"],
            "cumulative_reward": cumulative_out,
            "time": req.t_ms,
        }

        _append_row(req.session_id, row)

        if meta is not None:
            meta["last_seen"] = now
            meta["cumulative_reward"] = cumulative_reward
            if req.solved:
                meta["solved"] = True
                meta["done"] = True
            elif req.done:
                meta["done"] = True
        if solved or req.done or not _has_active_players(now):
            _sort_session(req.session_id, solved=True if solved else None)

    # expose cumulative reward in the returned analysis for convenience
    analysis["cumulative_reward"] = cumulative_out
    return analysis


def _validate_session_id(session_id: str) -> None:
    if not SESSION_ID_RE.match(session_id):
        raise HTTPException(status_code=400, detail="INVALID SESSION ID")


@app.post("/api/session/start")
def start(req : StartResponse):
    _validate_session_id(req.session_id)

    now = time.monotonic()
    session[req.session_id] = {
        "started": now,
        "last_seen": now,
        "done": False,
    }
    print(f"[start] {req.session_id[:8]} size={req.size} colors={req.num_colors} "
          f"moves={req.max_moves} seed={req.seed} board={req.board}")
    return {"ok" : True}

@app.post("/api/session/step")
def step(req : StepRequest):
    _validate_session_id(req.session_id)

    if req.session_id not in session:
        raise HTTPException(status_code=404, detail="UNKNOWN SESSION")

    analysis = _record_step(req)

    print(f"[{req.session_id[:8]} step {req.step}] t={req.t_ms}ms (+{req.dt_ms}ms) "
          f"noops={req.noops_before} moves {req.moves_left}->{req.next_moves_left} "
          f"action={req.action} flooded +{analysis['new_cells']} done={req.done} "
          f"reward={analysis['reward']} class={analysis['action_classification']}")
    print(f"    before: {req.state} / {req.flooded}")
    print(f"    after : {req.next_state} / {req.next_flooded}")
    return {
        "ok": True,
        "reward": analysis["reward"],
        "cumulative_reward": analysis.get("cumulative_reward"),
        "action_classification": analysis["action_classification"],
    }

@app.get("/api/ping")
def ping():
    return {"ok": True}


@app.get("/api/sessions")
def list_sessions():
    files = sorted(
        SESSIONS_DIR.glob("*.csv"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    sessions = []
    for path in files:
        try:
            raw_rows = read_rows(path)
        except OSError:
            continue

        rows = [normalise_row(row, index) for index, row in enumerate(raw_rows)]
        rows.sort(key=row_time)
        sessions.append({
            "session_id": path.stem,
            "steps": len(rows),
            "was_solved": any(
                str(row.get("was_solved", "")).lower() == "true" for row in rows
            ),
            "last_timestamp": rows[-1].get("timestamp") if rows else None,
            "classification_counts": collect_classification_counts(rows),
        })
    return {"sessions": sessions}


@app.get("/api/sessions/{session_id}")
def session_rows(session_id: str):
    _validate_session_id(session_id)
    path = _csv_path(session_id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="UNKNOWN SESSION")

    raw_rows = read_rows(path)
    rows = [normalise_row(row, index) for index, row in enumerate(raw_rows)]
    rows.sort(key=row_time)

    result_rows = []
    previous_time: int | None = None
    cumulative_reward = 0.0
    for index, row in enumerate(rows):
        elapsed = row_time(row)
        move_time = elapsed if previous_time is None else max(0, elapsed - previous_time)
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
            "step": index,
            "time": elapsed,
            "move_time": move_time,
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
        })

    return {
        "session_id": session_id,
        "rows": result_rows,
    }


NO_CACHE_HEADERS = {"Cache-Control": "no-cache"}


@app.exception_handler(404)
async def not_found_handler(request: Request, exc: HTTPException):
    """Return the themed 404 page for browser routes, JSON for API routes."""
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
