"""Exceptions for DAG task scheduling."""

from __future__ import annotations


class CycleError(ValueError):
    """Raised when task dependencies form one or more cycles."""
