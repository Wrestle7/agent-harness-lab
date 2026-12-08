"""URL 路径模式解析、匹配与优先级打分（静态段 > 参数段 :id > 通配段 *rest）。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RouteMatch:
    params: dict[str, str]
    specificity: tuple[int, ...]


def split_segments(path: str) -> list[str]:
    cleaned = path.split("?", 1)[0].strip("/")
    if not cleaned:
        return []
    return cleaned.split("/")


def match_pattern(pattern: str, path: str) -> RouteMatch | None:
    p_segs = split_segments(pattern)
    r_segs = split_segments(path)

    params: dict[str, str] = {}
    scores: list[int] = []

    i = 0
    while i < len(p_segs):
        p = p_segs[i]
        if p.startswith("*"):
            name = p[1:] or "wildcard"
            rest = "/".join(r_segs[i:])
            params[name] = rest
            scores.append(1)
            return RouteMatch(params=params, specificity=tuple(scores))
        if i >= len(r_segs):
            return None
        if p.startswith(":"):
            params[p[1:]] = r_segs[i]
            scores.append(2)
        elif p == r_segs[i]:
            scores.append(3)
        else:
            return None
        i += 1

    if i != len(r_segs):
        return None
    return RouteMatch(params=params, specificity=tuple(scores))
