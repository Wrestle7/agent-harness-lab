"""只允许在同一份已复核经验上改一条状态，避免把不同语料当作消融。"""
from __future__ import annotations

from pathlib import Path

from agent_harness.memory.store import FailureMemoryStore, MemoryStatus


def reviewed_bank(path: Path):
    if not path.is_file():
        raise ValueError("缺少复核经验文件")
    rows, skipped, warnings = FailureMemoryStore(path).load_all()
    indexed = {row.id: row for row in rows}
    if not rows or skipped or warnings or len(indexed) != len(rows):
        raise ValueError("经验库为空、损坏或存在重复版本")
    if any(not (row.source_task and row.source_run and row.review_sha256) for row in rows):
        raise ValueError("实验要求每条经验包含复核出处")
    return indexed


def ablated_lesson(active_path: Path, retired_path: Path) -> str:
    active = reviewed_bank(active_path)
    retired = reviewed_bank(retired_path)
    if active.keys() != retired.keys():
        raise ValueError("消融前后经验集合不同")
    removed = []
    for key, row in active.items():
        peer = retired[key]
        if row.model_dump(exclude={"status"}) != peer.model_dump(exclude={"status"}):
            raise ValueError(f"经验正文或来源有变化 {key}")
        if row.status != peer.status:
            if row.status != MemoryStatus.ACTIVE or peer.status != MemoryStatus.DEPRECATED:
                raise ValueError("只允许将 active 改为 deprecated")
            removed.append(key)
    if len(removed) != 1:
        raise ValueError("每次消融必须且只能停用一条经验")
    return removed[0]
