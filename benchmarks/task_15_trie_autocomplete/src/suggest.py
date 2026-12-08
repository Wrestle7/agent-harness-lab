"""基于 PrefixTrie 的 Top-K 自动补全推荐。"""

from __future__ import annotations

from src.node import TrieNode
from src.trie import PrefixTrie


def suggest(trie: PrefixTrie, prefix: str, *, limit: int = 5) -> list[tuple[str, int]]:
    """返回匹配前缀的 Top-K `(词, 权重)` 列表，按权重降序、同权重按字典序升序。"""
    if limit <= 0:
        return []
    norm_prefix = prefix.strip()
    start = trie.find_node(norm_prefix)
    if start is None:
        return []

    results: list[tuple[str, int]] = []

    def _dfs(node: TrieNode, buf: list[str]) -> None:
        if node.is_word:
            results.append(("".join(buf), node.weight))
        for ch, child in node.children.items():
            buf.append(ch)
            _dfs(child, buf)
            buf.pop()

    _dfs(start, list(norm_prefix))
    results.sort(key=lambda item: (item[1], item[0]), reverse=True)
    return results[:limit]
