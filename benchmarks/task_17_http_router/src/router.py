"""Web HTTP 路由器：路由注册、优先级裁决、404/405 响应与中间件执行。"""

from __future__ import annotations

from dataclasses import dataclass

from src.middleware import Handler, Middleware, compose_middlewares
from src.pattern import match_pattern
from src.request import Request, Response


@dataclass(frozen=True)
class _RouteEntry:
    method: str
    pattern: str
    handler: Handler


class HttpRouter:
    def __init__(self) -> None:
        self._routes: list[_RouteEntry] = []
        self._middlewares: list[Middleware] = []

    def use(self, middleware: Middleware) -> None:
        self._middlewares.append(middleware)

    def add_route(self, method: str, pattern: str, handler: Handler) -> None:
        self._routes.append(_RouteEntry(method=method.upper(), pattern=pattern, handler=handler))

    def dispatch(self, method: str, path: str, *, headers: dict[str, str] | None = None) -> Response:
        req_method = method.upper()
        req = Request(method=req_method, path=path, headers=dict(headers or {}))

        def _core_handler(request: Request) -> Response:
            for entry in self._routes:
                m = match_pattern(entry.pattern, request.path)
                if m is not None and entry.method == request.method:
                    request.params = m.params
                    return entry.handler(request)
            return Response(status=404, body="Not Found")

        pipeline = compose_middlewares(self._middlewares, _core_handler)
        return pipeline(req)
