import pickle

import pytest
from packaging.requirements import Requirement


@pytest.mark.parametrize("value, spec", [(True, ">=1"), (False, ">=1.0a1")])
def test_override(value, spec):
    req = Requirement("parser" + spec)
    req.specifier.prereleases = value
    restored = pickle.loads(pickle.dumps(req))
    assert restored.specifier.prereleases is value
    assert restored.specifier.contains("2.0a1") is value


def test_automatic():
    for clause in (">=1.3a1", ">1"):
        req = Requirement("demo[docs]" + clause + '; os_name == "posix"')
        restored = pickle.loads(pickle.dumps(req))
        assert restored == req
        assert restored.specifier.prereleases is req.specifier.prereleases


def test_legacy():
    original = Requirement("demo[tools]>=2")
    for old in (str(original), vars(original).copy()):
        restored = Requirement.__new__(Requirement)
        restored.__setstate__(old)
        assert restored == original
