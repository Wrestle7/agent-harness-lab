# agent-harness-lab

> 用 **Python 3.11、`Pydantic v2` 和 `asyncio`** 实现的 Coding Agent Harness。支持动态计划、项目记忆、双模式沙盒、跨进程 `stdio` MCP、5 类故障注入和 20 题并发基准评测。Web 控制台通过 FastAPI SSE 显示运行过程，SQLite 保存运行历史。全量测试共 **62 项**，其中包含真实 Docker 和 Uvicorn TCP 集成测试。

---

## 1. 系统全链路架构（CLI / Eval / FastAPI+SSE 三入口闭环）

```mermaid
flowchart LR
    subgraph Entry["1. 多入口接入"]
        CLI["CLI run / eval"]
        Web["单文件 Web 控制台<br/>会话历史 / 斜杠命令 / 工具 Diff"]
        API["FastAPI + SSE<br/>(白名单403 / 并发429 / SQLite)"]
        Web -->|"POST SSE"| API
    end

    CLI --> SB["2. local / Docker 隔离沙盒<br/>临时副本排除 hidden_tests/"]
    API --> SB
    SB --> MEM["3. 轻量 Memory + 工具路由<br/>(AGENTS.md / 冲突屏蔽 / 30→12裁剪)"]
    MEM --> CTX["4. 上下文视图<br/>(工作集感知折叠 + 尾钉最新 Plan)"]
    CTX --> LLM["5. LLMClient 调用<br/>(DeepSeek/Qwen 分类退避重试)"]
    LLM -->|"有 tool_calls"| GUARD["6. 熔断防线<br/>(费用/周期/计划空转/重叠重读)"]
    GUARD --> REG["7. ToolRegistry<br/>list_files / grep / read_file / edit_file / run_pytest"]
    REG --> EXEC["8. 沙盒执行 / stdio MCP<br/>local 终止进程树 / Docker 强制移除容器"]
    EXEC --> TRUNC["9. 双层截断<br/>(上下文40/60截断 + Trace预览上限)"]
    TRUNC --> CTX
    LLM -->|"无 tool_calls"| VER["10. 公开验收<br/>SHA-256 + pytest"]
    VER -->|"未通过"| CTX
    VER -->|"公开通过"| DONE["11. StopReason.COMPLETED<br/>JSONL Trace / SSE 推流 / 断连清理"]
    DONE -->|"仅 eval"| HOLDOUT["注入 hidden_tests/<br/>沿用本次沙盒模式执行终审"]
```

---

## 2. 核心工程亮点（v1 + v2 完整范围）

- **核心组件 100% 自研（不依赖编排框架）**：`AgentLoop`、工具注册/路由/容错、`PlanState`、`LightweightMemoryManager`、`ContextManager`、二阶段防作弊验证器与并发评测引擎全部基于原生 `Python 3.11 + Pydantic v2 + asyncio` 实现；外部仅使用官方 `openai` SDK（兼容 DeepSeek / 本地 Qwen）、官方 `mcp` SDK、`FastAPI`/`uvicorn`/`aiosqlite` 与 `pytest`。
- **Plan 动态规划与尾部钉白板**：结构化 `update_plan` 工具强制单时刻最多 1 条 `in_progress`、自动区分正常推进（`plan_updated`）与新线索重排（`plan_replanned`）；最新白板由 `ContextManager` 临时附在末尾消息视图中——**免疫旧输出折叠、防长程中间迷失，且不改早期消息前缀（Prefix Cache 友好）**；连续空转改计划受 `LOOP_DETECTED` 拦截（且不误杀参数校验自愈）。
- **分层轻量 Memory 与冲突防投毒**：自动加载仓库规则（`AGENTS.md` / `.agent_rules.md`，带预算截断与二进制/越界软链降级）+ JSONL 结构化历史失败经验（坏行跳过、过期过滤、原生中英文词项 Top-K 匹配）；支持**跨主题高重叠冲突检测**与 `annotate` / `suppress` 双策略，并强制包裹在 User 不可信数据区，严格执行 **`系统安全红线 > 项目规则 > 历史经验`** 优先级铁律。
- **最小安全防护、三级权限与全链路取消清理**：
  - 每次运行克隆任务仓库到独立临时目录（物理排除 `hidden_tests/`），文件读写强过 `resolve(strict=False)` + `is_relative_to(root)` 拦截 `../` 与软链越界；
  - `list_files` 按字典序返回沙盒相对路径，支持深度和条数上限，跳过隐藏测试、缓存目录和越界软链；
  - `local` 模式在超时或取消时终止进程树，并设置 `PYTHONDONTWRITEBYTECODE=1`，避免快速等长修改误读旧 `.pyc`。`docker` 模式从 `Dockerfile.sandbox` 构建镜像，在只读根文件系统和断网容器中运行 pytest，默认限额为 1 CPU、512 MiB 内存和 64 个 PID。真实容器测试检查了断网、配额、只读根目录和超时后零容器残留；
  - `ToolRegistry` 提供统一外层超时兜底（对 `run_pytest` 预留 `+5s` 防取消竞态）、Trace 大输出预览上限（防 270KB 日志撑爆 JSONL）与 30+ 工具按任务相关性 Top-K 菜单裁剪。
- **SWE-bench 风格二阶段验收 + 4 路并发评测**：
  - 事前 `write_guard` 路径归一化拦截改测试，事后运行前后双次核验公开测试 SHA-256 指纹 + 全量 `pytest`；
  - 公开全绿后外部注入 `hidden_tests/` 独立终审，精准揪出硬编码/欠泛化修复（归因标签 `OVERFIT_PUBLIC_TESTS`）；
  - `run_eval_suite` 基于 `asyncio.Semaphore(4)` + `asyncio.Lock` 原子写 `trials.jsonl` + 连续 3 次 0-token 基础设施早停熔断，自动产出分难度（Easy/Medium/Hard）对比表与失败 Bad Case 归因表。
- **Web 控制台与服务**：`GET /` 提供 Claude Code / OpenCode 风格的单文件控制台。可用斜杠命令选择基准任务、模型和沙盒，也可切换 stdio MCP。执行流显示工具结果、逐行 Diff 和悬浮计划。`POST /api/v1/runs/stream` 提供 SSE，`GET /health` 返回服务与 Docker 状态，`GET /api/v1/benchmarks` 返回基准任务。`GET /api/v1/runs` 和 `GET /api/v1/runs/{run_id}` 查询 SQLite 历史。断连后服务回收沙盒、释放并发槽位并更新记录。

![Web 控制台实跑截图（Docker 沙盒 + 逐行红绿 Diff + 折叠统计 + SQLite 历史）](docs/assets/web-console-demo.png)

---

## 3. 真实量化评测与跨模型 A/B 调优数据

### 3.1 DeepSeek `deepseek-chat`：12 题梯度基准 × 2 次（工作集感知折叠三组对照）

基准涵盖 5 Easy（`task_01~05`）+ 4 Medium（`task_06~09`）+ 3 Hard（`task_10~12`，5–6 文件多跳耦合），每组 24 趟（批次 `eval-20261208-053232-ee3d03` & `eval-20261208-054419-c7006f`）：

| 实验组 | 折叠配置 | 整体 Pass@1 | Easy (10) | Medium (8) | **Hard (6)** | **Hard 均 Prompt Tokens** | **Hard Token 节省** | 整体均 Prompt Tokens |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| **Baseline** (`masking_off`) | 关闭折叠 | **100.0% (24/24)** | 100% | 100% | **100.0% (6/6)** | **103,074.2** | Baseline | 47,265.2 |
| **初版固定窗口** (`keep=4`) | 固定计数窗口 | 66.7% (16/24) | 100% | 75.0% | **0.0% (0/6)** ❌ | 44,652.3 *(8 条早停)* | 无效 *(全 `LOOP_THRASHING`)* | 35,523.6 |
| **工作集感知折叠** (`keep=2, files=6`) | 保护 6 活跃源码 + 折 `grep`/已改旧码 | **95.8% (23/24)** | 100% | 87.5% | **100.0% (6/6)** ✅ | **91,634.7** | **-11.1% (-11,440/趟)** ✅ | 49,291.2 (+4.3%) |

> **关键发现**：固定计数窗口 `keep=4` 在 v1 的 3 文件小题上有效（15/15，省 7.7%），但扩到 5–6 文件 Hard 题后立刻因工作集大于窗口坍塌至 **0/6**；升级为**工作集感知折叠**后 Hard 组满血恢复 **6/6 (100%)** 且净省 **11.1%** Prompt Tokens（`task_10` 降 ~30%、`task_12 #2` 从 167k 降至 119k 省 **29%**）——这一设计也与后来走读 `Gemini CLI` 源码看到的 `RETRIEVAL_TOOL_NAMES_EXEMPT_FROM_COLLAPSE` 高度一致。

### 3.2 Qwen `Qwen3.5-122B-A10B`：20 题全量基准 + `hidden_tests/` 隐藏终审 + 4 路并发

基准扩充至 **20 题**（5 Easy + 8 Medium + 7 Hard，`task_01` ~ `task_20`，全量配齐 `hidden_tests/`），4 路并发跑 40 趟（批次 `eval-20261208-060124-989dd1`）：

| 实验组 | 整体 Pass@1（公开+隐藏双过） | Easy (5) | Medium (8) | Hard (7) | 均步数 | 均 Prompt Tokens | 均单趟耗时 | 4 路并发墙钟提速 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`masking_off`** | **95.0% (19/20)** | 80% | **100%** | **100%** | 11.35 | 85,792.9 | 39.63s | 累计 1,792s → 实际 ~8.7m (**3.43×**) |
| **`masking_on` (`keep=2, files=6`)** | **85.0% (17/20)** | 80% | 87.5% | 85.7% | 13.60 | 90,141.2 | 49.97s | 单任务最高省 **53.0%** (`task_13`) / **33.3%** (`task_12`) |

> **隐藏终审实战战果**：20 题实测中，SWE-bench 风格 `hidden_tests/` 真实活捉 **3 趟“公开测试全绿、隐藏测试失败（`OVERFIT_PUBLIC_TESTS`）”**（如 `task_02_ini_parser` 仅修 `#` 注释漏了 `;` 注释），验证了仅靠锁死公开测试无法防止修复欠泛化/硬编码。

---

## 4. 5 类故障注入演练与核心知识沉淀

仓库提供一键确定性故障注入脚本（`scripts/fault_injection.py`），5/5 全部稳定复现并落盘真实 JSONL Trace：
1. **工具超时**：自定义慢工具 `803ms` 统一兜底中止 + `run_pytest` `1238ms` 强杀 Windows 孙进程树；
2. **270KB 超大输出**：上下文头尾截断至 2,000 字符（保住尾部 `AssertionError`），JSONL Trace 预览压至 **4,465 字节（-98.3%）**；
3. **跨主题冲突 Memory**：精准捕获不同 `topic` 下的正反矛盾经验，`suppress` 策略拦截冲突条目仅放行干净经验；
4. **一次挂 30 个工具**：核心常驻 + 相关性 Top-K 裁剪为 10 个，每轮直省 **50.3%** Schema 字符并精准保留任务相关工具；
5. **穿插重读未改文件**：绕过旧纯只读滑窗的重叠重读在第 3 步先发提醒、第 5 步果断 `LOOP_DETECTED` 熔断（且 ≥50% 重叠阈值放行正常翻页衔接）。

**深度技术与面试文档直达**：
- 排障演进实录（含 18 条真实踩坑与 Trace 定位）：[docs/notes/failures.md](docs/notes/failures.md)
- 开源/业界架构对照（`mini-swe-agent` + `Gemini CLI` 真实源码 + `Claude Code` 官方架构）：[docs/notes/harness_reading.md](docs/notes/harness_reading.md)
- Session / Memory / RAG 边界与选型笔记：[docs/notes/session_memory_rag.md](docs/notes/session_memory_rag.md)
- 面试 5 大挖坑点与三层防反杀手册（100% 绑定本仓库真实代码与 Trace）：[docs/interview/hooks.md](docs/interview/hooks.md)

---

## 5. 目录结构

```text
src/agent_harness/
  config.py          # 双 API（DeepSeek / Qwen）强类型配置、SecretStr 脱敏与全部护栏开关
  schemas.py         # 核心协议契约（Role / StopReason / ToolCall / ToolResult / TraceEvent）
  trace.py           # 单行追加 + 立即 flush 的 JSONL Trace 写入器（支持实时回调）
  cli.py             # doctor / run / eval（支持并发与分层）/ serve 命令行入口
  sandbox/           # local 临时副本 / Docker 测试容器、路径校验、超时和取消清理
  tools/             # list_files 等 5 个内置 Pydantic 工具、三级权限、工具筛选、stdio MCP
  plan/              # PlanState 结构化白板、update_plan 动态重规划工具
  memory/            # AGENTS.md 项目规则加载、JSONL 失败经验检索、跨主题冲突检测与 suppress 策略
  context/           # 40%/60% 头尾截断、工作集感知 Observation Masking、尾部钉 Plan 白板
  loop/              # 异步 AgentLoop、LLMClient 协议、分类退避重试、SHA-256+pytest 验证器
  evals/             # 20 题基准加载、SWE-bench hidden_tests 终审、Semaphore 并发与归因报告器
  server/            # FastAPI POST SSE、aiosqlite 历史、static/index.html 单文件控制台
Dockerfile.sandbox    # Docker 双模式沙盒的 Python 3.11 / pytest 镜像
benchmarks/          # 20 个梯度多文件任务仓（task_01 ~ task_20，全配 tests/ + hidden_tests/）
scripts/             # fault_injection.py（一键运行 5 类确定性故障注入演练）
tests/               # 62 项自动化测试，含真实 Docker、stdio MCP 与 Uvicorn TCP
docs/                # failures.md、harness_reading.md、session_memory_rag.md、hooks.md、reviews.md
```

---

## 6. 本地环境与一键复现命令

使用 Python 3.11 或更新版本。安装项目及服务、测试依赖后，可在 conda 的 `agentforge` 环境运行以下命令。

```powershell
# 1. 安装依赖，首次运行时复制模板并填写模型 API Key
python -m pip install -e ".[dev,service]"
if (-not (Test-Path -LiteralPath .env)) { Copy-Item .env.example .env }

# 2. 启动 Docker 后构建镜像，再运行全量 62 项测试
docker build -f Dockerfile.sandbox -t agent-harness-sandbox:py311 .
python -m pytest -v

# 3. 环境与双 API 配置自检（API Key 自动脱敏）
python -m agent_harness.cli doctor

# 4. 一键运行 5 类确定性故障注入演练（落盘 5 份 Trace 与汇总 JSON）
python scripts/fault_injection.py --output-dir runs/fault_injection

# 5. 在单个仓库上运行 Coding Agent（支持 --use-mcp / --no-plan / --no-memory / --no-masking）
python -m agent_harness.cli --provider deepseek run `
  --repo benchmarks/task_06_invoice_ledger `
  --task "阅读 AGENTS.md、源码与测试，修复账单精度、折后计税与锁定汇率退款 Bug，确保 pytest 通过" `
  --sandbox docker --auto-approve-pytest

# 6. 一键复现 20 题 × 4 路并发 A/B 评测（含 SWE-bench hidden_tests 终审与工作集感知折叠）
python -m agent_harness.cli --provider qwen eval `
  --repeats 1 --ab --concurrency 4 --max-steps 25 `
  --sandbox docker --keep-recent-tools 2 --working-set-files 6 -y

# 7. 启动 Web 控制台
python -m agent_harness.cli serve --host 127.0.0.1 --port 8000 --max-concurrency 4
```

启动后访问 [本地控制台](http://127.0.0.1:8000)。输入 `/bench` 选择任务，或用 `/options` 填写仓库路径。`/sandbox` 切换 `local` 和 `docker`，`/mcp` 切换 stdio MCP。默认沙盒为 `local`，可在 `.env` 中通过 `AGENT_SANDBOX_MODE` 调整。
