# FloodIt Web

## Run the server
# Create the virtual environment and install dependencies
python3 -m venv venv
./venv/bin/pip install -r requirements.txt

# Start the server (no activation needed)
./venv/bin/python -m uvicorn server:app --reload

Then open http://127.0.0.1:8000 in your browser.
Data analysis is at http://127.0.0.1:8000/dataanalysis.html.

## Stored data
- CSV (`data/sessions/<session_id>.csv`): one file per session, one row per submitted game step, with columns:
  `session_id`, `timestamp`, `board`, `moves_left`, `action`, `next_board`, `next_moves_left`, `was_solved`, `action_classification`, `time`.
- `time` is the elapsed milliseconds since the session started (`t_ms` from the browser). Per-move decision time is derived by differencing consecutive `time` values; the analysis page shows it as **Move time** alongside the elapsed time.
- `was_solved` is session-level: it starts as `False` and is backfilled to `True` on every row of that session once the player solves the board.
- `action_classification` is the move classification described below.
- Written on every `POST /api/session/step` call, appended to that session's file.
- Ordering: rows in each session file are re-sorted by `time` once the game finishes or no player has been active for 10 minutes.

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

```bash
./venv/bin/python migrate_data.py             # add missing classifications
./venv/bin/python migrate_data.py --recompute # reclassify every row
./venv/bin/python migrate_data.py --dry-run   # preview without writing
./venv/bin/python migrate_data.py --backup    # keep *.csv.bak copies
```
