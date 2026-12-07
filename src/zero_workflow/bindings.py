"""Per-host isolated engine & model bindings (global template + project-local mirror)."""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

from . import REQUIRED_ROLES, SUPPORTED_ENGINES, SUPPORTED_HOSTS, VALID_MODES, VALID_ROLES
from .errors import SecurityBoundaryError, ZeroWorkflowError
from .paths import (
    atomic_write_json,
    ensure_within,
    read_json,
    source_repo_root,
    user_global_home,
    utc_now,
)


READ_ONLY_ROLES = ("researcher", "reviewer")
EFFORT_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,32}$")


def _blank_template(host: str) -> dict[str, Any]:
    tpl_path = source_repo_root() / "core" / "schema" / "slots.template.json"
    data = read_json(tpl_path)
    data["host"] = host
    return data


def global_binding_path(host: str) -> Path:
    if host not in SUPPORTED_HOSTS:
        raise ZeroWorkflowError(f"Unsupported host '{host}'.")
    return user_global_home() / "hosts" / host / "bindings.json"


def project_binding_path(root: Path, host: str) -> Path:
    if host not in SUPPORTED_HOSTS:
        raise ZeroWorkflowError(f"Unsupported host '{host}'.")
    return ensure_within(root, root / ".zero-workflow" / "hosts" / host / "bindings.json")


def _safe_read_json(path: Path) -> dict[str, Any] | None:
    try:
        if path.is_file():
            return read_json(path)
    except (OSError, ZeroWorkflowError):
        return None
    return None


def load_bindings(host: str, root: Path | None = None) -> dict[str, Any]:
    """Load bindings for one host: project-local mirror -> global template -> blank slots."""
    if host not in SUPPORTED_HOSTS:
        raise ZeroWorkflowError(f"Unsupported host '{host}'.")
    if root is not None:
        local = _safe_read_json(project_binding_path(root, host))
        if isinstance(local, dict) and isinstance(local.get("slots"), dict):
            return local
    glob = _safe_read_json(global_binding_path(host))
    if isinstance(glob, dict) and isinstance(glob.get("slots"), dict):
        return glob
    return _blank_template(host)


def list_unbound_required_roles(bindings: dict[str, Any]) -> list[str]:
    slots = bindings.get("slots", {})
    missing: list[str] = []
    for role in REQUIRED_ROLES:
        entry = slots.get(role, {})
        if not entry.get("engine") or not entry.get("model"):
            missing.append(role)
    return missing


def sync_global_to_project_mirror(root: Path, host: str) -> Path:
    """Copy existing global host bindings (or blank template) into .zero-workflow/hosts/<host>/."""
    target = project_binding_path(root, host)
    if target.is_file():
        return target
    data = load_bindings(host, root=None)
    data["host"] = host
    atomic_write_json(target, data)
    return target


def bind_role(
    host: str,
    role: str,
    engine: str,
    model: str,
    mode: str | None = None,
    reasoning_effort: str | None = None,
    binary_path: str | None = None,
    root: Path | None = None,
    scope: str = "both",
) -> dict[str, Any]:
    """Bind a role slot for one host without affecting any other host's bindings."""
    if host not in SUPPORTED_HOSTS:
        raise ZeroWorkflowError(f"Unsupported host '{host}'.")
    if role not in VALID_ROLES:
        raise ZeroWorkflowError(f"Unsupported role '{role}'. Valid: {', '.join(VALID_ROLES)}")
    if engine not in SUPPORTED_ENGINES:
        raise ZeroWorkflowError(f"Unsupported engine '{engine}'. Valid: {', '.join(SUPPORTED_ENGINES)}")
    if not model or not model.strip():
        raise ZeroWorkflowError("Model identifier must be non-empty.")
    if mode is not None and mode not in VALID_MODES:
        raise ZeroWorkflowError(f"Unsupported mode '{mode}'. Valid: {', '.join(VALID_MODES)}")
    if role in READ_ONLY_ROLES and mode is not None and mode != "read-only":
        raise SecurityBoundaryError(f"Role '{role}' is strictly read-only and cannot be bound with mode '{mode}'.")
    if reasoning_effort is not None:
        cleaned_effort = reasoning_effort.strip()
        if cleaned_effort and not EFFORT_PATTERN.match(cleaned_effort):
            raise ZeroWorkflowError(
                f"Invalid reasoning_effort '{reasoning_effort}'. Use only ASCII letters, digits, '.', '_', or '-'."
            )
    if scope not in ("both", "project", "global"):
        raise ZeroWorkflowError("Scope must be 'both', 'project', or 'global'.")

    data = copy.deepcopy(load_bindings(host, root=root))
    data["host"] = host
    data["updated_at"] = utc_now()
    slot = data.setdefault("slots", {}).setdefault(
        role,
        {"required": role in REQUIRED_ROLES, "mode": "read-only" if role in ("researcher", "reviewer") else "workspace-write"},
    )
    slot["engine"] = engine
    slot["model"] = model.strip()
    if mode is not None:
        slot["mode"] = mode
    if reasoning_effort is not None:
        slot["reasoning_effort"] = reasoning_effort.strip() or None
    if binary_path is not None:
        slot["binary_path"] = binary_path.strip() or None

    written: list[str] = []
    if scope in ("both", "project") and root is not None:
        p = project_binding_path(root, host)
        atomic_write_json(p, data)
        written.append(str(p))
    if scope in ("both", "global"):
        try:
            gp = global_binding_path(host)
            atomic_write_json(gp, data)
            written.append(str(gp))
        except OSError:
            if scope == "global":
                raise ZeroWorkflowError(f"Unable to write global host bindings at {global_binding_path(host)}")

    return {"host": host, "role": role, "slot": slot, "written": written, "unbound_required": list_unbound_required_roles(data)}
