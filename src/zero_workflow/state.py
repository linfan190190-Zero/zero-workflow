"""Project continuity, authority detection and recoverable workstream storage."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import __version__
from .errors import SecurityBoundaryError, ZeroWorkflowError
from .paths import (
    atomic_write_json,
    atomic_write_text,
    ensure_gitignore_entries,
    ensure_within,
    file_lock,
    read_json,
    relative_posix,
    rollback_on_error,
    safe_id,
    source_repo_root,
    upsert_managed_block,
    utc_now,
)

STATE_DIR_NAME = ".zero-workflow"
STATUS_START = "<!-- zero-workflow:managed:start -->"
STATUS_END = "<!-- zero-workflow:managed:end -->"
VALID_WORKSTREAM_STATES = ("active", "blocked", "pending_acceptance", "needs_reconciliation")
VALID_FINISH_STATES = ("completed", "cancelled")

DEFAULT_GITIGNORE_ENTRIES = [
    "_scratch/",
    ".zero-workflow/hosts/",
    ".zero-workflow/handoffs/private/",
]

INIT_GITIGNORE_ENTRIES = [
    *DEFAULT_GITIGNORE_ENTRIES,
    "__pycache__/",
    "*.py[cod]",
]


def state_dir(root: Path) -> Path:
    return ensure_within(root, root / STATE_DIR_NAME)


def config_path(root: Path) -> Path:
    return ensure_within(root, state_dir(root) / "config.json")


def index_path(root: Path) -> Path:
    return ensure_within(root, state_dir(root) / "index.json")


def state_lock_path(root: Path) -> Path:
    return ensure_within(root, state_dir(root) / ".state.lock")


def detect_foreign_owner(root: Path, status_file: str = "PROJECT_STATUS.md") -> dict[str, Any] | None:
    """Detect existing workflow/state authorities so Zero Workflow never silently hijacks them."""
    if (root / ".codex" / "development-workflow.json").is_file():
        return {
            "owner": "manage-development-workflow",
            "path": "PROJECT_STATUS.md" if (root / "PROJECT_STATUS.md").is_file() else ".codex/development-workflow.json",
            "writable": False,
        }
    if (root / ".project-continuity" / "config.json").is_file():
        return {
            "owner": "legacy-project-continuity",
            "path": ".project-continuity/config.json",
            "writable": False,
        }
    target = ensure_within(root, root / status_file)
    for name in ("STATE.md", "CODEX_STATE.md", "PROJECT_STATUS.md"):
        if (root / name).is_file() and (root / name).resolve() != target:
            return {"owner": "external-" + name.lower().replace(".", "-"), "path": name, "writable": False}
    if target.is_file():
        text = target.read_text(encoding="utf-8", errors="replace")
        if STATUS_START not in text:
            owner = ("legacy-project-continuity" if "<!-- project-continuity:managed:start -->" in text
                     else "external-markdown-status")
            return {"owner": owner, "path": relative_posix(target, root), "writable": False}
    return None


def module_enabled(cfg: dict[str, Any], key: str) -> bool:
    if cfg.get("schema_version") == 2:
        return key != "goals" or bool(cfg.get("goals_enabled"))
    return cfg.get("modules", {}).get(key, {}).get("enabled") is True


def require_writer(cfg: dict[str, Any], module: str) -> None:
    if os.environ.get("ZERO_WORKFLOW_WORKER") == "1":
        raise SecurityBoundaryError("Leaf workers cannot change project state.")
    if not module_enabled(cfg, module):
        raise ZeroWorkflowError(f"Module '{module}' is disabled.")


def load_config(root: Path) -> dict[str, Any]:
    cfg_file = config_path(root)
    if not cfg_file.is_file():
        raise ZeroWorkflowError(f"Zero Workflow is not initialized in {root}. Run 'init' first.")
    data = read_json(cfg_file)
    if not isinstance(data, dict) or data.get("schema_version") not in (2, 3):
        raise ZeroWorkflowError(f"Unsupported or corrupted config schema in {cfg_file}")
    return data


_ACTIVE_KEYS = ("id", "title", "state", "next_action", "updated_at")


def _active_entry(detail: dict) -> dict:
    return {key: detail[key] for key in _ACTIVE_KEYS}


def load_index(root: Path) -> dict[str, Any]:
    path = index_path(root)
    if not path.is_file():
        raise ZeroWorkflowError(f"Missing {path}. Rebuild the index before continuing.")
    data = read_json(path)
    if (not isinstance(data, dict) or data.get("schema_version") != 2
            or not isinstance(data.get("active"), list) or not isinstance(data.get("recent_outcomes"), list)):
        raise ZeroWorkflowError(f"Corrupted index in {path}. Run repair.")
    ids = set()
    for row in data["active"]:
        if (not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in _ACTIVE_KEYS)
                or row["state"] not in VALID_WORKSTREAM_STATES or row["id"] in ids
                or safe_id(row["id"]) != row["id"]):
            raise ZeroWorkflowError(f"Invalid active entry in {path}. Run repair.")
        ids.add(row["id"])
    for row in data["recent_outcomes"]:
        if (not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in
                ("id", "title", "state", "summary", "archive", "finished_at"))):
            raise ZeroWorkflowError(f"Invalid outcome in {path}. Run repair.")
    directory = ensure_within(root, state_dir(root) / "workstreams")
    if ids != {file.stem for file in directory.glob("*.json")}:
        raise ZeroWorkflowError("Active workstreams differ from the index. Run repair.")
    return data


def _require_status_writer(root: Path, cfg: dict) -> Path:
    require_writer(cfg, "continuity")
    if not cfg.get("status_writable") or detect_foreign_owner(root, cfg["status_file"]):
        raise SecurityBoundaryError("Status is externally managed. Use the owning workflow.")
    return ensure_within(root, root / cfg["status_file"])


def continuity_issues(root: Path) -> list[str]:
    try:
        cfg = load_config(root)
        if not module_enabled(cfg, "continuity") or not cfg.get("status_writable"):
            return []
        idx = load_index(root)
        issues = []
        for row in idx["active"]:
            detail = read_json(_workstream_path(root, row["id"]))
            if not isinstance(detail, dict) or any(row[k] != detail.get(k) for k in _ACTIVE_KEYS):
                issues.append(f"Inconsistent workstream: {row['id']}")
        for row in idx["recent_outcomes"]:
            if not ensure_within(root, root / row["archive"]).is_file():
                issues.append(f"Missing archive: {row['archive']}")
        status = ensure_within(root, root / cfg["status_file"])
        if detect_foreign_owner(root, cfg["status_file"]):
            issues.append("Conflicting project status owner.")
        if not status.is_file():
            issues.append(f"Missing {status.name}")
        else:
            body = status.read_text(encoding="utf-8")
            if (body.count(STATUS_START) != 1 or body.count(STATUS_END) != 1
                    or body.find(STATUS_START) > body.find(STATUS_END)):
                issues.append(f"Malformed managed markers in {status.name}")
            else:
                block = body.split(STATUS_START)[1].split(STATUS_END)[0].strip().splitlines()
                expected = _status_body(root, cfg, idx).splitlines()
                if block[:1] + block[2:] != expected[:1] + expected[2:]:
                    issues.append(f"Managed section in {status.name} differs from the index.")
        return issues
    except (ZeroWorkflowError, OSError, UnicodeError, KeyError, TypeError) as exc:
        return [str(exc)]


def _rebuild_index(root: Path) -> dict:
    active, recent = [], []
    for path in ensure_within(root, state_dir(root) / "workstreams").glob("*.json"):
        row = read_json(ensure_within(root, path))
        if (not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in _ACTIVE_KEYS)
                or row["id"] != path.stem or safe_id(row["id"]) != row["id"]
                or row["state"] not in VALID_WORKSTREAM_STATES):
            raise ZeroWorkflowError(f"Cannot reconstruct invalid workstream {path}.")
        active.append(_active_entry(row))
    for path in ensure_within(root, state_dir(root) / "archive").glob("*/*.json"):
        row = read_json(ensure_within(root, path))
        fields = ("id", "title", "state", "finished_at")
        if (not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in (*fields, "final_summary"))
                or row["state"] not in VALID_FINISH_STATES):
            raise ZeroWorkflowError(f"Cannot reconstruct invalid archive {path}.")
        recent.append({**{k: row[k] for k in fields}, "archive": relative_posix(path, root),
                       "summary": row["final_summary"]})
    active.sort(key=lambda row: row["updated_at"])
    recent.sort(key=lambda row: row["finished_at"], reverse=True)
    return {"schema_version": 2, "updated_at": utc_now(), "active": active, "recent_outcomes": recent[:20]}


def repair_index(root: Path, dry_run: bool = False) -> dict[str, Any]:
    def rebuild() -> dict:
        status = _require_status_writer(root, load_config(root))
        idx = _rebuild_index(root)
        report = {"dry_run": dry_run, "active": len(idx["active"]), "recent": len(idx["recent_outcomes"])}
        if not dry_run:
            with rollback_on_error(index_path(root), status):
                if index_path(root).exists():
                    report["backup"] = _backup(root, index_path(root))
                atomic_write_json(index_path(root), idx)
                render_status_markdown(root, load_config(root), idx)
        return report
    if dry_run:
        return rebuild()
    with file_lock(state_lock_path(root)):
        return rebuild()


def _backup(root: Path, path: Path) -> str:
    backup_dir = ensure_within(root, state_dir(root) / "migration-backups")
    backup_dir.mkdir(parents=True, exist_ok=True)
    dest = backup_dir / f"{path.name}.{uuid4().hex}.bak"
    shutil.copy2(path, dest)
    return relative_posix(dest, root)


def _read_template(name: str) -> str:
    tpl = source_repo_root() / "core" / "templates" / name
    if not tpl.is_file():
        raise ZeroWorkflowError(f"Missing template: {tpl}")
    return tpl.read_text(encoding="utf-8")


def init_project(
    root: Path,
    name: str | None = None,
    summary: str = "",
    handoff_mode: str | None = None,
    status_file: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Legacy API. New projects use the v3 explicit module configuration."""
    old = load_config(root) if config_path(root).exists() else {}
    if old.get("schema_version") == 3:
        raise ZeroWorkflowError("Use the v3 configuration command to change this project.")
    cfg = {
        **old,
        "schema_version": 2,
        "tool_version": __version__,
        "project_name": (name or old.get("project_name") or root.name).strip(),
        "summary": summary or old.get("summary", ""),
        "status_file": status_file or old.get("status_file", "PROJECT_STATUS.md"),
        "handoff_mode": handoff_mode or old.get("handoff_mode", "private"),
        "goals_enabled": bool(old.get("goals_enabled", False)),
        "initialized_at": old.get("initialized_at", utc_now()),
        "updated_at": utc_now(),
    }
    ensure_continuity(root, cfg, force)
    arch = ensure_within(root, root / "ARCHITECTURE.md")
    if not arch.exists():
        atomic_write_text(arch, _read_template("ARCHITECTURE.template.md"))
    ensure_gitignore_entries(root, INIT_GITIGNORE_ENTRIES)
    return cfg


def ensure_continuity(root: Path, cfg: dict, force: bool = False) -> dict:
    require_writer(cfg, "continuity")
    cfg.setdefault("handoff_mode", "private")
    if cfg["handoff_mode"] not in ("private", "shared"):
        raise ZeroWorkflowError("handoff_mode must be 'private' or 'shared'")
    status = ensure_within(root, root / cfg.get("status_file", "PROJECT_STATUS.md"))
    if status.suffix.lower() != ".md" or status.name.lower() in {
        "agents.md", "mission.md", "plan.md", "architecture.md", "acceptance.md"
    } or status.is_relative_to(state_dir(root)):
        raise ZeroWorkflowError("Use a dedicated Markdown status file.")
    cfg["status_file"] = relative_posix(status, root)
    with file_lock(state_lock_path(root)):
        owner = detect_foreign_owner(root, cfg["status_file"])
        if owner and force and owner["owner"] != "external-markdown-status":
            raise SecurityBoundaryError("Migrate the existing status owner separately before enabling writes.")
        with rollback_on_error(status, index_path(root), config_path(root)):
            if owner and not force:
                cfg.update(status_adapter=owner["owner"], status_writable=False, foreign_status_file=owner["path"])
            else:
                if owner:
                    _backup(root, status)
                    upsert_managed_block(status, STATUS_START, STATUS_END, "")
                cfg.pop("foreign_status_file", None)
                cfg.update(status_adapter="zero-workflow", status_writable=True)
                if not status.exists():
                    atomic_write_text(status, _read_template("PROJECT_STATUS.template.md"))
                if not index_path(root).exists():
                    atomic_write_json(index_path(root), _rebuild_index(root))
                render_status_markdown(root, cfg, load_index(root))
            atomic_write_json(config_path(root), cfg)
    return cfg


def _status_body(root: Path, cfg: dict, idx: dict) -> str:
    active = idx.get("active", [])
    recent = idx.get("recent_outcomes", [])[:5]

    lines = [
        f"- **Project**: {cfg.get('project_name', root.name)}",
        f"- **Updated**: {utc_now()}",
        f"- **Status Owner**: `{cfg.get('status_adapter', 'zero-workflow')}`",
        f"- **Goal Anchor**: {'enabled' if cfg.get('goals_enabled') else 'disabled'}",
        "",
        "## Active workstreams",
    ]
    if not active:
        lines.append("- _(none)_")
    else:
        for item in active:
            lines.append(
                f"- `{item['id']}` [{item['state']}] **{item['title']}** — Next: {item.get('next_action', 'TBD')}"
            )

    lines.append("")
    lines.append("## Recent outcomes")
    if not recent:
        lines.append("- _(none)_")
    else:
        for out in recent:
            lines.append(f"- `{out['id']}` [{out['state']}] {out['title']} — {out['summary']}")

    return "\n".join(lines)


def render_status_markdown(root: Path, cfg: dict[str, Any], idx: dict[str, Any]) -> None:
    if not cfg.get("status_writable") or not module_enabled(cfg, "continuity"):
        return
    status_path = _require_status_writer(root, cfg)
    body = _status_body(root, cfg, idx)
    if STATUS_START in body or STATUS_END in body:
        raise ZeroWorkflowError("Managed delimiters are not permitted in status entries.")
    upsert_managed_block(status_path, STATUS_START, STATUS_END, body)


def inspect_capabilities(root: Path) -> dict[str, Any]:
    """Read-only capability inspection (never loads full workstream details)."""
    initialized = config_path(root).is_file()
    if not initialized:
        foreign = detect_foreign_owner(root)
        return {
            "initialized": False,
            "tool_version": __version__,
            "root": str(root.resolve()),
            "foreign_owner": foreign,
            "status_writable": False,
            "goals_enabled": False,
            "active_ids": [],
            "commands": {"read": ["capabilities", "modules"], "write": ["init"]},
        }

    cfg = load_config(root)
    writable = module_enabled(cfg, "continuity") and bool(cfg.get("status_writable"))
    errors = []
    try:
        idx = load_index(root) if writable else {}
    except ZeroWorkflowError as exc:
        idx = {}
        errors.append(str(exc))
    active_ids = [
        {"id": item["id"], "title": item["title"], "state": item["state"], "updated_at": item.get("updated_at")}
        for item in idx.get("active", [])
    ]
    write_cmds = ["checkpoint", "handoff", "finish"] if writable and not errors else []
    read_cmds = ["capabilities", "doctor", "modules"]
    if module_enabled(cfg, "continuity"):
        read_cmds.append("resume")
    if module_enabled(cfg, "goals"):
        write_cmds.extend(["init-goals", "confirm-goals", "drift-check"])
        read_cmds.extend(["anchor", "finalize-check"])
    if module_enabled(cfg, "hygiene"):
        read_cmds.append("hygiene-check")
    if cfg["schema_version"]==3:
        for capability,command in (("experience","experience"),("review","review"),("release","release")):
            if module_enabled(cfg,capability):
                read_cmds.append(command+" list")
                write_cmds.append(command+(" save" if command=="experience" else " record"))
    if module_enabled(cfg, "collaboration"):
        read_cmds.extend(["discover", "show-bindings"])
        write_cmds.extend(["bind", "dispatch"])
    return {
        "initialized": True,
        "project_id": cfg.get("project_id"),
        "modules": cfg.get("modules", {}),
        "errors": errors,
        "tool_version": __version__,
        "root": str(root.resolve()),
        "project_name": cfg.get("project_name"),
        "status_file": cfg.get("foreign_status_file", cfg.get("status_file")),
        "status_adapter": cfg.get("status_adapter"),
        "status_writable": writable,
        "goals_enabled": bool(cfg.get("goals_enabled", False)),
        "architecture_file": "ARCHITECTURE.md" if (root / "ARCHITECTURE.md").is_file() else None,
        "active_count": None if errors else len(active_ids),
        "active_ids": active_ids,
        "commands": {
            "read": read_cmds,
            "write": write_cmds,
        },
    }


def _workstream_path(root: Path, workstream_id: str) -> Path:
    wid = safe_id(workstream_id)
    return ensure_within(root, state_dir(root) / "workstreams" / f"{wid}.json")


def _read_workstream(path: Path, idx: dict) -> dict:
    row = next((item for item in idx["active"] if item["id"] == path.stem), None)
    detail = read_json(path)
    if not row or not isinstance(detail, dict) or any(detail.get(k) != row[k] for k in _ACTIVE_KEYS):
        raise ZeroWorkflowError(f"Inconsistent workstream {path}. Run repair before editing.")
    return detail


def resume_project(root: Path, workstream_id: str | None = None) -> dict[str, Any]:
    """Pull-only restore: neutral inventory without ID, or single focused detail with exact ID."""
    cfg = load_config(root)
    if not module_enabled(cfg, "continuity"):
        raise ZeroWorkflowError("Project memory is disabled.")
    if not cfg.get("status_writable"):
        return {"mode": "external", "status_adapter": cfg["status_adapter"],
                "status_file": cfg.get("foreign_status_file", cfg["status_file"]),
                "note": "Use the project's existing workflow for progress and recovery."}
    idx = load_index(root)
    if not workstream_id:
        return {
            "mode": "inventory",
            "note": "Historical items are unverified carryover. Select one exact ID matching the current request.",
            "project_name": cfg.get("project_name"),
            "active": idx.get("active", []),
            "recent_count": len(idx.get("recent_outcomes", [])),
            "recent_outcomes": idx.get("recent_outcomes", [])[:5],
        }

    wpath = _workstream_path(root, workstream_id)
    if not wpath.is_file():
        raise ZeroWorkflowError(f"Workstream '{workstream_id}' not found in active workstreams.")
    detail = _read_workstream(wpath, idx)
    return {
        "mode": "focused",
        "note": "Verify restored claims against current files and authorities before acting.",
        "project_name": cfg.get("project_name"),
        "workstream": detail,
    }


def checkpoint_workstream(
    root: Path,
    workstream_id: str,
    title: str,
    goal: str,
    summary: str,
    next_action: str,
    state: str = "active",
    decisions: list[str] | None = None,
    blockers: list[str] | None = None,
    references: list[str] | None = None,
    deliverables: list[str] | None = None,
    phase: str | None = None,
    acceptance: list[str] | None = None,
    alignment: str | None = None,
    write_handoff: bool = False,
) -> dict[str, Any]:
    if state not in VALID_WORKSTREAM_STATES:
        raise ZeroWorkflowError(f"Invalid workstream state '{state}'.")

    wid = safe_id(workstream_id)
    with file_lock(state_lock_path(root)):
        cfg = load_config(root)
        status = _require_status_writer(root, cfg)
        idx = load_index(root)
        wpath = _workstream_path(root, wid)
        existing = _read_workstream(wpath, idx) if wpath.is_file() else {}
        now = utc_now()
        record = {
            "id": wid,
            "title": title.strip(),
            "goal": goal.strip(),
            "summary": summary.strip(),
            "next_action": next_action.strip(),
            "state": state,
            "decisions": list(decisions if decisions is not None else existing.get("decisions", [])),
            "blockers": list(blockers if blockers is not None else existing.get("blockers", [])),
            "references": list(references if references is not None else existing.get("references", [])),
            "goal_links": {
                "deliverables": list(deliverables if deliverables is not None else existing.get("goal_links", {}).get("deliverables", [])),
                "phase": phase if phase is not None else existing.get("goal_links", {}).get("phase"),
                "acceptance": list(acceptance if acceptance is not None else existing.get("goal_links", {}).get("acceptance", [])),
                "alignment": alignment if alignment is not None else existing.get("goal_links", {}).get("alignment"),
            },
            "created_at": existing.get("created_at", now),
            "updated_at": now,
        }
        entry = _active_entry(record)
        idx["active"] = [item for item in idx.get("active", []) if item.get("id") != wid]
        idx["active"].append(entry)
        idx["updated_at"] = now
        handoff_rel = None
        if write_handoff:
            mode = cfg.get("handoff_mode", "private")
            hpath = ensure_within(root, state_dir(root) / "handoffs" / mode / f"{wid}.md")
            md = [
                f"# Handoff: {record['title']} (`{wid}`)",
                "",
                f"- **State**: `{state}`",
                f"- **Updated**: {now}",
                f"- **Goal**: {record['goal']}",
                f"- **Summary**: {record['summary']}",
                f"- **Next Action**: {record['next_action']}",
            ]
            if record["decisions"]:
                md.extend(["", "## Decisions", *[f"- {d}" for d in record["decisions"]]])
            if record["blockers"]:
                md.extend(["", "## Blockers", *[f"- {b}" for b in record["blockers"]]])
            if record["references"]:
                md.extend(["", "## References", *[f"- `{r}`" for r in record["references"]]])
            handoff_rel = relative_posix(hpath, root)
        with rollback_on_error(status, index_path(root), wpath, *([hpath] if write_handoff else [])):
            atomic_write_json(wpath, record)
            atomic_write_json(index_path(root), idx)
            render_status_markdown(root, cfg, idx)
            if write_handoff:
                atomic_write_text(hpath, "\n".join(md) + "\n")

    return {"workstream": record, "handoff": handoff_rel}


def finish_workstream(root: Path, workstream_id: str, summary: str, final_state: str = "completed") -> dict[str, Any]:
    if final_state not in VALID_FINISH_STATES:
        raise ZeroWorkflowError(f"Invalid finish state '{final_state}'.")

    wid = safe_id(workstream_id)
    with file_lock(state_lock_path(root)):
        cfg = load_config(root)
        status = _require_status_writer(root, cfg)
        idx = load_index(root)
        wpath = _workstream_path(root, wid)
        if not wpath.is_file():
            raise ZeroWorkflowError(f"Active workstream '{wid}' does not exist.")
        detail = _read_workstream(wpath, idx)
        now = utc_now()
        detail["state"] = final_state
        detail["final_summary"] = summary.strip()
        detail["finished_at"] = now
        detail["updated_at"] = now

        ym = now[:7]
        archive_path = ensure_within(root, state_dir(root) / "archive" / ym / f"{wid}-{uuid4().hex}.json")
        idx["active"] = [item for item in idx.get("active", []) if item.get("id") != wid]
        outcome = {
            "id": wid,
            "title": detail.get("title", wid),
            "state": final_state,
            "summary": summary.strip(),
            "finished_at": now,
            "archive": relative_posix(archive_path, root),
        }
        idx["recent_outcomes"] = [outcome, *idx.get("recent_outcomes", [])][:20]
        idx["updated_at"] = now
        with rollback_on_error(status, index_path(root), wpath, archive_path):
            atomic_write_json(archive_path, detail)
            atomic_write_json(index_path(root), idx)
            render_status_markdown(root, cfg, idx)
            wpath.unlink()
    return outcome
