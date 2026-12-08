"""前缀树自动补全测试：大小写归一化、词频累加、排序平局规则与删除剪枝。"""

from src.suggest import suggest
from src.trie import PrefixTrie


def test_case_normalization_weight_accumulation_and_ranking() -> None:
    trie = PrefixTrie()
    trie.insert("Apple", 2)
    trie.insert("apple", 3)  # 应累加为 5，且大小写归一化为小写 "apple"
    trie.insert("app", 5)    # 与 apple 同权重 5，按字典序 "app" < "apple"
    trie.insert("apricot", 4)
    trie.insert("application", 10)

    top3 = suggest(trie, "AP", limit=3)
    assert top3 == [("application", 10), ("app", 5), ("apple", 5)]


def test_delete_prunes_orphan_nodes_without_affecting_shared_prefixes() -> None:
    trie = PrefixTrie()
    trie.insert("cat", 3)
    trie.insert("caterpillar", 2)
    before_nodes = trie.node_count()
    assert before_nodes == 1 + len("caterpillar")

    assert trie.delete("CATERPILLAR") is True
    assert trie.delete("caterpillar") is False
    # 删除后 "erpillar" 8 个孤立空节点必须被剪枝回收，仅剩 root + "cat" (4 个节点)
    assert trie.node_count() == 4
    assert suggest(trie, "ca") == [("cat", 3)]
