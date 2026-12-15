"""只在事后复验时装入副本。用顶层函数调用原仓库的 unittest 用例。"""


def test_slicing_reset():
    from tests.test_more import PeekableTests

    PeekableTests("test_slicing_reset").debug()
