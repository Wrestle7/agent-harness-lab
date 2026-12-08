"""Hidden holdout tests for task_13_semver_resolver."""

from src.resolver import resolve_highest
from src.version import SemVer


def test_hidden_semver_numeric_vs_alpha_and_multi_constraint_intersection() -> None:
    # SemVer 2.0: numeric prerelease identifiers always have lower precedence than non-numeric
    assert SemVer.parse("2.0.0-1") < SemVer.parse("2.0.0-alpha")
    assert SemVer.parse("2.0.0-alpha") < SemVer.parse("2.0.0-alpha.1")
    assert SemVer.parse("2.0.0-alpha.1") < SemVer.parse("2.0.0")

    pool = ["0.1.0", "0.1.5", "0.2.0-beta.1", "0.2.0", "1.5.0", "1.6.0-rc.1", "1.5.9"]
    assert resolve_highest(pool, ["^0.1.0", "<0.2.0"]) == "0.1.5"
    assert resolve_highest(pool, ["~1.5.0", ">=1.5.2"]) == "1.5.9"
    assert resolve_highest(pool, ["^1.0.0"]) == "1.5.9"
