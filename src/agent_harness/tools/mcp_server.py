"""基于官方 MCP Python SDK（FastMCP）的只读 stdio MCP Server。

职责：
1. 将沙盒受控的 `read_file` 与 `grep` 封装为标准 MCP 工具通过 stdio JSON-RPC 暴露；
2. 严禁向 stdout 打印任何非协议日志（日志统一走 stderr），防止污染 JSON-RPC 管道；
3. 内部复用 SandboxWorkspace.from_existing_dir() 与 builtin 工具逻辑，确保路径白名单与
   二进制/大文件防护丝毫不降级。

启动方式：
  python -m agent_harness.tools.mcp_server --sandbox-root <隔离沙盒根目录>
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from agent_harness.sandbox.workspace import SandboxWorkspace
from agent_harness.schemas import ToolCall
from agent_harness.tools.builtin import create_builtin_registry
from agent_harness.tools.permissions import AutoApprovePolicy


def build_readonly_mcp_server(sandbox_root: str | Path) -> FastMCP:
    """构造绑定到指定沙盒目录的只读 FastMCP 服务实例（暴露 read_file 与 grep）。"""
    sandbox = SandboxWorkspace.from_existing_dir(sandbox_root)
    local_registry = create_builtin_registry(sandbox)
    readonly_policy = AutoApprovePolicy(allowed_high_risk_tools=frozenset())

    mcp = FastMCP(name="agent-harness-readonly")

    async def _delegate(tool_name: str, payload: dict[str, object]) -> str:
        res = await local_registry.execute(
            ToolCall(
                id=f"mcp_{tool_name}",
                name=tool_name,
                arguments_raw=json.dumps(payload, ensure_ascii=False),
            ),
            permission_policy=readonly_policy,
        )
        if not res.ok:
            # 将结构化 error_type 前缀带回 Client，使桥接层能精确还原 path_violation / validation_error
            err_tag = res.error_type or "tool_error"
            raise ValueError(f"[{err_tag}] {res.content}")
        return res.content

    @mcp.tool(
        name="read_file",
        description="通过 MCP 读取沙盒内指定文件的文本内容（按行号分页，带行号前缀，严格受路径白名单约束）。",
    )
    async def read_file(
        path: str,
        start_line: int = 1,
        end_line: int | None = None,
    ) -> str:
        payload: dict[str, object] = {"path": path, "start_line": start_line}
        if end_line is not None:
            payload["end_line"] = end_line
        return await _delegate("read_file", payload)

    @mcp.tool(
        name="grep",
        description="通过 MCP 在沙盒内按关键字或正则递归搜索代码，返回 文件:行号:内容。",
    )
    async def grep(
        pattern: str,
        path: str = ".",
        is_regex: bool = False,
        max_results: int = 50,
    ) -> str:
        return await _delegate(
            "grep",
            {
                "pattern": pattern,
                "path": path,
                "is_regex": is_regex,
                "max_results": max_results,
            },
        )

    return mcp


def main(argv: list[str] | None = None) -> int:
    # stdio 模式下 stdout 专供 JSON-RPC 协议使用，全部日志强制写入 stderr
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    parser = argparse.ArgumentParser(description="agent-harness stdio MCP Server (read_file / grep)")
    parser.add_argument(
        "--sandbox-root",
        required=True,
        help="Absolute path of the isolated sandbox directory",
    )
    args = parser.parse_args(argv)

    server = build_readonly_mcp_server(args.sandbox_root)
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
