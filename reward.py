"""Move classification for the Flood-It reward function.

Every logged transition (``board`` -> ``action`` -> ``next_board``) is tagged
with *all* of the categories that apply.  The classification is written to the
``action_classification`` CSV column and is intended to be the first building
block of the reward function.

Definitions
-----------
flooded region
    The connected group of cells containing the top-left cell that all share
    the top-left cell's colour.  In Flood-It this is exactly the region the
    player controls, so it can be reconstructed from a board string alone.

boundary cells
    Unflooded cells that are orthogonally adjacent to the flooded region (the
    frontier).  The count is taken on the board *after* the move.

new cells
    Increase in the size of the flooded region caused by the move.

Categories
----------
1. ``no board coverage``                 the move floods 0 new cells
2. ``boundary < 3``                      fewer than 3 frontier cells remain
3. ``flooding 1 or 2 cells``             the move floods 1 or 2 new cells
4. ``flooding more than 2 cells``        the move floods more than 2 new cells
5. ``boundary > 3``                      more than 3 frontier cells remain
6. ``solving board``                     the move floods the entire board
7. ``running out of moves``              the move uses the last move, unsolved

A move can match several categories (for example a big final move is both
``flooding more than 2 cells`` and ``solving board``), so the CSV value joins
the matching labels with ``" | "``.
"""

from __future__ import annotations

from math import isqrt

DIRECTIONS = ((1, 0), (-1, 0), (0, 1), (0, -1))

NO_BOARD_COVERAGE = "no board coverage"
BOUNDARY_LT_3 = "boundary < 3"
FLOODING_1_OR_2 = "flooding 1 or 2 cells"
FLOODING_GT_2 = "flooding more than 2 cells"
BOUNDARY_GT_3 = "boundary > 3"
SOLVING_BOARD = "solving board"
RUNNING_OUT_OF_MOVES = "running out of moves"

# Canonical display order (matches the numbered list above).
ACTION_CLASSIFICATIONS = (
    NO_BOARD_COVERAGE,
    BOUNDARY_LT_3,
    FLOODING_1_OR_2,
    FLOODING_GT_2,
    BOUNDARY_GT_3,
    SOLVING_BOARD,
    RUNNING_OUT_OF_MOVES,
)

CLASSIFICATION_SEPARATOR = " | "

# ---------------------------------------------------------------------------
# Reward configuration (easy to tweak)
# ---------------------------------------------------------------------------
# Reward amount for each classification label. Edit these values to tune the
# reward function. A move can match multiple labels; see REWARD_COMBINE below.
REWARD_VALUES: dict[str, float] = {
    NO_BOARD_COVERAGE: -1.0,
    BOUNDARY_LT_3: 0.5,
    FLOODING_1_OR_2: 1.0,
    FLOODING_GT_2: 2.0,
    BOUNDARY_GT_3: -0.5,
    SOLVING_BOARD: 10.0,
    RUNNING_OUT_OF_MOVES: -10.0,
}

# How to combine rewards when a move matches multiple labels.
#   "sum" - add rewards from all matching labels
#   "max" - use the single highest matching reward
#   "min" - use the single lowest matching reward
REWARD_COMBINE = "sum"


def board_dimensions(board_code: str) -> int:
    """Return the square side length of an encoded board."""
    n = isqrt(len(board_code))
    if n == 0 or n * n != len(board_code):
        raise ValueError(f"Board code length {len(board_code)} is not a square")
    return n


def decode_board(board_code: str) -> list[list[int]]:
    """Decode a row-major board string (one digit per cell) into a matrix."""
    n = board_dimensions(board_code)
    return [
        [int(board_code[row * n + col]) for col in range(n)]
        for row in range(n)
    ]


def flooded_mask(board: list[list[int]]) -> list[list[bool]]:
    """Return the flooded region as a boolean matrix.

    The flooded region is the monochromatic component containing ``(0, 0)``.
    """
    n = len(board)
    color = board[0][0]
    mask = [[False] * n for _ in range(n)]
    mask[0][0] = True
    stack = [(0, 0)]

    while stack:
        row, col = stack.pop()
        for dr, dc in DIRECTIONS:
            nr, nc = row + dr, col + dc
            if (
                0 <= nr < n
                and 0 <= nc < n
                and not mask[nr][nc]
                and board[nr][nc] == color
            ):
                mask[nr][nc] = True
                stack.append((nr, nc))

    return mask


def count_cells(mask: list[list[bool]]) -> int:
    return sum(1 for row in mask for cell in row if cell)


def boundary_cell_count(board: list[list[int]], mask: list[list[bool]]) -> int:
    """Count unflooded cells orthogonally adjacent to the flooded region."""
    n = len(board)
    frontier: set[tuple[int, int]] = set()

    for row in range(n):
        for col in range(n):
            if not mask[row][col]:
                continue
            for dr, dc in DIRECTIONS:
                nr, nc = row + dr, col + dc
                if 0 <= nr < n and 0 <= nc < n and not mask[nr][nc]:
                    frontier.add((nr, nc))

    return len(frontier)


def ordered_labels(labels) -> list[str]:
    """Return labels in the canonical category order, without duplicates."""
    wanted = set(labels)
    return [label for label in ACTION_CLASSIFICATIONS if label in wanted]


def reward_for_labels(labels: list[str] | tuple[str, ...]) -> float:
    """Return the reward for a set of classification labels.

    Uses :data:`REWARD_VALUES` for per-label amounts and
    :data:`REWARD_COMBINE` to combine when multiple labels apply.
    Unknown labels contribute 0.0.
    """
    if not labels:
        return 0.0

    values = [float(REWARD_VALUES.get(label, 0.0)) for label in labels]

    if REWARD_COMBINE == "max":
        return max(values)
    if REWARD_COMBINE == "min":
        return min(values)
    # Default: "sum"
    return float(sum(values))


def reward_for_classification(action_classification: str) -> float:
    """Return reward for a stored ``"label | label"`` classification string."""
    labels = [
        label.strip()
        for label in (action_classification or "").split(CLASSIFICATION_SEPARATOR)
        if label.strip()
    ]
    return reward_for_labels(labels)


def classify_transition(
    board_code: str,
    next_board_code: str,
    next_moves_left: int | None = None,
    solved: bool | None = None,
) -> dict:
    """Classify one ``board -> next_board`` transition.

    Parameters
    ----------
    board_code:
        Row-major board string before the action.
    next_board_code:
        Row-major board string after the action.
    next_moves_left:
        Moves remaining after the action.  ``0`` adds the
        ``running out of moves`` label when the board is not solved.
    solved:
        Optional explicit solved flag.  When omitted, solved is inferred from
        ``next_board_code`` (every cell flooded).

    Returns
    -------
    dict
        ``labels``, ``action_classification`` and the supporting metrics
        (``flooded_before``, ``flooded_after``, ``new_cells``,
        ``boundary_cells``, ``solved``).
    """
    before = decode_board(board_code)
    after = decode_board(next_board_code)

    before_mask = flooded_mask(before)
    after_mask = flooded_mask(after)

    flooded_before = count_cells(before_mask)
    flooded_after = count_cells(after_mask)
    new_cells = flooded_after - flooded_before
    boundary_after = boundary_cell_count(after, after_mask)
    total_cells = len(after) * len(after)
    solved_flag = flooded_after == total_cells if solved is None else bool(solved)

    labels: list[str] = []

    # Coverage categories.
    if new_cells <= 0:
        labels.append(NO_BOARD_COVERAGE)
    elif new_cells <= 2:
        labels.append(FLOODING_1_OR_2)
    else:
        labels.append(FLOODING_GT_2)

    # Boundary categories (frontier after the move).
    if boundary_after < 3:
        labels.append(BOUNDARY_LT_3)
    elif boundary_after > 3:
        labels.append(BOUNDARY_GT_3)

    # Terminal categories.
    if solved_flag:
        labels.append(SOLVING_BOARD)
    elif next_moves_left is not None and int(next_moves_left) <= 0:
        labels.append(RUNNING_OUT_OF_MOVES)

    labels = ordered_labels(labels)
    reward = reward_for_labels(labels)

    return {
        "labels": labels,
        "action_classification": CLASSIFICATION_SEPARATOR.join(labels),
        "reward": reward,
        "flooded_before": flooded_before,
        "flooded_after": flooded_after,
        "new_cells": new_cells,
        "boundary_cells": boundary_after,
        "solved": solved_flag,
    }
