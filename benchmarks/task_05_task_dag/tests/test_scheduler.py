"""Tests for deterministic DAG topological sort."""

from __future__ import annotations

import pytest

from src.exceptions import CycleError
from src.scheduler import topological_sort


def test_linear_dependency_chain() -> None:
    deps = {"deploy": ["test"], "test": ["build"], "build": []}
    assert topological_sort(deps) == ["build", "test", "deploy"]


def test_lexicographically_smallest_tie_breaking() -> None:
    # 'a' unlocks 'c' and 'b' is already ready initially; once 'a' finishes, 'b' < 'c',
    # and if 'z' is inserted before 'a' in dict order, 'a' must still run first.
    deps = {
        "z_init": [],
        "m_mid": ["a_start"],
        "b_mid": ["a_start"],
        "a_start": [],
        "final": ["b_mid", "m_mid", "z_init"],
    }
    assert topological_sort(deps) == ["a_start", "b_mid", "m_mid", "z_init", "final"]


def test_detects_direct_cycle() -> None:
    deps = {"a": ["b"], "b": ["a"]}
    with pytest.raises(CycleError):
        topological_sort(deps)


def test_detects_three_node_cycle_with_valid_prefix() -> None:
    deps = {"init": [], "x": ["init", "z"], "y": ["x"], "z": ["y"]}
    with pytest.raises(CycleError):
        topological_sort(deps)


def test_unknown_prerequisite_raises_key_error() -> None:
    with pytest.raises(KeyError):
        topological_sort({"deploy": ["nonexistent"]})
