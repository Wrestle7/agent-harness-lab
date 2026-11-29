"""工具注册表与受控执行运行时（Pydantic 校验自愈 + 三级权限门控）。

所有工具调用统一从 ToolRegistry.execute() 进入，严格按 5 步流转：
1. 查找已注册工具；
2. 解析 JSON 并用 Pydantic v2 强类型校验（报错封装为 validation_error 回传模型自愈）；
3. 经过三级权限门控（拒绝封装为 permission_denied 回传模型）；
4. 执行具体工具函数（沙盒越界封装为 path_violation，其他异常兜底不崩 Loop）；
5. 可选写入 JSONL Trace 并返回统一 ToolResult。
"""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from agent_harness.sandbox.workspace import PathViolationError
from agent_harness.schemas import ToolCall, ToolResult
from agent_harness.tools.permissions import PermissionLevel, PermissionPolicy
from agent_harness.trace import JsonlTraceWriter


class ToolOutput(BaseModel):
    """单个工具函数内部返回的精简结果，由 Registry 补齐耗时与 tool_call_id。"""

    model_config = ConfigDict(extra="forbid")

    ok: bool = True
    content: str
    error_type: str | None = None
    exit_code: int | None = None


ToolHandler = Callable[[Any], Awaitable[ToolOutput]]


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """单个工具的元数据与强类型参数契约。"""

    name: str
    description: str
    args_model: type[BaseModel]
    permission_level: PermissionLevel
    handler: ToolHandler
    input_schema: dict[str, Any] | None = None

    def to_openai_tool(self) -> dict[str, Any]:
        """导出为 OpenAI Chat Completions 兼容的 Function Tool Schema。"""
        schema = (
            dict(self.input_schema)
            if self.input_schema is not None
            else self.args_model.model_json_schema()
        )
        schema.pop("title", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": schema,
            },
        }


def _format_validation_error(tool_name: str, exc: ValidationError) -> str:
    """将 Pydantic ValidationError 整理成模型易读、可直接自愈的纠错提示。"""
    lines = [f"工具 `{tool_name}` 参数校验失败，请修正以下字段后重试："]
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ())) or "<root>"
        msg = err.get("msg", "invalid value")
        err_kind = err.get("type", "")
        lines.append(f"- 字段 `{loc}` ({err_kind}): {msg}")
    return "\n".join(lines)


class ToolRegistry:
    """管理全部工具定义并统一承接校验、权限门控与容错执行。"""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec, *, replace: bool = False) -> None:
        """注册单个工具；默认禁止重名覆盖，显式传 replace=True 时可平滑替换为 MCP 等外部实现。"""
        if not replace and spec.name in self._specs:
            raise ValueError(f"工具名已存在，禁止重复注册: {spec.name}")
        self._specs[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def list_specs(self) -> list[ToolSpec]:
        return list(self._specs.values())

    def to_openai_tools(self) -> list[dict[str, Any]]:
        """导出全部已注册工具的 OpenAI Function Calling 描述列表。"""
        return [spec.to_openai_tool() for spec in self._specs.values()]

    async def execute(
        self,
        call: ToolCall,
        *,
        permission_policy: PermissionPolicy,
        trace: JsonlTraceWriter | None = None,
        step: int = 0,
    ) -> ToolResult:
        """执行一次模型发起的工具调用；任何业务/校验/权限错误均返回结构化 ToolResult。"""
        started = time.perf_counter()

        def _finish(
            *,
            ok: bool,
            content: str,
            error_type: str | None = None,
            exit_code: int | None = None,
        ) -> ToolResult:
            result = ToolResult(
                tool_call_id=call.id,
                name=call.name,
                ok=ok,
                content=content,
                error_type=error_type,
                duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
                exit_code=exit_code,
            )
            if trace is not None:
                trace.write_event(
                    step=step,
                    event_type="tool_result",
                    payload=result.model_dump(),
                )
            return result

        # 1. 查找已注册工具
        spec = self._specs.get(call.name)
        if spec is None:
            available = ", ".join(sorted(self._specs.keys()))
            return _finish(
                ok=False,
                error_type="unknown_tool",
                content=f"未知工具 `{call.name}`。当前可用工具: [{available}]。",
            )

        # 2. 解析原始 JSON 参数
        try:
            raw_args = json.loads(call.arguments_raw)
        except json.JSONDecodeError as exc:
            return _finish(
                ok=False,
                error_type="validation_error",
                content=(
                    f"工具 `{call.name}` 参数不是合法 JSON（{exc.msg}，位置 {exc.pos}）。"
                    "请输出合法 JSON 对象并重试。"
                ),
            )

        if not isinstance(raw_args, dict):
            return _finish(
                ok=False,
                error_type="validation_error",
                content=f"工具 `{call.name}` 参数必须是 JSON 对象（dict），当前类型为 {type(raw_args).__name__}。",
            )

        # 3. Pydantic v2 强类型参数校验（失败直接回传给模型自愈）
        try:
            validated_args = spec.args_model.model_validate(raw_args)
        except ValidationError as exc:
            return _finish(
                ok=False,
                error_type="validation_error",
                content=_format_validation_error(call.name, exc),
            )

        # 4. 三级权限门控
        decision = await permission_policy.authorize(
            spec.name,
            spec.permission_level,
            validated_args.model_dump(),
        )
        if trace is not None:
            trace.write_event(
                step=step,
                event_type="permission_check",
                payload={
                    "tool_call_id": call.id,
                    "name": spec.name,
                    "level": spec.permission_level.value,
                    "allowed": decision.allowed,
                    "reason": decision.reason,
                    "requires_confirmation": decision.requires_confirmation,
                },
            )
        if not decision.allowed:
            return _finish(
                ok=False,
                error_type="permission_denied",
                content=f"权限门控拦截（{spec.permission_level.value}）：{decision.reason}",
            )

        # 5. 执行具体工具并兜底捕获沙盒越界与其他运行时异常
        try:
            output = await spec.handler(validated_args)
        except PathViolationError as exc:
            return _finish(
                ok=False,
                error_type="path_violation",
                content=str(exc),
            )
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError) as exc:
            return _finish(
                ok=False,
                error_type="tool_error",
                content=str(exc),
            )
        except Exception as exc:  # noqa: BLE001 - 工具执行不得击穿 Agent Loop
            return _finish(
                ok=False,
                error_type="internal_error",
                content=f"工具 `{call.name}` 执行发生未预期异常: {type(exc).__name__}: {exc}",
            )

        return _finish(
            ok=output.ok,
            content=output.content,
            error_type=output.error_type,
            exit_code=output.exit_code,
        )
