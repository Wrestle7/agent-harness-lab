---
name: object-state
description: 检查复制、对象持久化、跨版本读取和序列化往返的状态保持。
tags: [序列化, 反序列化, pickle, 往返, 深复制, 浅复制, deepcopy, 持久化]
references: [roundtrip.md]
---

识别构造、运行时变更和恢复三个阶段各自负责的字段，区分需要保存的状态和可重新计算的缓存。用附录 roundtrip.md 核对兼容性检查范围。不要把不可信的输入交给反序列化接口。
