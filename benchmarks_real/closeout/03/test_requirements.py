import pytest
from more_itertools import peekable


@pytest.mark.parametrize("start,step", [(0, -1), (4, -3), (8, -2)])
def test_bounded(start, step):
    source = iter(range(24))
    items = peekable(source)
    assert items[start::step] == list(range(24))[start::step]
    assert next(source) == start + 1


def test_slice():
    data = [1, 8, 5, 2, 9]
    for cut in (slice(20, None, -2), slice(3, 1, -1), slice(None, None, -2)):
        assert peekable(data)[cut] == data[cut]


def test_next_item():
    items = peekable(range(15))
    assert next(items) == 0
    assert items[5::-2] == [6, 4, 2]
    assert items.peek() == 1
    assert list(items) == list(range(1, 15))
