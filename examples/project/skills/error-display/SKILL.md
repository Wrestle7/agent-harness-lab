---
name: error-display
description: 检查 Python 异常的结构化字段、显示文本、调用链与继承行为。
tags: [报错展示, 异常类, 异常对象, 格式化异常, 语法错误, 错误消息, 诊断, message, __str__]
references: [call-chain.md]
---

从产生原始错误的位置读到最终对外暴露异常的位置，核实中间层是否丢失信息。涉及构造函数、属性、字符串化相互调用时，使用附录 call-chain.md 检查调用顺序。
