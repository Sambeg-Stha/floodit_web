# FloodIt Web

## Run the server
# Create the virtual environment and install dependencies
python3 -m venv venv
./venv/bin/pip install -r requirements.txt

# Start the server (no activation needed)
./venv/bin/python -m uvicorn server:app --reload

Then open http://127.0.0.1:8000 in your browser.
Data analysis is at http://127.0.0.1:8000/dataanalysis.html.

## Deployment: single worker only

FloodIt Web keeps live session state in memory and serialises CSV access with
per-process locks. Run **one** Uvicorn worker:

```bash
./venv/bin/python -m uvicorn server:app --reload
```

Do **not** pass `--workers N` (N > 1) and do not set `WEB_CONCURRENCY` or
`UVICORN_WORKERS` above 1. The server prints a startup warning when it detects
more than one worker. Multi-worker deployments would race each other's CSVs
and in-memory state; SQLite-backed state is out of scope for this phase.

## Stored data

Each session has two files under `data/sessions/`:

- `<session_id>.meta.json` — session metadata, written on start and when the
  session finishes or is abandoned:
  `schema_version`, `session_id`, `seed`, `board_size`, `num_colors`,
  `max_moves`, `initial_board`, `started_at`, `status`
  (`active`, `solved`, `out_of_moves`, `abandoned`), `finished_at`, plus
  progress fields (`last_step`, `current_board`, `moves_left`,
  `cumulative_reward`).
- `<session_id>.csv` — one row per submitted game step. Columns:
  `session_id`, `step`, `timestamp`, `board`, `moves_left`, `action`,
  `next_board`, `next_moves_left`, `reward`, `was_solved`,
  `action_classification`, `cumulative_reward`, `time`, `dt_ms`,
  `noops_before`, `cells_flooded`, `flooded`, `next_flooded`.

`step` is the monotonic zero-based move number and is used to reject
out-of-order submissions and to make retries idempotent. `time` is the elapsed
milliseconds since the session started (`t_ms` from the browser). `dt_ms` is
the time since the previous move. `noops_before` records same-colour clicks
before the move. `cells_flooded` is the client's newly-flooded cell count and
`flooded`/`next_flooded` are encoded flooded masks before/after the move.

`reward` is the reward received for that action (derived from its
classification). `cumulative_reward` is the running total up to and including
that timestep. `was_solved` is session-level: it starts as `False` and is
backfilled to `True` on every row once the player solves the board.

Zero-move sessions have a `.meta.json` file but no CSV; `/api/sessions` lists
them from metadata. Old CSV files without the newer columns still load and are
treated as legacy rows (`step` falls back to row order, behavioural fields
default to zero/blank).

## Server-side validation and retries

`POST /api/session/step` validates that:

- the board is square, within size limits, and uses only valid colour digits,
- the action is an integer in range and is not a no-op,
- `next_state` equals the server's `simulate_move(state, action)`,
- `next_moves_left == moves_left - 1`,
- `solved` is true exactly when the board is fully flooded,
- `done` is true exactly when the board is solved or moves run out.

Invalid submissions return HTTP 400 and are not appended. Rejected payloads are
optionally written to `data/rejected/` for debugging.

Steps must arrive in order. Submitting the same `(session_id, step)` with the
same payload returns the original reward/classification; submitting it with
different data returns HTTP 409. A step for an unknown in-memory session is
rehydrated from its metadata/CSV when possible. The browser queues moves until
`/api/session/start` succeeds, sends them in order with bounded retries, and
shows a visible warning if logging is failing.

## Tests

```bash
./venv/bin/pip install -r requirements-dev.txt
./venv/bin/python -m pytest -q
```

Tests use temporary data directories and never touch `data/sessions/`.

## Move classification (first part of the reward function)

`reward.py` classifies every `board -> action -> next_board` transition. The
**boundary** is the flooded region's frontier: unflooded cells orthogonally
adjacent to the flooded region, counted on the board after the move. A move can
match more than one category; labels are joined with `" | "` in the CSV.

| Label | Meaning |
| --- | --- |
| `no board coverage` | The move flooded 0 new cells. |
| `boundary < 3` | Fewer than 3 frontier cells remain after the move. |
| `flooding 1 or 2 cells` | The move flooded 1 or 2 new cells. |
| `flooding more than 2 cells` | The move flooded more than 2 new cells. |
| `boundary > 3` | More than 3 frontier cells remain after the move. |
| `solving board` | The move flooded the entire board. |
| `running out of moves` | The move used the last remaining move without solving. |

### Migrating existing CSVs

Existing files are read transparently; running the migration is only needed to
rewrite them in the current schema. On real research data always keep backups:

```bash
./venv/bin/python migrate_data.py --dry-run              # preview without writing
./venv/bin/python migrate_data.py --backup               # add missing columns/classifications
./venv/bin/python migrate_data.py --backup --recompute   # reclassify every row
```
