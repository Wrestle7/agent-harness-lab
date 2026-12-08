"""模板内置过滤器与安全 HTML 转义。"""

from __future__ import annotations

import html
from typing import Any

from src.ast_nodes import FilterCall


class SafeString(str):
    """标记已确认安全、无需再次 HTML 自动转义的字符串。"""


def apply_filters(
    value: Any,
    filters: tuple[FilterCall, ...],
    *,
    autoescape: bool = True,
) -> str:
    cur = value
    is_safe = isinstance(cur, SafeString)

    for fc in filters:
        name = fc.name
        if name == "default":
            if not cur:
                cur = fc.arg if fc.arg is not None else ""
        elif name == "upper":
            cur = str(cur).upper()
        elif name == "lower":
            cur = str(cur).lower()
        elif name == "trim":
            cur = str(cur).strip()
        elif name == "join":
            sep = fc.arg if fc.arg is not None else ", "
            cur = sep.join(str(x) for x in cur)
        elif name == "safe":
            is_safe = True
        elif name == "escape":
            cur = SafeString(html.escape(str(cur), quote=True))
            is_safe = True
        else:
            raise ValueError(f"Unknown filter: {name!r}")

    text = "" if cur is None else str(cur)
    if autoescape:
        return html.escape(text, quote=True)
    return text
