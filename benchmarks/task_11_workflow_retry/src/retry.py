"""异步节点重试辅助函数。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from src.models import RetryConfig


async def run_with_retry(
    fn: Callable[[], Awaitable[Any]],
    cfg: RetryConfig,
) -> tuple[bool, int, Any, BaseException | None]:
    """按 RetryConfig 执行异步函数，返回 (succeeded, attempts, output, last_error)。"""
    total_attempts = max(1, cfg.max_retries)
    attempts = 0
    last_err: BaseException | None = None

    while attempts < total_attempts:
        attempts += 1
        try:
            out = await fn()
            return True, attempts, out, None
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if attempts < total_attempts and cfg.base_delay_sec > 0:
                await asyncio.sleep(cfg.base_delay_sec * (2 ** (attempts - 1)))

    return False, attempts, None, last_err
