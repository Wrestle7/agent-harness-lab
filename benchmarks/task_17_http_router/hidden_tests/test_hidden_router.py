"""Hidden holdout tests for task_17_http_router."""

from src.request import Request, Response
from src.router import HttpRouter


def test_hidden_nested_specificity_405_and_three_middlewares() -> None:
    router = HttpRouter()
    order: list[str] = []

    for label in ("A", "B", "C"):
        def _make(tag: str):
            def _mw(req: Request, nxt) -> Response:
                order.append(f"{tag}>")
                res = nxt(req)
                order.append(f"<{tag}")
                return res
            return _mw
        router.use(_make(label))

    router.add_route("GET", "/api/*rest", lambda r: Response(200, f"w:{r.params['rest']}"))
    router.add_route("GET", "/api/:ver/items/:id", lambda r: Response(200, f"p:{r.params['ver']}:{r.params['id']}"))
    router.add_route("GET", "/api/v1/items/featured", lambda r: Response(200, "s:featured"))
    router.add_route("PUT", "/api/v1/items/featured", lambda r: Response(200, "put:featured"))

    r1 = router.dispatch("GET", "/api/v1/items/featured?limit=10")
    assert r1.body == "s:featured"
    assert order == ["A>", "B>", "C>", "<C", "<B", "<A"]

    r2 = router.dispatch("GET", "/api/v2/items/hello%2Fworld")
    assert r2.body == "p:v2:hello/world"

    r3 = router.dispatch("PATCH", "/api/v1/items/featured")
    assert r3.status == 405
    assert r3.headers.get("Allow") == "GET, PUT"
