import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import socket
import threading
import time
from uuid import uuid4

from mcp.server.fastmcp import FastMCP

from agent_harness.context import truncate_head_tail
from agent_harness.loop import make_no_test_edit_guard
from agent_harness.sandbox import SandboxWorkspace
from agent_harness.schemas import ToolCall
from agent_harness.tools import AutoApprovePolicy, create_builtin_registry


def lab_server(root: Path, image: str):
    # 服务只接受比较脚本创建的临时任务副本，不能将任意项目作为可写工作区。
    root = root.resolve(strict=True)
    scratch = Path(__file__).resolve().parents[1] / ".tmp_sandbox" / "work"
    if not root.is_relative_to(scratch.resolve()) or root.name != "repo" or not root.parent.name.startswith("agent-harness-"):
        raise ValueError("必须使用独立的任务沙盒")
    if (root / ".git").exists() or (root / "hidden_tests").exists():
        raise ValueError("副本含有不可见内容")
    log = root.parent / "calls.jsonl"
    box = SandboxWorkspace.from_existing_dir(root, mode="docker", docker_image=image)
    registry = create_builtin_registry(box)
    policy = AutoApprovePolicy(write_guard=make_no_test_edit_guard(box))
    server = FastMCP(name="lab", stateless_http=True, json_response=True, log_level="WARNING")
    lock = asyncio.Lock()

    async def invoke(name, args):
        async with lock:
            call = ToolCall(id=uuid4().hex, name=name, arguments_raw=json.dumps(args))
            result = await registry.execute(call, permission_policy=policy, timeout_sec=35)
            record = dict(name=name, ok=result.ok, error_type=result.error_type)
            if name == "edit_file" and result.ok:
                record["path"] = box.to_relative_posix(box.resolve_path(args["path"]))
            with log.open("a", encoding="utf8") as out:
                out.write(json.dumps(record) + "\n")
            return truncate_head_tail(result.content).text

    @server.tool()
    async def list_files(path: str = ".", max_depth: int = 3, max_entries: int = 200) -> str:
        """按目录列出仓库相对路径。"""
        return await invoke("list_files", dict(path=path, max_depth=max_depth, max_entries=max_entries))

    @server.tool()
    async def read_file(path: str, start_line: int = 1, end_line: int | None = None) -> str:
        """按行号读取文件，路径相对仓库根，每次最多 200 行。"""
        return await invoke("read_file", dict(path=path, start_line=start_line, end_line=end_line))

    @server.tool()
    async def grep(pattern: str, path: str = ".", is_regex: bool = False, max_results: int = 50) -> str:
        """在仓库搜索文本或正则，返回路径、行号、内容。"""
        return await invoke("grep", dict(pattern=pattern, path=path, is_regex=is_regex, max_results=max_results))

    @server.tool()
    async def edit_file(path: str, old_text: str, new_text: str) -> str:
        """将唯一精确匹配的片段替换为新内容。不得改测试。"""
        return await invoke("edit_file", dict(path=path, old_text=old_text, new_text=new_text))

    @server.tool()
    async def run_pytest(target: str = ".", keyword: str | None = None, timeout_sec: float | None = None) -> str:
        """在断网 Docker 中运行 pytest，默认执行验收检查。"""
        return await invoke("run_pytest", dict(target=target, keyword=keyword, timeout_sec=timeout_sec))

    return server


@contextmanager
def ready_mcp(root: Path, image: str):
    """在启动客户端之前完成 MCP 初始化，避免首次模型请求早于工具发现。"""
    import uvicorn
    from starlette.responses import Response

    ticket = secrets.token_hex(32)
    app = lab_server(root, image).streamable_http_app()

    async def guarded(scope, receive, send):
        if scope["type"] == "http":
            token = dict(scope.get("headers", [])).get(b"authorization", b"")
            if not secrets.compare_digest(token, f"Bearer {ticket}".encode()):
                return await Response(status_code=403)(scope, receive, send)
            # 本实验只用发起请求的 JSON 响应，不提供独立的服务端通知流。
            if scope["method"] == "GET" and scope["path"] == "/mcp":
                return await Response(status_code=405, headers={"Allow": "POST"})(scope, receive, send)
        return await app(scope, receive, send)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(guarded, log_level="error", access_log=False, ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            limit = time.monotonic() + 15
            while not server.started:
                if not thread.is_alive() or time.monotonic() > limit:
                    raise RuntimeError("MCP 服务启动失败")
                thread.join(0.05)
            yield {"url": f"http://127.0.0.1:{port}/mcp", "headers": {"Authorization": f"Bearer {ticket}"},
                   "deferred": False}
        finally:
            server.should_exit = True
            thread.join(10)
            if thread.is_alive():
                raise RuntimeError("MCP 服务未按时退出")


if __name__ == "__main__":
    lab_server(Path(os.environ["LAB_REPO"]), os.environ["LAB_IMAGE"]).run(transport="stdio")
