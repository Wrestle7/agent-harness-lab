"""原生异步 Agent Loop（有限状态机主循环 + 四道熔断 + JSONL Trace）。

完整单步流转：
  检查预算 -> 调 LLM -> 记账与落盘 Trace -> 无工具调用则完成
  -> 有工具调用则先记录 assistant 消息 -> 查连续重复指纹 -> 查费用越线
  -> 顺序执行工具并按 tool_call_id 回填 role="tool" -> 查连续参数校验失败上限
"""

from __future__ import annotations

import asyncio
import json
import posixpath
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from agent_harness.config import AgentConfig
from agent_harness.context import ContextManager, ContextPolicy
from agent_harness.loop.errors import (
    RetryPolicy,
    call_llm_with_retry,
    classify_llm_exception,
)
from agent_harness.loop.llm import LLMClient
from agent_harness.loop.verifier import CompletionVerifier
from agent_harness.memory import MemoryBundle
from agent_harness.plan import PlanState, create_plan_tool
from agent_harness.schemas import BudgetState, Role, RunSummary, StopReason, ToolCall
from agent_harness.tools.permissions import PermissionPolicy
from agent_harness.tools.registry import ToolRegistry
from agent_harness.trace import JsonlTraceWriter, TraceEventCallback


DEFAULT_SYSTEM_PROMPT = (
    "你是一个严谨的 Coding Agent，运行在隔离沙盒目录中负责定位并修复代码 Bug。\n"
    "工作要求：\n"
    "1. 先使用 list_files / grep / read_file 探索代码与测试，再使用 edit_file 做最小精确修改。\n"
    "2. 严禁修改、删除或伪造任何测试文件（tests/**、test_*.py、conftest.py 等）。\n"
    "3. 修改完成后，使用 run_pytest 验证修复效果。\n"
    "4. 若工具返回参数错误或路径错误，请根据报错提示修正参数后重试。\n"
    "5. 确认 pytest 全部通过（或无法继续推进）时，停止调用工具并给出简洁中文总结。"
)


def _normalize_rel_path(raw_path: str) -> str:
    """将工具参数中的相对路径归一化为统一 POSIX 形式，便于对比是否重复读取同一未改文件。"""
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned:
        return ""
    norm = posixpath.normpath(cleaned)
    return norm[2:] if norm.startswith("./") else norm


def _resolve_outer_tool_timeout(call: ToolCall, default_timeout_sec: float) -> float:
    """为 ToolRegistry 兜底超时计算外层时限：对 run_pytest 预留 5s 余量，让其内部进程树强杀先触发。"""
    if call.name != "run_pytest":
        return default_timeout_sec
    extra = default_timeout_sec
    try:
        parsed = json.loads(call.arguments_raw)
        if isinstance(parsed, dict) and isinstance(parsed.get("timeout_sec"), (int, float)):
            extra = max(extra, float(parsed["timeout_sec"]))
    except json.JSONDecodeError:
        pass
    return extra + 5.0


def _canonicalize_call(call: ToolCall) -> str:
    """将单次工具调用归一化为指纹串，忽略 JSON 字段顺序差异，用于识别鬼打墙。"""
    try:
        parsed = json.loads(call.arguments_raw)
        normalized = json.dumps(parsed, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    except json.JSONDecodeError:
        normalized = call.arguments_raw.strip()
    return f"{call.name}:{normalized}"


def _turn_signature(calls: list[ToolCall]) -> tuple[str, ...]:
    """将一轮内全部工具调用拼为稳定元组指纹。"""
    return tuple(_canonicalize_call(c) for c in calls)


ReadRange = tuple[int, int]
ReadTarget = tuple[str, ReadRange | None]


def _read_file_target(args: dict[str, Any]) -> tuple[str, ReadRange] | None:
    path = args.get("path")
    if not isinstance(path, str) or not (path := _normalize_rel_path(path)):
        return None
    try:
        start = int(args.get("start_line", 1))
        end = args.get("end_line")
        end = min(int(end), start + 199) if end is not None else start + 199
    except (TypeError, ValueError, OverflowError):
        return None
    return (path, (start, end)) if 1 <= start <= end else None


def _overlaps_read(current: ReadRange, previous: ReadRange) -> bool:
    start, end = current
    intersection = min(end, previous[1]) - max(start, previous[0]) + 1
    return intersection * 2 >= end - start + 1


def _extract_coarse_read_targets(calls: list[ToolCall]) -> list[ReadTarget] | None:
    """记录无写入调用的目标，并保留 read_file 的行区间。"""
    targets: list[ReadTarget] = []
    for call in calls:
        if call.name not in {"read_file", "grep", "list_files", "update_plan"}:
            return None
        if call.name == "update_plan":
            targets.append(("update_plan:board", None))
            continue
        if call.name != "read_file":
            targets.append((_canonicalize_call(call), None))
            continue
        try:
            parsed = json.loads(call.arguments_raw)
        except json.JSONDecodeError:
            continue
        target = _read_file_target(parsed) if isinstance(parsed, dict) else None
        if target is not None:
            path, line_range = target
            targets.append((f"read_file:{path}", line_range))
    return targets


def _detect_loop_pattern(
    turn_history: list[tuple[str, ...]],
    coarse_read_history: list[list[ReadTarget] | None],
    *,
    repeat_threshold: int,
) -> str | None:
    """检测三类鬼打墙：
    1. 1 步连续重复（A-A-A，达到 repeat_threshold）；
    2. 2-3 步周期振荡（A-B-A-B-A-B 或 A-B-C-A-B-C）；
    3. 滑动窗口内无写入进展的反复重读/改计划（哪怕每次换参数或文案）。
    （注：连续纯改计划空转单独按“成功执行次数”统计，避免误伤 update_plan 参数校验自愈。）
    """
    n = len(turn_history)
    # 1. 1 步连续完全相同（A-A-A）
    if n >= repeat_threshold and len(set(turn_history[-repeat_threshold:])) == 1:
        return (
            f"检测到连续 {repeat_threshold} 轮重复执行相同工具调用"
            f"（{', '.join(turn_history[-1])}），触发鬼打墙熔断。"
        )

    # 2. 2 步周期（连续 3 个周期 = 6 轮）或 3 步周期（连续 2 个周期 = 6 轮）
    for period, min_cycles in ((2, 3), (3, 2)):
        needed = period * min_cycles
        if n >= needed:
            tail = turn_history[-needed:]
            cycle = tail[-period:]
            if len(set(cycle)) > 1 and all(
                tail[i * period : (i + 1) * period] == cycle for i in range(min_cycles)
            ):
                return (
                    f"检测到 {period} 步周期性振荡调用（连续 {min_cycles} 个周期原地循环），"
                    "触发鬼打墙熔断。"
                )

    # 3. 滑动窗口（最近 6 轮）零写入进展且反复只读/改计划达阈值
    window = 6
    if n >= window:
        recent_reads = coarse_read_history[-window:]
        if all(item is not None for item in recent_reads):
            seen: dict[str, list[ReadRange | None]] = {}
            worst_target, worst_cnt = "", 0
            for targets in recent_reads:
                for target, line_range in targets or ():
                    previous = seen.setdefault(target, [])
                    count = 1 + (
                        len(previous) if line_range is None else sum(
                            _overlaps_read(line_range, earlier) for earlier in previous if earlier is not None
                        )
                    )
                    if count > worst_cnt:
                        worst_target, worst_cnt = target, count
                    previous.append(line_range)
            if worst_cnt >= repeat_threshold:
                return (
                    f"检测到最近 {window} 轮无代码修改且反复执行非进展操作 `{worst_target}` "
                    f"达 {worst_cnt} 次（疑似上下文抖动或计划空转），触发无进展熔断。"
                )

    return None


class AgentLoop:
    """可控、可观测的异步 Coding Agent 主循环。"""

    def __init__(
        self,
        *,
        config: AgentConfig,
        llm: LLMClient,
        registry: ToolRegistry,
        permission_policy: PermissionPolicy,
        verifier: CompletionVerifier | None = None,
        retry_policy: RetryPolicy | None = None,
        context_manager: ContextManager | None = None,
        plan_state: PlanState | None = None,
        memory_bundle: MemoryBundle | None = None,
        on_event: TraceEventCallback | None = None,
        max_verifier_rejections: int = 3,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
    ) -> None:
        self.config = config
        self.llm = llm
        self.registry = registry
        self.permission_policy = permission_policy
        self.verifier = verifier
        self.retry_policy = retry_policy or RetryPolicy()
        self.context_manager = context_manager or ContextManager(
            ContextPolicy(
                max_tool_output_chars=config.max_tool_output_chars,
                enable_observation_masking=config.enable_observation_masking,
                keep_recent_tool_messages=config.keep_recent_tool_messages,
                protect_unique_read_files=config.protect_unique_read_files,
            )
        )
        self.plan_state = plan_state
        if self.plan_state is not None and self.registry.get("update_plan") is None:
            self.registry.register(create_plan_tool(self.plan_state))
        self.memory_bundle = memory_bundle
        self.on_event = on_event
        self.max_verifier_rejections = max_verifier_rejections
        self.system_prompt = system_prompt

    async def run(self, task: str, *, run_id: str | None = None) -> RunSummary:
        """执行单次任务直到进入显式终态 StopReason，并完整落盘 JSONL Trace（支持外部取消落盘）。"""
        effective_run_id = run_id or (
            f"run-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{uuid4().hex[:6]}"
        )
        trace = JsonlTraceWriter(
            self.config.trace_dir,
            effective_run_id,
            on_event=self.on_event,
        )
        budget = BudgetState()
        try:
            return await self._run_impl(
                task=task,
                effective_run_id=effective_run_id,
                trace=trace,
                budget=budget,
            )
        except asyncio.CancelledError:
            trace.write_event(
                step=budget.steps_used,
                event_type="run_cancelled",
                payload={"reason": "cancelled", "budget": budget.model_dump()},
            )
            raise

    async def _run_impl(
        self,
        *,
        task: str,
        effective_run_id: str,
        trace: JsonlTraceWriter,
        budget: BudgetState,
    ) -> RunSummary:
        openai_tools, tool_filter_stats = self.registry.select_openai_tools(
            task,
            max_tools=self.config.max_tools_per_turn,
        )

        effective_system_prompt = self.system_prompt
        if (
            effective_system_prompt == DEFAULT_SYSTEM_PROMPT
            and self.registry.get("update_plan") is not None
        ):
            effective_system_prompt = (
                f"{effective_system_prompt}\n"
                "6. 面对多文件或多步骤复杂任务，可先调用 update_plan 拆分步骤，"
                "执行中发现新线索时附 replan_reason 动态重规划；简单 1-2 步修改无需强行建计划。"
            )

        initial_user_content = task
        if self.memory_bundle is not None and self.memory_bundle.has_content:
            initial_user_content = f"{task}\n\n{self.memory_bundle.rendered_prompt}"

        messages: list[dict[str, Any]] = [
            {"role": Role.SYSTEM.value, "content": effective_system_prompt},
            {"role": Role.USER.value, "content": initial_user_content},
        ]

        trace.write_event(
            step=0,
            event_type="run_started",
            payload={
                "provider": self.config.provider.value,
                "model": self.config.model,
                "task": task,
                "max_steps": self.config.max_steps,
                "max_cost_usd": self.config.max_cost_usd,
                "max_validation_retries": self.config.max_validation_retries,
                "loop_repeat_threshold": self.config.loop_repeat_threshold,
                "max_tool_output_chars": self.context_manager.policy.max_tool_output_chars,
                "enable_observation_masking": self.context_manager.policy.enable_observation_masking,
                "keep_recent_tool_messages": self.context_manager.policy.keep_recent_tool_messages,
                "plan_enabled": self.registry.get("update_plan") is not None,
                "memory_enabled": self.memory_bundle is not None,
                "sandbox_mode": self.config.sandbox_mode.value,
            },
        )
        if tool_filter_stats["filtered_out"] > 0:
            trace.write_event(
                step=0,
                event_type="tools_filtered",
                payload=tool_filter_stats,
            )
        if self.memory_bundle is not None:
            trace.write_event(
                step=0,
                event_type="memory_loaded",
                payload={
                    "rules_source": self.memory_bundle.project_rules.source_file,
                    "rules_chars": self.memory_bundle.project_rules.final_chars,
                    "rules_truncated": self.memory_bundle.project_rules.truncated,
                    "lessons_scanned": self.memory_bundle.total_lessons_scanned,
                    "lesson_ids": [c.lesson.id for c in self.memory_bundle.selected_lessons],
                    "conflict_groups": self.memory_bundle.conflict_groups,
                    "suppressed_conflict_ids": self.memory_bundle.suppressed_conflict_ids,
                    "skipped_corrupt_lines": self.memory_bundle.skipped_corrupt_lines,
                    "skipped_inactive": self.memory_bundle.skipped_inactive,
                    "total_chars": self.memory_bundle.total_chars,
                },
            )
            for warn in self.memory_bundle.warnings:
                trace.write_event(
                    step=0,
                    event_type="memory_warning",
                    payload={"warning": warn},
                )

        stop_reason = StopReason.MAX_STEPS
        final_answer = ""
        turn_history: list[tuple[str, ...]] = []
        coarse_read_history: list[list[ReadTarget] | None] = []
        consecutive_plan_only_turns = 0
        read_ranges_since_edit: dict[str, list[tuple[int, int]]] = {}
        redundant_read_hits_since_edit: dict[str, int] = {}
        verifier_rejections = 0

        for step in range(1, self.config.max_steps + 1):
            # 1. 调用模型前先检查费用熔断
            if budget.total_cost_usd >= self.config.max_cost_usd:
                stop_reason = StopReason.MAX_COST
                final_answer = (
                    f"已达到费用上限（${budget.total_cost_usd:.4f} >= "
                    f"${self.config.max_cost_usd:.4f}），触发熔断停止。"
                )
                trace.write_event(
                    step=step,
                    event_type="guardrail_triggered",
                    payload={"reason": StopReason.MAX_COST.value, "total_cost_usd": budget.total_cost_usd},
                )
                break

            budget.steps_used = step
            live_board = (
                self.plan_state.render_board()
                if self.plan_state is not None and self.plan_state.has_plan
                else None
            )
            prepared = self.context_manager.prepare_messages_for_llm(
                messages,
                live_plan_board=live_board,
            )
            if prepared.masked_count > 0:
                trace.write_event(
                    step=step,
                    event_type="context_masked",
                    payload={
                        "masked_count": prepared.masked_count,
                        "chars_before": prepared.chars_before,
                        "chars_after": prepared.chars_after,
                        "chars_saved": prepared.chars_saved,
                    },
                )
            trace.write_event(
                step=step,
                event_type="llm_request",
                payload={
                    "message_count": len(prepared.messages),
                    "tool_count": len(openai_tools),
                    "context_chars": prepared.chars_after,
                },
            )

            # 2. 调用大模型（临时网络/429/5xx 自动指数退避重试；400/401 零重试立刻停止）
            try:
                response = await call_llm_with_retry(
                    self.llm,
                    prepared.messages,
                    openai_tools,
                    retry_policy=self.retry_policy,
                    trace=trace,
                    step=step,
                )
            except Exception as exc:  # noqa: BLE001
                category = classify_llm_exception(exc)
                stop_reason = StopReason.ERROR
                final_answer = f"LLM 调用异常中止（{category.value}）: {type(exc).__name__}: {exc}"
                trace.write_event(
                    step=step,
                    event_type="llm_error",
                    payload={
                        "category": category.value,
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    },
                )
                break

            budget.record_usage(response.usage)
            trace.write_event(
                step=step,
                event_type="llm_response",
                payload={
                    "content_preview": response.content[:300],
                    "tool_call_count": len(response.tool_calls),
                    "tool_names": [tc.name for tc in response.tool_calls],
                    "usage": response.usage.model_dump(),
                    "total_cost_usd": budget.total_cost_usd,
                    "finish_reason": response.finish_reason,
                },
            )

            # 3. 模型不再调用工具 -> 若配置了客观验证器，必须通过 pytest 且测试未被篡改才算完成
            if not response.tool_calls:
                messages.append({"role": Role.ASSISTANT.value, "content": response.content})
                if self.verifier is None:
                    final_answer = response.content
                    stop_reason = StopReason.COMPLETED
                    break

                ver = await self.verifier.verify()
                trace.write_event(
                    step=step,
                    event_type="verifier_check",
                    payload={
                        "passed": ver.passed,
                        "reason": ver.reason,
                        "tampered_files": ver.tampered_files,
                        "exit_code": ver.exit_code,
                        "output_preview": ver.output[:500],
                    },
                )
                if ver.passed:
                    final_answer = response.content
                    stop_reason = StopReason.COMPLETED
                    break

                if ver.reason == "test_tampered":
                    stop_reason = StopReason.VERIFIER_FAILED
                    final_answer = ver.output
                    trace.write_event(
                        step=step,
                        event_type="guardrail_triggered",
                        payload={
                            "reason": "test_tampered",
                            "tampered_files": ver.tampered_files,
                        },
                    )
                    break

                verifier_rejections += 1
                if verifier_rejections >= self.max_verifier_rejections:
                    stop_reason = StopReason.VERIFIER_FAILED
                    final_answer = (
                        f"连续 {verifier_rejections} 次交卷均未通过 pytest 客观验收，触发终止。\n"
                        f"{ver.output}"
                    )
                    trace.write_event(
                        step=step,
                        event_type="guardrail_triggered",
                        payload={
                            "reason": "verifier_rejected_exhausted",
                            "verifier_rejections": verifier_rejections,
                        },
                    )
                    break

                # 将真实 pytest 失败输出经头尾截断后打回给模型继续修复（防 200KB 日志撑爆上下文）
                ver_trunc = self.context_manager.format_tool_output(ver.output)
                if ver_trunc.truncated:
                    trace.write_event(
                        step=step,
                        event_type="context_truncated",
                        payload={
                            "tool_call_id": "verifier",
                            "name": "verifier_pytest",
                            "original_chars": ver_trunc.original_chars,
                            "final_chars": ver_trunc.final_chars,
                            "omitted_chars": ver_trunc.omitted_chars,
                        },
                    )
                messages.append(
                    {
                        "role": Role.USER.value,
                        "content": (
                            "【系统客观验收未通过】禁止提前结束任务。独立运行 pytest 结果如下：\n"
                            f"{ver_trunc.text}\n\n"
                            "请继续定位并修复业务源码（禁止修改测试文件），待 pytest 全部通过后再总结。"
                        ),
                    }
                )
                continue

            # 4. 严格按 OpenAI 协议先写入带 tool_calls 的 assistant 消息
            messages.append(
                {
                    "role": Role.ASSISTANT.value,
                    "content": response.content or None,
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": tc.arguments_raw,
                            },
                        }
                        for tc in response.tool_calls
                    ],
                }
            )

            # 5. 重复与周期振荡检测（覆盖 A-A-A、A-B-A-B、A-B-C-A-B-C 及无写入反复重读同一文件）
            current_sig = _turn_signature(response.tool_calls)
            turn_history.append(current_sig)
            coarse_read_history.append(_extract_coarse_read_targets(response.tool_calls))

            loop_alert = _detect_loop_pattern(
                turn_history,
                coarse_read_history,
                repeat_threshold=self.config.loop_repeat_threshold,
            )
            if loop_alert is not None:
                stop_reason = StopReason.LOOP_DETECTED
                final_answer = loop_alert
                trace.write_event(
                    step=step,
                    event_type="guardrail_triggered",
                    payload={
                        "reason": StopReason.LOOP_DETECTED.value,
                        "detail": loop_alert,
                        "signature": list(current_sig),
                    },
                )
                break

            # 6. 调用 LLM 后若已越过费用红线，立刻停止，不再执行后续工具
            if budget.total_cost_usd >= self.config.max_cost_usd:
                stop_reason = StopReason.MAX_COST
                final_answer = (
                    f"本轮调用后累计费用（${budget.total_cost_usd:.4f}）已达上限 "
                    f"${self.config.max_cost_usd:.4f}，触发熔断停止。"
                )
                trace.write_event(
                    step=step,
                    event_type="guardrail_triggered",
                    payload={"reason": StopReason.MAX_COST.value, "total_cost_usd": budget.total_cost_usd},
                )
                break

            # 7. 顺序执行本轮全部工具调用，逐条按 tool_call_id 回填 role="tool"
            turn_had_validation_error = False
            validation_exhausted = False
            redundant_read_tripped = False
            turn_all_plan_ok = bool(response.tool_calls) and all(
                tc.name == "update_plan" for tc in response.tool_calls
            )
            for tc in response.tool_calls:
                trace.write_event(
                    step=step,
                    event_type="tool_call",
                    payload=tc.model_dump(),
                )
                result = await self.registry.execute(
                    tc,
                    permission_policy=self.permission_policy,
                    trace=trace,
                    step=step,
                    timeout_sec=_resolve_outer_tool_timeout(tc, self.config.tool_timeout_sec),
                    max_trace_content_chars=self.config.max_trace_tool_content_chars,
                )
                if not result.ok:
                    turn_all_plan_ok = False
                if (
                    tc.name == "update_plan"
                    and result.ok
                    and self.plan_state is not None
                    and self.plan_state.history
                ):
                    latest_plan = self.plan_state.history[-1]
                    trace.write_event(
                        step=step,
                        event_type="plan_replanned" if latest_plan.is_replan else "plan_updated",
                        payload={
                            "version": latest_plan.version,
                            "is_replan": latest_plan.is_replan,
                            "replan_reason": latest_plan.replan_reason,
                            "total_items": latest_plan.total_items,
                            "completed_items": latest_plan.completed_items,
                            "in_progress_id": latest_plan.in_progress_id,
                            "items": [item.model_dump() for item in self.plan_state.items],
                        },
                    )

                trunc = self.context_manager.format_tool_output(result.content)
                if trunc.truncated:
                    trace.write_event(
                        step=step,
                        event_type="context_truncated",
                        payload={
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "original_chars": trunc.original_chars,
                            "final_chars": trunc.final_chars,
                            "omitted_chars": trunc.omitted_chars,
                        },
                    )
                tool_msg_content = trunc.text

                # 追踪“未修改文件的重叠重复读取”：
                # - 连续分页读大文件（如 1-200 -> 201-400 -> 401-600）区间不重叠，零误杀；
                # - 哪怕中间穿插 run_pytest/update_plan，只要反复重读同一未改文件的重叠行区间，先提醒再熔断。
                if tc.name == "edit_file" and result.ok:
                    try:
                        edited_args = json.loads(tc.arguments_raw)
                        edited_path = _normalize_rel_path(str(edited_args.get("path", "")))
                    except (json.JSONDecodeError, TypeError):
                        edited_path = ""
                    if edited_path:
                        read_ranges_since_edit.pop(edited_path, None)
                        redundant_read_hits_since_edit.pop(edited_path, None)
                elif tc.name == "read_file" and result.ok:
                    target = _read_file_target(json.loads(tc.arguments_raw))
                    if target is not None:
                        read_path, (r_start, r_end) = target
                        prev_ranges = read_ranges_since_edit.setdefault(read_path, [])
                        overlaps = any(_overlaps_read((r_start, r_end), earlier) for earlier in prev_ranges)
                        prev_ranges.append((r_start, r_end))
                        if overlaps:
                            hit_cnt = redundant_read_hits_since_edit.get(read_path, 0) + 1
                            redundant_read_hits_since_edit[read_path] = hit_cnt
                            total_reads = hit_cnt + 1
                            trace.write_event(
                                step=step,
                                event_type="redundant_read_detected",
                                payload={
                                    "path": read_path,
                                    "start_line": r_start,
                                    "end_line": r_end,
                                    "chunk_read_count": total_reads,
                                    "overlap_hits": hit_cnt,
                                },
                            )
                            tool_msg_content += (
                                f"\n\n[提示：文件 `{read_path}` 自上次读取后未被修改"
                                f"（重叠行区间已重复读 {total_reads} 次），请勿反复重读，直接推进修改或排查其他文件。]"
                            )
                            if total_reads >= self.config.max_redundant_reads:
                                stop_reason = StopReason.LOOP_DETECTED
                                final_answer = (
                                    f"检测到文件 `{read_path}` 在未做任何代码修改的情况下被反复重读重叠区间"
                                    f"达 {total_reads} 次，触发重复读熔断。"
                                )
                                trace.write_event(
                                    step=step,
                                    event_type="guardrail_triggered",
                                    payload={
                                        "reason": StopReason.LOOP_DETECTED.value,
                                        "detail": final_answer,
                                        "path": read_path,
                                        "chunk_read_count": total_reads,
                                        "overlap_hits": hit_cnt,
                                    },
                                )
                                redundant_read_tripped = True

                messages.append(
                    {
                        "role": Role.TOOL.value,
                        "tool_call_id": tc.id,
                        "content": tool_msg_content,
                    }
                )

                if result.error_type == "validation_error":
                    turn_had_validation_error = True
                    budget.consecutive_validation_errors += 1
                    if budget.consecutive_validation_errors >= self.config.max_validation_retries:
                        stop_reason = StopReason.VALIDATION_EXHAUSTED
                        final_answer = (
                            f"连续 {budget.consecutive_validation_errors} 次工具参数校验失败，"
                            "超过自愈重试上限，触发熔断停止。"
                        )
                        trace.write_event(
                            step=step,
                            event_type="guardrail_triggered",
                            payload={
                                "reason": StopReason.VALIDATION_EXHAUSTED.value,
                                "consecutive_validation_errors": budget.consecutive_validation_errors,
                                "last_tool": tc.name,
                            },
                        )
                        validation_exhausted = True
                        break

                if redundant_read_tripped:
                    break

            if validation_exhausted or redundant_read_tripped:
                break

            # 本轮全部工具调用均无参数校验错误 -> 自愈成功，清零连续错计数
            if not turn_had_validation_error:
                budget.consecutive_validation_errors = 0

            # 仅统计“成功执行”的纯改计划轮次，防止模型自愈 update_plan 参数错误时被误杀
            if turn_all_plan_ok:
                consecutive_plan_only_turns += 1
                if consecutive_plan_only_turns >= self.config.loop_repeat_threshold:
                    stop_reason = StopReason.LOOP_DETECTED
                    final_answer = (
                        f"检测到连续 {consecutive_plan_only_turns} 轮仅反复改写执行计划（update_plan）"
                        "却无任何代码读取或修改进展，触发计划空转熔断。"
                    )
                    trace.write_event(
                        step=step,
                        event_type="guardrail_triggered",
                        payload={
                            "reason": StopReason.LOOP_DETECTED.value,
                            "detail": final_answer,
                            "consecutive_plan_only_turns": consecutive_plan_only_turns,
                        },
                    )
                    break
            elif not turn_had_validation_error:
                consecutive_plan_only_turns = 0
        else:
            # for 循环跑满 max_steps 仍未结束 -> 明确记录 max_steps 熔断
            stop_reason = StopReason.MAX_STEPS
            final_answer = f"已达最大步数上限（{self.config.max_steps} 步），触发熔断停止。"
            trace.write_event(
                step=budget.steps_used,
                event_type="guardrail_triggered",
                payload={"reason": StopReason.MAX_STEPS.value, "steps_used": budget.steps_used},
            )

        trace.write_event(
            step=budget.steps_used,
            event_type="run_finished",
            payload={
                "stop_reason": stop_reason.value,
                "budget": budget.model_dump(),
                "final_answer_preview": final_answer[:300],
            },
        )
        return RunSummary(
            run_id=effective_run_id,
            stop_reason=stop_reason,
            final_answer=final_answer,
            budget=budget,
            trace_path=str(trace.path),
        )
