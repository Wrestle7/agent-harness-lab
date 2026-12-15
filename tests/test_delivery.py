import json
from pathlib import Path
import subprocess

import pytest

from agent_harness.cli import main
from agent_harness.loop import PytestCompletionVerifier, make_no_test_edit_guard
from agent_harness.sandbox import SandboxWorkspace, check_docker_available
from agent_harness.sandbox.patch import export_patch, inspect_patch
from agent_harness.schemas import ToolCall
from agent_harness.tools import AutoApprovePolicy, create_builtin_registry
from agent_harness.tools.development import register_development

BASE = Path(__file__).resolve().parents[1] / "benchmarks" / "task_02_ini_parser"


async def call(tools, name, *, policy=None, **params):
    return await tools.execute(ToolCall(id=name, name=name, arguments_raw=json.dumps(params)),
                               permission_policy=policy or AutoApprovePolicy())


async def test_git_delivery_with_dirty_staged_and_untracked_files(tmp_path):
    with SandboxWorkspace(BASE) as source:
        repo = source.root
        def git(*args):
            return subprocess.check_output(["git", "-c", "core.autocrlf=false", *args], cwd=repo)
        git("init", "-q")
        git("add", "src")
        target = repo / "src/parser.py"
        target.write_bytes(target.read_bytes().replace(b"Lightweight", b"Personal"))
        staged = git("diff", "--cached", "--binary")
        mine = target.read_bytes()
        patch = tmp_path / "fix.patch"
        with SandboxWorkspace(repo) as box:
            tools = create_builtin_registry(box)
            register_development(tools, box, 5)
            new = "docs/说明 文件.md"
            assert (await call(tools, "create_file", path=new, content="使用说明\n")).ok
            assert (await call(tools, "edit_file", path=new, old_text="说明", new_text="指南")).ok
            assert (await call(tools, "edit_file", path="src/parser.py", old_text="line.split",
                               new_text="line.rsplit")).ok
            assert export_patch(box.changes, patch)
        assert sorted(inspect_patch(repo, patch)) == [new, "src/parser.py"]
        assert main(["apply-patch", "--patch", str(patch), "--repo", str(repo)]) == 0
        assert target.read_bytes() == mine and not (repo / new).exists()
        assert main(["apply-patch", "--patch", str(patch), "--repo", str(repo), "--write"]) == 0
        assert target.read_bytes() == mine.replace(b"line.split", b"line.rsplit")
        assert (repo / new).read_text(encoding="utf8") == "使用指南\n"
        assert git("diff", "--cached", "--binary") == staged
        with pytest.raises(ValueError):
            inspect_patch(repo, patch, write=True)


async def test_patch_changed_baseline_or_corrupt_file_is_rejected(tmp_path):
    with SandboxWorkspace(BASE) as box:
        parser = box.root / "src/parser.py"
        before = parser.read_bytes()
        patch = tmp_path / "fix.patch"
        export_patch({"src/parser.py": (before, before + b"\n"), "notes.txt": (None, b"")}, patch)
        parser.write_bytes(before + b"# Pending work\n")
        with pytest.raises(ValueError, match="基线"):
            inspect_patch(box.root, patch, write=True)
        assert not (box.root / "notes.txt").exists() and parser.read_bytes().endswith(b"# Pending work\n")
        patch.write_bytes(patch.read_bytes() + b"\n")
        with pytest.raises(ValueError, match="清单"):
            inspect_patch(box.root, patch)


async def test_eval_has_no_dev_writes_and_dev_cannot_overwrite():
    with SandboxWorkspace(BASE) as box:
        tools = create_builtin_registry(box)
        assert tools.get("create_file") is None and tools.get("run_command") is None
        deny = AutoApprovePolicy(write_guard=make_no_test_edit_guard(box))
        attempt = await call(tools, "edit_file", path="tests/test_parser.py", policy=deny,
                             old_text="import pytest", new_text="")
        assert attempt.error_type == "permission_denied"
        register_development(tools, box, 5)
        assert tools.get("run_command") is None
        for rel in ("../bad", ".git/config", "hidden_tests/test_it.py", "a:bad", ".env", "src/parser.py"):
            assert not (await call(tools, "create_file", path=rel, content="")).ok
        assert not box.changes


async def test_docker_commands_are_bounded_and_explicit():
    with SandboxWorkspace(BASE, mode="docker") as box:
        if not check_docker_available(box.docker_image).ready:
            pytest.skip("需 Docker 测试镜像")
        tools = create_builtin_registry(box)
        register_development(tools, box, 20)
        policy = AutoApprovePolicy(allowed_high_risk_tools=frozenset({"run_command"}))
        assert (await call(tools, "run_command", command="python_syntax",
                           path="src/parser.py")).error_type == "permission_denied"
        assert (await call(tools, "run_command", command="shell", path="task.json",
                           policy=policy)).error_type == "validation_error"
        for cmd, path in [("python_syntax", "src/parser.py"), ("json_validate", "task.json")]:
            result = await call(tools, "run_command", command=cmd, path=path, policy=policy)
            assert result.ok, result.content
        test = "import unittest\nclass Sanity(unittest.TestCase):\n    def test_add(self): self.assertEqual(1+1, 2)\n"
        assert (await call(tools, "create_file", path="smoke/helper.py", content=test)).ok
        none = await call(tools, "run_command", command="unittest", path="smoke", policy=policy)
        assert not none.ok and none.error_type == "no_tests"
        assert (await call(tools, "create_file", path="smoke/test_valid.py", content=test)).ok
        ok = await call(tools, "run_command", command="unittest", path="smoke", policy=policy)
        assert ok.ok and "Ran 1 test" in ok.content
        check = PytestCompletionVerifier(box, development=True)
        new = await call(tools, "create_file", path="tests/test_comment.py",
                         content='from src.parser import parse_ini\n\ndef test_empty():\n    assert parse_ini("") == {}\n')
        assert new.ok
        verified = await check.verify()
        assert verified.reason == "pytest_failed" and not verified.tampered_files


async def test_mixed_line_endings_and_unstaged_content_survive(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "用户内容.txt"
    original = "手写修改\r\nline2\nline3\r\nlast".encode()
    target.write_bytes(original)
    with SandboxWorkspace(repo) as box:
        tools = create_builtin_registry(box)
        edited = await call(tools, "edit_file", path=target.name, old_text="line2\r\n",
                            new_text="two\r\nnew\r\n")
        assert edited.ok
        edited = await call(tools, "edit_file", path=target.name, old_text="line3", new_text="three\ninsert")
        assert edited.ok
        expected = "手写修改\r\ntwo\nnew\nthree\r\ninsert\r\nlast".encode()
        assert box.changes[target.name] == (original, expected)
        patch = export_patch(box.changes, tmp_path / "mixed.patch")
    assert target.read_bytes() == original
    inspect_patch(repo, patch, write=True)
    assert target.read_bytes() == expected


def test_wrong_final_digest_never_writes_partial_changes(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_bytes(b"a=1\n")
    patch = export_patch({"main.py": (b"a=1\n", b"a=2\n"), "new.txt": (None, b"extra")},
                         tmp_path / "test.patch")
    sidecar = Path(str(patch) + ".json")
    meta = json.loads(sidecar.read_bytes())
    meta["files"]["new.txt"]["after"] = "f" * 64
    sidecar.write_text(json.dumps(meta), encoding="utf8")
    with pytest.raises(ValueError, match="预演"):
        inspect_patch(repo, patch, write=True)
    assert (repo / "main.py").read_bytes() == b"a=1\n" and not (repo / "new.txt").exists()
    sidecar.write_text("[]", encoding="utf8")
    assert main(["apply-patch", "--repo", str(repo), "--patch", str(patch), "--write"]) == 1


def test_eval_protects_task_and_acceptance_materials():
    with SandboxWorkspace(BASE) as box:
        guard = make_no_test_edit_guard(box)
        for path in ("task.json", "acceptance/support.py", "acceptance/tests/backend.whl"):
            assert guard("edit_file", {"path": path}) is not None
        assert guard("edit_file", {"path": "src/task.json"}) is None
