---
name: iterable-contract
description: 处理惰性输入、流式转换、窗口、切片和迭代器的消费边界。
tags: [迭代器, 可迭代, 滑动窗口, 切片, 惰性, 生成器, 流式, 预取, iterable]
references: [consumption.md]
---

从数据进入生成器的位置追踪第一次读取和最后一次输出，区分原始数据、缓存和内部占位。检查调用者是否还要继续消费同一个输入。

涉及空输入、部分消费或延迟执行时，查阅附录 consumption.md，再按当前接口的文档与现有测试选取边界。
