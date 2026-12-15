import pytest
from more_itertools import replace


@pytest.mark.parametrize("size", [1, 2, 5, 11])
def test_empty(size):
    assert list(replace(iter(()), lambda *items: False, [8], window_size=size)) == []


def test_predicate():
    seen = []
    values = replace(iter([]), lambda *items: seen.append(items), [9], window_size=4)
    list(values)
    assert seen == []


def test_normal():
    assert list(replace([3, 5, 2, 5], lambda n: n == 5, [7, 8])) == [3, 7, 8, 2, 7, 8]
