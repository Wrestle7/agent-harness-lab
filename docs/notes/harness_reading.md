# 开源 Agent Harness 源码对照笔记（`harness_reading.md`）

> 本文件基于真实源码走读，按 **它怎么做 / 我怎么做 / 为什么不同** 结构对照业界代表性 Coding Agent 与 `agent-harness-lab` 的核心架构取舍，作为面试系统设计追问的一手素材。

---

## 一、`mini-swe-agent`（`SWE-agent/mini-swe-agent`）源码对照

> 走读版本：GitHub `SWE-agent/mini-swe-agent` 主分支（核心代码位于 `src/minisweagent/`）。

### 1. 主链路 11 步位置地图（对照 `agent-harness-lab`）

| 链路环节 | `mini-swe-agent` 文件位置 | `agent-harness-lab` 文件位置 |
|---|---|---|
| 1. CLI 入口与配置合并 | `src/minisweagent/run/mini.py` + `config/default.yaml` | `src/agent_harness/cli.py` + `config.py` |
| 2. 用户输入与模板拼装 | `agents/default.py`（Jinja2 `system_template` / `instance_template`） | `loop/engine.py`（`DEFAULT_SYSTEM_PROMPT` + `messages`） |
| 3. 上下文裁剪与瘦身 | `config/default.yaml`（Jinja2 `observation_template` 单条 10K 头尾截断） | `context/manager.py`（40%/60% 头尾截断 + 可开关 Observation Masking） |
| 4. LLM 调用与退避重试 | `models/litellm_model.py` + `models/utils/retry.py` | `loop/llm.py`（薄协议 `LLMClient`）+ `loop/errors.py`（分类退避） |
| 5. 工具定义与入参解析 | `models/utils/actions_toolcall.py`（仅 1 个 `bash` 工具） | `tools/builtin.py` + `tools/registry.py`（4 个 Pydantic 工具） |
| 6. 权限与人工确认 | `agents/interactive.py`（`human`/`confirm`/`yolo` + 正则白名单） | `tools/permissions.py`（只读/写入/高危三级 + Fail-Closed + `write_guard`） |
| 7. 沙盒与命令执行 | `environments/local.py`（本地 `shell=True`）或 `environments/docker.py` | `sandbox/workspace.py`（临时副本 + 白名单）+ `sandbox/process.py` |
| 8. 超时进程清理 | `environments/local.py:_run()`（POSIX `killpg`，Windows 仅 `kill()`） | `sandbox/process.py:kill_process_tree()`（Windows `taskkill /F /T` + POSIX `killpg`） |
| 9. 结果回填与格式纠错 | `agents/default.py` 捕获 `FormatError` 并追加纠错提示（带连续上限） | `tools/registry.py` 返回 `ToolResult(ok=False)` + `engine.py` 连续校验熔断 |
| 10. 完成判断 | `environments/local.py:_check_finished()`（打印暗号 `COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`） | `loop/verifier.py`（独立全量 `pytest` + 前后双次 SHA-256 防作弊） |
| 11. 轨迹落盘（Trace） | `agents/default.py:save()`（每步整份 `.traj.json` 覆盖写入） | `trace.py:JsonlTraceWriter`（每事件单行 JSONL 追加 + 立即 `flush`） |

---

### 2. 核心设计差异对照（它怎么做 / 我怎么做 / 为什么不同）

#### 差异 1：工具哲学——“Only Bash” vs “4 个 Pydantic 受控工具”
- **它怎么做**：在 `models/utils/actions_toolcall.py` 中只暴露 **1 个 `bash` 工具**（参数只有 `command: str`），读文件靠 `nl`/`sed`，改文件靠 `sed`/`cat <<'EOF'`，跑测试也走 `bash`；本地执行直接 `subprocess.Popen(command, shell=True)`。
- **我怎么做**：收窄工具面为 4 个强类型 Pydantic 工具（`read_file` / `grep` / `edit_file` / `run_pytest`），不开放万能 `shell`；文件操作强制过 `SandboxWorkspace.resolve_path()` 路径白名单，`edit_file` 用唯一片段替换并配写超时状态探针，`run_pytest` 固定 `sys.executable -m pytest` 禁止拼接任意命令。
- **为什么不同**：`mini-swe-agent` 面向 SWE-bench 研究评测，默认运行在 Linux **Docker 容器**里，依赖容器兜底所以可以放开万能 `bash` 换取最大灵活度与极简代码量；而 `agent-harness-lab` v1 直接在 Windows 宿主机本地运行，没有内核级容器隔离，必须靠**最小权限工具面 + 临时目录副本 + 路径白名单**来守住安全底线。

#### 差异 2：主循环控制流与熔断——“异常驱动 + `role="exit"`” vs “显式状态机 `StopReason`”
- **它怎么做**：`agents/default.py` 用继承自 `InterruptAgentFlow` 的异常族（`FormatError`、`LimitsExceeded`、`TimeExceeded`、`Submitted`）统一中断 `step()`，往 `self.messages` 追加一条 `{"role": "exit", ...}` 伪消息，循环末尾检查 `self.messages[-1]["role"] == "exit"` 退出；内置步数、费用、总耗时、连续格式错（默认 3 次）熔断，但**默认没有重复调用鬼打墙检测**。
- **我怎么做**：`loop/engine.py` 用显式终态枚举 `StopReason`（`COMPLETED` / `VERIFIER_FAILED` / `MAX_STEPS` / `MAX_COST` / `LOOP_DETECTED` / `VALIDATION_EXHAUSTED` / `ERROR`）驱动主循环；除了步数/费用/连续校验错外，还增加了**JSON 键排序归一化后的连续重复指纹检测（`LOOP_DETECTED`）**，在执行第 3 次冗余调用前提前刹车。
- **为什么不同**：异常驱动让 `mini-swe-agent` 的主循环压到了极致的 ~30 行，非常利于科研论文快速魔改；但显式 `StopReason` + 独立 `BudgetState` 更利于工程侧做离线评测归因（一眼分清“步数不够”还是“重复空转”还是“作弊被拦”），也避免把控制信号混进发给 LLM 的 `messages` 列表。

#### 差异 3：完成判定与防作弊——“模型喊暗号交卷” vs “闭环内独立 `pytest` + SHA-256 双核验”
- **它怎么做**：`environments/local.py:_check_finished()` 只要看到命令输出首行是 `COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT` 且返回码为 0，就抛 `Submitted` 结束任务；真正判断修没修好完全推迟到离线 SWE-bench 评测容器注入隐藏测试集时再跑。
- **我怎么做**：在 `loop/verifier.py` 中把验收前置进 Agent 闭环——模型想交卷时，系统独立校验开局拍下的测试文件 **SHA-256 指纹快照（运行前+运行后双查）**，并独立跑全量 `pytest`（注入 `PYTHONDONTWRITEBYTECODE=1` 防 `.pyc` 缓存碰撞）；未通过就打回继续修，检测到篡改测试直接 `VERIFIER_FAILED`。
- **为什么不同**：`mini-swe-agent` 的定位是“提交最终 `git diff` 给外部基准评委打分”，因此把验证与 Agent 解耦；而面向实战修 Bug 场景，如果不把客观测试验收放进循环内，模型经常“嘴上宣称修好”提前退出（假完成）。同时我们也清楚：SHA-256 只能防篡改现有测试，防硬编码凑用例仍需评测层“公开/隐藏测试分离”（SWE-bench 的强项）。

#### 差异 4：上下文管理、Windows 进程清理与 Trace 落盘细节
- **单条截断 vs 历史折叠**：两者都不约而同采用了**头尾截断**（`mini-swe-agent` 在 `config/default.yaml` 里按 10,000 字符 50%/50% 截断；我们按 8,000 字符 40%/60% 略偏重 `pytest` 尾部报错）。但 `mini-swe-agent` 默认不做历史旧输出折叠；我们新增了可开关的 **Observation Masking**（保留最近 2 条、绝不删 `tool_call_id`），用于定量评测省 Token 收益。
- **Windows 进程树强杀**：`mini-swe-agent` 的 `environments/local.py:89` 写的是 `os.killpg(...) if os.name == "posix" else process.kill()`——**在 Windows 上超时只杀父进程，会漏杀孙进程**；我们的 `sandbox/process.py` 在 Windows 下调用 `taskkill /F /T /PID` 端掉整棵进程树，并用实测单测验证孙进程确已退出。
- **权限默认安全（Fail-Open vs Fail-Closed）**：`mini-swe-agent` 的 `InteractiveAgent` 确认命令时直接按回车（`""`）即放行；我们的 `InteractivePermissionPolicy` 遵循 `[y/N]` 回车/EOF/超时一律默认拒绝（Fail-Closed）。
- **Trace 落盘可靠性**：`mini-swe-agent` 每步用 `path.write_text(json.dumps(data))` 整份覆盖重写 `.traj.json`；我们用 `JsonlTraceWriter` 按事件单行追加并立即 `flush`，避免写大文件半途崩溃损坏整个轨迹。

---

### 3. 一句话面试收口总结

> “我走读过 `mini-swe-agent` 源码：它的核心哲学是靠 Docker 强隔离 + 单一 `bash` 工具 + 异常驱动把主循环压到极简；而我的 `agent-harness-lab` 面向本地可控工程落地，做了 4 处有意识的差异设计——收窄为 4 个强类型 Pydantic 工具配沙盒路径白名单、补齐 Windows 进程树 `taskkill /T` 强杀、在闭环内前置独立 `pytest` + SHA-256 防篡改验收，以及用可开关的 Observation Masking 和追加式 JSONL Trace 提升成本可控性与可观测性。”
