"""结构化执行计划模块（PlanState + update_plan 工具 + 动态 Re-plan）。

核心设计：
1. 结构化随身白板：用 Pydantic v2 强校验每条待办（id / title / status），
   强制同一时刻最多 1 条处于 in_progress，防止模型并行发散跑偏。
2. 动态重规划（Re-plan）：执行中发现新线索时，模型可随时再次调用 update_plan
   更新清单并说明 replan_reason；PlanState 自动识别“仅推进状态”与“结构重规划”。
3. 零文件副作用：update_plan 归为 READ_ONLY 内部状态工具，不触碰沙盒文件、
   不触发高危弹窗，其最新白板视图由 ContextManager 挂在上下文尾部且免疫旧输出折叠。
"""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agent_harness.tools.permissions import PermissionLevel
from agent_harness.tools.registry import ToolOutput, ToolSpec


class PlanItemStatus(StrEnum):
    """单条待办步骤的生命周期状态。"""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


_STATUS_BADGE: dict[PlanItemStatus, str] = {
    PlanItemStatus.PENDING: "[ ]",
    PlanItemStatus.IN_PROGRESS: "[>]",
    PlanItemStatus.COMPLETED: "[x]",
    PlanItemStatus.CANCELLED: "[-]",
}


class PlanItem(BaseModel):
    """执行计划中的单条任务步骤。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=32, description="步骤唯一短标识，例如 p1 / p2")
    title: str = Field(min_length=1, max_length=200, description="简明步骤描述")
    status: PlanItemStatus = Field(
        default=PlanItemStatus.PENDING,
        description="步骤状态：pending / in_progress / completed / cancelled",
    )

    @field_validator("id", "title")
    @classmethod
    def _must_not_be_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("字段不能为空白字符串")
        return cleaned


class UpdatePlanArgs(BaseModel):
    """update_plan 工具参数契约：全量覆盖写入当前最新计划清单。"""

    model_config = ConfigDict(extra="forbid")

    items: list[PlanItem] = Field(
        min_length=1,
        max_length=12,
        description="按执行顺序排列的完整待办步骤列表（1-12 条）",
    )
    replan_reason: str | None = Field(
        default=None,
        max_length=300,
        description="当推翻或调整原有计划（Re-plan）时填写的新线索原因；仅推进状态可留空",
    )

    @field_validator("replan_reason")
    @classmethod
    def _clean_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def _validate_plan_invariants(self) -> UpdatePlanArgs:
        seen_ids: set[str] = set()
        in_progress_ids: list[str] = []
        for item in self.items:
            if item.id in seen_ids:
                raise ValueError(f"计划中存在重复的步骤 id: `{item.id}`，每条步骤 id 必须唯一")
            seen_ids.add(item.id)
            if item.status == PlanItemStatus.IN_PROGRESS:
                in_progress_ids.append(item.id)

        if len(in_progress_ids) > 1:
            raise ValueError(
                f"同一时刻最多只能有 1 条步骤处于 in_progress，当前同时标记了 {len(in_progress_ids)} 条"
                f"（{', '.join(in_progress_ids)}）"
            )
        return self


class PlanChangeSummary(BaseModel):
    """单次计划更新或重规划的结构化变更摘要（供 Trace 与 CLI 回显使用）。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = Field(ge=1)
    is_replan: bool
    replan_reason: str | None = None
    total_items: int = Field(ge=1)
    completed_items: int = Field(ge=0)
    cancelled_items: int = Field(ge=0)
    in_progress_id: str | None = None


class PlanState:
    """单次 Agent 运行期内的可变执行计划白板。"""

    def __init__(self) -> None:
        self.version: int = 0
        self.items: list[PlanItem] = []
        self.last_replan_reason: str | None = None
        self.history: list[PlanChangeSummary] = []

    @property
    def has_plan(self) -> bool:
        return bool(self.items)

    def update(self, args: UpdatePlanArgs) -> PlanChangeSummary:
        """全量更新计划清单，并自动识别本次是否属于动态重规划（Re-plan）。"""
        prev_structure = [(item.id, item.title) for item in self.items]
        new_structure = [(item.id, item.title) for item in args.items]

        is_replan = self.version > 0 and (
            args.replan_reason is not None or new_structure != prev_structure
        )

        self.version += 1
        self.items = list(args.items)
        if is_replan:
            self.last_replan_reason = args.replan_reason or "根据最新线索调整了计划步骤"

        completed = sum(1 for i in self.items if i.status == PlanItemStatus.COMPLETED)
        cancelled = sum(1 for i in self.items if i.status == PlanItemStatus.CANCELLED)
        in_progress = next(
            (i.id for i in self.items if i.status == PlanItemStatus.IN_PROGRESS),
            None,
        )

        summary = PlanChangeSummary(
            version=self.version,
            is_replan=is_replan,
            replan_reason=args.replan_reason if is_replan else None,
            total_items=len(self.items),
            completed_items=completed,
            cancelled_items=cancelled,
            in_progress_id=in_progress,
        )
        self.history.append(summary)
        return summary

    def render_board(self) -> str:
        """渲染紧凑、易读的最新计划白板，供注入上下文尾部防遗忘。"""
        if not self.items:
            return ""
        completed = sum(1 for i in self.items if i.status == PlanItemStatus.COMPLETED)
        active_total = sum(1 for i in self.items if i.status != PlanItemStatus.CANCELLED)
        lines = [f"【当前执行计划（v{self.version}，已完成 {completed}/{active_total}）】"]
        for item in self.items:
            badge = _STATUS_BADGE[item.status]
            lines.append(f"- {badge} {item.id}: {item.title} ({item.status.value})")
        if self.last_replan_reason:
            lines.append(f"（最近重规划原因：{self.last_replan_reason}）")
        return "\n".join(lines)


PlanUpdateCallback = Callable[[PlanChangeSummary, list[PlanItem]], None]


def create_plan_tool(
    plan_state: PlanState,
    *,
    on_update: PlanUpdateCallback | None = None,
) -> ToolSpec:
    """构造绑定到指定 PlanState 的 `update_plan` 工具契约。"""

    async def handle_update_plan(args: UpdatePlanArgs) -> ToolOutput:
        summary = plan_state.update(args)
        if on_update is not None:
            on_update(summary, list(plan_state.items))
        action = "已重规划执行计划" if summary.is_replan else "已更新执行计划"
        return ToolOutput(
            ok=True,
            content=f"{action}（v{summary.version}）。\n{plan_state.render_board()}",
        )

    return ToolSpec(
        name="update_plan",
        description=(
            "创建、推进或动态重规划当前任务的待办清单（全量覆盖写入，同一时刻最多 1 条 in_progress）。"
            "多文件或多步骤复杂任务建议先拆分计划，发现新线索时附 replan_reason 重排。"
        ),
        args_model=UpdatePlanArgs,
        permission_level=PermissionLevel.READ_ONLY,
        handler=handle_update_plan,
    )
