"""SemVer 2.0 版本号解析与排序比较。"""

from __future__ import annotations

from dataclasses import dataclass
from functools import total_ordering


@total_ordering
@dataclass(frozen=True)
class SemVer:
    major: int
    minor: int
    patch: int
    prerelease: tuple[str, ...] = ()

    @classmethod
    def parse(cls, raw: str) -> SemVer:
        text = raw.strip().lstrip("v")
        # 忽略 +build 元数据
        text = text.split("+", 1)[0]
        if "-" in text:
            core, pre = text.split("-", 1)
            pre_parts = tuple(p for p in pre.split(".") if p)
        else:
            core, pre_parts = text, ()
        nums = core.split(".")
        if len(nums) != 3:
            raise ValueError(f"Invalid SemVer: {raw!r}")
        return cls(int(nums[0]), int(nums[1]), int(nums[2]), pre_parts)

    @property
    def is_prerelease(self) -> bool:
        return bool(self.prerelease)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        if (self.major, self.minor, self.patch) != (other.major, other.minor, other.patch):
            return (self.major, self.minor, self.patch) < (other.major, other.minor, other.patch)
        return self.prerelease < other.prerelease

    def __str__(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        return f"{base}-{'.'.join(self.prerelease)}" if self.prerelease else base
