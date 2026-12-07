"""Shared error types and exit codes for Zero Workflow."""

from __future__ import annotations


class ZeroWorkflowError(RuntimeError):
    """Expected, user-facing domain or safety error (exit code 2)."""


class SecurityBoundaryError(ZeroWorkflowError):
    """Raised when an operation attempts to cross a path, recursion, or ownership boundary."""
