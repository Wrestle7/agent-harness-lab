"""Web HTTP 路由器优先级、URL 解码、405 Allow 与洋葱中间件测试。"""

from src.request import Request, Response
from src.router import HttpRouter


def test_static_beats_param_beats_wildcard_regardless_of_registration_order() -> None:
    router = HttpRouter()
    # 故意先注册最宽泛的通配与参数路由，最后注册静态路由
    router.add_route("GET", "/files/*filepath", lambda r: Response(200, f"wild:{r.params['filepath']}"))
    router.add_route("GET", "/users/:id", lambda r: Response(200, f"param:{r.params['id']}"))
    router.add_route("GET", "/users/me", lambda r: Response(200, "static:me"))

    assert router.dispatch("GET", "/users/me").body == "static:me"
    # URL 编码的参数必须解码（Alice%20Smith -> Alice Smith）
    assert router.dispatch("GET", "/users/Alice%20Smith").body == "param:Alice Smith"
    assert router.dispatch("GET", "/files/docs/a%20b.txt").body == "wild:docs/a b.txt"


def test_method_not_allowed_returns_405_with_sorted_allow_header() -> None:
    router = HttpRouter()
    router.add_route("POST", "/items/:id", lambda r: Response(201, "created"))
    router.add_route("GET", "/items/:id", lambda r: Response(200, "ok"))

    res = router.dispatch("DELETE", "/items/42")
    assert res.status == 405
    assert res.headers.get("Allow") == "GET, POST"
    assert router.dispatch("GET", "/unknown").status == 404


def test_middleware_onion_order() -> None:
    router = HttpRouter()
    trace: list[str] = []

    def mw1(req: Request, nxt) -> Response:
        trace.append("mw1:before")
        resp = nxt(req)
        trace.append("mw1:after")
        return resp

    def mw2(req: Request, nxt) -> Response:
        trace.append("mw2:before")
        resp = nxt(req)
        trace.append("mw2:after")
        return resp

    router.use(mw1)
    router.use(mw2)
    router.add_route("GET", "/ping", lambda r: (trace.append("handler"), Response(200, "pong"))[1])

    resp = router.dispatch("GET", "/ping")
    assert resp.status == 200
    assert trace == ["mw1:before", "mw2:before", "handler", "mw2:after", "mw1:after"]
