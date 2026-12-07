"""Schema 2 three-tier continuity state and read-only legacy owner compatibility."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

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


def detect_foreign_owner(root: Path) -> dict[str, Any] | None:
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
    status = root / "PROJECT_STATUS.md"
    if status.is_file():
        text = status.read_text(encoding="utf-8", errors="replace")
        if STATUS_START not in text:
            if "<!-- project-continuity:managed:start -->" in text:
                return {"owner": "legacy-project-continuity", "path": "PROJECT_STATUS.md", "writable": False}
            return {"owner": "external-markdown-status", "path": "PROJECT_STATUS.md", "writable": False}
    if (root / "STATE.md").is_file():
        return {"owner": "external-state-md", "path": "STATE.md", "writable": False}
    return None


def load_config(root: Path) -> dict[str, Any]:
    cfg_file = config_path(root)
    if not cfg_file.is_file():
        raise ZeroWorkflowError(f"Zero Workflow is not initialized in {root}. Run 'init' first.")
    data = read_json(cfg_file)
    if not isinstance(data, dict) or data.get("schema_version") != 2:
        raise ZeroWorkflowError(f"Unsupported or corrupted config schema in {cfg_file}")
    return data


def load_index(root: Path) -> dict[str, Any]:
    idx_file = index_path(root)
    if not idx_file.is_file():
        return {"schema_version": 2, "updated_at": utc_now(), "active": [], "recent_outcomes": []}
    data = read_json(idx_file)
    if not isinstance(data, dict):
        raise ZeroWorkflowError(f"Corrupted index in {idx_file}")
    data.setdefault("active", [])
    data.setdefault("recent_outcomes", [])
    return data


def _read_template(name: str) -> str:
    tpl = source_repo_root() / "core" / "templates" / name
    if not tpl.is_file():
        raise ZeroWorkflowError(f"Missing template: {tpl}")
    return tpl.read_text(encoding="utf-8")


def init_project(
    root: Path,
    name: str | None = None,
    summary: str = "",
    handoff_mode: str = "private",
    status_file: str = "PROJECT_STATUS.md",
    force: bool = False,
) -> dict[str, Any]:
    """Initialize Zero Workflow inside a single shared repository."""
    if handoff_mode not in ("private", "shared"):
        raise ZeroWorkflowError("handoff_mode must be 'private' or 'shared'")

    project_name = (name or root.name).strip()
    status_path = ensure_within(root, root / status_file)
    arch_path = ensure_within(root, root / "ARCHITECTURE.md")

    sdir = state_dir(root)
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "workstreams").mkdir(parents=True, exist_ok=True)
    (sdir / "archive").mkdir(parents=True, exist_ok=True)
    (sdir / "handoffs" / "private").mkdir(parents=True, exist_ok=True)
    (sdir / "handoffs" / "shared").mkdir(parents=True, exist_ok=True)
    (sdir / "hosts").mkdir(parents=True, exist_ok=True)

    with file_lock(state_lock_path(root)):
        foreign = detect_foreign_owner(root)
        adapter = "zero-workflow"
        writable_status = True

        if foreign and not force:
            adapter = foreign["owner"]
            writable_status = False
        elif foreign and force and status_path.is_file():
            backup_dir = ensure_within(root, sdir / "migration-backups")
            backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = utc_now().replace(":", "").replace("-", "")
            shutil.copy2(status_path, backup_dir / f"{status_path.name}.{stamp}.bak")
            atomic_write_text(status_path, _read_template("PROJECT_STATUS.template.md"))
        elif not status_path.exists():
            atomic_write_text(status_path, _read_template("PROJECT_STATUS.template.md"))

        if not arch_path.exists():
            atomic_write_text(arch_path, _read_template("ARCHITECTURE.template.md"))

        existing_cfg = read_json(config_path(root)) if config_path(root).is_file() else {}
        cfg = {
            "schema_version": 2,
            "tool_version": __version__,
            "project_name": project_name,
            "summary": summary or existing_cfg.get("summary", ""),
            "status_file": relative_posix(status_path, root),
            "status_adapter": adapter,
            "status_writable": writable_status,
            "handoff_mode": handoff_mode,
            "goals_enabled": bool(existing_cfg.get("goals_enabled", False)),
            "initialized_at": existing_cfg.get("initialized_at", utc_now()),
            "updated_at": utc_now(),
        }
        atomic_write_json(config_path(root), cfg)

        if not index_path(root).is_file():
            atomic_write_json(
                index_path(root),
                {"schema_version": 2, "updated_at": utc_now(), "active": [], "recent_outcomes": []},
            )

        ensure_gitignore_entries(root, INIT_GITIGNORE_ENTRIES)

        if writable_status:
            render_status_markdown(root, cfg, load_index(root))

    return cfg


def render_status_markdown(root: Path, cfg: dict[str, Any], idx: dict[str, Any]) -> None:
    if not cfg.get("status_writable", False):
        return
    status_path = ensure_within(root, root / cfg["status_file"])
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

    upsert_managed_block(status_path, STATUS_START, STATUS_END, "\n".join(lines))


def inspect_capabilities(root: Path) -> dict[str, Any]:
    """Read-only capability inspection (never loads full workstream details)."""
    initialized = config_path(root).is_file()
    foreign = detect_foreign_owner(root)
    if not initialized:
        return {
            "initialized": False,
            "tool_version": __version__,
            "root": str(root.resolve()),
            "foreign_owner": foreign,
            "status_writable": False,
            "goals_enabled": False,
            "active_ids": [],
            "commands": {"read": ["capabilities", "discover", "hygiene-check"], "write": ["init"]},
        }

    cfg = load_config(root)
    idx = load_index(root)
    active_ids = [
        {"id": item["id"], "title": item["title"], "state": item["state"], "updated_at": item.get("updated_at")}
        for item in idx.get("active", [])
    ]
    writable = bool(cfg.get("status_writable", False))
    write_cmds = ["checkpoint", "handoff", "finish"] if writable else []
    write_cmds.extend(["init-goals", "confirm-goals", "drift-check", "bind", "dispatch"])
    return {
        "initialized": True,
        "tool_version": __version__,
        "root": str(root.resolve()),
        "project_name": cfg.get("project_name"),
        "status_file": cfg.get("status_file"),
        "status_adapter": cfg.get("status_adapter"),
        "status_writable": writable,
        "goals_enabled": bool(cfg.get("goals_enabled", False)),
        "architecture_file": "ARCHITECTURE.md" if (root / "ARCHITECTURE.md").is_file() else None,
        "active_count": len(active_ids),
        "active_ids": active_ids,
        "commands": {
            "read": ["capabilities", "resume", "anchor", "hygiene-check", "discover", "doctor"],
            "write": write_cmds,
        },
    }


def _workstream_path(root: Path, workstream_id: str) -> Path:
    wid = safe_id(workstream_id)
    return ensure_within(root, state_dir(root) / "workstreams" / f"{wid}.json")


def resume_project(root: Path, workstream_id: str | None = None) -> dict[str, Any]:
    """Pull-only restore: neutral inventory without ID, or single focused detail with exact ID."""
    cfg = load_config(root)
    idx = load_index(root)
    if not workstream_id:
        return {
            "mode": "inventory",
            "note": "Historical items are unverified carryover. Select one exact ID matching the current request.",
            "project_name": cfg.get("project_name"),
            "active": idx.get("active", []),
            "recent_count": len(idx.get("recent_outcomes", [])),
        }

    wpath = _workstream_path(root, workstream_id)
    if not wpath.is_file():
        raise ZeroWorkflowError(f"Workstream '{workstream_id}' not found in active workstreams.")
    detail = read_json(wpath)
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
        if not cfg.get("status_writable", False):
            raise SecurityBoundaryError(
                f"Status owner '{cfg.get('status_adapter')}' is read-only. "
                "Update state through its native workflow or run 'init --force' after explicit user approval."
            )
        idx = load_index(root)
        wpath = _workstream_path(root, wid)
        existing = read_json(wpath) if wpath.is_file() else {}
        now = utc_now()
        record = {
            "id": wid,
            "title": title.strip(),
            "goal": goal.strip(),
            "summary": summary.strip(),
            "next_action": next_action.strip(),
            "state": state,
            "decisions": list(decisions or existing.get("decisions", [])),
            "blockers": list(blockers or existing.get("blockers", [])),
            "references": list(references or existing.get("references", [])),
            "goal_links": {
                "deliverables": list(deliverables or existing.get("goal_links", {}).get("deliverables", [])),
                "phase": phase or existing.get("goal_links", {}).get("phase"),
                "acceptance": list(acceptance or existing.get("goal_links", {}).get("acceptance", [])),
                "alignment": alignment or existing.get("goal_links", {}).get("alignment"),
            },
            "created_at": existing.get("created_at", now),
            "updated_at": now,
        }
        atomic_write_json(wpath, record)

        entry = {
            "id": wid,
            "title": record["title"],
            "state": state,
            "next_action": record["next_action"],
            "updated_at": now,
        }
        idx["active"] = [item for item in idx.get("active", []) if item.get("id") != wid]
        idx["active"].append(entry)
        idx["updated_at"] = now
        atomic_write_json(index_path(root), idx)
        render_status_markdown(root, cfg, idx)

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
            atomic_write_text(hpath, "\n".join(md) + "\n")
            handoff_rel = relative_posix(hpath, root)

    return {"workstream": record, "handoff": handoff_rel}


def finish_workstream(root: Path, workstream_id: str, summary: str, final_state: str = "completed") -> dict[str, Any]:
    if final_state not in VALID_FINISH_STATES:
        raise ZeroWorkflowError(f"Invalid finish state '{final_state}'.")

    wid = safe_id(workstream_id)
    with file_lock(state_lock_path(root)):
        cfg = load_config(root)
        if not cfg.get("status_writable", False):
            raise SecurityBoundaryError(
                f"Status owner '{cfg.get('status_adapter')}' is read-only; cannot finish via Zero Workflow."
            )
        wpath = _workstream_path(root, wid)
        if not wpath.is_file():
            raise ZeroWorkflowError(f"Active workstream '{wid}' does not exist.")
        detail = read_json(wpath)
        now = utc_now()
        detail["state"] = final_state
        detail["final_summary"] = summary.strip()
        detail["finished_at"] = now
        detail["updated_at"] = now

        ym = now[:7]
        archive_path = ensure_within(root, state_dir(root) / "archive" / ym / f"{wid}.json")
        atomic_write_json(archive_path, detail)
        wpath.unlink()

        idx = load_index(root)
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
        atomic_write_json(index_path(root), idx)
        render_status_markdown(root, cfg, idx)
    return outcome
