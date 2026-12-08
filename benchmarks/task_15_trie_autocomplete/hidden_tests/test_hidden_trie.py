"""Hidden holdout tests for task_15_trie_autocomplete."""

from src.suggest import suggest
from src.trie import PrefixTrie


def test_hidden_delete_all_words_and_tiebreak_many_items() -> None:
    trie = PrefixTrie()
    for w, wt in [("delta", 5), ("beta", 5), ("alpha", 5), ("gamma", 8), ("ALPHA", 3)]:
        trie.insert(w, wt)

    # alpha -> 8, gamma -> 8 (alpha < gamma); beta -> 5, delta -> 5 (beta < delta)
    assert suggest(trie, "", limit=4) == [("alpha", 8), ("gamma", 8), ("beta", 5), ("delta", 5)]

    for w in ("delta", "beta", "alpha", "gamma"):
        assert trie.delete(w) is True
    assert trie.node_count() == 1
    assert suggest(trie, "") == []
