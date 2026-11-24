# AI Agent 实习冲刺路线图（`agent-harness-lab`）

> **核心目标**：研二（2028 届），已在小公司实习 1 个月。用 **3 周高密度冲刺**完成可演示、可量化、可深挖的 Coding Agent 项目，于 **`2026-12-10` 前后开投第二段 Agent 应用/开发日常实习**，在 **2027 年 3 月暑期实习投递前积累两段实习**；随后通过 W4–W6 边投边升级简历亮点。长期目标（Agentic RL 算法岗）暂缓，待暑期实习有着落后再启动。

---

## 一、目标画像、环境约束与技术红线

### 1. 个人画像与本地环境
- **当前阶段**：计算机专业研二（3 年制，2028 届），已有 1 个月小公司实习经历，目标是 12 月中旬开投第二段日常实习。
- **工作区与仓库**：`D:\project\agent\agentStudy1124`（唯一贯穿项目 `agent-harness-lab`：在受控环境中读代码、检索、编辑并跑 `pytest` 修复 Bug）。
- **本地开发条件**：Windows（已装 Docker），直接复用现有 conda 环境 **`agentforge`**（`D:\IDE\Anaconda3_2022_10\envs\agentforge`，Python 3.11.16，已配齐 `pydantic v2 / openai / httpx / fastapi / uvicorn / sse-starlette / aiosqlite / mcp / pytest / python-dotenv`），个人 DeepSeek API（OpenAI 兼容接口；严禁将公司 Key/数据带入个人项目，`.env` 必须加入 `.gitignore`）；笔记统一存在本地 `docs/notes/`。
- **核心学习定位**：代码由 AI 高效编写，**你的核心职责是彻底看懂实现细节、能口头讲清每个设计取舍与数据流，并抗住面试官的项目深挖与故障排查追问**。

### 2. 硬性技术红线
1. **核心组件原生实现**：`Agent Loop`、工具注册与容错自愈、上下文管理、评测模块（Evals）必须使用原生 Python（3.11+）+ `Pydantic v2` + `asyncio` 实现。
2. **允许使用官方与轻量标准库**：允许按需使用官方 LLM SDK（如 `openai` 兼容 DeepSeek）、官方 **MCP SDK**、`FastAPI`、`SQLite / JSONL`、`pytest`。
3. **LangGraph 边界**：不进入主线依赖；仅用于 **W3（1 天概念对比笔记）** 与 **W7+（实现独立对照版本，在同一评测集上与原生实现定量比较）**。
4. **投递不推迟原则**：**`12/10` 前后准时开投**，不因后续 W4–W6 新增内容推迟投递；每完成一项增量里程碑，立刻同步更新 `README.md` 和简历中的“项目亮点”。

---

## 二、第一部分：3 周冲刺期（`2026-11-24 ~ 12-14`，冲 12/10 开投）

> **节奏总览**：每周聚焦 1 个高含金量交付节点；Pydantic v2 与 Python `asyncio` 等工程特性直接融入 W1 代码讲解中吸收，不单独浪费一周热身。

### W1（`2026-11-24 ~ 11-30`）：命令行版 Coding Agent（核心闭环）
- **项目交付**：
  - **仓库与日志基建**：W1 第一天 `git init` 并创建公开 GitHub 仓库（配置 `.gitignore` 屏蔽 `.env`），**每完成一个模块提交一次 git**；同步建立并持续维护 `docs/notes/failures.md` 踩坑日志（按 **现象 / Trace 定位 / 根因 / 修复** 记录），沉淀为 W3 面试素材。
  - 原生异步 `Agent Loop`（步数上限熔断 + 费用/Token 预算熔断 + 死循环检测）。
  - 基于 `Pydantic v2` 的工具注册中心，实现 4 个核心工具：`read_file`、`grep`、`edit_file`、`run_pytest`。
  - **最小安全防护**：每次运行先把任务仓库复制到临时目录隔离执行；文件工具做路径白名单校验（严格解析真实路径，禁止访问工作目录外，包括 `../` 路径穿越）；`run_pytest` 超时后强制结束整个进程树（特别注意 Windows 下子进程残留问题，如 `taskkill /T /F` 或等价进程树清理）。
  - **参数报错回传自愈**：模型输出非法 JSON 或缺参时不崩溃，将结构化 `ValidationError` 回传给模型自动纠错（带重试上限）。
  - 结构化 **JSONL Trace** 日志（记录每步输入/输出、工具耗时与退出码、Token 与费用）。
- **验收标准**：命令行一键运行，能在临时隔离目录中自主排查并修好至少 1 个带 Bug 的小型 Python 仓库（`pytest` 从失败变为全绿），路径穿越与超时进程树清理均通过测试，且能通过 Trace 讲清每一步执行链路。
- **本周八股清单**：
  - Python `asyncio` 事件循环机制、协程 vs 线程 vs 进程、为什么协程里不能用同步阻塞 I/O。
  - Agent 核心机制：ReAct 范式、Function Calling / Tool Use 底层交互协议、结构化输出（JSON Schema / Pydantic 校验）。
- **面试深挖题（5 道）**：
  1. 你的原生异步 `Agent Loop` 完整执行流程是怎样的？一次请求从用户输入到最终输出，消息列表里具体新增了哪些 Role 的消息？
  2. 模型调用工具时经常出现参数类型错、缺字段或胡编参数，你的自愈机制怎么设计的？如何防止自愈变成无限死循环？
  3. 为什么要同时做步数熔断和费用熔断？你是怎么检测 Agent 陷入“换着花样重复读同一个文件”这种死循环的？
  4. 你的 `edit_file` 和 `run_pytest` 工具在执行失败或超时时，分别把什么信息回传给模型？为什么不直接把原始异常抛出去？
  5. 如果线上某次任务没修好 Bug，你如何通过自己的 JSONL Trace 快速定位是“工具没调对”、“代码改错了”还是“结果没存进上下文”？

---

### W2（`2026-12-01 ~ 12-07`）：上下文优化 + 服务化 + MCP + 基线评测
- **执行优先级（时间紧张时严格按此顺序保核心）**：
  > **`评测与 A/B` > `上下文管理` > `MCP` > `SSE` > `SQLite`**（若本周时间来不及，**`SQLite` 会话持久化可顺延挪到 W4**，绝不阻塞 W2 评测与 W3 开投）。
- **项目交付**：
  - **基线量化评测与首次 A/B（最高优）**：由 **AI 批量生成 10 个任务仓库**（每个包含小模块 + 隐藏 Bug + 对应 `pytest` 测试），每条运行 **3 次（10×3）**，计算 **`Pass@1`**、平均 Token 与延迟，并完成 **1 次 A/B 对照实验**（如“是否开启旧输出折叠”对比）。**统计口径**：A/B 实验以 **Token 成本、延迟**为主要对比指标；成功率（`Pass@1`）同时报告，但明确注明“10 条任务样本量小，成功率差异可能受随机波动影响”。
  - **上下文管理**：大工具输出头尾截断 + 历史旧工具输出折叠（Observation Masking），控制长程任务 Token 膨胀。
  - **标准 MCP 接入**：使用官方 **MCP SDK** 封装 1 个独立 MCP Server（如代码检索或仓库信息工具），并接入主 Agent 调度。
  - **后端服务化**：使用 `FastAPI + SSE` 暴露流式接口，推送思考/工具调用/终态事件；处理客户端断连清理。
  - **会话持久化（可按需挪至 W4）**：基于 `SQLite` 实现多轮会话消息与运行状态持久化，支持按 `session_id` 恢复继续执行。
  - **提前启动简历初稿 & 持续记坑**：**W2 末即开始撰写简历初稿**（填入 W1–W2 项目框架与首批 A/B 指标占位/初版数据），并继续向 `docs/notes/failures.md` 补充踩坑记录。
- **验收标准**：输出 10×3 基线指标表与 1 份 A/B 对比结果（明确 Token/延迟主指标与成功率小样本说明）；MCP Server 与 FastAPI SSE 可正常调用（SQLite 视进度完成或标记挪至 W4）；简历初稿已起草。
- **本周八股清单**：
  - 上下文工程（截断、Observation Masking、摘要取舍、KV/Prefix Cache 静态前缀常识）与 Memory（短期会话记忆 vs 长期记忆）。
  - MCP（Model Context Protocol）架构（Host / Client / Server、stdio vs SSE 传输）与工具权限/安全边界。
  - 后端通信：SSE vs WebSocket 选型对比、HTTP 长连接与状态码、超时重试与幂等基础。
  - Agent 评测基础：为什么传统单测不够、确定性 Verifier、`Pass@1` 与 `Pass^k` 的含义区别。
- **面试深挖题（5 道）**：
  1. 你在上下文管理里用了旧输出折叠（Observation Masking）和截断，为什么没有直接用 LLM 做历史摘要？两者在成本、信息保留和缓存命中上有什么取舍？
  2. 你是怎么做 10×3 评测和那次 A/B 实验的？为什么每条任务要跑 3 次而不是 1 次？A/B 结果里成功率、Token 和延迟分别有什么变化？
  3. 为什么你的 Agent 服务选了 FastAPI + SSE 而不是 WebSocket？如果前端中途关闭页面断开 SSE，你的后端是怎么感知并停止调模型防烧钱的？
  4. 你基于 SQLite 做会话持久化时，表结构是怎么设计的？如果同一个 `session_id` 并发收到两个请求怎么避免状态覆盖？
  5. 你用官方 MCP SDK 封装 MCP Server 时，MCP 相比你 W1 手写的本地函数工具多了哪些收益和开销？什么场景值得上 MCP？

---

### W3（`2026-12-08 ~ 12-14`）：交付封装 + LangGraph 速通 + 🚩 12/10 前后开投
- **项目交付**：
  - **高质量 `README.md`**：包含清晰的系统架构图（ASCII / Mermaid）、W2 真实评测量化指标表（10×3 基线 + A/B 对比，标注 Token/延迟主指标及小样本说明）、以及一键复现运行与评测命令。
  - **简历定稿与投递**：在 W2 末简历初稿基础上精修定稿（整合第一段小公司实习 + `agent-harness-lab` 量化亮点 + `docs/notes/failures.md` 提炼的真实排错故事），**🚩 于 `12/10` 前后正式开始投递第二段 Agent 应用/开发日常实习**。
  - **1 天速通 LangGraph**：学习 LangGraph 核心概念（`StateGraph`、状态 Reducer、条件边、`Checkpointer`、Human-in-the-Loop），结合自身原生实现写出对比笔记 `docs/notes/langgraph_vs_native.md`。
- **验收标准**：陌生环境按 README 可一键跑通 Demo 与评测；能脱稿 5 分钟讲清项目架构、量化实验结论及自研 vs LangGraph 的工程取舍；简历已发出首批投递。
- **本周八股清单**：
  - RAG 基础（切分、Embedding、召回 + Rerank、混合检索）与 Agentic RAG（按需检索、引用证据核验）。
  - LLM 基础速通（Transformer 结构、Self-Attention、KV Cache 概念、Temperature / Top-p 采样参数、幻觉与上下文长度退化）。
  - 简历项目 STAR 表达与常见反问/压力面应对话术。
- **面试深挖题（5 道）**：
  1. 市场上这么多现成框架（比如 LangGraph），你为什么坚持原生手写核心 Agent Loop？如果让你用 LangGraph 重写当前项目，哪些模块能简化、哪些地方会失去控制力？
  2. 如果面试官质疑“你只有 10 条评测任务，怎么证明 A/B 优化不是随机波动？”，你会如何客观回应并说明下一步评测演进计划？
  3. 如果要把你现在的 Coding Agent 扩展到大型代码库（几百个文件），单靠 `grep` 和 `read_file` 会遇到什么瓶颈？你会怎么引入代码检索（RAG）或索引？
  4. 你在第一段实习和这个个人项目之间，有哪些共通的工程坑或能力迁移？你做过最难定位的一次 Agent 失败案例是什么？
  5. 如果当前服务要从个人 Demo 升级为团队内部多人同时使用的工具，你会按什么优先级补齐安全隔离、并发限流、成本监控和权限审批？

---

### 贯穿冲刺期的面试硬件
- **LeetCode Hot 100**：每天固定 **1–2 题**（优先刷透链表、二叉树、滑动窗口、哈希、双指针、动态规划、回溯/BFS）。
- **核心八股总清单**（按 W1–W3 分散消化并在 W3 串联复盘）：
  - **Agent 专项**：ReAct、Function Calling、MCP、Memory、上下文工程（截断/折叠/摘要/静态前缀）、Agent 评测（Verifier / Pass@1 / Pass^k / 错误归因）。
  - **RAG 专项**：基础流水线、混合检索与 Rerank、Agentic RAG 与幻觉/引用核验。
  - **LLM 基础**：Transformer、Attention、KV Cache 直觉、采样参数与上下文退化。
  - **Python 与后端**：`asyncio` 事件循环与异步阻塞、FastAPI 并发模型、SSE vs WebSocket、HTTP 基础与接口幂等。

---

## 三、第二部分：投后增量冲刺期（`W4–W6`，`2026-12-15 ~ 2027-01-04`）

> **核心原则**：**12/10 开投绝不等待本阶段**；边投递面试边推进 W4–W6，**每完成一项立刻同步更新 `README.md` 与简历中的“项目亮点”**，持续抬高面试筹码。

### W4–W5（`2026-12-15 ~ 12-28`）：M4 深度评测与归因闭环
- **项目交付**：
  - 将评测集扩展至 **15–20 条**含 Bug 小型仓库任务（覆盖边界报错、跨文件修改、误导信息等），每条多次采样统计 `Pass@1`、`Pass^k` 与成本/延迟。
  - 确定性 Verifier（防 Agent 修改测试文件作弊）+ 引入 **LLM-as-a-Judge** 评估排查路径质量，并用人工标注子集计算 **Cohen's Kappa** 校准裁判一致性。
  - 按标准 6 类故障标签完成失败归因统计：`PLANNING_ERROR`、`TOOL_SCHEMA_HALLUCINATION`、`CONTEXT_LOSS`、`PREMATURE_STOP`、`SANDBOX_TIMEOUT`、`VERIFIER_HACK`。
  - 基于归因结果做 **1 次定向架构优化**，并用 A/B 对照实验验证收益。
- **同步动作**：将“15–20 条评测集 + Kappa 校准裁判 + 故障归因定向优化 A/B 提升”更新至 `README.md` 与简历亮点。
- **面试深挖重点**：如何避免 LLM-as-a-Judge 自嗨？Cohen's Kappa 低了怎么排查？遇到 Agent 改单测作弊（Reward Hacking）怎么防？

### W6（`2026-12-29 ~ 2027-01-04`）：Subagent 上下文隔离与对比实验
- **项目交付**：
  - 实现**上下文隔离的代码探索子 Agent（Read-only Subagent）**，通过强类型 Handoff 契约向主 Agent 返回精简定位结果，附带最大深度与预算熔断。
  - 在同一 15–20 条评测集上完成 **单 Agent vs 主从 Subagent 对比实验**（对比任务成功率、总 Token 消耗与端到端延迟），提炼清晰的多智能体选型临界点。
- **同步动作**：将“Subagent 上下文隔离 + 单 vs 多 Agent 消融实验数据”更新至 `README.md` 与简历亮点。
- **面试深挖重点**：为什么很多场景 Multi-Agent 反而不如单 Agent？你如何解决主从之间的“传话失真”和子 Agent 预算失控？

---

## 四、第三部分：后续阶段提纲（`W7 及以后` / 第二段实习期间，不排具体日期）

> 按以下顺序弹性推进，节奏服务于第二段日常实习与 **2027 年 3 月暑期实习投递**：

1. **LangGraph 对照版本**：新建独立对照模块/分支，用 LangGraph 复现核心 Coding Agent 工作流，并在同一 15–20 条评测集上定量对比原生 Harness 与 LangGraph 在代码复杂度、可控性、延迟与调试成本上的差异（仍不进入主线依赖）。
2. **Docker 安全沙盒**：抽象可替换 `SandboxBackend`（本地 Windows 走 Docker 容器实现断网、受控目录挂载、CPU/内存/超时强杀，兼顾无 Docker 环境的受限子进程回退）。
3. **`VerifiableEnv` 可验证环境**：将沙盒与防作弊 Verifier 封装为异步 `reset(task_spec)` / `step(action)` 接口，支持多路并发 Rollout 并导出带 Reward 标注的标准轨迹数据集。
4. **算法底座线与 Colab GRPO 实训（暑期实习有着落后再启动）**：系统补齐 Transformer/Attention/PPO/DPO/GRPO/RLVR 理论与核心论文（ReAct、SWE-agent、τ-bench、DeepSeek-R1 等），在 Google Colab（T4 16GB）上基于自有 `VerifiableEnv` 轨迹用 `Qwen 0.5B–1.5B + LoRA + TRL GRPOTrainer + Loss Masking` 完成 `SFT → GRPO` 实训并阅读 `verl` 源码。

---

## 五、总进度追踪清单

### 3 周冲刺期（目标 `12/10` 前后开投）
- [x] 更新冲刺版 `ROADMAP.md` 与 `MENTOR_RULES.md`
- [ ] **W1（`11/24 ~ 11/30`）**：`git init` + 公开 GitHub 仓库 + `docs/notes/failures.md` + 命令行版 Coding Agent（异步 Loop + 4 个 Pydantic 工具 + 最小安全防护 + 自愈 + 熔断 + JSONL Trace）
- [ ] **W2（`12/01 ~ 12/07`）**：按优先级推进（10×3 评测与 A/B > 上下文折叠 > MCP > FastAPI/SSE > SQLite[可挪 W4]）+ **W2 末起草简历初稿**
- [ ] **W3（`12/08 ~ 12/14`）**：README（架构图+指标+一键复现）+ 精修简历 + LangGraph 1 天对比笔记 + **🚩 `12/10` 前后开投**

### 投后增量冲刺期（边投边更 README 与简历亮点）
- [ ] **W4–W5（`12/15 ~ 12/28`）**：M4 深度评测（15–20 条任务 + Kappa 校准 Judge + 6 类故障归因 + 定向优化 A/B）
- [ ] **W6（`12/29 ~ 2027-01-04`）**：Subagent 上下文隔离探索 + 单 vs 主从对比实验

### 后续阶段提纲（`W7+` / 第二段实习期间）
- [ ] LangGraph 同评测集对照版本
- [ ] Docker 沙盒隔离后端
- [ ] `VerifiableEnv` 并发 Rollout 环境
- [ ] 算法底座线与 Colab GRPO 实训（暑期实习有着落后启动）

### 面试硬件（持续打卡）
- [ ] LeetCode Hot 100（每日 1–2 题）
- [ ] 八股全清单复盘（Agent / RAG / LLM 基础 / Python `asyncio` / SSE）
