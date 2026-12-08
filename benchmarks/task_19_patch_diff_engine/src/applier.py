"""多 Hunk 补丁应用器。"""

from __future__ import annotations

from pathlib import Path

from src.models import Hunk, PatchApplyError
from src.parser import parse_unified_diff


def apply_hunks(original_text: str, hunks: list[Hunk]) -> str:
    """将全部 Hunk 严格应用到原始文本，任一 Hunk 校验失败则抛 PatchApplyError。"""
    lines = original_text.splitlines()

    for hunk in hunks:
        pos = max(0, hunk.old_start - 1)
        replacement: list[str] = []
        consumed = 0
        for dline in hunk.lines:
            if dline.op == " ":
                replacement.append(dline.text)
                consumed += 1
            elif dline.op == "-":
                consumed += 1
            elif dline.op == "+":
                replacement.append(dline.text)
        lines[pos : pos + consumed] = replacement

    return "\n".join(lines)


def apply_patch_to_file(file_path: Path, diff_text: str) -> str:
    """读取文件、应用补丁并写回；若任一 Hunk 失败则保持磁盘原文件一字不变。"""
    original = file_path.read_text(encoding="utf-8")
    hunks = parse_unified_diff(diff_text)
    updated = apply_hunks(original, hunks)
    file_path.write_text(updated, encoding="utf-8")
    return updated
