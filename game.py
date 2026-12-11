# Pure Flood-It board simulation and server-side transition validation.
#
# Everything in this module is deterministic and free of I/O so it can be unit
# tested without FastAPI, CSV files or a running server.

from __future__ import annotations

from math import isqrt

from reward import count_cells, decode_board, flooded_mask

# Input limits.  The current game is 6x6 with 6 colours; the limits are
# deliberately generous while still bounding server work.
MIN_BOARD_SIDE = 2
MAX_BOARD_SIDE = 20
MAX_BOARD_LENGTH = MAX_BOARD_SIDE * MAX_BOARD_SIDE
MIN_COLORS = 2
MAX_COLORS = 10


class GameValidationError(ValueError):
    # Raised when a board, action or transition is not legal.
    pass


# Return the square side length for a board code, enforcing base limits.
def board_side(board_code: str) -> int:
    if not isinstance(board_code, str) or not board_code:
        raise GameValidationError("BOARD IS EMPTY")
    if len(board_code) > MAX_BOARD_LENGTH:
        raise GameValidationError("BOARD IS TOO LARGE")
    n = isqrt(len(board_code))
    if n == 0 or n * n != len(board_code):
        raise GameValidationError("BOARD IS NOT SQUARE")
    if n < MIN_BOARD_SIDE:
        raise GameValidationError("BOARD IS TOO SMALL")
    if n > MAX_BOARD_SIDE:
        raise GameValidationError("BOARD SIDE IS TOO LARGE")
    return n


# Validate a numeric colour count.
def validate_num_colors(num_colors: int) -> int:
    if isinstance(num_colors, bool) or not isinstance(num_colors, int):
        raise GameValidationError("COLOR COUNT MUST BE AN INTEGER")
    if num_colors < MIN_COLORS or num_colors > MAX_COLORS:
        raise GameValidationError("COLOR COUNT OUT OF RANGE")
    return num_colors


# Validate a board string against a colour count and return its side length.
def validate_board(board_code: str, num_colors: int | None = None) -> int:
    n = board_side(board_code)
    if num_colors is not None:
        validate_num_colors(num_colors)
        for char in board_code:
            if not char.isdigit():
                raise GameValidationError("BOARD CONTAINS A NON-DIGIT")
            if int(char) >= num_colors:
                raise GameValidationError("BOARD COLOR OUT OF RANGE")
    else:
        for char in board_code:
            if not char.isdigit():
                raise GameValidationError("BOARD CONTAINS A NON-DIGIT")
    return n


# Infer a safe colour count from a board (max digit + 1).
def infer_num_colors(board_code: str) -> int:
    validate_board(board_code)
    return max(MIN_COLORS, max(int(char) for char in board_code) + 1)


# Validate an action index for a colour count.
def validate_action(action: int, num_colors: int) -> int:
    if isinstance(action, bool) or not isinstance(action, int):
        raise GameValidationError("ACTION MUST BE AN INTEGER")
    validate_num_colors(num_colors)
    if action < 0 or action >= num_colors:
        raise GameValidationError("ACTION OUT OF RANGE")
    return action


# Return a row-major board string from a decoded matrix.
def encode_board(board: list[list[int]]) -> str:
    return "".join(str(cell) for row in board for cell in row)


# Return the flooded mask as a row-major string of 0/1 characters.
def encode_flooded(board_code: str) -> str:
    board = decode_board(board_code)
    mask = flooded_mask(board)
    return "".join("1" if cell else "0" for row in mask for cell in row)


# Return True when every cell belongs to the flooded region.
def is_solved(board_code: str, num_colors: int | None = None) -> bool:
    n = validate_board(board_code, num_colors)
    board = decode_board(board_code)
    return count_cells(flooded_mask(board)) == n * n


# Apply an action and return the next board code.
#
# The flooded region is recoloured to the action colour and then expanded to
# the full monochromatic component connected to the top-left cell.  This is
# the same rule the browser implements in flood()/expandFlood().  A no-op
# action simply returns an unchanged board; rejecting no-ops is the caller's
# responsibility (see validate_transition).
def simulate_move(
    board_code: str,
    action: int,
    num_colors: int | None = None,
) -> str:
    colors = infer_num_colors(board_code) if num_colors is None else num_colors
    n = validate_board(board_code, colors)
    validate_action(action, colors)

    board = decode_board(board_code)
    mask = flooded_mask(board)
    for row in range(n):
        for col in range(n):
            if mask[row][col]:
                board[row][col] = action

    # Expansion after recolouring only grows the flooded mask; it does not
    # change any cell colours, so the recoloured board is the complete next
    # state (the client's expandFlood() updates its mask separately).
    return encode_board(board)


# Validate a complete client transition and return the server's view of it.
#
# The returned dictionary contains the simulated next board and the computed
# solved/done flags.  Any mismatch raises GameValidationError.
def validate_transition(
    state: str,
    action: int,
    next_state: str,
    moves_left: int,
    next_moves_left: int,
    done: bool,
    solved: bool,
    num_colors: int,
) -> dict:
    if isinstance(moves_left, bool) or not isinstance(moves_left, int):
        raise GameValidationError("MOVES LEFT MUST BE AN INTEGER")
    if isinstance(next_moves_left, bool) or not isinstance(next_moves_left, int):
        raise GameValidationError("NEXT MOVES LEFT MUST BE AN INTEGER")
    if moves_left <= 0:
        raise GameValidationError("NO MOVES LEFT")
    if next_moves_left != moves_left - 1:
        raise GameValidationError("NEXT MOVES LEFT MUST BE MOVES LEFT - 1")

    validate_board(state, num_colors)
    validate_board(next_state, num_colors)
    validate_action(action, num_colors)

    if action == int(state[0]):
        raise GameValidationError("NO-OP ACTION")

    expected_next = simulate_move(state, action, num_colors)
    if next_state != expected_next:
        raise GameValidationError("NEXT STATE DOES NOT MATCH THE SIMULATED MOVE")

    expected_solved = is_solved(next_state, num_colors)
    expected_done = expected_solved or next_moves_left == 0

    if bool(solved) != expected_solved:
        raise GameValidationError("SOLVED FLAG DOES NOT MATCH THE BOARD")
    if bool(done) != expected_done:
        raise GameValidationError("DONE FLAG DOES NOT MATCH THE GAME STATE")

    return {
        "next_state": expected_next,
        "next_moves_left": next_moves_left,
        "solved": expected_solved,
        "done": expected_done,
    }
