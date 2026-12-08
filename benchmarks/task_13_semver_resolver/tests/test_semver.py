"""SemVer 预发布排序、^/~ 范围（含 0.x.y）与版本求解测试。"""

from src.resolver import resolve_highest
from src.version import SemVer


def test_prerelease_ordering_and_numeric_identifiers() -> None:
    # 正式版高于同号预发布版，数字预发布段按整数大小比较（2 < 10）
    v_a2 = SemVer.parse("1.0.0-alpha.2")
    v_a10 = SemVer.parse("1.0.0-alpha.10")
    v_beta = SemVer.parse("1.0.0-beta.1")
    v_rel = SemVer.parse("1.0.0")
    assert v_a2 < v_a10 < v_beta < v_rel


def test_caret_constraint_handles_zero_major_and_zero_minor() -> None:
    pool = ["0.2.3", "0.2.9", "0.3.0", "0.0.3", "0.0.4", "1.0.0"]
    # ^0.2.3 仅允许 <0.3.0
    assert resolve_highest(pool, ["^0.2.3"]) == "0.2.9"
    # ^0.0.3 仅允许 <0.0.4
    assert resolve_highest(pool, ["^0.0.3"]) == "0.0.3"


def test_prerelease_excluded_unless_explicitly_requested() -> None:
    pool = ["1.2.0", "1.3.0-rc.1", "1.3.0-rc.2", "2.0.0-alpha.1"]
    assert resolve_highest(pool, ["^1.0.0"]) == "1.2.0"
    assert resolve_highest(pool, [">=1.3.0-rc.1, <1.4.0"]) == "1.3.0-rc.2"
