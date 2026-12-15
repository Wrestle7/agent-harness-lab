"""恢复限流或已全额预留的超时之前的成功响应。遇到文件写入、执行命令或轨迹差异时停止。"""
from collections import defaultdict
from pathlib import Path

from agent_harness.loop.llm import LLMResponse
from agent_harness.schemas import ToolCall
from agent_harness.trace import read_trace


def evidence(events):
    """只去掉重放一定不同的运行标识和耗时，保留请求长度、参数、可见输出和计费。"""
    return [(e.step, e.event_type, {k: v for k, v in e.payload.items() if k != "duration_ms"})
            for e in events]


class ReadOnlyPrefix:
    def __init__(self, old_path: Path, new_path: Path, calls: list[dict], *, timeout_reserve=None):
        self.old, self.new = old_path, new_path
        if new_path.exists():
            raise ValueError("目标轨迹已存在")
        events = read_trace(old_path)
        if not calls or len(events) < 3 or any(e.run_id != old_path.stem for e in events):
            raise ValueError("原始运行身份不一致")
        reason = calls[-1].get("error")
        if (events[-1].event_type != "run_finished" or events[-1].payload["stop_reason"] != "error"
                or events[-2].event_type != "llm_error" or events[-2].payload["message"] != reason
                or events[-3].event_type != "llm_request"):
            raise ValueError("末次请求或错误类型与账本不匹配")
        if reason == "APITimeoutError":
            if timeout_reserve is None or timeout_reserve != (calls[-1]["total_tokens"], calls[-1]["cost_cny"]):
                raise ValueError("超时请求必须全额占用预算")
        elif reason != "HTTP 429":
            raise ValueError("仅支持明确限流或已全额预留的超时")
        for c in calls[:-1] if reason == "APITimeoutError" else calls:
            if c.get("error") and (c["error"] != "HTTP 429" or c["total_tokens"] or c["cost_cny"]):
                raise ValueError("前缀存在无法核对的调用")
        # 限流发生在请求层，不在对话中。逐项与账本对应之后才允许跳过。
        self.source = [e for e in events[:-2] if e.event_type != "llm_retry"]
        attempts = [e for e in events[:-2] if e.event_type in {"llm_retry", "llm_response"}]
        if len(attempts) != len(calls) - 1:
            raise ValueError("重试数与账本不一致")
        for event, paid in zip(attempts, calls[:-1], strict=True):
            if event.event_type == "llm_retry":
                if paid.get("error") != "HTTP 429" or event.payload["message"] != "HTTP 429":
                    raise ValueError("重试不是已记录的限流")
            elif paid.get("error"):
                raise ValueError("模型响应与请求顺序不一致")
        self.preview_count = sum(e.event_type == "tool_result" and e.payload.get("trace_truncated", False)
                                 for e in self.source)
        successful = [c for c in calls if "error" not in c]
        by_step = defaultdict(list)
        for e in self.source:
            by_step[e.step].append(e)
        self.entries = []
        if not successful or self.source[-1].step != len(successful) + 1:
            raise ValueError("请求记录与步数不一致")
        for step, paid in enumerate(successful, 1):
            group = by_step[step]
            answers = [e.payload for e in group if e.event_type == "llm_response"]
            argv = [ToolCall.model_validate(e.payload) for e in group if e.event_type == "tool_call"]
            results = [e.payload for e in group if e.event_type == "tool_result"]
            if len(answers) != 1 or not argv or len(argv) != len(results):
                raise ValueError("缺少完整的工具响应")
            answer = answers[0]
            if (answer["content_preview"] or answer["finish_reason"] != "tool_calls"
                    or len(argv) != answer["tool_call_count"]
                    or any(paid[k] != v for k, v in answer["usage"].items())
                    or paid.get("finish") != answer["finish_reason"]):
                raise ValueError("仅接受无文本、账本一致的原始工具响应")
            for arg, result in zip(argv, results, strict=True):
                # update_plan 只更新本次循环的内存计划，重放后还要比对完整 plan_updated 事件。
                if (arg.name not in {"read_file", "grep", "list_files", "update_plan"} or not result["ok"]
                        or arg.id != result["tool_call_id"] or result["name"] != arg.name):
                    raise ValueError("禁止恢复含写入、执行或工具失败的前缀")
            self.entries.append(LLMResponse(tool_calls=argv, usage=answer["usage"],
                                            finish_reason=answer["finish_reason"]))
        self.position = 0
        self.verified = False

    def next_response(self):
        if self.position < len(self.entries):
            self.position += 1
            return self.entries[self.position - 1]
        if not self.verified:
            regenerated = read_trace(self.new)
            if (any(e.run_id != self.new.stem for e in regenerated)
                    or evidence(regenerated) != evidence(self.source)):
                raise ValueError("重新执行只读前缀的轨迹不匹配，停止付费续跑")
            self.verified = True
        return None
