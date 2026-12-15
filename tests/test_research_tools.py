from copy import deepcopy
import json
from pathlib import Path

import pytest

from agent_harness.config import AgentConfig
from agent_harness.context import ContextManager, ContextPolicy
from agent_harness.loop.engine import AgentLoop, _delivered_ranges, _read_hits
from agent_harness.loop.explorer import exploration_tools
from agent_harness.loop.llm import LLMResponse
from agent_harness.memory import LightweightMemoryManager, MemoryBundle
from agent_harness.memory.store import FailureLesson, FailureMemoryStore, MemoryStatus, _matched_task_tags
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.schemas import TokenUsage, ToolCall
from agent_harness.tools import AutoApprovePolicy, create_builtin_registry
from agent_harness.tools.repository import RepositoryIndex, register_index
from agent_harness.tools.skills import discover_skills, register_skills
from agent_harness.trace import read_trace


def request(tool_name, **args):
    return ToolCall(id=tool_name, name=tool_name, arguments_raw=json.dumps(args))


def skill_file(repo: Path):
    path = repo / ".agents/skills/pack/SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\nname: pack\ndescription: 归档检查\n---\n核验归档内成员。\n", encoding="utf8")
    return path


class Replay:
    def __init__(self, *responses):
        self.observed = []
        self.answers = iter(responses)

    async def chat(self, messages, tools):
        self.observed.append((deepcopy(messages), {item["function"]["name"] for item in tools}))
        return next(self.answers)


async def test_skill_metadata_body_and_hints_coexist(tmp_path):
    repo = tmp_path / "src"
    skill_file(repo)
    (repo / "item.py").write_text("def render(): pass\n", encoding="utf8")
    llm = Replay(LLMResponse(tool_calls=[request("load_skill", name="pack")]), LLMResponse(content="核验完成"))
    with SandboxWorkspace(repo) as box:
        loop = AgentLoop(config=AgentConfig(skills=True, retrieval="map", trace_dir=tmp_path / "log"),
                         llm=llm, registry=create_builtin_registry(box),
                         permission_policy=AutoApprovePolicy(), memory_bundle=MemoryBundle(rendered_prompt="已复核经验"))
        result = await loop.run("render 归档检查")
        assert result.final_answer == "核验完成"
        prompt = llm.observed[0][0][-1]["content"]
        assert all(s in prompt for s in ("归档检查", "pack", "已复核经验", "item.py", "render@1"))
        assert "核验归档内成员" not in prompt
        assert {"load_skill", "repo_map"} <= llm.observed[0][1]
        assert "核验归档内成员" in llm.observed[1][0][-1]["content"]
        assert not box.changes


async def test_skill_rejects_drift_and_unregistered_names(tmp_path):
    skill_file(tmp_path)
    with SandboxWorkspace(tmp_path) as box:
        reg = create_builtin_registry(box)
        assert reg.get("load_skill") is None
        entries = discover_skills(box.root)
        register_skills(reg, entries)
        path = entries["pack"].path
        path.write_text(path.read_text(encoding="utf8") + "追加\n", encoding="utf8")
        for value in ("pack", "missing", "../pack"):
            call = ToolCall(id="load", name="load_skill", arguments_raw=json.dumps({"name": value}))
            result = await reg.execute(call, permission_policy=AutoApprovePolicy())
            assert not result.ok and "追加" not in result.content


def test_skill_rejects_duplicates_and_malformed_data(tmp_path):
    orig = skill_file(tmp_path)
    other = tmp_path / "skills/pack/SKILL.md"
    other.parent.mkdir(parents=True)
    other.write_bytes(orig.read_bytes())
    with pytest.raises(ValueError, match="重名"):
        discover_skills(tmp_path)
    other.write_text("---\nname: wrong\ndescription: test\n---\nbody", encoding="utf8")
    with pytest.raises(ValueError, match="目录一致"):
        discover_skills(tmp_path)


def test_ast_refs_updates_and_fallback(tmp_path):
    (tmp_path / "hidden_tests").mkdir()
    (tmp_path / "hidden_tests/leak.py").write_text("def render(): pass\n", encoding="utf8")
    f = tmp_path / "renderer.py"
    f.write_text("def render(): pass\n", encoding="utf8")
    (tmp_path / "client.py").write_text("import renderer\nrenderer.render()\n", encoding="utf8")
    (tmp_path / "bad.py").write_text("def broken(\n", encoding="utf8")
    index = RepositoryIndex(tmp_path)
    assert index.describe("render", "map", 5)[0] == ["renderer.py"]
    assert "SyntaxError" in index.describe("broken", "hybrid", 3)[1]
    assert index.references("render", 10).splitlines() == [
        "definitions renderer.py:1 render", "uses client.py:2 render"]
    f.write_text("async def render_v2(): pass\n", encoding="utf8")
    assert index.references("render", 1) == "uses client.py:2 render"
    assert index.references("render_v2", 1) == "definitions renderer.py:1 render_v2"


async def test_child_context_tools_and_shared_budget(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "sample.py").write_text("private_observation = 73\n", encoding="utf8")
    usage = TokenUsage(total_tokens=11, prompt_tokens=10, completion_tokens=1, cost_usd=0.001)
    llm = Replay(LLMResponse(tool_calls=[request("read_file", path="sample.py")], usage=usage),
                 LLMResponse(content="只读结论", usage=usage), LLMResponse(content="交付", usage=usage))
    with SandboxWorkspace(repo) as box:
        registry = create_builtin_registry(box)
        register_index(registry, RepositoryIndex(box.root), "hybrid")
        child = exploration_tools(registry)
        assert {t.name for t in child.list_specs()} == {
            "grep", "list_files", "read_file", "repo_map", "find_references"}
        denied = await child.execute(request("edit_file", path="sample.py", old_text="73", new_text="0"),
                                     permission_policy=AutoApprovePolicy())
        assert not denied.ok and not box.changes
        cfg = AgentConfig(trace_dir=tmp_path / "log", explore=True, max_steps=5)
        result = await AgentLoop(config=cfg, llm=llm, registry=registry,
                                 permission_policy=AutoApprovePolicy()).run("调查", run_id="child-scope")
        assert result.budget.steps_used == 3 and result.budget.total_tokens == 33
        assert result.budget.total_cost_usd == pytest.approx(0.003)
        assert "private_observation" in str(llm.observed[1][0])
        assert "private_observation" not in str(llm.observed[2][0])
        assert "只读结论" in str(llm.observed[2][0]) and "edit_file" in llm.observed[2][1]
        events = read_trace(tmp_path / "log/exploration/child-scope-explorer.jsonl")
        assert events[-1].payload["total_tokens"] == 22


def test_read_window_preserves_only_fresh_small_files():
    messages = []
    for i in range(5):
        call = {"id": str(i), "function": {"name": "read_file", "arguments": json.dumps({"path": str(i)})}}
        messages.extend([{"role": "assistant", "tool_calls": [call]},
                         {"role": "tool", "tool_call_id": str(i), "content": "a" * 300}])
    def view(chars):
        policy = ContextPolicy(keep_recent_tool_messages=0, protect_unique_read_files=2, read_window_chars=chars)
        return ContextManager(policy).prepare_messages_for_llm(messages)
    assert view(0).masked_count == 3
    assert view(899).masked_count == 3
    assert view(900).masked_count == 2
    assert view(6000).masked_count == 1
    assert all(len(m["content"]) == 300 for m in messages[1::2])


def test_distinct_pages_do_not_accumulate_as_one_repeat():
    # 真实旧题 09。两个半页在第 60 行有交集，不表示同一区间读过三次。
    a, b = (60, 122), (1, 60)
    assert _read_hits(b, [a, b, a]) == 1
    assert _read_hits(a, [a, b, a, b]) == 2
    assert _read_hits((1, 200), [(1, 100), (101, 200)]) == 1
    assert _read_hits((5, 5), [(1, 5), (5, 8)]) == 2
    assert _read_hits((1, 7), [(1, 3), (2, 5)]) == 1


def test_truncation_does_not_mark_invisible_lines_as_seen():
    manager = ContextManager(ContextPolicy(max_tool_output_chars=650))
    content = "\n".join(f"L{i}: " + "x" * 48 for i in range(1, 51))
    result = manager.format_tool_output(content)
    ranges = _delivered_ranges(result.text, (1, 200), result.truncated)
    assert len(ranges) == 2
    assert ranges[0][0] == 1 and ranges[1][1] == 50
    assert _read_hits((20, 30), ranges * 3) == 0
    assert _delivered_ranges("L7: sample", (7, 206), False) == [(7, 7)]


def test_complementary_fragments_retained_until_edited():
    messages = []
    def append(name, content):
        key = str(len(messages))
        messages.extend([{"role": "assistant", "tool_calls": [{"id": key, "function": {
            "name": name, "arguments": '{"path":"file.py"}'}}]},
            {"role": "tool", "tool_call_id": key, "content": content}])
    append("read_file", "L1: " + "first" * 100)
    append("read_file", "L25: " + "second" * 100)
    append("read_file", "L90: " + "last" * 100)
    def masked(chars):
        manager = ContextManager(ContextPolicy(retain_observation_chars=chars, keep_recent_tool_messages=0))
        return manager.prepare_messages_for_llm(messages).masked_count
    assert masked(0) == 2
    assert masked(1100) == 1
    assert masked(2000) == 0
    append("edit_file", "row changed")
    assert masked(2000) == 3


def test_default_retention_can_be_disabled_without_disabling_the_working_set(monkeypatch):
    monkeypatch.delenv("AGENT_RETAIN_OBSERVATION_CHARS", raising=False)
    assert AgentConfig.from_env(env_file=None).retain_observation_chars == 64_000
    monkeypatch.setenv("AGENT_RETAIN_OBSERVATION_CHARS", "0")
    assert AgentConfig.from_env(env_file=None).retain_observation_chars == 0


async def test_default_loop_keeps_both_ranges_of_a_file(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "long.py").write_text(("x = 1\n" * 40) + ("y = 2\n" * 40), encoding="utf8")
    calls = [ToolCall(id=str(i), name="read_file", arguments_raw=json.dumps(
        dict(path="long.py", start_line=start, end_line=start + 39))) for i, start in enumerate((1, 41))]
    llm = Replay(*(LLMResponse(tool_calls=[c]) for c in calls), LLMResponse(content="已检查"))
    cfg = AgentConfig(trace_dir=tmp_path / "trace", keep_recent_tool_messages=0)
    with SandboxWorkspace(repo) as box:
        result = await AgentLoop(config=cfg, llm=llm, registry=create_builtin_registry(box),
                                 permission_policy=AutoApprovePolicy()).run("检查两段代码")
    assert result.final_answer == "已检查"
    visible = str(llm.observed[-1][0])
    assert "L1: x = 1" in visible and "L80: y = 2" in visible


@pytest.mark.parametrize("extra, expected", [(False, "completed"), (True, "loop_detected")])
async def test_alternating_pages_then_repeated_page(tmp_path, extra, expected):
    repo = tmp_path / "fixture"
    repo.mkdir()
    (repo / "store.py").write_text("x = 0\n" * 122, encoding="utf8")
    pages = [(60, 122), (1, 60)] * 2 + ([(62, 120)] if extra else [])
    responses = [LLMResponse(tool_calls=[ToolCall(id=f"r{i}", name="read_file",
                 arguments_raw=json.dumps(dict(path="store.py", start_line=a, end_line=b)))])
                 for i, (a, b) in enumerate(pages)]
    with SandboxWorkspace(repo) as box:
        llm = Replay(*responses, LLMResponse(content="完成"))
        cfg = AgentConfig(trace_dir=tmp_path / "traces", max_steps=8)
        result = await AgentLoop(config=cfg, llm=llm, registry=create_builtin_registry(box),
                                 permission_policy=AutoApprovePolicy()).run("检查存储实现")
        assert result.stop_reason.value == expected


def test_memory_guarded_tag_matching(tmp_path):
    assert _matched_task_tags("兼容标签", ["标签", "兼容标签", "标签"]) == ["兼容标签"]
    assert not _matched_task_tags("unpickled", ["pickle"])
    path = tmp_path / "notes.jsonl"
    store = FailureMemoryStore(path)
    lesson = FailureLesson(id="tags", topic="输入边界", lesson="验证单独和组合输入时的行为是否一致。",
                           tags=["解释器", "标签", "跨平台兼容性", "abi", "构建", "环境隔离"])
    store.append(lesson)
    store.append(lesson.model_copy(update=dict(id="old", status=MemoryStatus.DEPRECATED)))
    task = "解释器 标签 " + " ".join("word_" + str(i) for i in range(80))
    mgr = LightweightMemoryManager(memory_file=path, tag_pairs=True)
    bundle = mgr.load_for_task(repo_root=tmp_path, task=task)
    assert [c.lesson.id for c in bundle.selected_lessons] == ["tags"]
    assert bundle.skipped_inactive == 1
    assert not mgr.load_for_task(repo_root=tmp_path, task="其他问题").selected_lessons
