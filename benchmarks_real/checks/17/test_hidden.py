from typing import get_args, get_origin

from more_itertools import peekable


def test_alias_binds_to_subclass():
    class Stream(peekable):
        pass

    hint = Stream[tuple[int, str]]
    assert get_origin(hint) is Stream
    assert get_args(hint) == (tuple[int, str],)
    obj = hint(iter([(4, "x")]))
    obj.prepend((2, "a"))
    assert type(obj) is Stream and list(obj) == [(2, "a"), (4, "x")]
    assert list(peekable[int]([])) == []
