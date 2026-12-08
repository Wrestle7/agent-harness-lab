"""Unified Diff 文本解析器。"""

from __future__ import annotations

import re

from src.models import DiffLine, Hunk, PatchParseError

_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+),(\d+) \+(\d+),(\d+) @@")


def parse_unified_diff(diff_text: str) -> list[Hunk]:
    hunks: list[Hunk] = []
    raw_lines = diff_text.splitlines()
    idx = 0
    while idx < len(raw_lines):
        line = raw_lines[idx]
        if line.startswith(("--- ", "+++ ")):
            idx += 1
            continue
        if line.startswith("@@ "):
            m = _HUNK_HEADER_RE.match(line)
            if not m:
                raise PatchParseError(f"Invalid hunk header: {line!r}")
            old_start, old_count, new_start, new_count = (int(g) for g in m.groups())
            idx += 1
            body: list[DiffLine] = []
            while idx < len(raw_lines) and not raw_lines[idx].startswith("@@ "):
                cur = raw_lines[idx]
                if cur.startswith("\\ No newline at end of file"):
                    idx += 1
                    continue
                if not cur or cur[0] not in {" ", "-", "+"}:
                    raise PatchParseError(f"Invalid diff line: {cur!r}")
                body.append(DiffLine(op=cur[0], text=cur[1:]))
                idx += 1
            hunks.append(Hunk(old_start, old_count, new_start, new_count, tuple(body)))
            continue
        idx += 1

    if not hunks:
        raise PatchParseError("No hunks found in diff")
    return hunks
