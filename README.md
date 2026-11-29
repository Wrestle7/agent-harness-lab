# agent-harness-lab

> 基于原生 Python 3.11 + `Pydantic v2` + `asyncio` 自研的可控 Coding Agent Harness（**无编排框架依赖**），完整打通隔离沙盒、三级权限门控、客观防作弊验收、上下文折叠、跨进程 `stdio` MCP 工具发现、JSONL Trace 可观测性与自动化 A/B 评测闭环。

---

## 1. 系统主链路架构（11 步闭环）

```mermaid
flowchart LR
    U["1. CLI / Eval 入口<br/>(cli.py / evals)"] --> S["2. 临时沙盒克隆<br/>+ SHA-256 快照"]
    S --> C["3. 上下文视图<br/>(Observation Masking)"]
    C --> L["4. LLMClient 调用<br/>(分类指数退避重试)"]
    L -->|"有 tool_calls"| G1["5. 周期振荡 / 费用<br/>熔断检查"]
    G1 --> R["6. ToolRegistry<br/>(Pydantic 校验自愈)"]
    R --> P["7. 三级权限门控<br/>(只读 / 写保护 / 高危确认)"]
    P --> E["8. 沙盒执行 / MCP<br/>(路径白名单 + 进程树强杀)"]
    E --> T["9. 头尾截断回填<br/>(40%头 + 60%尾)"]
    T --> C
    L -->|"无 tool_calls"| V["10. 客观完成判定<br/>(前后双次 SHA-256 + pytest)"]
    V -->|"未通过: 打回重修"| C
    V -->|"全绿零篡改"| F["11. StopReason.COMPLETED<br/>+ JSONL Trace 落盘"]
```

---

## 2. 核心设计亮点（v1 冻结范围）

- **核心组件 100% 自研（不依赖编排框架）**：`AgentLoop`、工具注册与校验自愈、上下文管理、防作弊验证器与评测器全部基于原生 `Python 3.11` + `Pydantic v2` + `asyncio` 实现；外部仅引入官方 `openai` SDK（兼容 DeepSeek / 本地 Qwen 双端点）、官方 `mcp` SDK、`python-dotenv` 与 `pytest`。
- **可控有限状态机 & 多层熔断**：显式终态枚举 `StopReason`（`completed` / `verifier_failed` / `max_steps` / `max_cost` / `loop_detected` / `validation_exhausted` / `error`）；除步数/费用上限外，支持 JSON 键序归一化重复检测、2–3 步周期振荡检测与滑动窗口无写入重读检测。
- **最小安全防护 & 三级权限门控**：
  - 每次运行克隆任务仓库到独立临时目录，所有文件操作经 `resolve(strict=False)` + `is_relative_to(root)` 拦截 `../` 与符号链接越界；
  - `run_pytest` 超时后按平台强杀整棵进程树（Windows `taskkill /F /T /PID` / POSIX `killpg`），并注入 `PYTHONDONTWRITEBYTECODE=1`；
  - 工具按 `READ_ONLY`（直通）/ `WORKSPACE_WRITE`（沙盒受控 + 禁改测试钩子）/ `HIGH_RISK`（`[y/N]` + `EOF`/超时 Fail-Closed 确认，评测模式支持白名单放行）三级管控。
- **客观验收 & 防作弊双保险**：事前路径归一化拦截修改测试文件（防 `./tests/`、`src/../tests/` 绕过），事后在独立运行全量 `pytest` 前后双次核验测试文件 SHA-256 指纹快照。
- **报错分类（Error Taxonomy）**：参数错封装 `ToolResult(ok=False)` 回传模型自愈；网络超时 / 429 / 5xx 走指数退避重试（关闭 `AsyncOpenAI` 隐藏重试防放大）；400 / 401 零重试立刻停止；`edit_file` 写超时先做磁盘字节状态探针防重复副作用。
- **上下文瘦身 & 跨进程 MCP**：单条大输出按 40% 头 + 60% 尾截断保住 `pytest` 尾部 `AssertionError`；多轮历史支持可开关的 **Observation Masking**（保留最近工作集窗口，绝不删 `tool_call_id`）；内置官方 `FastMCP` 只读 `stdio` Server（封装 `read_file` / `grep`）与动态 Pydantic 校验 Client 适配器（`--use-mcp` 一键切换）。

---

## 3. 首次量化评测与 A/B 调优实验（DeepSeek `deepseek-chat`，5 任务 × 3 次）

在自建 5 任务基准（`benchmarks/task_01` ~ `task_05`，涵盖限流器边界、INI 引号解析、LRU 缓存状态、购物车可变默认参数与折扣、DAG 拓扑排序与环检测）上运行了 **开/关旧输出折叠 A/B 对照与窗口调优复测**（每组 15 趟）：

| 实验组 | 折叠配置 | Pass@1 | 通过/总计 | 平均步数 | 平均 Prompt Tokens | 平均总 Tokens | 平均延迟 | 平均费用 (USD) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| **Baseline** (`masking_off`) | 关闭折叠 | **100.0%** | **15/15** | 4.80 | 14,003.4 | 14,791.5 | 7.17s | \$0.004648 |
| **初版折叠** (`keep=2`) | 窗口小于 3 文件工作集 → Context Thrashing | 53.3% | 8/15 | 11.67 | 34,505.7 (+146.4%) | 35,552.3 (+140.4%) | 11.05s | \$0.010468 |
| **调优折叠** (`keep=4` + 周期检测) | 覆盖 3–4 文件工作集 + 非诱导占位符 | **100.0%** | **15/15** | 4.87 | **12,926.5 (-7.7%)** | **13,676.3 (-7.5%)** | **6.62s (-7.7%)** | **\$0.004315 (-7.2%)** |

> **关键发现与统计边界说明**：
> - **主要对比指标为 Token 成本与延迟**：初版 `keep=2` 在 2 文件任务 `task_01` 上立省 **43.5% Token**，但在 3 文件任务（`task_03_lru_cache`、`task_05_task_dag`）上因工作集大于保护窗口触发 3 文件循环重读；调优为 `keep=4` 并升级周期振荡检测后，复测全绿（`task_01` 单任务仍净省 **29.7%**），平均 Prompt Tokens 与延迟均下降 **7.7%**。
> - **样本量局限声明**：v1 评测集规模较小（5 条短步数任务 × 3 次），成功率差异易受采样随机波动影响；在更长步数（10–30 步）的多文件仓库中，Observation Masking 的 Token 压缩收益将进一步放大（留待 v2 扩容至 10+ 任务复测）。

---

## 4. 真实工程踩坑与源码对照沉淀

本仓库坚持“每次故障用 Trace 定位并写回归测试”，详细排障记录见 [docs/notes/failures.md](docs/notes/failures.md)，`mini-swe-agent` 源码对照见 [docs/notes/harness_reading.md](docs/notes/harness_reading.md)：

1. **多文件上下文抖动（Context Thrashing）**：`keep_recent_tool_messages=2` 小于 3 文件工作集，诱发 `cache.py → test_cache.py → stats.py` 无限循环重读并绕过 1 步判重 → 窗口调至 `4`、优化占位符措辞并升级 2–3 步周期与滑窗无写入重读检测后，`Pass@1` 从 53.3% 恢复至 100%。
2. **真实 502 触发双层重试放大（Retry Amplification）**：`AsyncOpenAI` 默认隐藏 `max_retries=2` 与外层 `call_llm_with_retry(max_retries=3)` 乘法叠加出 $(1+2)\times(1+3)=12$ 次请求，单趟 502 空等 70s → 显式设 `AsyncOpenAI(max_retries=0)` 统一收口重试观测，并增加评测批次连续 3 次 0-token 故障早停熔断。
3. **1 秒内等长修复撞 CPython `.pyc` 旧缓存**：Agent 在同一整数秒内将 `a - b` 改为等长 5 字节的 `a + b`，因 `.pyc` 头仅校验整数秒 `mtime` 与字节大小导致二次 `pytest` 误读旧字节码报假失败 → 沙盒子进程统一注入 `PYTHONDONTWRITEBYTECODE=1` 一行根治。
4. **Windows 下 `run_pytest` 超时孙进程残留**：`proc.kill()` 在 Windows 仅杀父进程，派生孙进程滞留锁死沙盒临时目录 → 超时后在 Windows 调 `taskkill /F /T /PID`（POSIX 用 `os.killpg`），单测实测验证孙进程 PID 彻底退出。

---

## 5. 目录结构

```text
src/agent_harness/
  config.py          # 双 API（DeepSeek / Qwen）强类型配置与 SecretStr 脱敏
  schemas.py         # 核心协议契约（Role / StopReason / ToolCall / ToolResult / TraceEvent）
  trace.py           # 单行追加 + 立即 flush 的 JSONL Trace 写入器（支持实时回调）
  cli.py             # doctor / run（带实时步骤回显）/ eval 命令行入口
  sandbox/           # 临时目录克隆隔离、路径白名单、Windows/POSIX 进程树强杀
  tools/             # 4 个 Pydantic 工具、三级权限门控、stdio MCP Server & Client 桥接
  context/           # 40%/60% 头尾截断与可开关 Observation Masking
  loop/              # 异步 AgentLoop、LLMClient 协议、分类退避重试、SHA-256+pytest 验证器
  evals/             # 基准加载、串行故障隔离跑批、trials.jsonl 实时落盘与 A/B 报告器
benchmarks/          # 5 个自建迷你 Bug 任务仓库（task_01 ~ task_05）
tests/               # 34 条离线单测与跨进程集成测试（覆盖沙盒/权限/Loop/防作弊/折叠/MCP/评测）
docs/                # failures.md 排障日志、harness_reading.md 源码对照、hooks.md / reviews.md
```

---

## 6. 本地环境与一键复现命令

核心依赖：`Python >= 3.11`、`pydantic>=2.0`、`openai>=1.50`、`python-dotenv`、`mcp>=1.0`、`pytest>=8.0`（默认在本地 conda 环境 `agentforge` 下验证通过）。

```bash
# 1. 复制环境变量模板并填入 DEEPSEEK_API_KEY 或课题组 QWEN_API_KEY（.env 已加入 .gitignore）
cp .env.example .env

# 2. 运行全量 34 条自动化单测（含 Windows 进程树强杀、跨进程 stdio MCP、5 基准自检）
pytest -v

# 3. 环境与双 API 配置自检（API Key 自动脱敏）
PYTHONPATH=src python -m agent_harness.cli doctor

# 4. 在单个仓库上运行 Coding Agent（带终端实时步骤回显；可选 --use-mcp 走 stdio MCP Server）
PYTHONPATH=src python -m agent_harness.cli --provider deepseek run \
  --repo benchmarks/task_01_rate_limiter \
  --task "定位并修复限流器 Bug，确保 pytest 全部通过" \
  --auto-approve-pytest

# 5. 一键复现 5 任务 × 3 次开/关折叠 A/B 评测（结果落盘至 runs/<eval_id>/report.md）
PYTHONPATH=src python -m agent_harness.cli --provider deepseek eval --repeats 3 --ab -y
```
