# 踩坑与故障排查日志（`failures.md`）

> 本文件记录 `agent-harness-lab` 开发、调试与评测过程中的真实 Bug 与工程排障案例，固定采用 **现象 / Trace 定位 / 根因 / 修复** 四段式结构，作为 W3 简历亮点与面试故障排查题的直接素材。

---

## 记录模板

```markdown
### [YYYY-MM-DD] 模块名：简短故障标题
- **故障标签**（可选，W4 起对齐 6 类标签）：`PLANNING_ERROR` / `TOOL_SCHEMA_HALLUCINATION` / `CONTEXT_LOSS` / `PREMATURE_STOP` / `SANDBOX_TIMEOUT` / `VERIFIER_HACK` / `INFRA`
- **现象**：对外表现（报错信息、退出码、Token 异常飙升、超时卡死等）
- **Trace 定位**：在 `traces/<run_id>.jsonl` 的哪一步（step / event_type）看到什么异常信号
- **根因**：代码或协议层面的真正原因
- **修复**：改动点、回归测试及防复发护栏
```

---

## 故障记录

> （当前刚完成 W1 项目骨架初始化，尚未出现运行时故障；后续每遇到一个典型 Bug 立即追加在此下方。）
