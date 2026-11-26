"""原生异步 Agent Loop（有限状态机主循环 + 四道熔断 + JSONL Trace）。

完整单步流转：
  检查预算 -> 调 LLM -> 记账与落盘 Trace -> 无工具调用则完成
  -> 有工具调用则先记录 assistant 消息 -> 查连续重复指纹 -> 查费用越线
  -> 顺序执行工具并按 tool_call_id 回填 role="tool" -> 查连续参数校验失败上限
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from agent_harness.config import AgentConfig
from agent_harness.loop.llm import LLMClient
from agent_harness.schemas import BudgetState, Role, RunSummary, StopReason, ToolCall
from agent_harness.tools.permissions import PermissionPolicy
from agent_harness.tools.registry import ToolRegistry
from agent_harness.trace import JsonlTraceWriter


DEFAULT_SYSTEM_PROMPT = (
    "你是一个严谨的 Coding Agent，运行在隔离沙盒目录中负责定位并修复代码 Bug。\n"
    "工作要求：\n"
    "1. 先使用 grep / read_file 了解代码与测试，再使用 edit_file 做最小精确修改。\n"
    "2. 修改完成后，使用 run_pytest 验证修复效果。\n"
    "3. 若工具返回参数错误或路径错误，请根据报错提示修正参数后重试。\n"
    "4. 确认问题已解决（或无法继续推进）时，停止调用工具并给出简洁中文总结。"
)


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


class AgentLoop:
    """可控、可观测的异步 Coding Agent 主循环。"""

    def __init__(
        self,
        *,
        config: AgentConfig,
        llm: LLMClient,
        registry: ToolRegistry,
        permission_policy: PermissionPolicy,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
    ) -> None:
        self.config = config
        self.llm = llm
        self.registry = registry
        self.permission_policy = permission_policy
        self.system_prompt = system_prompt

    async def run(self, task: str, *, run_id: str | None = None) -> RunSummary:
        """执行单次任务直到进入显式终态 StopReason，并完整落盘 JSONL Trace。"""
        effective_run_id = run_id or (
            f"run-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{uuid4().hex[:6]}"
        )
        trace = JsonlTraceWriter(self.config.trace_dir, effective_run_id)
        budget = BudgetState()
        openai_tools = self.registry.to_openai_tools()

        messages: list[dict[str, Any]] = [
            {"role": Role.SYSTEM.value, "content": self.system_prompt},
            {"role": Role.USER.value, "content": task},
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
            },
        )

        stop_reason = StopReason.MAX_STEPS
        final_answer = ""
        last_turn_sig: tuple[str, ...] | None = None
        consecutive_repeats = 0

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
            trace.write_event(
                step=step,
                event_type="llm_request",
                payload={"message_count": len(messages), "tool_count": len(openai_tools)},
            )

            # 2. 调用大模型（兜底捕获 SDK/网络异常，确保已落盘轨迹与清理逻辑不丢）
            try:
                response = await self.llm.chat(messages, openai_tools)
            except Exception as exc:  # noqa: BLE001
                stop_reason = StopReason.ERROR
                final_answer = f"LLM 调用异常中止: {type(exc).__name__}: {exc}"
                trace.write_event(
                    step=step,
                    event_type="llm_error",
                    payload={"error_type": type(exc).__name__, "message": str(exc)},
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

            # 3. 模型不再调用工具 -> 正常结束
            if not response.tool_calls:
                messages.append({"role": Role.ASSISTANT.value, "content": response.content})
                final_answer = response.content
                stop_reason = StopReason.COMPLETED
                break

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

            # 5. 连续重复调用检测（先拦再执行，避免把同一无用动作执行第 N 次）
            current_sig = _turn_signature(response.tool_calls)
            if current_sig == last_turn_sig:
                consecutive_repeats += 1
            else:
                last_turn_sig = current_sig
                consecutive_repeats = 1

            if consecutive_repeats >= self.config.loop_repeat_threshold:
                stop_reason = StopReason.LOOP_DETECTED
                final_answer = (
                    f"检测到连续 {consecutive_repeats} 轮重复执行相同工具调用"
                    f"（{', '.join(current_sig)}），触发鬼打墙熔断。"
                )
                trace.write_event(
                    step=step,
                    event_type="guardrail_triggered",
                    payload={
                        "reason": StopReason.LOOP_DETECTED.value,
                        "consecutive_repeats": consecutive_repeats,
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
                )
                messages.append(
                    {
                        "role": Role.TOOL.value,
                        "tool_call_id": tc.id,
                        "content": result.content,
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

            if validation_exhausted:
                break

            # 本轮全部工具调用均无参数校验错误 -> 自愈成功，清零连续错计数
            if not turn_had_validation_error:
                budget.consecutive_validation_errors = 0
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
