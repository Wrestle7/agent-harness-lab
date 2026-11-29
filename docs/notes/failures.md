# 踩坑与故障排查日志（`failures.md`）

> 本文件记录 `agent-harness-lab` 在 v1 最小故障演示、日常调试与 v2 故障注入中的真实 Bug 与工程演进案例。固定结合 **演进叙事（最初做法 → 暴露问题 → 改进取舍）** 与 **排障四要素（现象 / Trace 定位 / 根因 / 修复）**，可直接转化为简历亮点与面试故事。

---

## 记录模板

```markdown
### [YYYY-MM-DD] 模块名：简短故障标题
- **故障标签**（可选，后续深度评测对齐 6 类标签）：`PLANNING_ERROR` / `TOOL_SCHEMA_HALLUCINATION` / `CONTEXT_LOSS` / `PREMATURE_STOP` / `SANDBOX_TIMEOUT` / `VERIFIER_HACK` / `INFRA`
- **最初简单做法**：最开始怎么设计的（或假设了什么正常路径）
- **故意造坑 / 实测暴露的问题（现象 + Trace 定位）**：
  - 现象：对外表现（报错信息、退出码、Token 异常飙升、超时残留等）
  - Trace 定位：在 `traces/<run_id>.jsonl` 的哪一步（`step` / `event_type`）看到什么异常信号（贴关键 2–5 行摘要）
- **根因**：代码、并发或协议层面的真正原因
- **改进后的做法与取舍（修复）**：具体改动、为什么选这个方案（备选方案有什么代价）、回归测试与防复发护栏
```

---

## 故障记录

### [2026-11-26] sandbox/process：Windows 下 `run_pytest` 超时派孙进程残留与输出管道挂起
- **故障标签**：`SANDBOX_TIMEOUT`
- **最初简单做法**：直接用 `asyncio.wait_for(proc.communicate(), timeout=...)`，超时后调用 `proc.kill()` 杀子进程。
- **故意造坑 / 实测暴露的问题（现象 + Trace 定位）**：
  - 现象：在 `tests/test_sandbox_and_tools.py::test_run_pytest_timeout_kills_entire_process_tree` 与最小故障演示 `fault-demo-001` 中，构造死循环测试并派生 `subprocess.Popen` 孙进程 `sleep(60)`。若只杀外层 `pytest` 进程，Windows 上孙进程会残留后台占用 CPU 并锁死沙盒临时目录文件句柄；同时如果子进程疯狂刷屏，`communicate()` 无上限缓冲可能撑爆内存。
  - Trace 定位：`fault-demo-001` 第 `step=4` 依次记录了 `permission_check`（`high_risk`, `allowed=true`）与 `tool_result`：
    - `{"step":4,"event_type":"tool_result","payload":{"name":"run_pytest","ok":false,"error_type":"timeout","duration_ms":1492.74,"exit_code":null,"content":"pytest 执行超时（>1.2s），已强杀整棵进程树（killed_process_tree=True）..."}}`
- **根因**：Windows 的 `TerminateProcess`（即 `proc.kill()`）默认只终止单个 PID，不会级联终止该进程派生出的子孙进程；且 `communicate()` 默认无字节上限。
- **改进后的做法与取舍（修复）**：
  - `src/agent_harness/sandbox/process.py` 在创建子进程时隔离进程组（Windows `CREATE_NEW_PROCESS_GROUP` / POSIX `start_new_session=True`），超时后调用 `kill_process_tree()`（Windows 用 `taskkill /F /T /PID`，POSIX 用 `os.killpg`），同时用 `_read_stream_capped` 按 512KB 上限增量读取输出并强制 `PYTHONUTF8=1` 防 Windows GBK 乱码。
  - 备选方案是引入第三方 `psutil` 遍历杀进程或直接上 Docker；v1 为保持零额外依赖与毫秒级启动，选标准库 + 系统 `taskkill /T`，并通过单测核验孙进程 PID 确已退出且沙盒 `cleanup()` 无锁清理。

### [2026-11-26] tools/permissions：交互式高危确认超时的线程滞留边界（刻意留档，v2 演进）
- **故障标签**：`INFRA`
- **最初简单做法**：`InteractivePermissionPolicy.authorize()` 使用 `asyncio.wait_for(asyncio.to_thread(self.input_fn, prompt), timeout=60)` 实现终端高危确认超时自动拒绝（Fail-Closed）。
- **故意造坑 / 实测暴露的问题（现象 + Trace 定位）**：
  - 现象：在 `test_three_tier_permissions_and_fail_closed` 中，模拟 `_slow_input` 超时（`confirm_timeout_sec=0.05`）后，协程能立即返回 `error_type="permission_denied"` 并继续运行；但在真实终端调用阻塞 `input()` 时，Python 无法强杀已启动的 OS 线程，超时后旧线程仍会滞留等待回车，若连续多次超时，多个后台线程会竞争 `stdin`。
  - Trace 定位：单次超时能正常在 `permission_check` 记录 `allowed=false` 与超时原因，不阻塞主协程。
- **根因**：CPython 的线程没有强制取消机制，阻塞式 `sys.stdin.readline()` 不会响应协程取消。
- **改进后的做法与取舍（修复）**：
  - v1 阶段保留该轻量实现（CLI 交互场景极少连续无人值守超时，且批量评测走 `AutoApprovePolicy` 不触碰 `stdin`）；
  - 待 v2 接入 `FastAPI + SSE` 后，将高危审批改为基于 `asyncio.Future` / 审批队列的纯异步事件等待，彻底摆脱阻塞式 `stdin` 线程。
  - 同步留档一条防作弊提醒：11/28 实现“禁止修改测试文件”的 `write_guard` 时，必须先经 `sandbox.resolve_path()` + `to_relative_posix()` 规范化路径，绝不能直接对原始参数做 `startswith("tests/")`，否则会被 `./tests/...` 或 `src/../tests/...` 绕过。

### [2026-11-26] loop/engine：重复工具调用鬼打墙（含 JSON 键序变化）与 A-B-A-B 振荡边界
- **故障标签**：`PLANNING_ERROR`
- **最初简单做法**：只用 `max_steps=20` 硬兜底，或直接拿模型返回的原始字符串 `arguments_raw` 比对重复。
- **故意造坑 / 实测暴露的问题（现象 + Trace 定位）**：
  - 现象：在 `tests/test_agent_loop.py::test_agent_loop_detects_repeated_calls_ignoring_json_key_order` 与最小故障演示 `fault-loop-001` 中，模型第 1 轮发 `{"path":"app.py","start_line":1}`、第 2 轮换了键序发 `{"start_line":1,"path":"app.py"}`、第 3 轮再发相同调用。若直接比较原始字符串会漏检，白跑满 `max_steps`；且归因混成 `max_steps`，看不出模型早已卡死。
  - Trace 定位：`fault-loop-001` 第 `step=3` 在真正执行第 3 次工具前即落盘熔断信号：
    - `{"step":1,"event_type":"tool_call","payload":{"id":"r1","name":"read_file","arguments_raw":"{\"path\":\"app.py\",\"start_line\":1}"}}`
    - `{"step":2,"event_type":"tool_call","payload":{"id":"r2","name":"read_file","arguments_raw":"{\"start_line\":1,\"path\":\"app.py\"}"}}`
    - `{"step":3,"event_type":"guardrail_triggered","payload":{"reason":"loop_detected","consecutive_repeats":3,"signature":["read_file:{\"path\":\"app.py\",\"start_line\":1}"]}}`
    - `{"step":3,"event_type":"run_finished","payload":{"stop_reason":"loop_detected","budget":{"steps_used":3}}}`
- **根因**：大模型生成的 JSON 键顺序与空白不固定，直接字符串判重易漏检；同时只靠最大步数无法区分“正常推进但步数不够”与“原地空转”。
- **改进后的做法与取舍（修复）**：
  - `src/agent_harness/loop/engine.py` 在 `_canonicalize_call()` 中先解析 JSON 再以 `sort_keys=True` 归一化参数指纹，连续达到 `loop_repeat_threshold=3` 时在执行工具前立刻以 `StopReason.LOOP_DETECTED` 刹车。
  - **刻意留档的工程边界**：当前指纹只检测**连续相邻轮**完全相同（A-A-A）；若模型陷入 **A-B-A-B 两步交替振荡**（如交替读 `a.py` 与 `b.py`），会跳过 `LOOP_DETECTED` 最终落入 `MAX_STEPS` 兜底。v2 故障注入阶段（“反复读同一文件”场景）可升级为最近 K 轮滑动窗口频次/无进展检测。

### [2026-11-27] sandbox/process + verifier：1 秒内等长修复触发 CPython `.pyc` 旧缓存导致 `pytest` 偶发假失败
- **故障标签**：`INFRA`
- **最初简单做法**：沙盒内子进程直接运行 `sys.executable -m pytest -q`，未关闭 Python 字节码缓存（`.pyc`）。
- **故意造坑 / 实测暴露的问题（现象 + Trace 定位）**：
  - 现象：在 `tests/test_verifier_and_errors.py::test_verifier_rejects_premature_finish_then_passes_after_real_fix` 实测中，Step 1 考官跑 `pytest` 失败（源码 `return a - b`）→ Step 2 在几毫秒后把 `a - b` 改成 `a + b` → Step 3 再次跑 `pytest` 验收，结果**偶发失败**（同一测试跑 3 次，前 2 次红、第 3 次绿！）。
  - Trace 定位：Step 2 `tool_result` 明确显示 `edit_file` 已成功把 `a - b` 改为 `a + b`（`ok=true`），但紧接着 Step 3 的 `verifier_check` 依然报错 `assert -1 == 5`，把正确修复打回。
- **根因**：CPython 的 `.pyc` 文件头默认只校验 **整数秒级 `mtime` + 文件字节长度**。当 Agent 在 Step 1 跑完 `pytest` 生成 `calc.cpython-311.pyc` 后，在**同一秒内**把 `a - b` 替换成**字节数完全相同**的 `a + b`（同为 5 字节），Step 3 的 `pytest` 看到 `mtime`（整数秒）与 `size` 都没变，直接加载了旧 `.pyc` 字节码，完全忽略了磁盘上的新源码！只有跨过整数秒边界时才碰巧重新编译通过。
- **改进后的做法与取舍（修复）**：
  - 在 `src/agent_harness/sandbox/process.py` 的 `run_subprocess_in_sandbox()` 中统一注入环境变量 `PYTHONDONTWRITEBYTECODE=1`（同时配合 `importlib` 零缓存开销，且不会在沙盒里产生多余 `__pycache__`）。
  - 备选方案是每次 `edit_file` 后手动删 `__pycache__` 或 `time.sleep(1.1)`；前者漏掉动态生成缓存、后者白白拖慢评测速度，注入 `PYTHONDONTWRITEBYTECODE=1` 零副作用且根治，回归连跑 100% 稳定通过。

### [2026-11-27] loop/verifier + errors：假交卷打回、测试篡改防作弊与报错分类重试（含写超时边界留档）
- **故障标签**：`VERIFIER_HACK`
- **最初简单做法**：Agent Loop 只要看到模型不再调工具就直接标 `COMPLETED`；且未区分 400 协议错与 429/网络抖动，所有 LLM 异常一律直接停止。
- **故意造坑 / 实测暴露的问题（现象 + Trace 定位）**：
  - 现象：在 `fault-verifier-001` 与 `tests/test_verifier_and_errors.py` 中模拟 4 类故障——① 临时 `ConnectionError`；② 绕弯路径 `./tests/test_calc.py` 企图改测试；③ 未修源码直接假交卷；④ 绕开 `edit_file` 直接篡改测试文件。
  - Trace 定位：依次记录 `llm_retry`（退避重试成功）、`permission_check(allowed=false, 禁止修改受保护的测试文件)`、`verifier_check(passed=false, reason="pytest_failed")` 打回、以及 `guardrail_triggered(reason="test_tampered")` 拦截作弊。
- **根因**：模型存在“提前宣称完成”和“修改测试用例过检（Reward Hacking）”两类固有风险；网络抖动与客户端协议错若不分类会导致要么脆弱早退、要么对 400 无效空重试。
- **改进后的做法与取舍（修复）**：
  - `verifier.py` 落地“事前路径归一化 `write_guard` + 事后运行前后双次 SHA-256 指纹复核 + 独立全量 `pytest`”闭环；`errors.py` 落地 4 类报错分类与指数退避重试；`builtin.py` 为 `edit_file` 接入写超时状态探针（防超时重发产生重复副作用）。
  - **刻意留档的工程边界**：若某任务仓库测试代码故意在 `tests/` 目录下写运行时临时输出文件（例如 `tests/output.txt`），开局后新增文件会被 `TestIntegritySnapshot` 视作“未授权新增测试文件”拦截——v1 按标准约定要求测试输出写入 `tmp_path`，后续如需兼容遗留仓库可在 `is_test_rel_path` 中收窄为仅保护 `.py`/`.ini` 测试文件。

### [2026-11-27] context/manager：273KB 超大 `pytest` 日志头尾截断与旧输出折叠的 Prefix Cache 权衡
- **故障标签**：`CONTEXT_LOSS`
- **最初简单做法**：工具输出与考官打回日志原样塞进 `messages`，且不折叠历史旧工具结果。
- **故意造坑 / 实测暴露的问题（现象 + Trace 定位）**：
  - 现象：在 `fault-context-001` 与 `tests/test_context_manager.py` 中构造打印 4,000 行噪音后断言失败的测试，单次 `run_pytest` 输出高达 **273,469 字符（~273KB）**；且此前 `AgentLoop` 考官打回路径（`ver.output`）漏过截断，一旦验收失败吐出 200KB 日志仍可能触发 API 400 撑爆上下文。
  - Trace 定位：接入 `ContextManager` 后，`fault-context-001` 真实记录：
    - `{"step":1,"event_type":"context_truncated","payload":{"tool_call_id":"c1","name":"run_pytest","original_chars":273469,"final_chars":1500,"omitted_chars":272021}}`
    - `{"step":4,"event_type":"context_masked","payload":{"masked_count":1,"chars_before":4503,"chars_after":3049,"chars_saved":1454}}`
- **根因**：`pytest` 核心断言报错位于输出末尾，若只做头部截断会丢掉报错；而将旧工具结果全量留存会导致每轮 Input Token 滚雪球暴涨。
- **改进后的做法与取舍（修复）**：
  - `src/agent_harness/context/manager.py` 实现 40% 头 + 60% 尾的严格上限截断，并在 `engine.py` 同时覆盖工具结果与考官打回日志；同时实现可开关的 Observation Masking（保护最近 `keep_recent_tool_messages=2` 条、跳过短文本、绝不删除 `tool_call_id`）。
  - **刻意留档的工程边界（Prefix Cache 权衡）**：每一轮一旦有新的旧 `role="tool"` 跌出保护窗口被改成占位符，都会改动该位置之后的消息前缀，可能短暂降低服务端 **KV/Prefix Cache** 命中率。工业界高吞吐优化通常采用“分批/滞后折叠”（例如攒满 N 轮再一次性折叠旧窗口，而不是每步微调前缀）；v1 先保持按步折叠简单清晰，在 `11/30` 实测 A/B Token 收益，作为面试深入讨论点留档。

### [2026-11-29] tools/mcp：stdio MCP Server 子进程 `runpy` 重复导入警告与跨进程错误类型保真
- **故障标签**：`INFRA`
- **最初简单做法**：在 `tools/__init__.py` 中直接 re-export `mcp_server.py` 的工厂函数，并用 `python -m agent_harness.tools.mcp_server` 启动 stdio MCP Server。
- **故意造坑 / 实测暴露的问题（现象 + Trace 定位）**：
  - 现象：在 `fault-mcp-001` 跨进程演示启动 `mcp_server` 时，`stderr` 报出 `<frozen runpy>:128: RuntimeWarning: 'agent_harness.tools.mcp_server' found in sys.modules after import of package 'agent_harness.tools'`；此外如果 MCP Server 只把异常字符串返回而不带标签，客户端很难区分越界攻击（`path_violation`）与普通工具错误。
  - Trace 定位：修复后 `fault-mcp-001` 干净运行并准确还原跨进程故障类型：
    - `{"step":1,"event_type":"tool_result","payload":{"name":"grep","ok":true,"content":"app.py:2: return 'hello mcp'","duration_ms":5.3}}`
    - `{"step":2,"event_type":"tool_result","payload":{"name":"read_file","ok":false,"error_type":"path_violation","duration_ms":2.48}}`
    - `{"step":3,"event_type":"tool_result","payload":{"name":"read_file","ok":false,"error_type":"validation_error","duration_ms":0.06}}`
- **根因**：`python -m pkg.mod` 会先加载父包 `pkg/__init__.py`，若父包提前导入了 `mod`，会导致模块在真正作为 `__main__` 执行前已进入 `sys.modules`。
- **改进后的做法与取舍（修复）**：
  - 从 `tools/__init__.py` 移除对 `mcp_server` 的 eager import，消除 `RuntimeWarning`；
  - `mcp_server.py` 失败时统一抛出带 `[error_type]` 前缀的错误，`mcp_client.py` 桥接层正则解析精确还原 `path_violation` / `validation_error`，并用动态 Pydantic `extra="forbid"` 在客户端侧提前拦下错填字段（如 `file_path` 耗时仅 `0.06ms`，省掉一次跨进程 RPC）。
  - **刻意留档的工程边界**：`_json_schema_type_to_python` 当前覆盖常见基础类型与 `anyOf` 可空联合，暂不递归展开极复杂的嵌套 `$ref` / `oneOf` JSON Schema（若接入此类复杂第三方 MCP Server，客户端会优雅退化为 `Any` 交由服务端校验兜底）。

### [2026-11-29] loop/llm + evals：真实 502 故障暴露的“双层重试放大（Retry Amplification）”与评测批次熔断缺失
- **故障标签**：`INFRA`
- **最初简单做法**：`OpenAICompatibleLLMClient` 初始化 `AsyncOpenAI` 时沿用默认 `max_retries=2`，同时外层 `call_llm_with_retry()` 又配了 `max_retries=3`；评测跑批 `run_eval_suite()` 对单试次异常做了隔离，但没有跨试次的连续基础设施故障熔断。
- **故意造坑 / 实测暴露的问题（现象 + Trace 定位）**：
  - 现象：在 `11/29` 启动课题组 Qwen 5×3 A/B 真实评测（`eval-20261129-111148-aacf31`）时，远端网关恰好返回 `502 Bad Gateway`。结果单趟失败耗时长达 **~70 秒**，且评测脚本持续空跑下一趟（若不人工取消将白耗 ~35 分钟）。
  - Trace 定位：查看 `eval-20261129-111148-aacf31-masking_off-task_01_rate_limiter-t1.jsonl`，每两次 `llm_retry` 之间间隔高达 **~17 秒**（远大于我们设置的 `0.5s / 1.0s / 2.0s` 退避）：
    - `11:11:48` `llm_request` → `11:12:05` `llm_retry(attempt=1, delay_sec=0.5, 502)` → `11:12:22` `llm_retry(attempt=2, delay_sec=1.0, 502)` → `11:12:39` `llm_retry(attempt=3, delay_sec=2.0, 502)` → `11:12:58` `llm_error(502)`。
- **根因**：① `openai` SDK 默认内置 `max_retries=2`，与我们自研的 `call_llm_with_retry(max_retries=3)` 发生**乘法嵌套放大**，单次 `step=1` 实际悄悄发了 $(1+2)\times(1+3)=12$ 次 HTTP 请求，且 SDK 内层重试对 JSONL Trace 完全不可见；② 评测引擎在连续 0-token `StopReason.ERROR` 时缺少批次级早停熔断。
- **改进后的做法与取舍（修复）**：
  - 在 `src/agent_harness/loop/llm.py` 中显式设置 `AsyncOpenAI(..., max_retries=0)`，将重试控制权与可观测性 100% 收归自研 `call_llm_with_retry()`；
  - 在 `src/agent_harness/evals/runner.py` 中新增 `max_consecutive_infra_errors=3` 批次级熔断（连续 3 趟 0-token 基础设施错即提前收尾并落盘已有明细），同时将 `summary.final_answer` 透传写入 `TrialResult.error`。


### [2026-11-29] context/manager + loop/engine：5×3 真实 A/B 评测暴露“折叠保护窗口过小引发 3 文件上下文抖动（Context Thrashing）”
- **故障标签**：`CONTEXT_LOSS` / `PLANNING_ERROR`
- **最初简单做法**：`ContextPolicy` 默认将旧输出折叠保护窗口设为 `keep_recent_tool_messages=2`，占位符写着“如需原文请重新调用该工具”；同时 `AgentLoop` 的 `LOOP_DETECTED` 仅检测 1 步连续重复（`A-A-A`）。
- **故意造坑 / 实测暴露的问题（现象 + Trace 定位）**：
  - 现象：在 DeepSeek (`deepseek-chat`) 上运行首次 5 任务 × 3 次开/关折叠 A/B 真实评测（`eval-20261129-113906-f9c76b`，30 趟总花费约 $0.23）：
    - `masking_off`：**15/15（100.0% Pass@1）**，平均 4.80 步，平均 **14,791.5 tokens**（$0.0046/趟）；
    - `masking_on`（`keep=2`）：在仅需 2 个文件工作集的任务上成功大省 Token（如 `task_01_rate_limiter` 从 **14,569 → 8,237 tokens，省 43.5%**；`task_04_cart_discount` 从 **13,960 → 11,766 tokens，省 15.7%**）；但在需要同时看 3 个文件的 `task_03_lru_cache`（0/3）和 `task_05_task_dag`（0/3）上全部跑满 `max_steps=20` 失败，拉低整体 `Pass@1` 至 **53.3%（8/15）**、平均 Token 反飙至 **35,552.3**！
  - Trace 定位：检查 `eval-20261129-113906-f9c76b-masking_on-task_03_lru_cache-t1.jsonl`：
    - Step 1 读 `src/cache.py` + `tests/test_cache.py` → Step 2 读第 3 个文件 `src/stats.py`；
    - Step 3 触发 `context_masked(masked_count=1)` 把 `src/cache.py` 折掉 → 模型重读 `src/cache.py`；
    - Step 4 折掉 `tests/test_cache.py` → 模型重读 `tests/test_cache.py`；
    - Step 5 折掉 `src/stats.py` → 模型重读 `src/stats.py`；
    - 如此陷入 `cache.py → test_cache.py → stats.py` 三步周期抖动直至 Step 20 `max_steps`！
- **根因**：
  1. **经典工作集抖动（Thrashing）**：任务工作集为 3 个文件，但折叠保护窗口仅 `keep_recent_tool_messages=2`（`working_set > window`），读第 3 个文件必然把第 1 个刚读的源码折掉，叠加占位符提示“如需原文请重新调用”，直接诱发模型无限循环重读；
  2. **1 步判重漏检多步振荡**：`A → B → C → A → B → C` 周期为 3，绕过了仅查连续相邻轮（`A-A-A`）的 `LOOP_DETECTED`，一路空转烧满 20 步。
- **改进后的做法与取舍（修复方向）**：
  - 方案：将保护窗口按工作集需求调优（`keep_recent_tool_messages=4` + 优化占位符措辞不诱导重读），并将 `AgentLoop` 重复检测升级为支持周期性振荡（`A-B-A-B` / `A-B-C-A-B-C`）的滑动窗口检测，随后在同评测集复测验证。
- **复测验证结果（`eval-20261129-115259-7667d8`，commit `140f1fb`，DeepSeek `deepseek-chat` 5×3）**：
  - `keep_recent_tool_messages` 调优至 `4` + 周期振荡/滑窗反复重读检测上线后，复测结果全面翻盘：
    - `Pass@1`：**53.3% (8/15) → 100.0% (15/15)**（`task_03_lru_cache` 与 `task_05_task_dag` 均从 0/3 恢复至 3/3）；
    - 平均 Prompt Tokens：**14,003.4 (`masking_off`) → 12,926.5 (`masking_on keep=4`)，净省 7.7%**（`task_01` 单任务省 29.7%）；
    - 平均端到端延迟：**7.17s → 6.62s（-7.7%）**；平均单趟费用：**$0.004648 → $0.004315（-7.2%）**。
