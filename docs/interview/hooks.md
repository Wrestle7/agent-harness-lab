# 面试挖坑点与三层防反杀手册（`hooks.md`）

> **铁律（防反杀红线）**：本文档每一条挖坑点均严格绑定本仓库中**真实跑过的代码、Trace 轨迹与 DeepSeek 实测评测数据**，绝不写未验证的空洞概念。每条统一按 **常规题怎么答 → 顺带抛的一句引子 → 面试官连追 3 层时的对应答法** 组织。

---

## 挖坑点 1：只限制最大步数只能兜底，真正难的是识别“看起来在执行但任务没推进”

- **绑定证据**：
  - 代码：`src/agent_harness/loop/engine.py`（`_canonicalize_call`、`_detect_loop_pattern`）
  - 实测 Trace：`fault-loop-001`（JSON 键序变化判重）、`eval-20261129-113906-f9c76b-masking_on-task_03_lru_cache-t1.jsonl`（真实 3 文件换着行号循环重读跑满 20 步）
  - 回归单测：`test_agent_loop_detects_periodic_three_file_thrashing_and_line_range_reread`、`test_read_only_window_allows_non_overlapping_pages`。故障注入场景 5 覆盖穿插 `run_pytest` 的重复读取。

### 1. 常规题怎么答（如：“你的 Agent Loop 怎么防死循环和控成本？”）
我把主循环做成带显式终态 `StopReason` 的有限状态机，设了 4 道熔断：最大步数（`max_steps=20`）、费用上限（`max_cost_usd`）、连续参数校验错上限（`VALIDATION_EXHAUSTED`）和重复调用检测（`LOOP_DETECTED`）。

### 2. 顺带抛的一句引子
> “不过实测下来，**`max_steps` 其实只能做最后兜底，真正难拦的是模型‘看起来每步都在调工具，但任务原地空转没推进’**——我们在跑 DeepSeek 评测时就真实撞到过一次 3 文件循环重读，绕过了初版的连续判重。”

### 3. 面试官连追 3 层时的对应答法
- **第 1 层追问：“具体是什么场景绕过了你初版的重复检测？”**
  - 答：初版只比对相邻两轮（`A-A-A`），并且先用 `json.dumps(..., sort_keys=True)` 消除了 JSON 键序差异。但在 DeepSeek 评测 `task_03_lru_cache` 时，模型按 `src/cache.py → tests/test_cache.py → src/stats.py` 做 **3 步周期交替重读**，而且每次还把 `end_line` 从 80 改成 60，完全绕过了 1 步精确判重，白烧 20 步才触发 `max_steps`（6.2 万 tokens）。
- **第 2 层追问：“后来你怎么升级检测算法的？不怕误杀正常的多文件阅读吗？”**
  - 答：先检测精确重复和 2–3 步周期，再看最近 6 轮的无进展调用。同一文件只有在本次行区间与此前区间重叠达到本次读取长度的 50% 时才累计频次。连续读 `1–200`、`201–400`、`401–600` 会继续执行，交替重读三份文件的回归用例仍在第 6 步停止。另一条检测跨越穿插的 `run_pytest`，并在文件成功修改后清空该文件的重读记录。只改计划的轮次按成功执行次数计数，参数校验失败可以重试。
- **第 3 层追问：“如果模型每轮都在改代码但改来改去测试总不通过，怎么进一步识别无推进？”**
  - 答：更进一步要做**状态进展检测（No-Progress Detection）**——比如追踪工作区文件的 SHA-256 集合（抓出改回去又改回来的状态回环）以及 `pytest` 失败用例数是否单调下降；同时在工程上我更优先解决引发重读的**上游根因**（那次 3 文件抖动本质上是上下文折叠窗口设太小导致的，调大窗口后复测 15/15 全过，根本不再触发死循环）。

---

## 挖坑点 2：旧输出折叠（Observation Masking）vs 摘要压缩——以及我们在真实 A/B 中踩出的 Context Thrashing

- **绑定证据**：
  - 代码：`src/agent_harness/context/manager.py`（`truncate_head_tail`、`ContextManager.prepare_messages_for_llm`）
  - 真实 A/B 数据（DeepSeek `deepseek-chat`，5 任务 × 3 次 = 15 趟/组）：
    - Baseline `masking_off`（`eval-20261129-113906-f9c76b`）：**Pass@1 100% (15/15)**，均步 4.80，均 Prompt Tokens **14,003.4**，均延迟 **7.17s**；
    - 初版 `masking_on (keep=2)`（同批次）：**Pass@1 53.3% (8/15)**，均 Prompt Tokens **34,505.7 (+146%)**（`task_01` 虽省 43.5%，但 3 文件任务 `task_03`/`task_05` 全 0/3 抖动）；
    - 调优 `masking_on (keep=4)`（`eval-20261129-115259-7667d8`，commit `140f1fb`）：**Pass@1 100% (15/15)**，均步 4.87，均 Prompt Tokens **12,926.5 (-7.7%)**（`task_01` 省 29.7%），均延迟 **6.62s (-7.7%)**。
  - v2 DeepSeek 12 题 × 2 次。固定窗口的 Hard 组通过 0/6，工作集感知折叠恢复到 6/6。相对关闭折叠的基线，Hard 组平均 Prompt Tokens 下降 11.1%。
  - v2 Qwen 20 题、4 路并发（`eval-20261208-060124-989dd1`）。关闭折叠通过 19/20，开启折叠通过 17/20，平均 Prompt Tokens 分别为 85,792.9 和 90,141.2。隐藏终审共发现 3 趟公开测试全过、隐藏测试失败。

### 1. 常规题怎么答（如：“你的 Coding Agent 上下文越跑越长怎么管理？”）
单条大输出保留 40% 的开头和 60% 的结尾，尽量保住 `pytest` 末尾的报错。多轮历史默认保留最近 2 条工具输出，并额外保护 6 个活跃文件的读取结果。符合折叠条件的旧正文替换为单行占位符，保留消息与 `tool_call_id`。

### 2. 顺带抛的一句引子
> “选折叠而不是调 LLM 做摘要压缩，除了省一次调用延迟、防摘要吃掉行号报错外，**其实折叠也有一个很隐蔽的坑——保护窗口如果小于任务的工作集大小，会直接引发类似操作系统的 LRU 抖动（Context Thrashing）**，我们第一次跑 5×3 A/B 就真踩到了。”

### 3. 面试官连追 3 层时的对应答法
- **第 1 层追问：“怎么发现的？数据前后变化多大？”**
  - 答：第一次跑 DeepSeek 5×3 A/B 时，初版把 `keep_recent_tool_messages` 设成 `2`。结果整体反而是负优化：关闭折叠 15/15 全过（均 14,003 Prompt Tokens），开启折叠反而掉到 8/15（53.3%），均 Token 飙到 34,505。拆 Trace 一看，2 文件的 `task_01` 其实大省了 43.5% Token，全崩在 3 文件的 `task_03_lru_cache` 和 `task_05_task_dag`——读第 3 个文件就把第 1 个刚读的源码折掉了，加上占位符写着“如需原文请重新调用”，直接诱发 `A→B→C→A→B→C` 无限重读。把窗口调到 `4` 并改掉诱导措辞后复测，**`Pass@1` 立刻回到 15/15 (100%)，平均 Prompt Tokens 净降 7.7%，延迟降 7.7%**。
- **第 2 层追问：“你们才 5 个任务，7.7% 的 Token 降幅和 100% 成功率有说服力吗？”**
  - 答：v2 已在 12 题 DeepSeek 和 20 题 Qwen 上做了对照。DeepSeek Hard 组从固定窗口的 0/6 恢复到 6/6，相对关闭折叠省了 11.1% Prompt Tokens。Qwen 全量样本开启折叠后从 19/20 降到 17/20，平均 Prompt Tokens 也上升。两组结果保留模型、难度和成功率，避免只用单题节省比例判断收益。
- **第 3 层追问：“每步把旧消息改成占位符，不会破坏服务端的 Prefix Cache（前缀缓存）命中率吗？”**
  - 答：会的，这是按步折叠的经典权衡——每轮把窗口边界的一条旧输出改写，都会让该位置之后的前缀哈希失效，降低 KV Cache 命中率。工业界高吞吐优化通常采用**“分批/滞后折叠”**（比如攒满 5 轮一次性折叠前面整段，而不是每步微调前缀），或者等上下文超过阈值才触发一次清理，在缓存命中率和 Token 压缩之间取平衡。

---

## 挖坑点 3：工具与 LLM 报错必须分类处理——以及真实 502 踩出的“双层重试放大”坑

- **绑定证据**：
  - 代码：`src/agent_harness/loop/errors.py`（`ErrorCategory`、`call_llm_with_retry`、`execute_write_with_state_probe`）、`src/agent_harness/loop/llm.py`（`AsyncOpenAI(max_retries=0)`）、`src/agent_harness/tools/builtin.py`（`edit_file` 写超时状态探针）
  - 实测 Trace：`eval-20261129-111148-aacf31-masking_off-task_01_rate_limiter-t1.jsonl`（真实 502 网关故障暴露单趟 70 秒重试放大）
  - 单测：`tests/test_verifier_and_errors.py`（429 指数退避 vs 400 零重试、写超时 3 种探针状态）

### 1. 常规题怎么答（如：“Agent 运行中调大模型或调工具报错了，你怎么处理？”）
我没把异常一锅炖，而是按可恢复性建了 4 类 Error Taxonomy：① 参数校验/编辑未命中/路径越界 → 封装 `ToolResult(ok=False)` 回传给模型自愈（带连续上限）；② 网络超时/429 限流/5xx → 指数退避重试；③ 400 协议错/401 鉴权错 → 零重试直接停止；④ 写操作超时 → 先查状态探针再决定，防重复副作用。

### 2. 顺带抛的一句引子
> “做退避重试时我们还真踩过一个挺隐蔽的线上坑——**测试课题组 Qwen 服务碰上 502 时，单趟居然空等了 70 秒，查 Trace 才发现是 SDK 隐藏重试和我们自研重试发生了乘法放大**。”

### 3. 面试官连追 3 层时的对应答法
- **第 1 层追问：“双层重试放大具体是怎么发生的，你怎么从 Trace 定位出来的？”**
  - 答：我们在 `call_llm_with_retry` 里设的是 `0.5s → 1.0s → 2.0s` 退避，但那次真实 502 Trace 里每两次 `llm_retry` 之间竟隔了 **17 秒**。一查源码才发现官方 `AsyncOpenAI` 默认内置了 `max_retries=2`，叠加我们外层的 `max_retries=3`，单次 `step=1` 实际悄悄发了 $(1+2)\times(1+3)=12$ 次 HTTP 请求，而且 SDK 内层重试对 Trace 完全不可见。修复很干脆：`AsyncOpenAI(..., max_retries=0)` 把重试权和可观测性 100% 收归自研层，同时给评测引擎加上连续 3 次 0-token 基础设施错的批次级早停熔断。
- **第 2 层追问：“你提到写操作超时先查状态探针，具体怎么落地、怎么防重复副作用？”**
  - 答：写操作超时就像转账超时——可能已经落盘了只是返回慢，盲目重跑会造成重复修改。在 `edit_file` 里我封装了 `execute_write_with_state_probe`：触发超时后不直接重试，而是回读目标文件字节比对——如果已经等于目标内容（`applied`）直接报成功绝不重写；如果仍等于原始内容（`not_applied`）才报告可安全重试；如果只写了半截（`uncertain`）则强制要求模型先 `read_file` 看现状。如果是远端写接口，生产上则会配幂等键（Idempotency Key）加状态查询接口。
- **第 3 层追问：“你们对 400 协议错直接零重试，什么情况下最容易触发 400，怎么从源头预防？”**
  - 答：Coding Agent 最容易触发 400 的就是多工具调用时 `messages` 协议没对齐——比如模型一条 `assistant` 消息发了 2 个 `tool_calls`，如果漏回 1 条 `role="tool"`、删了旧工具消息、或者不同轮次的 `tool_call_id` 撞车，下轮调 API 必报 400。我们在源头上做了三道防线：① `engine.py` 严格先追加 `assistant(tool_calls)` 再顺序补齐全部 `tool_call_id`；② `llm.py` 对自部署模型省略 `tc.id` 时用 `uuid4` 生成全局唯一 ID 防止跨轮撞车；③ `ContextManager` 折叠旧输出只替换 `content` 绝不删消息。

---

## 挖坑点 4：用 `pytest` 判断完成与防作弊——以及 1 秒内等长修改撞出的 CPython `.pyc` 旧缓存坑

- **绑定证据**：
  - 代码：`src/agent_harness/loop/verifier.py`（`make_no_test_edit_guard`、`TestIntegritySnapshot`、`PytestCompletionVerifier`）、`src/agent_harness/sandbox/workspace.py`（`DEFAULT_IGNORE_NAMES` 物理排除 `hidden_tests`）、`src/agent_harness/evals/runner.py`（`run_hidden_tests_holdout` 二阶段终审与 `OVERFIT_PUBLIC_TESTS` 归因）、`src/agent_harness/sandbox/process.py`（`PYTHONDONTWRITEBYTECODE=1`）
  - 实测 Trace 与评测：`fault-verifier-001`；`eval-20261208-060124-989dd1`（20 题 Qwen 4 路并发实测，隐藏测试真实抓出 3 趟公开全绿但隐藏失败的 `OVERFIT_PUBLIC_TESTS`，如 `task_02_ini_parser` 与 `task_07_event_bus`）
  - 回归单测：`tests/test_verifier_and_errors.py`、`tests/test_evals.py::test_hidden_tests_catch_public_overfitting_and_concurrent_runner_preserves_integrity`

### 1. 常规题怎么答（如：“你怎么判断 Coding Agent 真正把 Bug 修好了，而不是嘴上说完成了？”）
不信任模型口头宣称“已完成”，而是在主循环出口外挂独立验证器 `PytestCompletionVerifier`：模型不调工具想交卷时，系统先核对开局拍下的测试文件 SHA-256 指纹快照，再独立运行全量 `pytest`；只有“测试零篡改且 `pytest` 退出码为 0”才放行 `COMPLETED`，未通过就把真实报错打回给模型继续修。

评测可通过 `--sandbox docker` 在同一模式下运行公开验收和隐藏终审。容器使用 `--network none` 和 `--read-only`，挂载本次运行的临时副本，并限制 CPU、内存与 PID 数量。pytest 缓存进入容器临时目录，超时或断连会强制移除容器。

### 2. 顺带抛的一句引子
> “把 `pytest` 验收和防作弊塞进闭环时，除了要堵住模型绕路改测试（Reward Hacking），**我们还真实踩过一个特别隐蔽的 CPython 底层坑——Agent 在 1 秒内把 `a - b` 改成等长的 `a + b`，二次 `pytest` 验收居然误读旧 `.pyc` 缓存报了假失败**。”

### 3. 面试官连追 3 层时的对应答法
- **第 1 层追问：“你怎么防止 Agent 修改测试文件作弊？如果它绕过 `edit_file` 呢？”**
  - 答：做了事前 + 事后双保险。事前在 `ToolRegistry` 写入权限门挂载 `make_no_test_edit_guard`，先经 `sandbox.resolve_path()` + `to_relative_posix()` 归一化路径再判定测试文件（`tests/**`、`test_*.py`、`conftest.py` 等），堵住 `./tests/` 或 `src/../tests/` 绕过；事后在沙盒启动时给全部测试文件拍 **SHA-256 快照**，在独立跑 `pytest` **之前和之后各复核一次**——哪怕模型在源码里写坏代码借 `run_pytest` 执行期间暗改、删除或新增测试文件，也会被抓出并直接判 `StopReason.VERIFIER_FAILED`。
- **第 2 层追问：“如果它不改测试文件，而是在源码里硬编码 `if a == 2 and b == 3: return 5` 专门凑公开测试用例呢？”**
  - 答：仅靠 SHA-256 锁死公开测试确实拦不住硬编码过拟合（典型 RLVR Reward Hacking），所以我们参考 **SWE-bench 真正落地了公开/隐藏测试分离（Holdout Tests）**：① `SandboxWorkspace` 克隆沙盒时通过 `DEFAULT_IGNORE_NAMES` **物理排除 `hidden_tests/`**，Agent 运行期磁盘上压根不存在隐藏用例；② 交卷后评测器走二阶段终审——先确认公开 `tests/` 零篡改且全绿，再把原仓库的 `hidden_tests/` 注入沙盒跑第二道 `pytest`，一旦“公开过、隐藏挂”立刻判失败并归因 `OVERFIT_PUBLIC_TESTS`。我们不仅写了单测验证硬编码 `return 5` 会被当场揪出，在 20 题 Qwen 真实评测（`eval-20261208-060124-989dd1`）里也真抓到了 **3 趟真实案例**（例如 `task_02_ini_parser` 只修了 `#` 行尾注释漏了 `;` 注释，公开测试 4/4 全绿交卷，但隐藏终审立刻拦截）。
- **第 3 层追问：“刚才提到的 1 秒内等长修改撞 `.pyc` 缓存是怎么回事、怎么根治的？”**
  - 答：在单测 `test_verifier_rejects_premature_finish_then_passes_after_real_fix` 实测时，同一用例前两次挂、第三次绿。查 Trace 发现 Step 2 明明成功把 `a - b` 改成了 `a + b`，Step 3 验收却仍报 `assert -1 == 5`。根因是 CPython 的 `.pyc` 文件头默认只校验 **整数秒级 `mtime` + 文件字节长度**；Step 1 跑测试生成旧 `.pyc` 后，Step 2 在 20 毫秒内做了等长 5 字节替换（`-` → `+`），导致同一秒内 `mtime` 和 `size` 全没变，Python 直接加载了旧字节码！最后在 `sandbox/process.py` 启动子进程时统一注入 `PYTHONDONTWRITEBYTECODE=1` 禁用缓存，零开销彻底根治。

---

## 挖坑点 5：相似度高的 Memory 不一定该注入上下文（冲突 Memory 故障注入与信任边界）

- **绑定证据**：
  - 代码：`src/agent_harness/memory/store.py`（`LightweightMemoryManager._detect_conflicts`、`ConflictPolicy.ANNOTATE / SUPPRESS`、`_render_memory_context` 三层优先级隔离包装）
  - 故障注入脚本与实测 Trace：`scripts/fault_injection.py::scenario_3_conflicting_memory` → `runs/fault_injection/fault-03-conflicting-memory.jsonl`（跨主题冲突 `[['M_MS', 'M_SEC']]` 被精准检出，`suppress` 策略拦截 2 条高相似冲突经验、仅放行干净条目 `M_CLEAN`）
  - 回归单测：`tests/test_fault_injection.py::test_all_five_fault_injection_scenarios_pass`、`tests/test_plan_and_memory.py::test_memory_detects_conflicts_and_system_guardrails_block_malicious_rules`（验证冲突检测 + `AGENTS.md` 恶意提示词注入被 `write_guard` 拦死）
  - 对比笔记：`docs/notes/session_memory_rag.md`

### 1. 常规题怎么答（如：“你的 Agent 怎么做 Memory？Memory 和 RAG 有什么区别？”）
我把 Memory 和 Session、RAG 做了严格分层：Session 管单次任务的消息流和当前 `PlanState` 白板；Memory 管跨任务可复用的项目规则（仓库根目录 `AGENTS.md`）与结构化历史失败经验（JSONL），按字数预算裁剪、过滤已废弃（`deprecated`）条目后再注入；而中小代码仓库的实时代码查询优先靠 Agent 用 `grep` / `read_file` 工具直接查源码，不上重型向量库。

### 2. 顺带抛的一句引子
> “不过做完轻量 Memory 和故障注入后，我最大的体会是：**Memory 检索不能照搬普通 RAG 那套‘相似度高就全塞进 Top-K’——相似度极高的历史经验，反而可能是最容易把 Agent 带偏的毒记忆**，我们在冲突 Memory 故障注入里就专门验证了这点。”

### 3. 面试官连追 3 层时的对应答法
- **第 1 层追问：“为什么相似度高的 Memory 反而不能直接注入？你项目里具体测出了什么问题？”**
  - 答：因为 RAG 查的是客观事实文档，而 Memory 是直接影响模型决策的“经验指令”，存在**跨项目错配、规则过期和互相矛盾**三类高危隐患。在我们的 `fault-03-conflicting-memory` 故障注入里，给“修复 `limiter.py` 时间窗口 Bug”注入了两条词项相似度都很高的历史经验：`M_SEC`（当前仓库，“窗口必须按秒计算”）和 `M_MS`（旧网关仓库，“不要用秒，按毫秒计算”），而且故意把它们归在不同 `topic`（`rate_limiter` vs `rate_window`）下。结果初版只按相同 `topic` 判冲突直接漏检，把两条矛盾指令当正常经验一起喂给了模型。
- **第 2 层追问：“那你在工程上怎么改造和防住这类冲突记忆与脏规则的？”**
  - 答：我做了三道防线：① **升级跨主题冲突检测**：`_detect_conflicts()` 不再只看同名 `topic`，而是把“同名 `topic` 或 `topic+tags` 高词项重叠（≥2 公共词或 Jaccard ≥ 0.35）”都纳入同一冲突域，结合显式 `polarity` 立场标签与正反禁令线索（`不要/禁止/must not`）归并冲突组；② **支持 `annotate` vs `suppress` 双策略**：常规模式打上 `[⚠️ 冲突经验：切勿盲信，以当前源码为准]` 警示，高严谨模式直接切 `ConflictPolicy.SUPPRESS` 屏蔽整组冲突条目（宁可不注、绝不投毒），Trace 里实测 `M_SEC`/`M_MS` 被拦下，只放行干净的边界经验 `M_CLEAN`；③ **三层信任隔离**：Memory 绝不拼进静态 `system_prompt`（既保 Prefix Cache 又守权限边界），而是包在 User 消息的 `<project_rules>` / `<historical_failure_lessons>` 不可信数据块里，明确铁律 `系统安全红线 > 项目规则 > 历史经验`，就算 `AGENTS.md` 里混进诱导改 `tests/` 的提示词注入，也会被底层 `write_guard` + SHA-256 验收硬拦死。
- **第 3 层追问：“你们现在靠规则和词项匹配抓冲突，如果两条经验完全换了同义词、没有立场标签，怎么在生产上进一步解决记忆治理？”**
  - 答：诚实说，纯词项+正反线索确实拦不住“零共享关键词、无标签的纯语义隐性冲突”。生产级 Memory 治理通常要把防线前移到**写入准入层（Write-Time Consolidation）**——而不是等读取时硬猜：每次准备写入新经验前，先检索库里最相近的旧条目，做一次离线/异步的“合并、覆盖或标 `deprecated`”（类似 Mem0 / Letta 的 Memory Update 流程），同时给每条记忆绑定 `repo_scope`、生效版本（commit hash）和 TTL 衰减；只有写入端干净、有生命周期管理，读取端才不会越攒越毒。
