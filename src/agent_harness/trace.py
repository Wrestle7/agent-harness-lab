"""结构化 JSONL Trace 读写模块。

设计要点：
1. 每条事件独立序列化为单行 JSON 并立即 flush，确保进程异常中断或超时强杀后，
   已完成步骤的轨迹依然完整落盘，不会因内存缓冲丢失现场。
2. 统一以 UTF-8 编码读写，避免 Windows 默认 GBK 编码导致中文或特殊字符报错。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent_harness.schemas import TraceEvent


TraceEventCallback = Callable[[TraceEvent], None]


class JsonlTraceWriter:
    """面向单次 Agent 运行的 JSONL Trace 追加写入器。"""

    def __init__(
        self,
        trace_dir: Path,
        run_id: str,
        *,
        on_event: TraceEventCallback | None = None,
    ) -> None:
        self.trace_dir = Path(trace_dir)
        self.run_id = run_id
        self.on_event = on_event
        self.trace_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.trace_dir / f"{run_id}.jsonl"

    def write_event(
        self,
        step: int,
        event_type: str,
        payload: dict[str, Any] | None = None,
    ) -> TraceEvent:
        """构造一条 TraceEvent 并以单行 JSON 追加落盘；若注册了回调则实时通知。"""
        event = TraceEvent(
            run_id=self.run_id,
            step=step,
            event_type=event_type,
            payload=payload or {},
        )
        with self.path.open("a", encoding="utf-8") as f:
            f.write(event.model_dump_json() + "\n")
            f.flush()
        if self.on_event is not None:
            self.on_event(event)
        return event


def read_trace(path: str | Path) -> list[TraceEvent]:
    """从 JSONL Trace 文件反序列化全部事件，用于复盘排查与离线评测。"""
    trace_path = Path(path)
    events: list[TraceEvent] = []
    with trace_path.open("r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if not stripped:
                continue
            events.append(TraceEvent.model_validate_json(stripped))
    return events
