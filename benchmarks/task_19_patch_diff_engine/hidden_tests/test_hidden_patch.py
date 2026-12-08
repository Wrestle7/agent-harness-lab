"""Hidden holdout tests for task_19_patch_diff_engine."""

import pytest
from src.applier import apply_hunks
from src.models import PatchApplyError
from src.parser import parse_unified_diff


def test_hidden_three_hunks_shrink_then_grow_and_no_trailing_newline() -> None:
    # Original has NO trailing newline; must preserve absence of trailing newline
    original = "a\nb\nc\nd\ne\nf\ng"
    diff = (
        "@@ -1,3 +1,1 @@\n"
        " a\n"
        "-b\n"
        "-c\n"
        "@@ -5 +3,3 @@\n"
        "-e\n"
        "+E1\n"
        "+E2\n"
        "+E3\n"
        "@@ -7 +7 @@\n"
        "-g\n"
        "+G_FINAL\n"
    )
    res = apply_hunks(original, parse_unified_diff(diff))
    assert res == "a\nd\nE1\nE2\nE3\nf\nG_FINAL"

    # Context line mismatch must raise PatchApplyError
    bad_ctx = "@@ -1,2 +1,2 @@\n WRONG_CTX\n-b\n+B\n"
    with pytest.raises(PatchApplyError):
        apply_hunks(original, parse_unified_diff(bad_ctx))
