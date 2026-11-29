"""Sliding window rate limiter configuration and quota models."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class QuotaSnapshot:
    """Point-in-time quota snapshot for a single user."""

    user_id: str
    used: int
    limit: int
    remaining: int
    window_seconds: float
