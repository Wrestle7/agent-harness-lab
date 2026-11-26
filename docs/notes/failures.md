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
