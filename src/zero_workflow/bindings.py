"""Per-host isolated engine & model bindings (global template + project-local mirror)."""

from __future__ import annotations

import os
import re
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from . import REQUIRED_ROLES, SUPPORTED_ENGINES, SUPPORTED_HOSTS, VALID_MODES, VALID_ROLES
from .errors import SecurityBoundaryError, ZeroWorkflowError
from .paths import (
    atomic_write_json,
    ensure_within,
    file_lock,
    read_json,
    rollback_on_error,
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
    home = user_global_home()
    return ensure_within(home, home / "hosts" / host / "bindings.json")


def project_binding_path(root: Path, host: str) -> Path:
    if host not in SUPPORTED_HOSTS:
        raise ZeroWorkflowError(f"Unsupported host '{host}'.")
    return ensure_within(root, root / ".zero-workflow" / "hosts" / host / "bindings.json")


def load_bindings(host: str, root: Path | None = None) -> dict[str, Any]:
    """Explicit local snapshots override defaults. Never mask a damaged file by changing engines."""
    paths = [global_binding_path(host)]
    if root is not None:
        paths.insert(0, project_binding_path(root, host))
    for path in paths:
        if path.is_file():
            data = read_json(path)
            if not isinstance(data, dict) or not isinstance(data.get("slots"), dict) or data.get("host") not in (None, host):
                raise ZeroWorkflowError(f"Invalid host binding file: {path}")
            for role, slot in data["slots"].items():
                if role not in VALID_ROLES or not isinstance(slot, dict):
                    raise ZeroWorkflowError(f"Invalid slot: {role}")
                slot["required"] = False
            return data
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
    scope: str = "project",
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
    model = model.strip()
    if model.startswith("-") or not model.isprintable() or model == "<codex-model>":
        raise ZeroWorkflowError("Invalid or placeholder model identifier.")
    if engine != "native" and model == "inherit":
        raise ZeroWorkflowError("Specify an actual CLI model.")
    if (mode == "orchestrator" and role != "brain") or (role == "brain" and mode not in (None, "orchestrator")):
        raise ZeroWorkflowError("Only the lead session uses orchestrator mode.")

    def update(slot):
        if engine != slot.get("engine"):
            slot.pop("binary_path", None)
            slot["reasoning_effort"] = None
        elif model != slot.get("model"):
            slot["reasoning_effort"] = None
        slot.pop("follow", None)
        slot.update(required=False, engine=engine, model=model)
        if mode is not None:
            slot["mode"] = mode
        if reasoning_effort is not None:
            slot["reasoning_effort"] = reasoning_effort.strip() or None
        if binary_path is not None:
            slot["binary_path"] = binary_path.strip() or None
        return slot

    return _edit(host, role, root, scope, update)


def unbind_role(host: str, role: str, root: Path | None = None, scope: str = "project") -> dict:
    return _edit(host, role, root, scope, lambda _: _blank_template(host)["slots"][role])


def _edit(host, role, root, scope, update):
    if os.getenv("ZERO_WORKFLOW_WORKER") == "1":
        raise SecurityBoundaryError("Leaf workers cannot update bindings.")
    if scope not in ("both", "project", "global") or role not in VALID_ROLES:
        raise ZeroWorkflowError("Invalid binding scope or role.")
    targets = []
    if scope != "global":
        if root is None or not (root / ".zero-workflow/config.json").is_file():
            raise ZeroWorkflowError("Project bindings require an initialized project.")
        targets.append((root, project_binding_path(root, host)))
    if scope != "project":
        targets.append((None, global_binding_path(host)))
    result = None
    written = []
    with ExitStack() as stack:
        for _, target in targets:
            stack.enter_context(file_lock(target.with_suffix(".lock")))
        stack.enter_context(rollback_on_error(*(p for _, p in targets)))
        for context, target in targets:
            data = load_bindings(host, root=context)
            data["host"] = host
            data["updated_at"] = utc_now()
            current = data["slots"].get(role) or _blank_template(host)["slots"][role]
            data["slots"][role] = update(current)
            atomic_write_json(target, data)
            written.append(str(target))
            if result is None:
                result = data
    return {"host": host, "role": role, "slot": result["slots"][role],
            "written": written, "unbound_required": list_unbound_required_roles(result)}


ENGINES = ("codex-cli", "claude-cli", "agy-cli")
