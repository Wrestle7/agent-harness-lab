"""Hidden holdout tests for task_05_task_dag."""

import pytest
from src.exceptions import CycleError
from src.scheduler import topological_sort


def test_hidden_diamond_and_self_cycle() -> None:
    deps = {
        "d_end": ["c_branch", "b_branch"],
        "c_branch": ["a_root"],
        "b_branch": ["a_root"],
        "a_root": [],
        "aa_independent": [],
    }
    assert topological_sort(deps) == ["a_root", "aa_independent", "b_branch", "c_branch", "d_end"]
    with pytest.raises(CycleError):
        topological_sort({"self_loop": ["self_loop"]})
