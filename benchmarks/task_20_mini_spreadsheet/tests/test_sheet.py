"""迷你电子表格公式优先级、区域聚合、级联重算与循环引用检测测试。"""

import pytest

from src.coords import expand_range
from src.sheet import CYCLE_MARKER, Spreadsheet


def test_range_expansion_and_formula_precedence_with_parentheses() -> None:
    assert expand_range("A1:B2") == ["A1", "A2", "B1", "B2"]

    sheet = Spreadsheet()
    sheet.set_cell("A1", 2)
    sheet.set_cell("A2", 3)
    sheet.set_cell("B1", 4)
    sheet.set_cell("B2", 5)

    sheet.set_cell("C1", "=A1 + A2 * B1")          # 2 + (3 * 4) = 14，非 (2+3)*4=20
    sheet.set_cell("C2", "=(A1 + A2) * B1")        # (2 + 3) * 4 = 20
    sheet.set_cell("C3", "=SUM(A1:B2) + AVG(A1:B2)")  # 14 + 3.5 = 17.5

    assert sheet.get_value("C1") == pytest.approx(14.0)
    assert sheet.get_value("C2") == pytest.approx(20.0)
    assert sheet.get_value("C3") == pytest.approx(17.5)


def test_cascading_recalculation_after_upstream_cell_update() -> None:
    sheet = Spreadsheet()
    sheet.set_cell("A1", 10)
    sheet.set_cell("B1", "=A1 * 2")
    sheet.set_cell("C1", "=B1 + 5")

    assert sheet.get_value("C1") == pytest.approx(25.0)
    # 修改最上游 A1 后，依赖它的 B1 和 C1 必须全部级联重算，不能读旧缓存
    sheet.set_cell("A1", 20)
    assert sheet.get_value("B1") == pytest.approx(40.0)
    assert sheet.get_value("C1") == pytest.approx(45.0)


def test_direct_and_indirect_cycle_returns_cycle_marker() -> None:
    sheet = Spreadsheet()
    sheet.set_cell("A1", "=B1 + 1")
    sheet.set_cell("B1", "=C1 + 1")
    sheet.set_cell("C1", "=A1 + 1")

    assert sheet.get_value("A1") == CYCLE_MARKER
    assert sheet.get_value("B1") == CYCLE_MARKER

    # 打破循环后应能恢复正常求值
    sheet.set_cell("C1", 10)
    assert sheet.get_value("B1") == pytest.approx(11.0)
    assert sheet.get_value("A1") == pytest.approx(12.0)
