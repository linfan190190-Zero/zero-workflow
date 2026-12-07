"""Goal Anchor locking, drift quarantine, drift checks, and finalization gate."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from .errors import ZeroWorkflowError
from .paths import (
    atomic_write_json,
    atomic_write_text,
    ensure_within,
    file_lock,
    read_json,
    source_repo_root,
    utc_now,
)
from .state import (
    config_path,
    load_config,
    load_index,
    render_status_markdown,
    state_dir,
    state_lock_path,
)

CHECKBOX_RE = re.compile(r"^-\s*\[([ xX])\]\s*(.+)$")
ONGOING_PROJECT_MODES = ("ongoing", "continuous", "multi-work", "studio")


def _normalize_project_mode(raw_lines: list[str]) -> str:
    for line in raw_lines:
        cleaned = line.strip()
        if not cleaned or cleaned.startswith("<!--"):
            continue
        stripped = cleaned.lstrip("-*• ").strip()
        if not stripped:
            continue
        token = stripped.split()[0].strip("`*_.,:; ").lower()
        if token in ONGOING_PROJECT_MODES:
            return "ongoing"
        if token == "finite":
            return "finite"
    return "finite"


def goal_state_path(root: Path) -> Path:
    return ensure_within(root, state_dir(root) / "goal-state.json")


def _template_text(name: str) -> str:
    return (source_repo_root() / "core" / "templates" / name).read_text(encoding="utf-8")


def _extract_sections(markdown_text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current = "_root"
    sections[current] = []
    for raw in markdown_text.replace("\r\n", "\n").splitlines():
        if raw.startswith("## "):
            current = raw[3:].strip().lower()
            sections[current] = []
        else:
            sections[current].append(raw.strip())
    return {k: [line for line in v if line] for k, v in sections.items()}


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compute_goal_fingerprints(root: Path) -> dict[str, Any]:
    """Hash canonical goal definitions while allowing checkbox progress updates."""
    mission_file = ensure_within(root, root / "MISSION.md")
    plan_file = ensure_within(root, root / "PLAN.md")
    acceptance_file = ensure_within(root, root / "ACCEPTANCE.md")
    missing = [p.name for p in (mission_file, plan_file, acceptance_file) if not p.is_file()]
    if missing:
        raise ZeroWorkflowError(f"Missing goal anchor file(s): {', '.join(missing)}. Run 'init-goals' first.")

    m_sec = _extract_sections(mission_file.read_text(encoding="utf-8"))
    p_sec = _extract_sections(plan_file.read_text(encoding="utf-8"))
    a_sec = _extract_sections(acceptance_file.read_text(encoding="utf-8"))

    mission_locked = "\n".join(
        [
            "core:" + "\n".join(m_sec.get("core goal", [])),
            "deliverables:" + "\n".join(m_sec.get("final deliverables", [])),
            "non_goals:" + "\n".join(m_sec.get("non-goals", [])),
            "mode:" + "\n".join(m_sec.get("project mode", ["finite"])),
        ]
    )
    plan_locked = "phases:" + "\n".join(p_sec.get("phases", []))

    criteria_wording: list[str] = []
    total_criteria = 0
    checked_criteria = 0
    unchecked_items: list[str] = []
    for line in a_sec.get("final acceptance criteria", []):
        match = CHECKBOX_RE.match(line)
        if match:
            total_criteria += 1
            done = match.group(1).lower() == "x"
            wording = match.group(2).strip()
            criteria_wording.append(wording)
            if done:
                checked_criteria += 1
            else:
                unchecked_items.append(wording)

    acceptance_locked = "criteria:" + "\n".join(criteria_wording)
    mode_lines = m_sec.get("project mode", ["finite"])
    mode = _normalize_project_mode(mode_lines)

    return {
        "mode": mode,
        "hashes": {
            "mission": _sha256_text(mission_locked),
            "plan": _sha256_text(plan_locked),
            "acceptance": _sha256_text(acceptance_locked),
        },
        "current_phase": (p_sec.get("current phase") or ["P1"])[0],
        "priority_next": (p_sec.get("highest-priority next step") or [""])[0],
        "criteria": {
            "total": total_criteria,
            "checked": checked_criteria,
            "unchecked": unchecked_items,
        },
    }


def init_goals(root: Path) -> dict[str, Any]:
    with file_lock(state_lock_path(root)):
        cfg = load_config(root)
        created: list[str] = []
        for filename, tpl in (
            ("MISSION.md", "MISSION.template.md"),
            ("PLAN.md", "PLAN.template.md"),
            ("ACCEPTANCE.md", "ACCEPTANCE.template.md"),
        ):
            target = ensure_within(root, root / filename)
            if not target.exists():
                atomic_write_text(target, _template_text(tpl))
                created.append(filename)

        cfg["goals_enabled"] = True
        cfg["updated_at"] = utc_now()
        atomic_write_json(config_path(root), cfg)

        gpath = goal_state_path(root)
        if not gpath.is_file():
            atomic_write_json(
                gpath,
                {
                    "schema_version": 2,
                    "status": "unconfirmed",
                    "confirmed_at": None,
                    "confirmed_hashes": None,
                    "audits": [],
                },
            )
        render_status_markdown(root, cfg, load_index(root))
    return {"created": created, "goals_enabled": True}


def confirm_goals(root: Path) -> dict[str, Any]:
    with file_lock(state_lock_path(root)):
        cfg = load_config(root)
        if not cfg.get("goals_enabled"):
            raise ZeroWorkflowError("Goal Anchor is disabled. Run 'init-goals' first.")
        fp = compute_goal_fingerprints(root)
        gpath = goal_state_path(root)
        existing = read_json(gpath) if gpath.is_file() else {"audits": []}
        state = {
            "schema_version": 2,
            "status": "confirmed",
            "mode": fp["mode"],
            "confirmed_at": utc_now(),
            "confirmed_hashes": fp["hashes"],
            "audits": existing.get("audits", []),
        }
        atomic_write_json(gpath, state)
    return state


def inspect_goal_state(root: Path) -> dict[str, Any]:
    cfg = load_config(root)
    if not cfg.get("goals_enabled"):
        return {"enabled": False, "status": "disabled"}

    fp = compute_goal_fingerprints(root)
    gpath = goal_state_path(root)
    stored = read_json(gpath) if gpath.is_file() else {"status": "unconfirmed", "confirmed_hashes": None, "audits": []}

    if stored.get("status") != "confirmed" or stored.get("confirmed_hashes") != fp["hashes"]:
        return {
            "enabled": True,
            "status": "unconfirmed_or_changed",
            "quarantined": True,
            "message": "Goal definitions are unconfirmed or changed since confirmation. Quarantine goal text until user re-confirms.",
            "criteria": fp["criteria"],
        }

    audits = stored.get("audits", [])
    return {
        "enabled": True,
        "status": "confirmed",
        "quarantined": False,
        "mode": fp["mode"],
        "current_phase": fp["current_phase"],
        "priority_next": fp["priority_next"],
        "criteria": fp["criteria"],
        "latest_audit": audits[-1] if audits else None,
    }


def record_drift_check(
    root: Path,
    deliverables: list[str],
    phase: str,
    acceptance: list[str],
    priority_next: str,
    verdict: str,
    risks: list[str] | None = None,
) -> dict[str, Any]:
    if verdict not in ("aligned", "warning", "drifted"):
        raise ZeroWorkflowError(f"Invalid drift verdict '{verdict}'.")
    with file_lock(state_lock_path(root)):
        anchor = inspect_goal_state(root)
        if not anchor.get("enabled") or anchor.get("quarantined"):
            raise ZeroWorkflowError(
                "Goal Anchor must be enabled and confirmed before recording a drift check."
            )
        gpath = goal_state_path(root)
        stored = read_json(gpath)
        audit = {
            "checked_at": utc_now(),
            "deliverables": list(deliverables),
            "phase": phase.strip(),
            "acceptance": list(acceptance),
            "priority_next": priority_next.strip(),
            "verdict": verdict,
            "risks": list(risks or []),
        }
        audits = list(stored.get("audits", []))
        audits.append(audit)
        stored["audits"] = audits[-20:]
        atomic_write_json(gpath, stored)
    return audit


def finalize_check(root: Path) -> dict[str, Any]:
    anchor = inspect_goal_state(root)
    blockers: list[str] = []
    if not anchor.get("enabled"):
        blockers.append("Goal Anchor is not enabled.")
        return {"ready": False, "blockers": blockers}
    if anchor.get("quarantined"):
        blockers.append("Goal definitions are unconfirmed or changed since last confirmation.")
        return {"ready": False, "blockers": blockers}

    criteria = anchor["criteria"]
    if criteria["total"] == 0:
        blockers.append("ACCEPTANCE.md has no observable checkbox criteria.")
    if criteria["unchecked"]:
        blockers.append(f"Unchecked acceptance criteria remain ({len(criteria['unchecked'])}).")

    idx = load_index(root)
    if idx.get("active"):
        blockers.append(f"Active or blocked workstreams remain ({len(idx['active'])}).")

    latest = anchor.get("latest_audit")
    if not latest:
        blockers.append("No drift-check audit has been recorded.")
    elif latest.get("verdict") != "aligned":
        blockers.append(f"Latest drift-check verdict is '{latest.get('verdict')}', expected 'aligned'.")

    return {"ready": len(blockers) == 0, "mode": anchor.get("mode", "finite"), "blockers": blockers}
