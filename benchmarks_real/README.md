# 开源仓库评测与 DeepSeek 复现

[本轮结果](results/20261214/REPORT.md) · [对照实验复现命令](EXPERIMENTS.md) · [上游出处](SOURCES.md) · [首轮 16 题历史结果](results/deepseek-060647.md) · [任务清单](manifest.json)

## 范围与验收

20 道题取自 more-itertools/more-itertools、pallets/click、pypa/packaging 的真实提交。任务描述与检查由本项目编写，未采用官方 SWE-bench 评分。题面不提供解题文件路径。模型能阅读上游测试、项目文档和公开验收。开始时的副本不含参考提交、Git 历史或隐藏用例。

| 题号 | 类型 | 验收重点 |
|---|---|---|
| 01–05 | 缺陷定位 | 数值范围、空窗口、切片、环境变量与 ABI |
| 06–09 | 多入口联动 | 标签解析、帮助排版、标记语法与复制语义。06、07 的参考修复跨文件，08、09 可在公共实现处一次修好 |
| 10–12 | 功能与回归 | 诊断定位、单次设置、混合输入 |
| 13–14 | 重构 | 延迟格式化与版本裁剪 |
| 15–16 | 构建 | 用校验过 SHA-256 的 flit_core 实际构建 sdist，检查压缩包内容 |
| 17–20 | 新增 Issue | 运行时泛型、终端进度、混合约束、跨版本序列化 |

`scripts/real_suite.py` 从清单中的修复提交取第一父提交，提取干净源码并加入验收文件。在起始版本上，公开检查必须恰好一个目标用例失败、一个回归用例通过。另一份副本只替换上游变更的实现文件，保持验收文件相同，再要求两个公开用例及独立隐藏用例通过。每题的隐藏用例含多项断言。

这组任务只评价上述行为。默认 pytest 读取新增的 pytest.ini，收集 acceptance 目录。完整上游套件可能还需要安装项目元数据、额外依赖或线程资源，单独运行的结果不能混入本组指标。

## 准备与运行

在项目根目录用 Python 3.11、Git 和 Docker 执行。依赖、镜像和 DeepSeek 凭据配置见根目录 README。首次准备从 GitHub 和包源下载，之后复用 runs/real 下的本地缓存。请勿把私有凭据填入命令、任务或评测记录。

```powershell
$env:TMP = (New-Item -ItemType Directory -Force .tmp_sandbox/work).FullName
$env:TEMP = $env:TMP
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = (Resolve-Path src).Path
python scripts/real_suite.py --sandbox docker
```

仅验收指定任务可追加 `--only 01 06 15`。只使用最后显示“已验证”的批次。下方给出本次机器上的实际路径，新运行时按终端输出更新变量。校验任务本身不调用模型。以下 eval 会向已配置的 DeepSeek 发送所选开源任务的上下文并消耗额度。示例明确关闭了折叠，便于复测基线。要使用本轮选定的上下文策略，将折叠设为 `true`，保留预算设为 `AGENT_RETAIN_OBSERVATION_CHARS=64000`。

```powershell
$suite = 'runs/real/validated-o_ogg4ho/suite'  # 换成本次校验输出
$env:AGENT_ENABLE_OBSERVATION_MASKING = 'false'
$env:AGENT_ENABLE_MEMORY = 'false'
$env:AGENT_ENABLE_PLAN_TOOL = 'true'
$env:AGENT_MAX_COST_USD = '0.35'
python -m agent_harness.cli --provider deepseek eval --benchmarks $suite --sandbox docker --repeats 1 --concurrency 3 --max-steps 25 -y
```

只测两题可追加 `--task-id task_real_08 --task-id task_real_10`。费用阈值按本机模型配置估算，单次请求结束时可能越过阈值。执行前半程没有成功编辑时会提醒模型预留验证步骤。复测同一配置也可能因服务端采样而不同。当前出题脚本保留 Click 的默认压力测试排除项，可用 `python scripts/real_suite.py --sandbox docker --click-smoke $suite` 单独核对。

## 补丁与独立回放

eval 会把 edit_file 修改过的已有文件导出到评测目录的 traces/patches。run 入口可加 `--out-patch runs/fix.patch`。补丁按第一次成功编辑前的字节和最后一次成功编辑后的字节生成，导出时用 git apply --check 检验。没有净修改就不生成文件，已有输出不覆盖。启动前用户的未提交内容属于基线，源仓库始终留在原地。补丁可能依赖那份基线，换到纯净 HEAD 时可能不适用。测试进程自行产生的文件不计入交付。

```powershell
$run = 'runs/eval-20261214-060647-b0be78'  # 使用当前 eval 输出，原始历史记录仅本地保留
python scripts/real_suite.py --sandbox docker --replay $suite $run
```

回放把补丁应用在另一份临时副本，重新核验公开与隐藏结果，同原记录不一致会返回非零状态。通过双测与正常交卷分列。缺少补丁且原先失败的试次会明确跳过。

## 检索实验与 Trace 复核

```powershell
python scripts/retrieval_eval.py $suite
python scripts/trace_review.py $run --verification "$suite/../verification.jsonl"
```

离线检索只用题面的英文标识符，排除通用验收指令。候选为实现包下的 Python 文件和根目录构建配置，排除测试。四组分别按标识符计数、路径和定义名、定义与静态引用、BM25 加定义与引用排序。无匹配时返回空列表。同分按路径排序，生成排名后才读取上游改动路径评分。离线实验只测文件定位，端到端实验另用 `scripts/study.py retrieval` 测量修复结果。

复核工具按 run_id 对齐事件。audit.json 记录首次读取参考文件的步数、编辑片段长度、工具失败数、包含编辑的模型轮次输出量和跨轮重复编辑量。多工具共用一个响应，每轮只计一次。candidates.json 是待复核记录，injections.json 统计各经验的注入和验收次数。看不到文件、上下文丢失、误读需求等原因需要具体证据，不能由隐藏测试失败直接推定。

人工复核字段为 cause 和 evidence。可选分类有 localization、context_loss、tool_error、edit_mismatch、partial_fix、spec_mismatch、requirement_misread、test_environment、budget、unknown。复核时可增加单条结构化 lesson。经验只从复核过的失败生成，输出写到单独的新目录，不自动更新日常记忆。下例只适用于相同批次的原始追踪。新批次要按新的完整 run_id 另作复核。

```powershell
$reviews = 'benchmarks_real/reviews/deepseek-060647.json'
python scripts/trace_review.py $run --reviews $reviews --verification "$suite/../verification.jsonl" --probe-task "$suite/task_real_16"
python scripts/trace_review.py $run --reviews $reviews --probe-task "$suite/task_real_16" --retire sdist-content-check
```

首条命令生成可供试验的 reviewed.jsonl。第二条命令单独生成停用版本。需要复测经验时，在本次 PowerShell 会话中指定 `AGENT_MEMORY_FILE` 为选定版本的实际路径，设 `AGENT_ENABLE_MEMORY=true`，只评估非来源题，再用 trace_review.py 读取新批次。比较相同任务、相同预算的多次运行才能评价收益。

## 持续集成

[GitHub Actions 配置](../.github/workflows/ci.yml) 在推送和拉取请求时构建 Docker 测试镜像，执行测试并复算公开统计，无需模型密钥。手动触发时勾选 `validate_upstream`，可额外下载并检验 20 个上游任务。这一步需要联网，仍不调用模型。
