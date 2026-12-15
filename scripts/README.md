# `scripts/` 脚本索引

本目录按用途分为五类；为保持单测导入（`scripts.*`）与已发布报告中的复现命令稳定，脚本平铺在 `scripts/` 根目录。

> **费用提醒**：标注「离线」的脚本不发起任何模型请求；标注「在线」的脚本会调用外部 LLM API，通常需要显式传入 `--run` 或费用上限参数。

## 1. 工程韧性与演练

| 脚本 | 网络/模型 | 说明 |
|---|---|---|
| `fault_injection.py` | 离线 | 一键运行 5 类确定性故障注入（超时杀进程树、270KB 大输出截断、跨主题冲突 Memory、30 工具裁剪、穿插重复读） |
| `resume_drill.py` | 在线 | 两次主动进程退出后从检查点恢复，验证账本、新增测试与补丁回放 |

## 2. 上游真实仓库题库与离线评测工具

| 脚本 | 网络/模型 | 说明 |
|---|---|---|
| `real_suite.py` | 离线（首次拉取镜像需联网） | 从 3 个上游仓库固定 20 个父提交，校验起点失败与参考修复通过，支持补丁独立回放 |
| `retrieval_eval.py` | 离线 | 在 20 题上离线评估词项、仓库地图、AST 符号引用、混合检索的前三召回 |
| `lesson_eval.py` | 离线 | 验证历史失败经验在真实任务上的命中、来源排除与单条停用 |
| `skill_eval.py` | 离线 | 验证项目技能目录压缩与只读 `load_skill` 正文/附录加载 |
| `trace_review.py` | 离线 | 按 `run_id` 对齐 Trace 与验收结果，辅助人工归因并从已复核记录生成经验库 |

## 3. 2026-12-14 真实仓库消融与多客户端对照

| 脚本 | 网络/模型 | 说明 |
|---|---|---|
| `study.py` | 在线 | 驱动 15 组 DeepSeek 配对实验（半程提醒、折叠、可见区间判重、上下文保留、检索、探索、记忆、技能） |
| `study_report.py` | 离线 | 聚合实验结果并导出脱敏统计；`--verify-export` 离线复算 450 趟统计与客户端对照 |
| `compare_agents.py` | 在线 | 同模型、同 5 个 MCP 工具对比本项目、Kimi Code CLI 与 OpenCode |
| `compare_mcp.py` | 离线 | 为外部 CLI 提供隔离的 5 工具 stdio MCP 桥接 |
| `client_behavior.py` | 离线 | 统计三客户端的工具调用顺序、自测次数与末次自测假绿比例 |
| `paired_effects.py` | 离线 | 对中断批次提取完整配对子集并计算胜/负/平 |

## 4. 2026-12-15 双模型探针、停止规则与事故恢复

| 脚本 | 网络/模型 | 说明 |
|---|---|---|
| `paid_probe.py` | 离线检查 / `--phase` 在线 | 方舟豆包与硅基流动 Qwen 的固定小样本探针、预算守卫与补丁回放 |
| `probe_recovery.py` | 离线 | 针对限流/超时中断的只读工具响应保守重放与事件哈希核对 |
| `probe_audit.py` | 离线 | 逐编辑轮在干净副本重建中间代码版本并复验公开与隐藏测试 |
| `stop_study.py` | 离线 | 在历史 60 趟（90 版本）与本轮 10 趟（26 版本）上离线评估 4 种停止条件 |
| `probe_environment.py` | 离线（需 Docker） | 交叉复验上游测试依赖、PID 限额与默认验收的差异 |
| `probe_cases.py` | 离线 | 报告专用的事后行为检查用例（01/06/11/17 号反例） |
| `decision_report.py` | 离线 | 复算 `benchmarks_real/results/20261215` 的预算、停止规则与逐题留一敏感性 |

## 5. 2026-12-15 收尾策略与首次编辑覆盖实验

| 脚本 | 网络/模型 | 说明 |
|---|---|---|
| `closeout_suite.py` | 离线（需 Docker） | 预检收尾 3 题的公开需求检查项与参考修复 |
| `closeout_study.py` | 在线（需 `--run`） | 运行 6 组豆包与 2 组 Qwen 等预算收尾策略对照 |
| `closeout_audit.py` | 离线 | 复核 24 条收尾轨迹、补丁清单与去重用量；`--check` 只读校验脱敏归档 |
| `closeout_routes.py` | 离线 | 离线比较“等自测/首次编辑/每轮编辑”三种需求检查时机与动态尾预算触发点 |
| `closeout_counterexample.py` | 离线（需 Docker） | 对第 01 题分步应用上游比较修复与哈希修复，验证逐项证据拦截漏修 |
| `closeout_protocol.py` | 离线重放 / 在线短复验 | 复现并核对 Qwen 空正文零工具 `stop` 响应的 `invalid_submission` 修复 |
| `coverage_pair.py` | 在线（需 `--run`） | 10 道不重叠上游题的 B 组 vs `--early-coverage` 豆包配对实验 |
| `coverage_history.py` | 离线重放 + 在线分叉 | 复用历史 3 题 B 组前缀，验证首次编辑提前检查的差异 |
| `coverage_qwen.py` | 在线（需 `--run`） | Qwen 3 题小样本复验 `--early-coverage` |
| `coverage_analysis.py` | 离线 | 计算精确 McNemar 检验、补丁回放与用量汇总；`--check` 校验脱敏归档 |
| `coverage_upstream.py` | 离线（需 Docker） | 在隔离副本运行相关上游回归套件，检查自建验收覆盖缺口 |
| `coverage_gap.py` | 离线（需 Docker） | 回放第 03 题切片回归拦截与第 02 题一次性迭代器反例 |
