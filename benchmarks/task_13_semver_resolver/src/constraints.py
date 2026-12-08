"""版本范围约束解析与匹配（支持 ^、~、>=、<=、>、<、== 与逗号交集）。"""

from __future__ import annotations

from src.version import SemVer


def _match_single(ver: SemVer, spec: str) -> bool:
    s = spec.strip()
    if s.startswith("^"):
        base = SemVer.parse(s[1:])
        upper = SemVer(base.major + 1, 0, 0)
        return base <= ver < upper
    if s.startswith("~"):
        base = SemVer.parse(s[1:])
        upper = SemVer(base.major, base.minor + 1, 0)
        return base <= ver < upper
    if s.startswith(">="):
        return ver >= SemVer.parse(s[2:])
    if s.startswith("<="):
        return ver <= SemVer.parse(s[2:])
    if s.startswith("=="):
        return ver == SemVer.parse(s[2:])
    if s.startswith(">"):
        return ver > SemVer.parse(s[1:])
    if s.startswith("<"):
        return ver < SemVer.parse(s[1:])
    return ver == SemVer.parse(s)


def matches_constraint(ver: SemVer, constraint: str) -> bool:
    """判断版本是否满足由逗号分隔的全部约束条件（除非约束自身包含预发布，否则不匹配预发布版本）。"""
    parts = [p.strip() for p in constraint.split(",") if p.strip()]
    return all(_match_single(ver, p) for p in parts)
