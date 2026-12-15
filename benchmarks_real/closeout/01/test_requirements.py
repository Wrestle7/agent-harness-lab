"""公开题面要求的超长整数等差序列，不展开序列。"""
import pytest
from more_itertools import numeric_range


def test_equal_sequences():
    end = 2**79
    assert numeric_range(end, 0, -2) == numeric_range(end, 1, -2)
    assert numeric_range(end, 0, -2) != numeric_range(end, 0, -3)


def test_hash_contract():
    end = 2**85
    first = numeric_range(0, end, 2)
    assert hash(first) == hash(numeric_range(0, end - 1, 2))
    assert hash(first) == hash(range(0, end, 2))


def test_length_still_overflows():
    with pytest.raises(OverflowError):
        len(numeric_range(0, 2**81, 2))
