"""Host adapter orchestration and repository diagnostics (doctor)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

from . import SUPPORTED_HOSTS
from .bindings import list_unbound_required_roles, load_bindings, sync_global_to_project_mirror
from .errors import ZeroWorkflowError
from .hygiene import check_hygiene
from .paths import source_repo_root
from .state import inspect_capabilities


def _load_adapter_module(host: str):
    if host not in SUPPORTED_HOSTS:
        raise ZeroWorkflowError(f"Unsupported host '{host}'. Supported: {', '.join(SUPPORTED_HOSTS)}")
    adapter_py = source_repo_root() / "adapters" / host / "adapter.py"
    if not adapter_py.is_file():
        raise ZeroWorkflowError(f"Adapter implementation missing: {adapter_py}")
    spec = importlib.util.spec_from_file_location(f"zw_adapter_{host.replace('-', '_')}", adapter_py)
    if spec is None or spec.loader is None:
        raise ZeroWorkflowError(f"Failed to load adapter spec: {adapter_py}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sync_project_hosts(root: Path, hosts: list[str]) -> dict[str, Any]:
    """Install/refresh host-specific directories inside ONE shared target repository."""
    results: dict[str, Any] = {}
    for host in hosts:
        mod = _load_adapter_module(host)
        mirror = sync_global_to_project_mirror(root, host)
        res = mod.sync_project(root=root, source_root=source_repo_root(), binding_path=mirror)
        results[host] = res
    return results


def deploy_host_plugin(host: str, target_dir: Path | None = None) -> dict[str, Any]:
    """Deploy a machine-level host bundle (e.g. Antigravity standalone plugin)."""
    mod = _load_adapter_module(host)
    if not hasattr(mod, "deploy_plugin"):
        raise ZeroWorkflowError(f"Host '{host}' uses repository-scoped sync ('init --hosts {host}'), not a global plugin.")
    return mod.deploy_plugin(source_root=source_repo_root(), target_dir=target_dir)


def diagnose_project(root: Path, host: str | None = None) -> dict[str, Any]:
    """Run holistic diagnostics across continuity state, hygiene, and host bindings."""
    checks: list[dict[str, str]] = []

    def add(level: str, code: str, message: str) -> None:
        checks.append({"level": level, "code": code, "message": message})

    caps = inspect_capabilities(root)
    if not caps["initialized"]:
        add("error", "not_initialized", f"Zero Workflow is not initialized in {root}.")
    else:
        add("ok", "initialized", f"Initialized project '{caps.get('project_name')}' (adapter={caps.get('status_adapter')}).")
        if not caps.get("status_writable"):
            add("warn", "readonly_status_adapter", f"Status authority '{caps.get('status_adapter')}' is read-only.")

    hygiene = check_hygiene(root)
    for item in hygiene["issues"]:
        add(item["level"], f"hygiene:{item['code']}", item["message"])

    hosts_to_check = [host] if host else list(SUPPORTED_HOSTS)
    for h in hosts_to_check:
        bpath = root / ".zero-workflow" / "hosts" / h / "bindings.json"
        if bpath.is_file():
            bindings = load_bindings(h, root=root)
            unbound = list_unbound_required_roles(bindings)
            if unbound:
                add("warn", f"bindings:{h}:unbound", f"Host '{h}' has unbound required roles: {', '.join(unbound)}")
            else:
                add("ok", f"bindings:{h}:ready", f"Host '{h}' required role bindings are complete.")

    counts = {
        "error": sum(1 for c in checks if c["level"] == "error"),
        "warn": sum(1 for c in checks if c["level"] == "warn"),
        "ok": sum(1 for c in checks if c["level"] == "ok"),
        "info": sum(1 for c in checks if c["level"] == "info"),
    }
    return {"root": str(root.resolve()), "checks": checks, "counts": counts}
