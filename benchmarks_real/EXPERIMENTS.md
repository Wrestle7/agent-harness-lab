# 如何复现实验

## 不调用模型的核验

安装依赖后，从项目根目录运行。原始上下文、API 配置、模型回答和补丁都留在本机。仓库附带的是脱敏统计，足以复算表格，无法仅凭这些统计重做补丁验收。

```powershell
$env:TMP = (New-Item -ItemType Directory -Force .tmp_sandbox/work).FullName
$env:TEMP = $env:TMP
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = (Resolve-Path src).Path
python scripts/study_report.py --verify-export benchmarks_real/results/20261214
python scripts/trace_review.py --published
python scripts/trace_review.py --published --retire sdist-content-check
python -m pytest -p no:cacheprovider -ra tests
```

完整测试需要 Docker 和本项目的测试镜像。首次准备上游仓库和构建依赖需要联网。按 [README](README.md) 生成 20 题，以下命令中的 `$suite` 指向脚本最后一行给出的 suite 目录。

```powershell
python scripts/real_suite.py --sandbox docker --sources-only
python scripts/real_suite.py --sandbox docker --click-smoke $suite
python scripts/retrieval_eval.py $suite
```

## 启动同题比较

下面的命令会把开源题目和模型所选上下文发送到配置的 DeepSeek 服务并产生费用。各命令独立挑选使用。每次启动创建新目录。默认每次运行 25 步，单试次费用估值阈值 0.35 美元。批次费用阈值只约束新派发，在途任务可超出阈值。并发时按完成时间写入试次，汇总按任务和重复编号配对。

```powershell
$early = 1..16 | ForEach-Object { 'task_real_{0:d2}' -f $_ }
$later = 17..20 | ForEach-Object { 'task_real_{0:d2}' -f $_ }
$hard = @('task_09_kv_transaction', 'task_10_mini_orm_query')
$three = $hard + 'task_12_template_engine'
$rest = Get-ChildItem benchmarks -Directory | Where-Object { $_.Name -notin $hard } | Select-Object -ExpandProperty Name
$nav = @('task_real_06', 'task_real_07', 'task_real_08', 'task_real_10')
$reuse = @('task_real_06', 'task_real_10', 'task_real_16')
$memory = python scripts/trace_review.py --published

python scripts/study.py progress $suite --tasks $early --repeats 3 --concurrency 3 --max-estimate 9
python scripts/study.py holdout $suite --tasks $later --repeats 3 --concurrency 3 --max-estimate 3.2
python scripts/study.py fold benchmarks --tasks $hard --repeats 3 --concurrency 2 --max-estimate 1
python scripts/study.py fold benchmarks --tasks $rest --repeats 1 --concurrency 3 --max-estimate 1.5
python scripts/study.py window benchmarks --tasks $three --repeats 3 --concurrency 2 --max-estimate 1
python scripts/study.py guard benchmarks --tasks $three --repeats 3 --concurrency 2 --max-estimate 1
python scripts/study.py edit benchmarks --tasks task_11_workflow_retry task_13_semver_resolver task_19_patch_diff_engine --repeats 3 --concurrency 2 --max-estimate 1
python scripts/study.py release_small benchmarks --concurrency 2 --max-estimate 1.25
python scripts/study.py release_real $suite --concurrency 3 --max-estimate 4.5
python scripts/study.py retention $suite --concurrency 4 --max-estimate 4.9
python scripts/study.py retrieval $suite --tasks $nav --concurrency 2 --max-estimate 2.4
python scripts/study.py explore $suite --tasks $nav --repeats 2 --concurrency 2 --max-estimate 2.4
python scripts/study.py memory $suite --memory-file $memory --tasks $reuse --repeats 2 --concurrency 2 --max-estimate 1.9
python scripts/study.py recall $suite --memory-file $memory --tasks $reuse --repeats 2 --concurrency 2 --max-estimate 1.9
python scripts/study.py skills $suite --tasks task_real_15 task_real_16 --repeats 2 --concurrency 2 --max-estimate 1.25
```

`fold` 的第二次运行使用其余 18 题，报告中标为 `transfer`。每个批次的 study.json 保存模型、题面哈希、代码哈希、实验变量、试次队列与种子。各批次之间做过代码修正。复现命令会在当前代码上运行同样的实验设计。模型采样、机器负载与服务端缓存也可能变化。比较时请以同一批次为单位。

## 检查补丁与聚合

将 `$batches` 设置为刚生成的完整实验目录列表。只运行一次实验时也可以直接在命令后跟它的目录。回放使用对应的隔离题库重新应用每份补丁，核验公开和隐藏结果。原始分数失败且没有补丁的试次保留在分母中，单独计为无补丁。

```powershell
$batches = @('runs/study-holdout-1214', 'runs/study-retention-1214')
python scripts/real_suite.py --sandbox docker --replay-study $batches
python scripts/study_report.py $batches --require-replay
```

这里的目录名取自本机，复跑时使用实际目录。新批次严格验证补丁清单。仅最早的历史批次缺少该清单，单独回放它时使用 `python scripts/real_suite.py --sandbox docker --replay-study runs/study-progress-1214 --legacy-patches`。

多个同名批次要分别汇总。可用 `--sample <某条本机轨迹>` 额外导出一份白名单事件样例，只保留步骤、事件、工具名、成功标志和计数。用 `--compare <各客户端试验目录>` 合并外部对照，每个任务必须恰好有三个客户端各一份有效结果。`--verify-export` 会复算分组汇总、补丁数量、配对胜负和客户端汇总。随项目运行的测试还会核对上游版本、检索分数、恢复记录与 Trace 样例。

## 与其他 Coding Agent 对照

实测使用 Kimi Code CLI 2.10.0、OpenCode 1.18.32 和本项目。需要 Node.js、可在 PATH 中找到的 OpenCode，以及项目的 service 依赖。Kimi Code 在项目忽略目录中安装，或通过 `LAB_KIMI_CODE_JS` 指向该版本的 dist/main.mjs。CLI 使用临时配置和临时主目录，关闭自动更新与非实验工具。Kimi 的配置格式可查阅 [提供商文档](https://www.kimi.com/code/docs/en/kimi-code-cli/configuration/providers.html)、[Agent 工具限制](https://www.kimi.com/code/docs/en/kimi-code-cli/customization/agents.html) 和 [MCP 发现机制](https://www.kimi.com/code/docs/en/kimi-code-cli/customization/mcp.html)。OpenCode 使用[自定义提供商](https://opencode.ai/v1/docs/providers/)。

```powershell
npm.cmd install --prefix .tmp_sandbox/tools/kimi-code --ignore-scripts --no-fund --no-audit --no-save @moonshot-ai/kimi-code@2.10.0
python scripts/compare_agents.py $suite task_real_02 task_real_06 task_real_10 --max-estimate 2
python scripts/compare_agents.py $suite task_real_17 task_real_18 task_real_19 task_real_20 --max-estimate 2
```

代理只把一次性本地令牌交给 CLI。实际模型密钥保留在父进程。外部 CLI 通过 MCP 获得相同的五种仓库操作，工具返回格式、系统提示和框架自身行为会有差异。主程序对公共任务副本做最终验收，对非空补丁在第二份副本重验。无模型请求、缺少指定工具或服务错误的启动会报错，不能混入有效样本。已挂载工具但模型选择不操作时保留失败。

## 本机保留的数据

`runs`、`traces`、`.tmp_sandbox` 都被 Git 忽略。原始轨迹、检查点、MCP 本机诊断和补丁可能含有文件内容与路径，请勿直接公开。报告中用到的经验来源为原始批次的 05、13、15 题，验证题为 06、10、16。可从 [已复核材料](reviews/deepseek-060647.json) 检查人工判断、证据、经验文本及标签。
