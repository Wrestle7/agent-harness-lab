"""洋葱模型中间件链组装器。"""

from __future__ import annotations

from collections.abc import Callable

from src.request import Request, Response


Handler = Callable[[Request], Response]
Middleware = Callable[[Request, Handler], Response]


def compose_middlewares(middlewares: list[Middleware], endpoint: Handler) -> Handler:
    """将中间件按注册顺序 [m1, m2] 组装为洋葱模型：m1 进入 -> m2 进入 -> endpoint -> m2 退出 -> m1 退出。"""
    current = endpoint
    for mw in middlewares:
        nxt = current
        current = lambda req, _mw=mw, _nxt=nxt: _mw(req, _nxt)
    return current
