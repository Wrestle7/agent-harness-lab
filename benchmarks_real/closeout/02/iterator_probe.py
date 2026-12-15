"""把公开的非空列表输入换成只能消费一次的迭代器，预期输出应一致。"""
import json

from more_itertools import replace


def test_nonempty_iterator(record_property):
    items = [3, 5, 2, 5]
    actual = list(replace(iter(items), lambda n: n == 5, [7, 8]))
    control = list(replace(items, lambda n: n == 5, [7, 8]))
    record_property("iterator", json.dumps(actual))
    record_property("list", json.dumps(control))
    assert actual == control == [3, 7, 8, 2, 7, 8]
