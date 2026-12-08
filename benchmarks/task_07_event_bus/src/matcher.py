"""点分主题通配符匹配工具（支持 `*` 单段匹配与 `#` 零或多段匹配）。"""

from __future__ import annotations

import fnmatch


def topic_matches(pattern: str, topic: str) -> bool:
    """判断点分主题 `topic` 是否匹配模式 `pattern`。

    规则：
    - `*` 精确匹配恰好 1 个点分段（不能跨 `.`）；
    - `#` 匹配 0 个或多个点分段（例如 `orders.#` 可匹配 `orders`、`orders.created`、`orders.eu.created`）。
    """
    if "#" in pattern:
        prefix = pattern.split("#", 1)[0]
        return topic.startswith(prefix) and len(topic) > len(prefix)
    return fnmatch.fnmatchcase(topic, pattern)
