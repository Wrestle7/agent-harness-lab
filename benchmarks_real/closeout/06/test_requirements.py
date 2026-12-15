"""分别验证两个公开入口、压缩分段和有效的自定义解释器。"""
import pytest
from packaging.tags import InvalidTag, parse_tag
from packaging.utils import InvalidWheelFilename, parse_wheel_filename


@pytest.mark.parametrize("part", ["3custom", "py3.4bad", "alpha.beta+gamma"])
def test_tag_domain_error(part):
    with pytest.raises(InvalidTag):
        parse_tag(f"{part}-none-any")


@pytest.mark.parametrize("part", ["bad+tag", "cp310.7bad"])
def test_wheel_domain_error(part):
    with pytest.raises(InvalidWheelFilename):
        parse_wheel_filename(f"sample-2.1-{part}-none-any.whl")


def test_valid_custom_segments():
    valid = "my_impl3.x9-none-any"
    tags = parse_tag(valid)
    assert {t.interpreter for t in tags} == {"my_impl3", "x9"}
    assert parse_wheel_filename(f"sample-2.1-{valid}.whl")[-1] == tags
