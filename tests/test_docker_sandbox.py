"""Docker 沙盒双模式（local | docker）单测与真实容器集成测试。"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_harness.config import AgentConfig, SandboxMode
from agent_harness.sandbox import (
    DEFAULT_DOCKER_IMAGE,
    DockerAvailability,
    SandboxWorkspace,
    build_docker_run_command,
    check_docker_available,
    run_command_in_docker,
)
from agent_harness.sandbox import docker as docker_mod
from agent_harness.server import create_app


def test_build_docker_run_command_enforces_security_and_resource_limits(tmp_path: Path) -> None:
    """校验 docker run 参数严格包含断网、CPU/内存/PID 限额、只读根文件系统与工作区挂载。"""
    cname, cmd = build_docker_run_command(
        ["python", "-m", "pytest", "-o", "cache_dir=/tmp/pytest_cache", "-q"],
        cwd=tmp_path,
        image="agent-harness-sandbox:py311",
    )
    assert cname.startswith("agent-sb-")
    assert cmd[:4] == ["docker", "run", "--rm", "--name"]
    assert cmd[4] == cname
    assert "--network" in cmd and cmd[cmd.index("--network") + 1] == "none"
    assert "--cpus" in cmd and cmd[cmd.index("--cpus") + 1] == "1"
    assert "--memory" in cmd and cmd[cmd.index("--memory") + 1] == "512m"
    assert "--pids-limit" in cmd and cmd[cmd.index("--pids-limit") + 1] == "64"
    assert "--read-only" in cmd
    assert "--tmpfs" in cmd and "/tmp:rw,nosuid,size=64m" in cmd
    assert "-v" in cmd and cmd[cmd.index("-v") + 1] == f"{tmp_path.resolve()}:/workspace:rw"
    assert "-w" in cmd and cmd[cmd.index("-w") + 1] == "/workspace"
    assert "PYTHONDONTWRITEBYTECODE=1" in cmd
    assert "PYTHONUTF8=1" in cmd
    assert cmd[-6:] == ["agent-harness-sandbox:py311", "python", "-m", "pytest", "-o", "cache_dir=/tmp/pytest_cache", "-q"] or cmd[-7:] == ["agent-harness-sandbox:py311", "python", "-m", "pytest", "-o", "cache_dir=/tmp/pytest_cache", "-q"]


def test_docker_timeout_and_cancel_invoke_force_remove_container(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """确定性单测：无论超时还是 CancelledError（SSE 断连），均必须触发 docker rm -f 强杀容器。"""
    removed: list[str] = []

    class _DummyStream:
        async def read(self, _n: int = 4096) -> bytes:
            await asyncio.sleep(30.0)
            return b""

    class _HangingProc:
        def __init__(self) -> None:
            self.pid = 999999
            self.returncode: int | None = None
            self.stdout = _DummyStream()
            self.stderr = _DummyStream()
            self._killed = asyncio.Event()

        async def wait(self) -> int:
            await self._killed.wait()
            self.returncode = -9
            return -9

        def kill(self) -> None:
            self._killed.set()

    async def _fake_exec(*_args: Any, **_kwargs: Any) -> _HangingProc:
        return _HangingProc()

    def _fake_rm(container_name: str, *, timeout_sec: float = 5.0) -> bool:
        _ = timeout_sec
        removed.append(container_name)
        return True

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    monkeypatch.setattr(docker_mod, "force_remove_container", _fake_rm)
    monkeypatch.setattr(docker_mod, "kill_process_tree", lambda _pid: True)

    async def _run() -> None:
        # 1. 超时场景
        res = await run_command_in_docker(
            ["python", "-c", "import time; time.sleep(60)"],
            cwd=tmp_path,
            timeout_sec=0.1,
        )
        assert res.timed_out is True
        assert res.killed_process_tree is True
        assert len(removed) == 1
        assert removed[0].startswith("agent-sb-")

        # 2. 协程被取消（模拟 SSE 客户端中途断连）
        task = asyncio.create_task(
            run_command_in_docker(
                ["python", "-c", "import time; time.sleep(60)"],
                cwd=tmp_path,
                timeout_sec=10.0,
            )
        )
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(removed) == 2
        assert removed[1].startswith("agent-sb-")

    asyncio.run(_run())


def test_server_rejects_docker_mode_with_400_when_unavailable(tmp_path: Path) -> None:
    """当 Docker 未就绪时，/health 如实上报 docker_available=False，POST 请求 docker 模式立刻返 400。"""
    allowed = tmp_path / "allowed"
    repo = allowed / "demo"
    repo.mkdir(parents=True)

    fake_unavail = DockerAvailability(
        cli_installed=True,
        daemon_running=False,
        image_ready=False,
        image=DEFAULT_DOCKER_IMAGE,
        detail="Docker 守护进程未启动（测试模拟）",
    )

    app = create_app(
        base_config=AgentConfig(trace_dir=tmp_path / "traces", sandbox_mode=SandboxMode.LOCAL),
        allowed_repo_roots=[allowed],
        db_path=tmp_path / "server.db",
        docker_checker=lambda _img: fake_unavail,
    )

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            health = (await client.get("/health")).json()
            assert health["default_sandbox_mode"] == "local"
            assert health["docker_available"] is False
            assert "未启动" in health["docker_detail"]

            resp = await client.post(
                "/api/v1/runs/stream",
                json={
                    "repo_path": str(repo),
                    "task": "测试 Docker 未就绪熔断",
                    "sandbox_mode": "docker",
                },
            )
            assert resp.status_code == 400
            assert "Docker 沙盒不可用" in resp.json()["detail"]

            # 熔断发生在占槽位之前，活跃运行数必须为 0
            assert (await client.get("/health")).json()["active_runs"] == 0

    asyncio.run(_run())


def test_real_docker_sandbox_pytest_network_isolation_and_timeout_cleanup(tmp_path: Path) -> None:
    """真实 Docker 集成测试：验证 pytest 执行、--network none 断网与超时强杀零容器残留。"""
    avail = check_docker_available(DEFAULT_DOCKER_IMAGE, timeout_sec=3.0)
    if not avail.ready:
        pytest.skip(f"跳过真实 Docker 集成测试：{avail.detail}")

    repo = tmp_path / "mini_repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "src" / "math_ops.py").write_text(
        "def mul(a, b):\n    return a * b\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tests" / "test_math_ops.py").write_text(
        "import os\n"
        "import socket\n"
        "from pathlib import Path\n"
        "from src.math_ops import mul\n\n"
        "def test_mul():\n"
        "    assert mul(6, 7) == 42\n\n"
        "def test_network_is_disabled():\n"
        "    s = socket.socket()\n"
        "    s.settimeout(1.0)\n"
        "    try:\n"
        "        s.connect(('1.1.1.1', 80))\n"
        "        assert False, '容器内居然能连外网！'\n"
        "    except OSError:\n"
        "        pass\n"
        "    finally:\n"
        "        s.close()\n\n"
        "def test_resource_limits_and_read_only_root():\n"
        "    cgroup = Path('/sys/fs/cgroup')\n"
        "    if (cgroup / 'cpu.max').is_file():\n"
        "        quota, period = (cgroup / 'cpu.max').read_text().split()\n"
        "        memory = cgroup / 'memory.max'\n"
        "        pids = cgroup / 'pids.max'\n"
        "    else:\n"
        "        cpu = cgroup / 'cpu'\n"
        "        quota = (cpu / 'cpu.cfs_quota_us').read_text()\n"
        "        period = (cpu / 'cpu.cfs_period_us').read_text()\n"
        "        memory = cgroup / 'memory' / 'memory.limit_in_bytes'\n"
        "        pids = cgroup / 'pids' / 'pids.max'\n"
        "    assert int(quota) == int(period) > 0\n"
        "    assert int(memory.read_text()) == 512 * 1024**2\n"
        "    assert int(pids.read_text()) == 64\n"
        "    assert os.statvfs('/').f_flag & os.ST_RDONLY\n",
        encoding="utf-8",
        newline="\n",
    )

    async def _run() -> None:
        with SandboxWorkspace(repo, mode="docker", docker_image=DEFAULT_DOCKER_IMAGE) as sb:
            # 1. 正常执行 pytest（含断网断言）且不污染 /workspace/.pytest_cache
            res = await sb.run_pytest(["-q"], timeout_sec=20.0)
            assert res.timed_out is False
            assert res.exit_code == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
            assert "3 passed" in res.stdout
            assert not (sb.root / ".pytest_cache").exists()

            # 2. 死循环超时强杀容器，校验零残留容器
            t_res = await run_command_in_docker(
                ["python", "-c", "import time; print('started', flush=True); time.sleep(60)"],
                cwd=sb.root,
                timeout_sec=1.5,
                image=DEFAULT_DOCKER_IMAGE,
            )
            assert t_res.timed_out is True
            assert t_res.killed_process_tree is True

    asyncio.run(_run())

    leftover = subprocess.run(
        ["docker", "ps", "-a", "--filter", "name=agent-sb-", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert leftover.stdout.strip() == "", f"存在未回收的沙盒容器: {leftover.stdout}"
