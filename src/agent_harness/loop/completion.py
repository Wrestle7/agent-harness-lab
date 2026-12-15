"""工具结果、需求证据、交付提示与预算。只读取在线可见状态，交卷仍经独立验收。"""
from __future__ import annotations

import json
from time import perf_counter

from agent_harness.closeout import CloseoutState, Evidence, budget_advice
from agent_harness.config import AgentConfig
from agent_harness.loop.coverage import verify_requirements
from agent_harness.loop.llm import LLMResponse
from agent_harness.loop.verifier import CompletionVerifier, VerificationResult
from agent_harness.sandbox.workspace import SandboxWorkspace
from agent_harness.schemas import BudgetState, ToolCall, ToolResult
from agent_harness.tools.permissions import PermissionLevel, PermissionPolicy
from agent_harness.trace import JsonlTraceWriter

_GUIDANCE = {
    "focus": "仍无成功编辑。只查能够区分候选原因的关键位置，再实施最小修改。",
    "repair": "仍有失败或缺少证据。优先处理能复现用户问题的失败，区分环境异常与实现错误。",
    "verify": "已有编辑，尚未取得默认验收结果。优先执行不带筛选的 run_pytest。",
    "deliver": "默认验收已通过。核对剩余要求，若无需再改就停止调用工具并总结。",
}


class CompletionController:
    def __init__(self, config: AgentConfig, task: str, workspace: SandboxWorkspace | None,
                 verifier: CompletionVerifier | None, policy: PermissionPolicy,
                 trace: JsonlTraceWriter):
        self.config, self.options = config, config.closeout
        self.box, self.verifier, self.policy, self.trace = workspace, verifier, policy, trace
        self.items = self.options.checklist(task)
        if self.options.enabled and verifier is None:
            raise ValueError("启用交付策略需要独立验收器")
        if any(r.tests for r in self.items) and workspace is None:
            raise ValueError("可执行需求必须绑定工作副本")
        self.state = CloseoutState()
        self._pending(0)

    def _pending(self, step: int) -> None:
        s = self.state
        s.evidence = {r.id: Evidence(revision=s.revision, step=step, tests=r.tests,
                                    status="pending" if r.tests else "unverified",
                                    reason="awaiting_test" if r.tests else "manual") for r in self.items}

    def _event(self, step: int, name: str, **fields) -> None:
        self.trace.write_event(step=step, event_type=name, payload={"revision": self.state.revision, **fields})

    def observe(self, step: int, call: ToolCall, result: ToolResult) -> None:
        s = self.state
        if call.name in {"edit_file", "create_file"} and result.ok:
            s.invalidate(step)
            if self.box is not None:
                s.net_files = sum(before != after for before, after in self.box.changes.values())
            self._pending(step)
            self._event(step, "revision_changed", tool=call.name, net_files=s.net_files)
        elif call.name == "run_command" and (result.exit_code is not None or result.error_type == "timeout"):
            # 开发模式可执行项目命令，副作用未知，不复用旧验证。
            previous = s.last_edit
            s.invalidate(step)
            s.last_edit = previous
            self._pending(step)
            self._event(step, "revision_changed", tool=call.name)
        elif call.name == "run_pytest" and result.exit_code is not None:
            s.self_test_ms += result.duration_ms
            args = json.loads(call.arguments_raw)
            default = args.get("target", ".") in {".", "./"} and not (args.get("keyword") or "").strip()
            if default:
                s.observe_public(result.ok, step)
            s.targeted_ok = result.ok
            s.last_test_failed = not result.ok
            self._event(step, "test_observation", default=default, ok=result.ok,
                        exit_code=result.exit_code, duration_ms=result.duration_ms)
        elif call.name == "run_pytest":
            s.self_test_ms += result.duration_ms
            s.targeted_ok = False
            s.last_test_failed = True

    async def verify_public(self, step: int, purpose: str) -> VerificationResult:
        if self.verifier is None:
            raise ValueError("未绑定验收器")
        started = perf_counter()
        ver = await self.verifier.verify()
        elapsed = round((perf_counter() - started) * 1000, 3)
        s = self.state
        s.verifier_ms += elapsed
        s.public_runs += 1
        s.proactive_runs += int(purpose == "proactive")
        s.observe_public(ver.passed, step)
        self._event(step, "public_check", purpose=purpose, passed=ver.passed,
                    reason=ver.reason, duration_ms=elapsed)
        return ver

    async def cover(self, step: int) -> None:
        s = self.state
        if not self.items or s.checked:
            return
        if any(r.tests for r in self.items):
            assert self.box is not None
            started = perf_counter()
            evidence, ran = await verify_requirements(self.box, self.items, s.revision, step,
                                                       self.policy, self.config.tool_timeout_sec)
            elapsed = round((perf_counter() - started) * 1000, 3)
            s.evidence = evidence
            s.coverage_runs += int(ran)
            s.verifier_ms += elapsed
        else:
            ran, elapsed = False, 0.0
        s.checked = True
        self._event(step, "coverage_check", ran=ran, duration_ms=elapsed,
                    evidence={k: e.model_dump(mode="json") for k, e in s.evidence.items()})

    def board(self) -> str:
        if not self.items:
            return ""
        s = self.state
        lines = [f"【需求核对，代码版本 {s.revision}】无证据的条目不能声称已验证。"]
        for item in self.items:
            evidence = s.evidence[item.id]
            node = "、".join(item.tests) if item.tests else "需人工核对"
            lines.append(f"{item.id} {item.text}  [{evidence.status} / {evidence.reason}] {node}")
        return "\n".join(lines)

    async def after_tools(self, step: int) -> str:
        """按完整一轮处理。测试后同轮再次写入时，observe 已撤销该次成功信号。"""
        s = self.state
        if self.options.early_coverage and s.last_edit == step and not s.early_checked:
            # 仅首个有编辑的完整轮次。同一版本后来的自测和交卷复用证据。
            s.early_checked = True
            await self.cover(step)
        if self.options.hint and s.last_edit == step and s.net_files == 0:
            self._event(step, "zero_diff")
            return "本轮结束后与任务开始时的文件内容相同。请确认原问题是否仍可复现。"
        if not (s.last_edit and s.targeted_ok):
            return ""
        if s.review_done:
            if self.options.coverage and s.public is True and not s.checked:
                await self.cover(step)
            return ""
        s.review_done = True
        if self.options.hint and s.public is not True:
            permission = await self.policy.authorize("run_pytest", PermissionLevel.HIGH_RISK,
                                                     {"target": ".", "purpose": "proactive"})
            if permission.allowed:
                ver = await self.verify_public(step, "proactive")
                if not ver.passed:
                    self._event(step, "review_feedback", reason=ver.reason)
                    return "局部自测通过，但默认公开验收未通过。请修复以下失败。\n" + ver.output[-1000:]
            else:
                self._event(step, "review_skipped", reason="permission_denied")
        if self.options.coverage:
            await self.cover(step)
        return ""

    def before_request(self, step: int, budget: BudgetState) -> str:
        s = self.state
        options = self.options
        hints = []
        self._event(step, "completion_decision", phase=s.phase, public=s.public,
                    observed_step=s.last_public_step, gaps=s.gaps, edited=s.last_edit)
        if options.hint and s.phase == "deliver" and not s.announced:
            s.hint_count += 1
            s.announced = True
            self._event(step, "completion_hint", observed_step=s.last_public_step,
                        verified=s.verified, total=len(self.items))
            hints.append("默认公开验收已通过。核对原始需求；若无具体缺口，停止调用工具并总结。"
                         "如需继续修改，先说明未满足的要求和依据。")
        advice = budget_advice(options.budget, s, self.config.max_steps - step + 1,
                               budget.total_cost_usd, self.config.max_cost_usd, step - 1)
        if advice and advice.phase != s.last_budget_phase:
            s.last_budget_phase = advice.phase
            # 同一个版本已发过交付提示时，预算模块不重复催交。
            if not (advice.phase == "deliver" and s.announced):
                s.budget_count += 1
                self._event(step, "budget_hint", **advice.model_dump())
                hints.append(f"含本轮剩余 {advice.remaining} 步，按当前用量估计可用 {advice.affordable} 步。"
                             + ("当前没有可交付的净修改，请重新核对原始问题。"
                                if advice.phase == "focus" and s.net_files == 0 else _GUIDANCE[advice.phase])
                             + "必要时最后一步仍可修改。")
        board = self.board()
        if board:
            s.board_count += 1
            self._event(step, "coverage_board", total=len(self.items), verified=s.verified)
            hints.append(board)
        return "\n".join(hints)

    def _record_final(self, ver: VerificationResult) -> None:
        self.state.final_public, self.state.final_reason = ver.passed, ver.reason
        self.state.tampered_files = list(ver.tampered_files)

    async def check_at_limit(self, step: int) -> None:
        """额度耗尽时只记录代码结论，绝不把耗尽或循环保护重标为正常交付。"""
        permission = await self.policy.authorize("run_pytest", PermissionLevel.HIGH_RISK,
                                                 {"target": ".", "purpose": "limit"})
        if not permission.allowed:
            self._event(step, "review_skipped", reason="permission_denied")
            return
        ver = await self.verify_public(step, "limit")
        self._record_final(ver)
        if ver.passed:
            await self.cover(step)
            if any(e.reason == "test_tampered" for e in self.state.evidence.values()):
                self._record_final(VerificationResult(passed=False, reason="test_tampered"))

    def invalid_answer(self, step: int, response: LLMResponse, budget: BudgetState) -> str | None:
        """无正文的合法工具轮照常执行。无效答复计入协议重试，不能消耗交卷次数。"""
        if response.tool_calls:
            return None
        if response.finish_reason == "length":
            reason = "truncated"
            feedback = "上一条回答因长度限制中断，请给出完整精简的结果，仍需操作时请调用工具。"
        elif not response.content.strip():
            reason = "empty"
            feedback = "没有收到正文或工具调用。若尚未完成，请使用提供的工具。已有验证证据时请给出完整总结。"
        else:
            budget.consecutive_validation_errors = 0
            return None
        self.state.invalid_answers += 1
        budget.consecutive_validation_errors += 1
        self._event(step, "invalid_submission", reason=reason,
                    consecutive=budget.consecutive_validation_errors)
        return feedback

    async def submit(self, step: int) -> VerificationResult:
        s = self.state
        s.submissions += 1
        ver = await self.verify_public(step, "submission")
        self._record_final(ver)
        if ver.passed:
            await self.cover(step)
            if s.gaps:
                reason = "test_tampered" if any(e.reason == "test_tampered" for e in s.evidence.values()) \
                    else "requirement_failed"
                ver = VerificationResult(passed=False, reason=reason,
                                         output="公开检查已过，仍有未通过的显式验收条件。\n" + self.board())
                if reason == "test_tampered":
                    self._record_final(ver)
        if not ver.passed:
            s.rejected += 1
        return ver
