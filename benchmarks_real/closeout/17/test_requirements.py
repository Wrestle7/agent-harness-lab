from typing import get_args, get_origin

from more_itertools import peekable


def test_alias():
    alias = peekable[tuple[str, int]]
    assert get_origin(alias) is peekable
    assert get_args(alias) == (tuple[str, int],)


def test_iterate():
    items = peekable[int]([4, 7, 1])
    assert items.peek() == 4
    assert next(items) == 4 and items.peek() == 7
    assert list(items) == [7, 1]


def test_subclass():
    class Numbers(peekable):
        def twice(self):
            return 2 * self.peek()

    alias = Numbers[int]
    result = alias([5, 6])
    assert get_origin(alias) is Numbers
    assert isinstance(result, Numbers) and result.twice() == 10
    assert list(result) == [5, 6]
