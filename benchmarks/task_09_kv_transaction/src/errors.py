"""事务 KV 异常定义。"""

from __future__ import annotations


class TransactionError(RuntimeError):
    """无活动事务或非法事务操作异常。"""


class SavepointError(TransactionError):
    """命名 Savepoint 不存在或操作非法。"""
