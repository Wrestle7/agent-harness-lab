# 20 道真实仓库任务的来源

每道题固定在对应实现提交的第一父提交。题面由本项目改写，公开用例和隐藏用例由本项目编写。10 道题能关联到单独的 GitHub Issue，另 10 道以 PR 作为问题来源。表中的短哈希链接到完整提交，机器读取的哈希在 [manifest.json](manifest.json)。

| 题号 | 问题 | 仓库 | Issue | PR | 实现提交 | 证据位置 |
|---|---|---|---|---|---|---|
| 01 | 超长等差序列 | more-itertools | [#1344](https://github.com/more-itertools/more-itertools/issues/1344) | [#1345](https://github.com/more-itertools/more-itertools/pull/1345) | [c6292147](https://github.com/more-itertools/more-itertools/commit/c629214760c78c0a2235e896d335cccfb3a64466) | PR 正文关联 Issue |
| 02 | 空输入的滑动替换 | more-itertools | [#1336](https://github.com/more-itertools/more-itertools/issues/1336) | — | [af341af7](https://github.com/more-itertools/more-itertools/commit/af341af7fd98bd77246930eed7260ee64f83201e) | 修复提交 |
| 03 | 反向切片过度消费 | more-itertools | — | [#1322](https://github.com/more-itertools/more-itertools/pull/1322) | [e6ce1b0f](https://github.com/more-itertools/more-itertools/commit/e6ce1b0f65a57c459fc5004ad84158447b65b0ac) | [关联提交](https://github.com/more-itertools/more-itertools/commit/69dbc3392928afe1cc892a387bf0e721522f21c2) |
| 04 | 环境变量提示 | click | — | [#3884](https://github.com/pallets/click/pull/3884) | [c53d3732](https://github.com/pallets/click/commit/c53d3732b98c764932e146c007146ad402acb229) | [关联提交](https://github.com/pallets/click/commit/8c73ff134480f436faa0d041bd19aaf949aac22c) |
| 05 | 无锁解释器的兼容标签 | packaging | — | [#1555](https://github.com/pypa/packaging/pull/1555) | [cf2cdf09](https://github.com/pypa/packaging/commit/cf2cdf099375f7e208168cd2d8880699aeef0583) | 修复提交 |
| 06 | 解释器标记校验 | packaging | [#577](https://github.com/pypa/packaging/issues/577) | [#1351](https://github.com/pypa/packaging/pull/1351) | [26fa1d42](https://github.com/pypa/packaging/commit/26fa1d42ccd98010d5fcf701dd10069e761b034c) | PR 正文关联 Issue |
| 07 | 窄终端排版 | click | [#3362](https://github.com/pallets/click/issues/3362) | [#3902](https://github.com/pallets/click/pull/3902) | [7996a89c](https://github.com/pallets/click/commit/7996a89c5a4ce1c451e2e1c9c5a00eb0c844d4ce) | [关联提交](https://github.com/pallets/click/commit/a46a95c733d0ed72f63cd2915f2bc4a09a7179f9) |
| 08 | 环境标记的引号规则 | packaging | [#1399](https://github.com/pypa/packaging/issues/1399) | [#1403](https://github.com/pypa/packaging/pull/1403) | [1eb66ee0](https://github.com/pypa/packaging/commit/1eb66ee0a5259a2f6ffb23735bf9a6757abc1e7b) | PR 正文关联 Issue |
| 09 | 选项默认值的复制 | click | — | [#3805](https://github.com/pallets/click/pull/3805) | [f58ca3e8](https://github.com/pallets/click/commit/f58ca3e81424a35626c8a475eb59ab95589008ce) | [关联提交](https://github.com/pallets/click/commit/4295457ddc7b5ca9a733d59ca40d9651b02b9b1d) |
| 10 | 诊断位置接口 | packaging | — | [#1547](https://github.com/pypa/packaging/pull/1547) | [0efe21aa](https://github.com/pypa/packaging/commit/0efe21aa398df645c259ee31e54a8a4400b1fc6b) | 修复提交 |
| 11 | 单次执行的上下文设置 | click | [#2110](https://github.com/pallets/click/issues/2110) | [#3896](https://github.com/pallets/click/pull/3896) | [90a2973f](https://github.com/pallets/click/commit/90a2973f85fffc4d8a20effb2bcdff3f394c5e62) | [关联提交](https://github.com/pallets/click/commit/fdb65f4809719580436acb067410cec64433e5de) |
| 12 | 混合输入的版本约束 | packaging | — | [#1485](https://github.com/pypa/packaging/pull/1485) | [9afc1879](https://github.com/pypa/packaging/commit/9afc187996400b417b7109b1b3452d7fdcfe7696) | 修复提交 |
| 13 | 延迟格式化解析异常 | packaging | — | [#1554](https://github.com/pypa/packaging/pull/1554) | [f91ea793](https://github.com/pypa/packaging/commit/f91ea7931fa551eb498ca2cdf5644dbbf20bcbc6) | 修复提交 |
| 14 | 版本对象无副作用裁剪 | packaging | — | [#1523](https://github.com/pypa/packaging/pull/1523) | [268e4549](https://github.com/pypa/packaging/commit/268e4549b500117d8af5d0a11c1b9a2e8a0d06bb) | 修复提交 |
| 15 | 源码发行包缺失开发文件 | more-itertools | — | [#1331](https://github.com/more-itertools/more-itertools/pull/1331) | [da864da6](https://github.com/more-itertools/more-itertools/commit/da864da6d8beaa49d693b719cbc21a5d88dfb475) | [关联提交](https://github.com/more-itertools/more-itertools/commit/4aeb4338ae1407d8da9723e86da99efeb446f719) |
| 16 | 发行包遗失更新日志 | click | — | [#3685](https://github.com/pallets/click/pull/3685) | [b3a191bf](https://github.com/pallets/click/commit/b3a191bf58db2a4bd13706981af78d41b7b5a056) | [关联提交](https://github.com/pallets/click/commit/42235de05e38e3b9c9346662a3c6b6a36901b8a1) |
| 17 | 可窥视迭代器的运行时类型标注 | more-itertools | [#849](https://github.com/more-itertools/more-itertools/issues/849) | — | [ddc0d867](https://github.com/more-itertools/more-itertools/commit/ddc0d867703639bd81abd9bf9bd4c7db28365a50) | 修复提交 |
| 18 | 进度条结束时的余数 | click | [#3571](https://github.com/pallets/click/issues/3571) | — | [f316d5cb](https://github.com/pallets/click/commit/f316d5cb3aa89b57c14aee54da6ac9062ac5bec4) | 修复提交 |
| 19 | 任意相等约束后的空格 | packaging | [#1500](https://github.com/pypa/packaging/issues/1500) | [#1531](https://github.com/pypa/packaging/pull/1531) | [5a7d3386](https://github.com/pypa/packaging/commit/5a7d3386d2777180a381eb947f21293124ce8df5) | 修复提交 |
| 20 | 序列化后的预发行版本策略 | packaging | [#1204](https://github.com/pypa/packaging/issues/1204) | [#1206](https://github.com/pypa/packaging/pull/1206) | [5c163f53](https://github.com/pypa/packaging/commit/5c163f5382fb6cba408b7c42efb8a03ffa041f4b) | 修复提交 |

运行 `python scripts/real_suite.py --sandbox docker --sources-only` 可以核对修复提交与关联提交的祖先关系，以及提交消息中的编号。01、06、08 的 Issue 由 PR 正文关联，脚本仅校验对应的 PR 和提交。原始讨论和最终合入的变更范围有时不同，验收只覆盖 [checks](checks) 实际检查的行为。

01–16 先用于开发和诊断。17–20 在第一批进度提醒对照完成后新增，用来独立复核提醒实验，之后也用于组合复测。
