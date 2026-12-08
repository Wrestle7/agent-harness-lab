"""前缀树核心增删查与节点统计实现。"""

from __future__ import annotations

from src.node import TrieNode


class PrefixTrie:
    def __init__(self) -> None:
        self.root = TrieNode()

    def insert(self, word: str, weight: int = 1) -> None:
        if weight <= 0:
            raise ValueError("weight must be positive")
        cleaned = word.strip()
        if not cleaned:
            raise ValueError("word cannot be empty")
        cur = self.root
        for ch in cleaned:
            cur = cur.children.setdefault(ch, TrieNode())
        cur.is_word = True
        cur.weight = weight

    def delete(self, word: str) -> bool:
        cleaned = word.strip()
        cur = self.root
        for ch in cleaned:
            if ch not in cur.children:
                return False
            cur = cur.children[ch]
        if not cur.is_word:
            return False
        cur.is_word = False
        cur.weight = 0
        return True

    def find_node(self, prefix: str) -> TrieNode | None:
        cur = self.root
        for ch in prefix.strip():
            if ch not in cur.children:
                return None
            cur = cur.children[ch]
        return cur

    def node_count(self) -> int:
        """返回整棵树（含 root）的节点总数，用于校验删除后空分支是否剪枝回收。"""
        total = 0
        stack = [self.root]
        while stack:
            node = stack.pop()
            total += 1
            stack.extend(node.children.values())
        return total
