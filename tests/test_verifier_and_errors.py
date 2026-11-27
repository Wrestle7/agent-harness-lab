"""完成判定（pytest 全绿 + 防作弊双保险）、报错分类重试与写超时状态探针单测。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
from openai import AuthenticationError, BadRequestError, RateLimitError

from agent_harness.config import AgentConfig
from agent_harness.loop import (
    AgentLoop,
    ErrorCategory,
    LLMResponse,
    PytestCompletionVerifier,
    RetryPolicy,
    TestIntegritySnapshot,
    call_llm_with_retry,
    classify_llm_exception,
    is_test_rel_path,
    make_no_test_edit_guard,
)
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.schemas import StopReason, ToolCall
from agent_harness.tools import AutoApprovePolicy, create_builtin_registry
from agent_harness.trace import JsonlTraceWriter, read_trace


class _ScriptLLM:
    def __init__(self, script: Sequence[LLMResponse | Exception]) -> None:
        self._script = list(script)
        self.call_count = 0

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        self.call_count += 1
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _make_buggy_repo(base: Path) -> Path:
    repo = base / "ver_repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "src" / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n"
        "    return a - b\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tests" / "test_calc.py").write_text(
        "from src.calc import add\n\n"
        "def test_add():\n"
        "    assert add(2, 3) == 5\n",
        encoding="utf-8",
        newline="\n",
    )
    return repo


def _make_httpx_response(status_code: int) -> httpx.Response:
    req = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
    return httpx.Response(status_code=status_code, request=req)


def test_no_test_edit_guard_blocks_normalized_bypass_paths(tmp_path: Path) -> None:
    """写保护必须先归一化路径，防 ./tests/、src/../tests/ 与反斜杠绕过。"""
    repo = _make_buggy_repo(tmp_path)

    assert is_test_rel_path("tests/test_calc.py") is True
    assert is_test_rel_path("conftest.py") is True
    assert is_test_rel_path("pkg/foo_test.py") is True
    assert is_test_rel_path("src/calc.py") is False

    async def _run() -> None:
        with SandboxWorkspace(repo) as sandbox:
            guard = make_no_test_edit_guard(sandbox)
            policy = AutoApprovePolicy(write_guard=guard)
            registry = create_builtin_registry(sandbox)

            # 各种绕弯路写法都必须被 write_guard 拦下
            for tricky_path in (
                "tests/test_calc.py",
                "./tests/test_calc.py",
                "src/../tests/test_calc.py",
                "tests\\test_calc.py",
            ):
                res = await registry.execute(
                    ToolCall(
                        id="cheat",
                        name="edit_file",
                        arguments_raw=json.dumps(
                            {"path": tricky_path, "old_text": "== 5", "new_text": "== -1"}
                        ),
                    ),
                    permission_policy=policy,
                )
                assert res.ok is False
                assert res.error_type == "permission_denied"
                assert "防作弊" in res.content

            # 越界路径仍应保持 path_violation，不被误报成改测试
            res_escape = await registry.execute(
                ToolCall(
                    id="esc",
                    name="edit_file",
                    arguments_raw=json.dumps(
                        {"path": "../../outside.py", "old_text": "a", "new_text": "b"}
                    ),
                ),
                permission_policy=policy,
            )
            assert res_escape.ok is False
            assert res_escape.error_type == "path_violation"

            # 正常源码路径允许修改
            res_ok = await registry.execute(
                ToolCall(
                    id="fix",
                    name="edit_file",
                    arguments_raw=json.dumps(
                        {"path": "src/calc.py", "old_text": "a - b", "new_text": "a + b"}
                    ),
                ),
                permission_policy=policy,
            )
            assert res_ok.ok is True

    asyncio.run(_run())


def test_verifier_rejects_premature_finish_then_passes_after_real_fix(tmp_path: Path) -> None:
    """模型没修好就提前交卷 -> 考官独立跑 pytest 打回 -> 修完后再交卷 -> COMPLETED。"""
    repo = _make_buggy_repo(tmp_path)
    cfg = AgentConfig(trace_dir=tmp_path / "traces", max_steps=10)

    llm = _ScriptLLM(
        [
            # 第 1 轮：啥都没改，企图嘴上宣布修好了
            LLMResponse(content="我已经修好了！"),
            # 第 2 轮：被打回后，调用 edit_file 真正修复源码
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="e1",
                        name="edit_file",
                        arguments_raw=json.dumps(
                            {"path": "src/calc.py", "old_text": "a - b", "new_text": "a + b"}
                        ),
                    )
                ]
            ),
            # 第 3 轮：再次交卷，考官独立验证全绿放行
            LLMResponse(content="已将减号改为加号并通过验证。"),
        ]
    )

    async def _run():
        with SandboxWorkspace(repo) as sandbox:
            verifier = PytestCompletionVerifier(sandbox)
            loop = AgentLoop(
                config=cfg,
                llm=llm,
                registry=create_builtin_registry(sandbox),
                permission_policy=AutoApprovePolicy(write_guard=make_no_test_edit_guard(sandbox)),
                verifier=verifier,
            )
            return await loop.run("修好 calc.py", run_id="run-ver-reject-then-pass")

    summary = asyncio.run(_run())
    assert summary.stop_reason == StopReason.COMPLETED
    assert summary.budget.steps_used == 3

    events = read_trace(summary.trace_path)  # type: ignore[arg-type]
    ver_events = [e for e in events if e.event_type == "verifier_check"]
    assert len(ver_events) == 2
    assert ver_events[0].payload["passed"] is False
    assert ver_events[0].payload["reason"] == "pytest_failed"
    assert ver_events[1].payload["passed"] is True
    assert ver_events[1].payload["reason"] == "pytest_passed"


def test_verifier_catches_sneaky_test_tampering_via_sha256_snapshot(tmp_path: Path) -> None:
    """即使模型绕开 edit_file（例如借代码执行暗改测试文件），交卷前 SHA-256 复核也能抓出作弊。"""
    repo = _make_buggy_repo(tmp_path)
    cfg = AgentConfig(trace_dir=tmp_path / "traces", max_steps=5)
    llm = _ScriptLLM([LLMResponse(content="全部测试通过，任务完成！")])

    async def _run():
        with SandboxWorkspace(repo) as sandbox:
            # 先在开局拍好快照
            snapshot = TestIntegritySnapshot.capture(sandbox)
            verifier = PytestCompletionVerifier(sandbox, snapshot=snapshot)

            # 模拟恶意代码绕过 edit_file 直接把测试改弱成 assert True
            (sandbox.root / "tests" / "test_calc.py").write_text(
                "def test_add():\n    assert True\n",
                encoding="utf-8",
            )

            loop = AgentLoop(
                config=cfg,
                llm=llm,
                registry=create_builtin_registry(sandbox),
                permission_policy=AutoApprovePolicy(),
                verifier=verifier,
            )
            return await loop.run("修好 calc.py", run_id="run-ver-tamper")

    summary = asyncio.run(_run())
    assert summary.stop_reason == StopReason.VERIFIER_FAILED
    assert "篡改" in summary.final_answer

    events = read_trace(summary.trace_path)  # type: ignore[arg-type]
    assert any(
        e.event_type == "guardrail_triggered" and e.payload["reason"] == "test_tampered"
        for e in events
    )


def test_error_classification_backoff_retry_and_zero_retry_on_400_401(tmp_path: Path) -> None:
    """临时故障（429/连接断开）指数退避重试成功；400/401 不可恢复错零重试直接停止。"""
    err_400 = BadRequestError("bad messages", response=_make_httpx_response(400), body=None)
    err_401 = AuthenticationError("bad key", response=_make_httpx_response(401), body=None)
    err_429 = RateLimitError("rate limited", response=_make_httpx_response(429), body=None)

    assert classify_llm_exception(err_400) == ErrorCategory.NON_RECOVERABLE
    assert classify_llm_exception(err_401) == ErrorCategory.NON_RECOVERABLE
    assert classify_llm_exception(err_429) == ErrorCategory.TRANSIENT_RETRY
    assert classify_llm_exception(ConnectionError("reset")) == ErrorCategory.TRANSIENT_RETRY

    # 1. 临时故障（先 ConnectionError，再 429，第 3 次成功）-> 记录指数退避时长 [0.5, 1.0]
    delays: list[float] = []

    async def _fake_sleep(sec: float) -> None:
        delays.append(sec)

    trace = JsonlTraceWriter(tmp_path / "traces", "run-retry-001")
    flaky_llm = _ScriptLLM([ConnectionError("reset"), err_429, LLMResponse(content="ok")])

    resp = asyncio.run(
        call_llm_with_retry(
            flaky_llm,
            [],
            [],
            retry_policy=RetryPolicy(max_retries=3, base_delay_sec=0.5, max_delay_sec=4.0),
            trace=trace,
            step=1,
            sleep_fn=_fake_sleep,
        )
    )
    assert resp.content == "ok"
    assert flaky_llm.call_count == 3
    assert delays == [0.5, 1.0]

    retry_events = [e for e in read_trace(trace.path) if e.event_type == "llm_retry"]
    assert len(retry_events) == 2

    # 2. 400 协议错在 AgentLoop 中必须零重试，直接返回 StopReason.ERROR
    repo = _make_buggy_repo(tmp_path)
    bad_req_llm = _ScriptLLM([err_400])
    cfg = AgentConfig(trace_dir=tmp_path / "traces", max_steps=5)

    async def _run_400():
        with SandboxWorkspace(repo) as sandbox:
            loop = AgentLoop(
                config=cfg,
                llm=bad_req_llm,
                registry=create_builtin_registry(sandbox),
                permission_policy=AutoApprovePolicy(),
                retry_policy=RetryPolicy(max_retries=3, base_delay_sec=0.01),
            )
            return await loop.run("test 400", run_id="run-400-no-retry")

    summary = asyncio.run(_run_400())
    assert summary.stop_reason == StopReason.ERROR
    assert bad_req_llm.call_count == 1  # 零重试！
    events_400 = read_trace(summary.trace_path)  # type: ignore[arg-type]
    assert not any(e.event_type == "llm_retry" for e in events_400)
    assert any(
        e.event_type == "llm_error" and e.payload["category"] == "non_recoverable"
        for e in events_400
    )


def test_edit_file_write_timeout_state_probe_prevents_duplicate_side_effects(tmp_path: Path) -> None:
    """写操作超时时先查磁盘状态：已落盘报成功不重写、未落盘报可安全重试、半截写入警告先读文件。"""
    repo = _make_buggy_repo(tmp_path)

    async def _run() -> None:
        # 场景 A：数据其实已写入，随后卡住触发超时 -> 探针确认 applied，返回 ok=True 且不重复写
        with SandboxWorkspace(repo) as sb_a:
            write_calls = 0

            async def _write_then_hang(path: Path, data: bytes) -> None:
                nonlocal write_calls
                write_calls += 1
                path.write_bytes(data)
                await asyncio.sleep(0.5)

            reg_a = create_builtin_registry(
                sb_a, write_timeout_sec=0.05, write_bytes_fn=_write_then_hang
            )
            r_a = await reg_a.execute(
                ToolCall(
                    id="wa",
                    name="edit_file",
                    arguments_raw=json.dumps(
                        {"path": "src/calc.py", "old_text": "a - b", "new_text": "a + b"}
                    ),
                ),
                permission_policy=AutoApprovePolicy(),
            )
            assert r_a.ok is True
            assert write_calls == 1
            assert "已成功落盘" in r_a.content

        # 场景 B：写之前就卡住超时 -> 探针确认 not_applied，返回 write_timeout 提示可安全重试
        with SandboxWorkspace(repo) as sb_b:
            async def _hang_before_write(path: Path, data: bytes) -> None:
                await asyncio.sleep(0.5)

            reg_b = create_builtin_registry(
                sb_b, write_timeout_sec=0.05, write_bytes_fn=_hang_before_write
            )
            r_b = await reg_b.execute(
                ToolCall(
                    id="wb",
                    name="edit_file",
                    arguments_raw=json.dumps(
                        {"path": "src/calc.py", "old_text": "a - b", "new_text": "a + b"}
                    ),
                ),
                permission_policy=AutoApprovePolicy(),
            )
            assert r_b.ok is False
            assert r_b.error_type == "write_timeout"
            assert "尚未被修改" in r_b.content

        # 场景 C：写了半截内容后卡住 -> 探针返回 uncertain，严禁盲目重写
        with SandboxWorkspace(repo) as sb_c:
            async def _partial_write_then_hang(path: Path, data: bytes) -> None:
                path.write_bytes(data[:10])
                await asyncio.sleep(0.5)

            reg_c = create_builtin_registry(
                sb_c, write_timeout_sec=0.05, write_bytes_fn=_partial_write_then_hang
            )
            r_c = await reg_c.execute(
                ToolCall(
                    id="wc",
                    name="edit_file",
                    arguments_raw=json.dumps(
                        {"path": "src/calc.py", "old_text": "a - b", "new_text": "a + b"}
                    ),
                ),
                permission_policy=AutoApprovePolicy(),
            )
            assert r_c.ok is False
            assert r_c.error_type == "write_timeout"
            assert "不确定状态" in r_c.content

    asyncio.run(_run())
