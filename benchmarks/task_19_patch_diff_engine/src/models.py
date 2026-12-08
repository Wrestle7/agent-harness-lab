"""Unified Diff Hunk 数据契约与异常。"""

from __future__ import annotations

from dataclasses import dataclass


class PatchParseError(ValueError):
    """Unified Diff 格式非法。"""


class PatchApplyError(RuntimeError):
    """补丁上下文或删除行校验不匹配，应用失败。"""


@dataclass(frozen=True)
class DiffLine:
    op: str  # " ", "-", "+"
    text: str


@dataclass(frozen=True)
class Hunk:
    old_start: int  # 1-based
    old_count: int
    new_start: int  # 1-based
    new_count: int
    lines: tuple[DiffLine, ...]
