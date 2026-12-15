import json
from pathlib import Path

from filelock import Timeout
import pytest

from agent_harness.config import AgentConfig
from agent_harness.loop.checkpoint import Checkpoint, Cursor, load_snapshot
from agent_harness.plan import PlanState, create_plan_tool
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.schemas import BudgetState, ToolCall
from agent_harness.tools import AutoApprovePolicy, create_builtin_registry

SOURCE = Path(__file__).resolve().parents[1] / "benchmarks" / "task_02_ini_parser"


def start(box, file, resume, cfg):
    plan = PlanState()
    registry = create_builtin_registry(box)
    registry.register(create_plan_tool(plan))
    ck = Checkpoint(file, box, resume=resume)
    with ck.lock:
        state = ck.start("修复行尾注释", cfg, registry.to_openai_tools(), [], plan)
    return plan, ck, registry, state


async def test_checkpoint_uses_real_edits_plan_and_refuses_drift(tmp_path):
    path = tmp_path / "checkpoint.json"
    cfg = AgentConfig()
    with SandboxWorkspace(SOURCE) as source:
        repo = source.root
        with SandboxWorkspace(repo) as box:
            plan, ck, registry, _ = start(box, path, False, cfg)
            entries = []
            for name, args in [
                ("update_plan", {"items": [{"id": "locate", "title": "记录修改前的解析规则",
                                            "status": "completed"}]}),
                ("edit_file", {"path": "src/parser.py", "old_text": "Lightweight",
                               "new_text": "Local lightweight"}),
            ]:
                call = ToolCall(id=name, name=name, arguments_raw=json.dumps(args))
                result = await registry.execute(call, permission_policy=AutoApprovePolicy())
                assert result.ok
                entries.append({"role": "assistant", "tool_calls": [{"id": name, "type": "function",
                                "function": {"name": name, "arguments": call.arguments_raw}}]})
                entries.append({"role": "tool", "tool_call_id": name, "content": result.content})
            cursor = Cursor(messages=entries, turns=[], reads=[], plan_only=0, ranges={}, redundant={},
                            rejections=0, failed_calls=set(), edited=True, failures=[])
            with ck.lock:
                ck.save("修复行尾注释", "test", BudgetState(), cursor, plan)
                with pytest.raises(Timeout):
                    with Checkpoint(path, box, resume=True).lock:
                        pytest.fail("不应允许并发写入同一检查点")
            expected_edits = box.changes.copy()
        with SandboxWorkspace(repo) as box:
            plan, ck, _, saved = start(box, path, True, cfg)
            assert saved.cursor.messages == entries
            assert box.changes == expected_edits and plan.version == 1
            assert plan.items[0].id == "locate"
        with SandboxWorkspace(repo) as box:
            with pytest.raises(ValueError, match="配置"):
                start(box, path, True, AgentConfig(max_steps=30))
            assert not box.changes
        (repo / "src/errors.py").touch()
        with (repo / "src/errors.py").open("ab") as f:
            f.write(b"\n")
        with SandboxWorkspace(repo) as box:
            with pytest.raises(ValueError, match="配置"):
                start(box, path, True, cfg)
            assert not box.changes
    data = json.loads(path.read_text(encoding="utf8"))
    data["payload"] += " "
    path.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="校验失败"):
        load_snapshot(path)


async def test_snapshot_masks_stale_source_and_keeps_latest_text():
    from agent_harness.context import ContextManager, ContextPolicy

    with SandboxWorkspace(SOURCE) as box:
        tools = create_builtin_registry(box, edit_feedback="snapshot")
        messages = []
        for name, args in [("read_file", {}), ("edit_file", {"old_text": "Lightweight",
                                                              "new_text": "Local lightweight"})]:
            request = ToolCall(id=name, name=name,
                               arguments_raw=json.dumps({"path": "src/parser.py", **args}))
            result = await tools.execute(request, permission_policy=AutoApprovePolicy())
            assert result.ok
            messages.extend([{"role": "assistant", "tool_calls": [{"id": name, "function": {
                "name": name, "arguments": request.arguments_raw}}]},
                {"role": "tool", "tool_call_id": name, "content": result.content}])
        view = ContextManager(ContextPolicy(keep_recent_tool_messages=0, protect_edit_snapshots=True))
        shown = view.prepare_messages_for_llm(messages)
        assert "已折叠" in shown.messages[1]["content"]
        assert "Local lightweight" in shown.messages[3]["content"]
        assert "def parse_ini(" in shown.messages[3]["content"]
        assert "Lightweight" in messages[1]["content"]
