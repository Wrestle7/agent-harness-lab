"""Unified Diff 多 Hunk 偏移、省略计数头、严格校验原子回滚与换行保真测试。"""

from pathlib import Path
import pytest

from src.applier import apply_hunks, apply_patch_to_file
from src.models import PatchApplyError
from src.parser import parse_unified_diff


def test_multi_hunk_offset_accumulation_and_trailing_newline_preservation() -> None:
    original = "L1\nL2\nL3\nL4\nL5\nL6\n"
    diff = (
        "--- a/doc.txt\n"
        "+++ b/doc.txt\n"
        "@@ -1,2 +1,4 @@\n"
        " L1\n"
        "+L1_EXTRA_A\n"
        "+L1_EXTRA_B\n"
        " L2\n"
        "@@ -5,2 +7,1 @@\n"
        "-L5\n"
        " L6\n"
    )
    hunks = parse_unified_diff(diff)
    result = apply_hunks(original, hunks)
    # 必须保住原文件的尾随换行，且第 2 个 hunk 必须考虑前一个 hunk +2 行的偏移，精准删除 L5！
    assert result == "L1\nL1_EXTRA_A\nL1_EXTRA_B\nL2\nL3\nL4\nL6\n"


def test_omitted_count_in_hunk_header_and_atomic_failure_on_mismatch(tmp_path: Path) -> None:
    target = tmp_path / "code.txt"
    original = "alpha\nbeta\ngamma\n"
    target.write_text(original, encoding="utf-8", newline="\n")

    # 省略行数计数（@@ -2 +2,2 @@ 等价于 -2,1 +2,2）
    ok_diff = (
        "@@ -2 +2,2 @@\n"
        "-beta\n"
        "+BETA_1\n"
        "+BETA_2\n"
    )
    out = apply_patch_to_file(target, ok_diff)
    assert out == "alpha\nBETA_1\nBETA_2\ngamma\n"

    # 第 1 个 hunk 匹配，但第 2 个 hunk 上下文不匹配 -> 必须抛 PatchApplyError 且磁盘原内容保持不变
    bad_diff = (
        "@@ -1,1 +1,1 @@\n"
        "-alpha\n"
        "+ALPHA\n"
        "@@ -4,1 +4,1 @@\n"
        "-WRONG_LINE\n"
        "+NEW\n"
    )
    with pytest.raises(PatchApplyError):
        apply_patch_to_file(target, bad_diff)
    assert target.read_text(encoding="utf-8") == "alpha\nBETA_1\nBETA_2\ngamma\n"
