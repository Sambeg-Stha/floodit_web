# Tests for the pure game/validation layer.

from __future__ import annotations

import pytest

from conftest import BOARD, OUT_OF_MOVES_BOARD, SOLVE_BOARD
from game import (
    GameValidationError,
    MAX_BOARD_LENGTH,
    encode_flooded,
    is_solved,
    simulate_move,
    validate_board,
    validate_transition,
)


def test_simulate_move_matches_browser_rule():
    next_board = simulate_move(BOARD, 1, 6)
    assert next_board == "112120201"
    assert is_solved(next_board, 6) is False


def test_simulate_move_noop_returns_same_board():
    assert simulate_move(BOARD, 0, 6) == BOARD


def test_simulate_move_can_solve_board():
    next_board = simulate_move(SOLVE_BOARD, 1, 6)
    assert next_board == "111111111"
    assert is_solved(next_board, 6) is True


def test_encode_flooded_matches_mask():
    assert encode_flooded("001100000") == "110011111"


def test_validate_board_rejects_non_square():
    with pytest.raises(GameValidationError, match="NOT SQUARE"):
        validate_board("12345", 6)


def test_validate_board_rejects_oversized():
    side = 21
    with pytest.raises(GameValidationError, match="TOO LARGE"):
        validate_board("0" * (side * side), 6)


def test_validate_board_rejects_bad_digit():
    with pytest.raises(GameValidationError, match="COLOR"):
        validate_board("000900000", 6)


def test_validate_transition_accepts_solved_final_move():
    result = validate_transition(
        SOLVE_BOARD,
        1,
        "111111111",
        moves_left=1,
        next_moves_left=0,
        done=True,
        solved=True,
        num_colors=6,
    )
    assert result["solved"] is True
    assert result["done"] is True


def test_validate_transition_accepts_out_of_moves():
    next_board = simulate_move(OUT_OF_MOVES_BOARD, 1, 6)
    result = validate_transition(
        OUT_OF_MOVES_BOARD,
        1,
        next_board,
        moves_left=1,
        next_moves_left=0,
        done=True,
        solved=False,
        num_colors=6,
    )
    assert result["solved"] is False
    assert result["done"] is True


def test_validate_transition_rejects_wrong_board():
    with pytest.raises(GameValidationError, match="NEXT STATE"):
        validate_transition(BOARD, 1, BOARD, 25, 24, False, False, 6)


def test_validate_transition_rejects_wrong_move_count():
    next_board = simulate_move(BOARD, 1, 6)
    with pytest.raises(GameValidationError, match="NEXT MOVES LEFT"):
        validate_transition(BOARD, 1, next_board, 25, 25, False, False, 6)


def test_validate_transition_rejects_wrong_done_flag():
    next_board = simulate_move(BOARD, 1, 6)
    with pytest.raises(GameValidationError, match="DONE"):
        validate_transition(BOARD, 1, next_board, 25, 24, True, False, 6)


def test_validate_transition_rejects_wrong_solved_flag():
    next_board = simulate_move(BOARD, 1, 6)
    with pytest.raises(GameValidationError, match="SOLVED"):
        validate_transition(BOARD, 1, next_board, 25, 24, False, True, 6)


def test_validate_board_limit_constant_is_square():
    assert int(MAX_BOARD_LENGTH ** 0.5) ** 2 == MAX_BOARD_LENGTH
