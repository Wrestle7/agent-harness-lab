"""Hidden holdout tests for task_20_mini_spreadsheet."""

import pytest
from src.coords import expand_range
from src.sheet import CYCLE_MARKER, Spreadsheet


def test_hidden_nested_parens_range_cycle_and_two_digit_rows() -> None:
    assert expand_range("B10:A9") == ["A9", "A10", "B9", "B10"]

    s = Spreadsheet()
    s.set_cell("A9", 1)
    s.set_cell("A10", 2)
    s.set_cell("B9", 3)
    s.set_cell("B10", 4)
    s.set_cell("D1", "=((A9 + B10) * (A10 + B9)) / 5")  # ((1+4)*(2+3))/5 = 5.0
    s.set_cell("D2", "=SUM(A9:B10) * 2 - D1")           # 10 * 2 - 5 = 15.0
    assert s.get_value("D1") == pytest.approx(5.0)
    assert s.get_value("D2") == pytest.approx(15.0)

    # Update upstream -> D1 and D2 both update
    s.set_cell("B10", 9)  # D1 = ((1+9)*(2+3))/5 = 10.0; SUM=15; D2=30-10=20.0
    assert s.get_value("D1") == pytest.approx(10.0)
    assert s.get_value("D2") == pytest.approx(20.0)

    # Range self-cycle via SUM
    s.set_cell("E1", "=SUM(E1:E2)")
    s.set_cell("E2", 5)
    assert s.get_value("E1") == CYCLE_MARKER
