# 用 CLI 做一次可交付的仓库修改

从项目根目录运行。需要 Python 3.11、Git、Docker 和已安装的项目依赖。实测选择 DeepSeek。只将允许发送给所选模型的任务和代码交给工具。模型请求发生在宿主进程，Docker 的断网限制适用于测试和受控命令。

## 1. 开发与评测权限

| 能力 | 默认评测模式 | 开发模式 `--mode dev` |
|---|---|---|
| 读文件、列目录、搜索、精确替换 | 可用 | 可用 |
| 改动已有测试或验收材料 | 写入前拦截，验收前后核对测试指纹 | 可维护测试，验收过程中仍核对指纹 |
| 新建 UTF-8 文件 | 关闭 | `create_file` 仅新建，已有目标拒绝覆盖 |
| pytest | 交互确认或显式授权 | 同左 |
| 限定命令 | 关闭 | Docker 中的 Python 语法检查、JSON 格式检查和 unittest 发现 |
| 原工作区与暂存区 | 运行时都不写入 | 运行时都不写入 |

每次运行建立独立的文件副本，不复制 Git 历史、隐藏测试、项目运行记录和常见环境凭据文件。宿主机上的普通文件仍有可能含敏感信息。使用前应确认所选仓库适合发送到模型服务。执行不受信任的代码时选用 Docker。开发模式可改测试，模型给出的通过结论仍需检查测试是否覆盖原始需求。

```powershell
$env:TMP = (New-Item -ItemType Directory -Force .tmp_sandbox/work).FullName
$env:TEMP = $env:TMP
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = (Resolve-Path src).Path
$repo = 'benchmarks/task_02_ini_parser'
$out = 'runs/dev-' + [guid]::NewGuid().ToString('N')
$common = @('--repo', $repo, '--mode', 'dev', '--sandbox', 'docker',
            '--auto-approve-pytest', '--allow-commands', '--show-diff',
            '--max-steps', '25', '--out-patch', "$out/solution.patch", '-y')
python -m agent_harness.cli --provider deepseek run @common --checkpoint "$out/state.json" --task "修复行尾注释，保留双引号内的 # 和分号，补回归测试并验证。"
```

`-y` 跳过模型选择。只有显式指定 `--auto-approve-pytest` 才能自动执行 pytest，再加 `--allow-commands` 才能自动执行上述三类受控命令。工具不接收任意 Shell 字符串。

## 2. 中断后继续

Resume 指从最近的检查点继续同一任务。在上面的命令中途终止后，保留相同仓库、模式、模型和工具设置，再执行以下命令。

```powershell
python -m agent_harness.cli --provider deepseek run @common --resume "$out/state.json"
```

- 收到模型响应时保存 `pending`。如果工具已经写入副本，进程却没来得及保存这一轮，恢复时从上一完整轮次重建副本，消费已保存的模型响应。不会为了同一条已保存的响应再发请求。
- 工具完成后保存 `ready`，下次从下一轮开始。检查点包括对话、计划历史、已编辑文件、失败与重复读计数、运行预算。续跑使用新的 Trace，`run_resumed` 记录来源。
- 正常交付或达到硬停止条件后标记 `finished`，不能重复续跑。校验失败、已加锁、题面或基线变化都会阻止恢复。使用新目录发起新的任务。
- 检查点保存实际文件内容和上下文，只放在可信的私有目录。哈希用于检出损坏，不能证明文件来自可信作者。模型服务已计费但本地尚未收到完整响应时，无法保证网络请求只计费一次。副本外的副作用不在恢复范围内。只读探索中断时保留已登记预算，主循环可继续，未完成的探索摘要会丢失。

在示例题上用 `python scripts/resume_drill.py` 可主动注入两次进程退出，自动核对账本、补丁回放与测试。它使用真实模型并产生费用。

## 3. 最终 Diff 与应用

运行结束后，先审阅最终 Diff。补丁只包含编辑工具记录的净变化和新文件。已有文件用第一次成功编辑前的内容作基线，新文件基线为不存在。测试过程中生成的缓存不计入交付。

例如你已经手改了解析器第一行，Agent 只改第十行。用原工作区字节做基线时，补丁只描述第十行的变化，应用后第一行仍在，暂存区也不改变。若你在运行中又改过同一个文件，预检会报告基线冲突，应先人工核对。

```powershell
Get-Content -LiteralPath "$out/solution.patch" -Encoding UTF8
python -m agent_harness.cli apply-patch --repo $repo --patch "$out/solution.patch"
```

预检读取补丁和同名的 `.patch.json` 清单，核对补丁摘要、目标路径和文件初始内容，在独立副本预演应用并校验最终摘要。确认要写回指定工作区时才执行下方命令。它不提交、不暂存、不切换分支。若想保留示例题的失败基线，请仅在自己的开发仓库或另一个副本上应用。

```powershell
python -m agent_harness.cli apply-patch --repo $repo --patch "$out/solution.patch" --write
```

工作区由文件副本提供，当前接口支持文本创建和编辑。暂未覆盖分支管理、合并冲突自动解决、文件删除与重命名。不要把未受信任来源的补丁和清单直接应用到工作区。

## 4. 可选实验开关

| 参数 | 作用 |
|---|---|
| `--no-progress-reminder` | 关闭半程仍未成功编辑时的提示。总预算小于 10 步时不触发 |
| `--edit-feedback minimal / preview / snapshot` | 编辑后只报告状态、局部预览或小文件快照。快照上限为 4200 字符和 180 行 |
| `--read-window-chars N` | 在字符预算内把保留文件数扩至最多两倍，仍以每文件最近片段为基础 |
| `--retain-observation-chars N` | 工作集开启时保留互补片段和检索结果，排除编辑前的旧源码。默认 64000 字符，0 关闭补充保留。优先保护项可能超过该软预算 |
| `--no-masking` | run 入口关闭旧工具结果折叠，单次输出上限仍生效 |
| `--retrieval map / references / hybrid` | 初始候选文件及可调用的仓库地图、静态同名引用查询。Python AST 无法区分所有动态绑定 |
| `--explore` | 分配总预算中至多 4 步给只读探索，主循环只接收至多 1200 字符的摘要。总预算至少 3 步 |
| `--skills` | 发现 `.agents/skills/<name>/SKILL.md` 和 `skills/<name>/SKILL.md`，先展示名称与描述，模型可调用 `load_skill`。正文不会自动作为脚本执行 |
| `--memory-tag-pairs` | 在正常记忆检索基础上，以题面命中两个独立标签为补充信号。需启用记忆并提供复核库 |

项目技能示例见 [package-review](../examples/skills/package-review/SKILL.md)。这些命令的效果、反例和适用范围见[实测报告](../benchmarks_real/results/20261214/REPORT.md)。

## 5. 让 Agent 根据证据收尾

三个策略默认关闭，可以单独启用。`run` 和 `eval` 使用相同的判定逻辑。运行时只能看公开证据，隐藏测试在 Agent 退出后由评测器注入。具体数据见[收尾策略对照](../benchmarks_real/results/20261215-closeout/REPORT.md)和[首次编辑检查的配对实验](../benchmarks_real/results/20261215-coverage/REPORT.md)。

| 开关 | 触发条件与行为 | 保留的限制 |
|---|---|---|
| `--completion-hint` | 成功修改后，局部自测通过时按权限复核默认 pytest。默认自测已通过时直接核对需求。符合条件时每个版本最多提示一次交卷 | 收到提示后仍可继续修改。模型发出最终回答时仍需独立验收 |
| `--coverage` | 每轮向模型展示需求与证据。评测任务可在 `task.json` 的 `requirements` 提供用于验收的公开节点 | 没有映射会按句提取原需求，最多展示 16 条，只供提醒 |
| `--early-coverage` | 同时开启需求覆盖，首个有成功编辑的完整轮次结束后先检查一次 | 最后一轮没有后续提示机会，仍按终态检查。之后恢复原有触发条件 |
| `--requirements PATH` | 单次 `run` 读取非空 JSON 数组，自动开启覆盖策略 | 只接受公开的相对路径和函数级 pytest 节点 |
| `--tail-budget fixed` | 剩余 3 步以内按当前状态提示 | 固定阈值可作后续对照 |
| `--tail-budget adaptive` | 结合剩余步数、累计费用和当前验证状态决定提示时间 | 不额外增加模型轮次，保留最后一步编辑机会 |

以第 06 题准备好的工作副本为例，以下命令会调用方舟。只在允许发送仓库内容且接受用量费用时运行。

```powershell
python -m agent_harness.cli --provider ark run --repo runs/closeout-1215/suite/task_real_06 --task "校验标签和 wheel 文件名中的解释器段，保留合法自定义解释器" --requirements benchmarks_real/closeout/06/requirements.json --completion-hint --tail-budget adaptive --no-memory --max-steps 16 --sandbox docker --auto-approve-pytest --yes
```

### 清单在什么时候会阻止提交

清单由任务提供方维护。一项可映射多个测试，同一参数化函数的每个实例都需通过。示例来自[超长序列任务](../benchmarks_real/closeout/01/requirements.json)。

```json
[
  {"id":"hash","text":"等价序列的哈希与内置 range 一致","tests":["requirements_public/test_requirements.py::test_hash_contract"]},
  {"id":"space","text":"不展开整个序列","tests":[]}
]
```

每个成功的写操作递增版本号并清空旧证据。同一轮先测后改，刚才的结果也会失效。修改后首次成功自测、默认验收通过的交卷或预算耗尽后的成功补验都可触发检查。启用主动复核时，如果局部自测通过但默认验收失败，会先反馈失败。同版检查结果复用，正式交卷仍重新运行默认验收。清单和证据会进入检查点，续跑需要保持原策略和清单不变。

空正文且没有工具调用的响应、因长度上限中断的无工具回答，都记为 `invalid_submission`。它们占用实际步数与费用，计入连续协议错误上限，不进入提交验收。模型只发出合法工具调用时允许正文为空。编辑后净改动归零时，主动提示会提醒复核原问题，避免把“写过文件”误判为有可交付改动。

| 状态 | 含义 | 能否交卷 |
|---|---|---|
| `pending` | 当前版本尚未检查 | 先运行对应检查 |
| `verified` | 当前版本的映射节点全部通过 | 该项满足 |
| `failed` | 至少一个断言失败 | 拒绝交卷并反馈缺口 |
| `unverified` 且有映射 | 跳过、拒绝授权、节点缺失、未正常收集或报告不可用 | 拒绝交卷，按原因处理 |
| `unverified` 且无映射 | 需要人工确认 | 允许交卷，在回答中列出待核对项 |

### 怎么读预算和指标

自适应策略取剩余步数与按历史平均费用估算可用步数的较小值。尚无成功修改时余 6 步开始聚焦，存在失败时余 4 步提醒修复，已有编辑待验时余 3 步提醒验证，具备交卷条件时余 2 步提醒总结。同一版本同一阶段不持续追加相同提示。费用估计不能保证下一次调用的精确价格，原有费用、步数和循环保护仍然生效。

`completion_decision` 记录当前阶段，`review_feedback` 记录局部成功后默认复核失败，`completion_hint` 和 `budget_hint` 记录实际提示，`coverage_board` 与 `coverage_check` 区分清单展示和执行，`public_check` 标记检查发生在主动复核、交卷还是到限补验。普通评测报告分别统计最终通过、正常交付、正常交卷后隐藏失败、单次通过消耗以及验证耗时。稳定通过后的用量和回归必须重建历史代码版本，详见[离线复验脚本](../scripts/closeout_audit.py)。
