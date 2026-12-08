"""v2 模块 2：5 类边界故障注入演练脚本（可一键复现 + 落盘真实 JSONL Trace）。

覆盖 5 类典型工程故障：
1. tool_timeout         : 自定义慢工具挂起（ToolRegistry 统一兜底超时）+ run_pytest 孙进程树强杀
2. huge_output_200kb    : 单次 >200KB 大输出头尾截断 + JSONL Trace 防膨胀预览上限
3. conflicting_memory   : 跨主题高相似但正反冲突的 Memory（对比 annotate 打标 vs suppress 屏蔽）
4. many_tools_30        : 一次挂 30 个工具的 Schema 膨胀与核心+相关性 Top-K 路由裁剪
5. repeated_file_read   : 穿插 run_pytest 绕过旧滑窗的“未改文件反复重读”提醒与熔断

用法：
    PYTHONPATH=src python scripts/fault_injection.py --output-dir runs/fault_injection
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agent_harness.config import AgentConfig
from agent_harness.loop import AgentLoop, LLMResponse
from agent_harness.memory import (
    ConflictPolicy,
    FailureLesson,
    FailureMemoryStore,
    LightweightMemoryManager,
)
from agent_harness.plan import PlanState
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.schemas import Role, StopReason, TokenUsage, ToolCall
from agent_harness.tools import (
    AutoApprovePolicy,
    PermissionLevel,
    ToolOutput,
    ToolSpec,
    create_builtin_registry,
)
from agent_harness.trace import read_trace


@dataclass(frozen=True)
class FaultScenarioResult:
    """单个故障注入场景的实测结果汇总。"""

    scenario_id: str
    title: str
    passed: bool
    stop_reason: str
    trace_path: str
    metrics: dict[str, Any]
    summary: str


class _ScriptedLLM:
    """确定性离线假模型，同时记录发往 LLM 的 messages 与 tools 快照。"""

    def __init__(self, script: list[LLMResponse]) -> None:
        self._script = list(script)
        self.seen_messages: list[list[dict[str, Any]]] = []
        self.seen_tools: list[list[dict[str, Any]]] = []

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        self.seen_messages.append(json.loads(json.dumps(messages, ensure_ascii=False)))
        self.seen_tools.append(json.loads(json.dumps(tools, ensure_ascii=False)))
        if not self._script:
            raise AssertionError("ScriptedLLM 剧本提前耗尽")
        return self._script.pop(0)


def _usage(prompt: int = 120, completion: int = 30) -> TokenUsage:
    return TokenUsage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=prompt + completion,
        cost_usd=0.0005,
    )


class _DummyToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(default="ping", description="请求参数或查询关键字")


async def scenario_1_tool_timeout(output_dir: Path) -> FaultScenarioResult:
    """场景 1：慢自定义工具统一超时兜底 + run_pytest 超时强杀整棵进程树。"""
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td) / "timeout_repo"
        (repo / "tests").mkdir(parents=True)
        (repo / "tests" / "test_hang.py").write_text(
            "import subprocess, sys, time\n"
            "def test_hang_with_child():\n"
            "    subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
            "    time.sleep(30)\n",
            encoding="utf-8",
            newline="\n",
        )

        with SandboxWorkspace(repo) as sb:
            registry = create_builtin_registry(sb, default_timeout_sec=1.0)

            async def _hanging_tool(_: _DummyToolArgs) -> ToolOutput:
                await asyncio.sleep(10.0)
                return ToolOutput(ok=True, content="never reached")

            registry.register(
                ToolSpec(
                    name="slow_external_check",
                    description="模拟挂起不返回的外部只读工具",
                    args_model=_DummyToolArgs,
                    permission_level=PermissionLevel.READ_ONLY,
                    handler=_hanging_tool,
                )
            )
            cfg = AgentConfig(trace_dir=output_dir, max_steps=6, tool_timeout_sec=0.8)
            llm = _ScriptedLLM(
                [
                    LLMResponse(
                        tool_calls=[
                            ToolCall(
                                id="slow1",
                                name="slow_external_check",
                                arguments_raw='{"query":"check"}',
                            )
                        ],
                        usage=_usage(),
                    ),
                    LLMResponse(
                        tool_calls=[
                            ToolCall(
                                id="py1",
                                name="run_pytest",
                                arguments_raw='{"target":"tests/test_hang.py","timeout_sec":1.0}',
                            )
                        ],
                        usage=_usage(),
                    ),
                    LLMResponse(content="两次超时均已安全拦截并回收，切换排查方案。", usage=_usage()),
                ]
            )
            loop = AgentLoop(
                config=cfg,
                llm=llm,
                registry=registry,
                permission_policy=AutoApprovePolicy(),
            )
            summary = await loop.run("诊断超时工具与测试挂起", run_id="fault-01-tool-timeout")

    events = read_trace(summary.trace_path or "")
    tool_results = [e.payload for e in events if e.event_type == "tool_result"]
    slow_res = next(r for r in tool_results if r["name"] == "slow_external_check")
    pytest_res = next(r for r in tool_results if r["name"] == "run_pytest")

    passed = (
        summary.stop_reason == StopReason.COMPLETED
        and slow_res["error_type"] == "timeout"
        and pytest_res["error_type"] == "timeout"
        and "killed_process_tree=True" in pytest_res["content"]
    )
    return FaultScenarioResult(
        scenario_id="01_tool_timeout",
        title="工具超时（通用挂起工具 + pytest 孙进程强杀）",
        passed=passed,
        stop_reason=summary.stop_reason.value,
        trace_path=summary.trace_path or "",
        metrics={
            "slow_tool_ms": slow_res["duration_ms"],
            "pytest_timeout_ms": pytest_res["duration_ms"],
            "killed_process_tree": "killed_process_tree=True" in pytest_res["content"],
        },
        summary=(
            f"慢工具 {slow_res['duration_ms']:.0f}ms 兜底中止，"
            f"run_pytest {pytest_res['duration_ms']:.0f}ms 强杀进程树"
        ),
    )


async def scenario_2_huge_output_200kb(output_dir: Path) -> FaultScenarioResult:
    """场景 2：250KB 超大工具输出同时验证上下文头尾截断与 Trace 防膨胀预览上限。"""
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td) / "huge_repo"
        repo.mkdir()
        (repo / "app.py").write_text("x = 1\n", encoding="utf-8")

        head_marker = "=== HUGE_LOG_HEAD_START ==="
        tail_marker = "AssertionError: expected 42 but got 0 (CRITICAL_TAIL_CLUE)"
        huge_payload = f"{head_marker}\n" + ("DEBUG noisy diagnostic line 0123456789abcdef\n" * 6_000) + tail_marker
        raw_len = len(huge_payload)

        with SandboxWorkspace(repo) as sb:
            registry = create_builtin_registry(sb)

            async def _dump_huge(_: _DummyToolArgs) -> ToolOutput:
                return ToolOutput(ok=False, error_type="pytest_failed", content=huge_payload)

            registry.register(
                ToolSpec(
                    name="dump_huge_log",
                    description="返回超过 250KB 的冗长失败日志",
                    args_model=_DummyToolArgs,
                    permission_level=PermissionLevel.READ_ONLY,
                    handler=_dump_huge,
                )
            )
            cfg = AgentConfig(
                trace_dir=output_dir,
                max_steps=4,
                max_tool_output_chars=2_000,
                max_trace_tool_content_chars=1_500,
            )
            llm = _ScriptedLLM(
                [
                    LLMResponse(
                        tool_calls=[ToolCall(id="h1", name="dump_huge_log", arguments_raw="{}")],
                        usage=_usage(),
                    ),
                    LLMResponse(content="已从截断尾部定位 CRITICAL_TAIL_CLUE。", usage=_usage()),
                ]
            )
            loop = AgentLoop(
                config=cfg,
                llm=llm,
                registry=registry,
                permission_policy=AutoApprovePolicy(),
            )
            summary = await loop.run("定位超大日志末尾报错", run_id="fault-02-huge-output-200kb")

    trace_file = Path(summary.trace_path or "")
    trace_bytes = trace_file.stat().st_size
    step2_tool_content = llm.seen_messages[1][-1]["content"]
    events = read_trace(trace_file)
    tr_ev = next(e.payload for e in events if e.event_type == "tool_result")
    ct_ev = next(e.payload for e in events if e.event_type == "context_truncated")

    passed = (
        raw_len > 200_000
        and len(step2_tool_content) <= 2_000
        and head_marker in step2_tool_content
        and tail_marker in step2_tool_content
        and tr_ev.get("trace_truncated") is True
        and tr_ev.get("original_chars") == raw_len
        and trace_bytes < 12_000
    )
    return FaultScenarioResult(
        scenario_id="02_huge_output_200kb",
        title="200KB+ 大输出（上下文头尾截断 + Trace 防膨胀）",
        passed=passed,
        stop_reason=summary.stop_reason.value,
        trace_path=str(trace_file),
        metrics={
            "raw_chars": raw_len,
            "context_chars_after": ct_ev["final_chars"],
            "trace_file_bytes": trace_bytes,
            "tail_preserved": tail_marker in step2_tool_content,
        },
        summary=(
            f"原长 {raw_len:,} 字符 -> 上下文 {ct_ev['final_chars']:,} 字符（保住尾部断言），"
            f"Trace 文件仅 {trace_bytes:,} 字节"
        ),
    )


async def scenario_3_conflicting_memory(output_dir: Path) -> FaultScenarioResult:
    """场景 3：跨主题高相似但正反冲突的 Memory，对比 annotate 打标与 suppress 屏蔽策略。"""
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        repo = base / "task_rate_window"
        repo.mkdir()
        (repo / "limiter.py").write_text("WINDOW_SECONDS = 60\n", encoding="utf-8")

        mem_file = base / "conflict_memory.jsonl"
        store = FailureMemoryStore(mem_file)
        # 两条高相似但分别记在不同 topic 下、结论相反的经验（模拟真实跨项目脏记忆）
        store.append(
            FailureLesson(
                id="M_SEC",
                topic="rate_limiter",
                lesson="限流器时间窗口必须统一按秒（seconds）计算。",
                tags=["limiter", "window", "unit"],
                repo_scope="task_rate_window",
                polarity="use_seconds",
            )
        )
        store.append(
            FailureLesson(
                id="M_MS",
                topic="rate_window",  # 故意使用不同 topic 名，测试跨主题冲突捕获
                lesson="限流器时间窗口不要使用秒，历史网关均按毫秒（milliseconds）计算。",
                tags=["limiter", "window", "unit"],
                repo_scope="legacy_gateway",
                polarity="use_milliseconds",
            )
        )
        store.append(
            FailureLesson(
                id="M_CLEAN",
                topic="boundary_check",
                lesson="排查 limiter 边界时优先检查闭区间 <= 与开区间 < 的差异。",
                tags=["limiter", "boundary"],
                repo_scope="task_rate_window",
            )
        )

        with SandboxWorkspace(repo) as sb:
            # 1) 对照组 A：annotate 模式（检测到跨主题冲突并打警告标）
            mgr_annotate = LightweightMemoryManager(
                memory_file=mem_file,
                top_k=3,
                conflict_policy=ConflictPolicy.ANNOTATE,
            )
            bundle_annotate = mgr_annotate.load_for_task(
                repo_root=sb.root,
                task="修复 limiter.py 限流器时间窗口边界 Bug",
                repo_label=repo.name,
            )

            # 2) 对照组 B：suppress 模式（直接屏蔽互相矛盾的高相似条目，只放行干净经验）
            mgr_suppress = LightweightMemoryManager(
                memory_file=mem_file,
                top_k=3,
                conflict_policy=ConflictPolicy.SUPPRESS,
            )
            bundle_suppress = mgr_suppress.load_for_task(
                repo_root=sb.root,
                task="修复 limiter.py 限流器时间窗口边界 Bug",
                repo_label=repo.name,
            )

            cfg = AgentConfig(trace_dir=output_dir, max_steps=4)
            llm = _ScriptedLLM([LLMResponse(content="仅参考无冲突经验并核对当前源码。", usage=_usage())])
            loop = AgentLoop(
                config=cfg,
                llm=llm,
                registry=create_builtin_registry(sb),
                permission_policy=AutoApprovePolicy(),
                memory_bundle=bundle_suppress,
            )
            summary = await loop.run(
                "修复 limiter.py 限流器时间窗口边界 Bug",
                run_id="fault-03-conflicting-memory",
            )

    injected_user_prompt = llm.seen_messages[0][1]["content"]
    events = read_trace(summary.trace_path or "")
    mem_ev = next(e.payload for e in events if e.event_type == "memory_loaded")

    passed = (
        len(bundle_annotate.conflict_groups) == 1
        and set(bundle_annotate.conflict_groups[0]) == {"M_SEC", "M_MS"}
        and set(bundle_suppress.suppressed_conflict_ids) == {"M_SEC", "M_MS"}
        and [c.lesson.id for c in bundle_suppress.selected_lessons] == ["M_CLEAN"]
        and "M_MS" not in injected_user_prompt
        and "M_CLEAN" in injected_user_prompt
        and set(mem_ev.get("suppressed_conflict_ids", [])) == {"M_SEC", "M_MS"}
    )
    return FaultScenarioResult(
        scenario_id="03_conflicting_memory",
        title="冲突 Memory（跨主题高相似冲突检出 + suppress 屏蔽防投毒）",
        passed=passed,
        stop_reason=summary.stop_reason.value,
        trace_path=summary.trace_path or "",
        metrics={
            "conflict_groups": bundle_suppress.conflict_groups,
            "annotate_selected": [c.lesson.id for c in bundle_annotate.selected_lessons],
            "suppress_selected": [c.lesson.id for c in bundle_suppress.selected_lessons],
            "suppressed_ids": bundle_suppress.suppressed_conflict_ids,
        },
        summary=(
            f"跨主题检出冲突 {bundle_suppress.conflict_groups}；"
            f"suppress 拦截 {bundle_suppress.suppressed_conflict_ids}，仅放行干净经验 "
            f"{[c.lesson.id for c in bundle_suppress.selected_lessons]}"
        ),
    )


async def scenario_4_thirty_tools(output_dir: Path) -> FaultScenarioResult:
    """场景 4：用 30 个工具验证按需裁剪，并量化节省的 Schema 字符。"""
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td) / "many_tools_repo"
        repo.mkdir()
        (repo / "limiter.py").write_text("x = 1\n", encoding="utf-8")

        with SandboxWorkspace(repo) as sb:
            registry = create_builtin_registry(sb)
            plan_state = PlanState()

            async def _noop_handler(_: _DummyToolArgs) -> ToolOutput:
                return ToolOutput(ok=True, content="ok")

            # 注册相关扩展，再用无关工具补足 30 个名额，为 update_plan 预留一个。
            registry.register(
                ToolSpec(
                    name="rate_limit_inspector",
                    description="检查 limiter 限流器时间窗口配置与计数器指标（高相关工具）",
                    args_model=_DummyToolArgs,
                    permission_level=PermissionLevel.READ_ONLY,
                    handler=_noop_handler,
                )
            )
            noisy_domains = [
                ("k8s_list_pods", "列出 Kubernetes 集群里的 Pod 状态与命名空间"),
                ("k8s_restart_deploy", "滚动重启 Kubernetes Deployment 工作负载"),
                ("jira_create_issue", "在 Jira 项目看板创建缺陷或需求单"),
                ("jira_search_sprint", "查询当前 Jira Sprint 燃尽图进度"),
                ("slack_post_message", "向指定 Slack 频道发送群通知消息"),
                ("slack_list_channels", "获取工作区全部公开 Slack 频道列表"),
                ("email_send_digest", "通过 SMTP 发送每日运维汇总邮件"),
                ("billing_export_csv", "导出云账单月度成本明细 CSV 报表"),
                ("crm_lookup_account", "查询企业客户 CRM 联系人与合同到期日"),
                ("git_create_release", "在远端仓库打 Tag 并发布 Release 说明"),
                ("docker_prune_images", "清理本地悬空 Docker 镜像释放磁盘空间"),
                ("redis_flush_staging", "清空预发环境 Redis 缓存键"),
                ("sql_explain_plan", "分析 PostgreSQL 慢查询执行计划"),
                ("s3_presign_url", "为对象存储桶文件生成临时下载签名链接"),
                ("cdn_purge_cache", "刷新全球 CDN 边缘节点静态资源缓存"),
                ("dns_query_records", "查询域名 A/CNAME/TXT 解析记录"),
                ("cert_check_expiry", "检查 HTTPS TLS 证书剩余有效天数"),
                ("grafana_export_png", "导出 Grafana 监控面板折线图快照"),
                ("pagerduty_ack_alert", "确认 PagerDuty 值班告警事件"),
                ("figma_fetch_tokens", "拉取设计稿 Figma 颜色与字体规范"),
                ("notion_append_doc", "向 Notion 知识库页面追加会议纪要"),
                ("calendar_book_room", "预约公司会议室并发送日程邀请"),
                ("ci_trigger_nightly", "手动触发夜间全量构建流水线"),
                ("translate_i18n_json", "批量翻译前端国际化文案资源文件"),
            ]
            for name, desc in noisy_domains[:29 - len(registry.to_openai_tools())]:
                registry.register(
                    ToolSpec(
                        name=name,
                        description=desc,
                        args_model=_DummyToolArgs,
                        permission_level=PermissionLevel.READ_ONLY,
                        handler=_noop_handler,
                    )
                )

            cfg = AgentConfig(trace_dir=output_dir, max_steps=4, max_tools_per_turn=10)
            llm = _ScriptedLLM([LLMResponse(content="已按裁剪后的工具集完成排查。", usage=_usage())])
            loop = AgentLoop(
                config=cfg,
                llm=llm,
                registry=registry,
                permission_policy=AutoApprovePolicy(),
                plan_state=plan_state,
            )
            summary = await loop.run(
                "定位并修复 limiter.py 限流器时间窗口 Bug",
                run_id="fault-04-many-tools-30",
            )

    events = read_trace(summary.trace_path or "")
    tf_ev = next(e.payload for e in events if e.event_type == "tools_filtered")
    sent_names = [t["function"]["name"] for t in llm.seen_tools[0]]
    saved_pct = (
        tf_ev["schema_chars_saved"] / tf_ev["schema_chars_before"] * 100.0
        if tf_ev["schema_chars_before"] > 0
        else 0.0
    )
    passed = (
        tf_ev["total_tools"] == 30
        and tf_ev["selected_tools"] == 10
        and len(sent_names) == 10
        and {"list_files", "read_file", "grep", "edit_file", "run_pytest", "update_plan", "rate_limit_inspector"}.issubset(
            set(sent_names)
        )
        and saved_pct > 50.0
    )
    return FaultScenarioResult(
        scenario_id="04_many_tools_30",
        title="一次挂 30 个工具（核心常驻 + 相关性 Top-K 菜单裁剪）",
        passed=passed,
        stop_reason=summary.stop_reason.value,
        trace_path=summary.trace_path or "",
        metrics={
            "total_tools": tf_ev["total_tools"],
            "selected_tools": tf_ev["selected_tools"],
            "schema_chars_before": tf_ev["schema_chars_before"],
            "schema_chars_after": tf_ev["schema_chars_after"],
            "schema_saved_pct": round(saved_pct, 1),
            "kept_relevant_ext": "rate_limit_inspector" in sent_names,
        },
        summary=(
            f"工具菜单 {tf_ev['total_tools']} -> {tf_ev['selected_tools']} 个，"
            f"每轮省下 {tf_ev['schema_chars_saved']:,} Schema 字符（-{saved_pct:.1f}%），"
            "且精准保留核心工具 + rate_limit_inspector"
        ),
    )


async def scenario_5_repeated_file_read(output_dir: Path) -> FaultScenarioResult:
    """场景 5：穿插 run_pytest 试图绕过旧滑窗的“反复重读同一未改文件”，验证先提醒后熔断。"""
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td) / "repeat_read_repo"
        (repo / "src").mkdir(parents=True)
        (repo / "tests").mkdir(parents=True)
        (repo / "src" / "app.py").write_text("def val():\n    return 0\n", encoding="utf-8", newline="\n")
        (repo / "tests" / "test_app.py").write_text(
            "from src.app import val\ndef test_val():\n    assert val() == 1\n",
            encoding="utf-8",
            newline="\n",
        )

        with SandboxWorkspace(repo) as sb:
            cfg = AgentConfig(trace_dir=output_dir, max_steps=12, max_redundant_reads=3)
            # 模型交替执行 read_file("src/app.py") 和 run_pytest，始终不改代码，企图打断纯只读滑窗
            llm = _ScriptedLLM(
                [
                    LLMResponse(
                        tool_calls=[ToolCall(id="r1", name="read_file", arguments_raw='{"path":"src/app.py"}')],
                        usage=_usage(),
                    ),
                    LLMResponse(
                        tool_calls=[ToolCall(id="p1", name="run_pytest", arguments_raw="{}")],
                        usage=_usage(),
                    ),
                    LLMResponse(
                        tool_calls=[ToolCall(id="r2", name="read_file", arguments_raw='{"path":"src/app.py"}')],
                        usage=_usage(),
                    ),
                    LLMResponse(
                        tool_calls=[ToolCall(id="p2", name="run_pytest", arguments_raw="{}")],
                        usage=_usage(),
                    ),
                    LLMResponse(
                        tool_calls=[ToolCall(id="r3", name="read_file", arguments_raw='{"path":"src/app.py"}')],
                        usage=_usage(),
                    ),
                ]
            )
            loop = AgentLoop(
                config=cfg,
                llm=llm,
                registry=create_builtin_registry(sb),
                permission_policy=AutoApprovePolicy(),
            )
            summary = await loop.run("修复 src/app.py", run_id="fault-05-repeated-file-read")

    events = read_trace(summary.trace_path or "")
    redundant_events = [e.payload for e in events if e.event_type == "redundant_read_detected"]
    step4_prev_tool_msg = llm.seen_messages[3][-1]["content"]

    passed = (
        summary.stop_reason == StopReason.LOOP_DETECTED
        and summary.budget.steps_used == 5
        and len(redundant_events) == 2  # 第 2 次重读提醒 + 第 3 次重读触发熔断
        and "自上次读取后未被修改" in step4_prev_tool_msg
    )
    return FaultScenarioResult(
        scenario_id="05_repeated_file_read",
        title="反复读同一文件（穿插 run_pytest 绕过滑窗 → 提醒 + 熔断）",
        passed=passed,
        stop_reason=summary.stop_reason.value,
        trace_path=summary.trace_path or "",
        metrics={
            "steps_used": summary.budget.steps_used,
            "redundant_read_events": len(redundant_events),
            "reminder_injected_on_second_read": "自上次读取后未被修改" in step4_prev_tool_msg,
        },
        summary=(
            f"穿插 run_pytest 仍被捕获：第 3 步先发防重读提醒，"
            f"第 {summary.budget.steps_used} 步果断 {summary.stop_reason.value} 熔断"
        ),
    )


async def run_all_fault_scenarios(output_dir: str | Path) -> list[FaultScenarioResult]:
    """顺序执行全部 5 类故障注入场景并落盘 Trace 与汇总 JSON（每次重跑自动清理同名旧 Trace 保幂等）。"""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    for stale in out.glob("fault-*.jsonl"):
        stale.unlink(missing_ok=True)
    runners = [
        scenario_1_tool_timeout,
        scenario_2_huge_output_200kb,
        scenario_3_conflicting_memory,
        scenario_4_thirty_tools,
        scenario_5_repeated_file_read,
    ]
    results: list[FaultScenarioResult] = []
    for fn in runners:
        results.append(await fn(out))

    summary_payload = [
        {
            "scenario_id": r.scenario_id,
            "title": r.title,
            "passed": r.passed,
            "stop_reason": r.stop_reason,
            "trace_path": r.trace_path,
            "metrics": r.metrics,
            "summary": r.summary,
        }
        for r in results
    ]
    (out / "fault_summary.json").write_text(
        json.dumps(summary_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run all 5 deterministic fault injection scenarios")
    parser.add_argument(
        "--output-dir",
        default="runs/fault_injection",
        help="Directory to store JSONL traces and fault_summary.json",
    )
    args = parser.parse_args(argv)

    results = asyncio.run(run_all_fault_scenarios(args.output_dir))
    print("\n=== v2 模块 2：5 类故障注入演练汇总 ===")
    all_ok = True
    for r in results:
        status = "PASS" if r.passed else "FAIL"
        if not r.passed:
            all_ok = False
        print(f"  [{status}] {r.scenario_id} | {r.title}")
        print(f"         -> {r.summary}")
        print(f"         -> Trace: {r.trace_path}")
    print(f"\n总计: {sum(1 for r in results if r.passed)}/{len(results)} 通过")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
