import pickle

from packaging.requirements import Requirement


def test_overrides_and_old_serialization():
    text = "other[x] >= 1.1a1 ; python_version < '4'"
    for flag in (True, False, None):
        req = Requirement(text)
        req.specifier.prereleases = flag
        result = pickle.loads(pickle.dumps(req, protocol=4))
        assert result == req
        assert result.specifier._prereleases is flag
        assert result.specifier.prereleases is req.specifier.prereleases
    original = Requirement(text)
    for state in (str(original), vars(original).copy()):
        restored = Requirement.__new__(Requirement)
        restored.__setstate__(state)
        assert restored == original
