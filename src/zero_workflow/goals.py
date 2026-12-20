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
    relative_posix,
    safe_id,
    rollback_on_error,
)
from .state import (
    config_path,
    module_enabled,
    require_writer,
    continuity_issues,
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


def goal_dir(root: Path, workstream_id: str | None = None) -> Path:
    if workstream_id is None:
        return root.resolve()
    return ensure_within(root, state_dir(root) / "goals" / safe_id(workstream_id))


def goal_state_path(root: Path, workstream_id: str | None = None) -> Path:
    base = state_dir(root) if workstream_id is None else goal_dir(root, workstream_id)
    return ensure_within(root, base / "goal-state.json")


def _template_text(name: str) -> str:
    return (source_repo_root() / "core" / "templates" / name).read_text(encoding="utf-8")


def _extract_sections(markdown_text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current = "_root"
    sections[current] = []
    for raw in markdown_text.replace("\r\n", "\n").splitlines():
        if raw.startswith("## "):
            current = raw[3:].strip().lower()
            sections.setdefault(current, [])
        else:
            sections[current].append(raw.strip())
    return {k: [line for line in v if line] for k, v in sections.items()}


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compute_goal_fingerprints(root: Path, workstream_id: str | None = None) -> dict[str, Any]:
    """Hash canonical goal definitions while allowing checkbox progress updates."""
    root = goal_dir(root, workstream_id)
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

    problems = []

    def ids(lines: list[str], prefix: str) -> list[str]:
        result = []
        for line in lines:
            if line.startswith("<!--"):
                continue
            match = re.fullmatch(r"(?:[-*]\s+)?\[(" + prefix + r"\d+)\]\s+(.+)", line)
            if not match or match[1] in result:
                problems.append(f"Missing or duplicate [{prefix}#] ID or description in {line!r}.")
            else:
                result.append(match[1])
        if not result:
            problems.append(f"Define at least one [{prefix}#] item.")
        return result

    if not any(not line.startswith("<!--") for line in m_sec.get("core goal", [])):
        problems.append("MISSION.md requires a core goal.")
    if re.search(r"\b(?:TODO|TBD)\b(?=\s*:|\s*$)", "\n".join((mission_locked, plan_locked, acceptance_locked)), re.I | re.M):
        problems.append("Replace TODO/TBD placeholders before confirming goals.")
    deliverable_ids = ids(m_sec.get("final deliverables", []), "D")
    phase_ids = ids(p_sec.get("phases", []), "P")
    acceptance_ids = ids(criteria_wording, "A")
    current_phase = (p_sec.get("current phase") or [""])[0].strip("[]")
    if current_phase not in phase_ids:
        problems.append("Current phase must reference an existing [P#].")
    if any(not CHECKBOX_RE.match(line) and not line.startswith("<!--")
           for line in a_sec.get("final acceptance criteria", [])):
        problems.append("Each final acceptance criterion needs a checkbox.")
    return {
        "mode": mode,
        "problems": problems,
        "deliverable_ids": deliverable_ids,
        "phase_ids": phase_ids,
        "acceptance_ids": acceptance_ids,
        "hashes": {
            "mission": _sha256_text(mission_locked),
            "plan": _sha256_text(plan_locked),
            "acceptance": _sha256_text(acceptance_locked),
        },
        "current_phase": current_phase,
        "priority_next": (p_sec.get("highest-priority next step") or [""])[0],
        "criteria": {
            "total": total_criteria,
            "checked": checked_criteria,
            "unchecked": unchecked_items,
        },
    }


def init_goals(root: Path, workstream_id: str | None = None) -> dict[str, Any]:
    with file_lock(state_lock_path(root)):
        cfg = load_config(root)
        if cfg["schema_version"] == 2:
            cfg["goals_enabled"] = True
        require_writer(cfg, "goals")
        directory = goal_dir(root, workstream_id)
        files = [ensure_within(directory, directory / (name + ".md"))
                 for name in ("MISSION", "PLAN", "ACCEPTANCE")]
        gpath = goal_state_path(root, workstream_id)
        created = []
        with rollback_on_error(*files, gpath, config_path(root)):
            for target in files:
                if not target.exists():
                    atomic_write_text(target, _template_text(target.stem + ".template.md"))
                    created.append(relative_posix(target, root))
            if not gpath.exists():
                atomic_write_json(gpath, {"schema_version": 2, "status": "unconfirmed",
                                          "confirmed_at": None, "confirmed_hashes": None, "audits": []})
            if cfg["schema_version"] == 2 or not cfg.get("goals_enabled"):
                cfg.update(goals_enabled=True, updated_at=utc_now())
                atomic_write_json(config_path(root), cfg)
                if module_enabled(cfg, "continuity") and cfg.get("status_writable"):
                    render_status_markdown(root, cfg, load_index(root))
    return {"created": created, "goals_enabled": True, "workstream_id": workstream_id}


def confirm_goals(root: Path, workstream_id: str | None = None) -> dict[str, Any]:
    with file_lock(state_lock_path(root)):
        cfg = load_config(root)
        require_writer(cfg, "goals")
        fp = compute_goal_fingerprints(root, workstream_id)
        gpath = goal_state_path(root, workstream_id)
        if fp["problems"]:
            raise ZeroWorkflowError(" ".join(fp["problems"]))
        existing = read_json(gpath) if gpath.is_file() else {"audits": []}
        if existing.get("confirmed_hashes") == fp["hashes"] and existing.get("status") == "confirmed":
            return existing
        state = {
            "schema_version": 2,
            "status": "confirmed",
            "mode": fp["mode"],
            "confirmed_at": utc_now(),
            "confirmed_hashes": fp["hashes"],
            "audits": [],
            "previous_audits": (existing.get("previous_audits", []) + existing.get("audits", []))[-20:],
        }
        atomic_write_json(gpath, state)
    return state


def inspect_goal_state(root: Path, workstream_id: str | None = None) -> dict[str, Any]:
    cfg = load_config(root)
    if not module_enabled(cfg, "goals"):
        return {"enabled": False, "status": "disabled"}

    fp = compute_goal_fingerprints(root, workstream_id)
    gpath = goal_state_path(root, workstream_id)
    stored = read_json(gpath) if gpath.is_file() else {"status": "unconfirmed", "confirmed_hashes": None, "audits": []}

    if fp["problems"] or stored.get("status") != "confirmed" or stored.get("confirmed_hashes") != fp["hashes"]:
        return {
            "enabled": True,
            "status": "unconfirmed_or_changed",
            "quarantined": True,
            "problems": fp["problems"],
            "message": "Goal definitions are unconfirmed or changed since confirmation. Quarantine goal text until user re-confirms.",
            "criteria": fp["criteria"],
        }

    audits = stored.get("audits", [])
    return {
        "enabled": True,
        "status": "confirmed",
        "quarantined": False,
        "mode": fp["mode"],
        "workstream_id": workstream_id,
        "confirmed_hashes": fp["hashes"],
        "phase_ids": fp["phase_ids"],
        "deliverable_ids": fp["deliverable_ids"],
        "acceptance_ids": fp["acceptance_ids"],
        "current_phase": fp["current_phase"],
        "priority_next": fp["priority_next"],
        "criteria": fp["criteria"],
        "latest_audit": audits[-1] if audits else None,
    }


def _evidence_hashes(root: Path, evidence: list[str]) -> dict[str, str]:
    result = {}
    for value in evidence:
        if Path(value).is_absolute():
            raise ZeroWorkflowError("Evidence must use a project-relative path.")
        path = ensure_within(root, root / value)
        if not path.is_file() or not path.stat().st_size:
            raise ZeroWorkflowError(f"Missing or empty evidence file: {value}")
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        result[relative_posix(path, root)] = digest.hexdigest()
    return result


def record_drift_check(
    root: Path,
    deliverables: list[str],
    phase: str,
    acceptance: list[str],
    priority_next: str,
    verdict: str,
    risks: list[str] | None = None,
    evidence: list[str] | None = None,
    workstream_id: str | None = None,
) -> dict[str, Any]:
    if verdict not in ("aligned", "warning", "drifted"):
        raise ZeroWorkflowError(f"Invalid drift verdict '{verdict}'.")
    with file_lock(state_lock_path(root)):
        require_writer(load_config(root), "goals")
        anchor = inspect_goal_state(root, workstream_id)
        if not anchor.get("enabled") or anchor.get("quarantined"):
            raise ZeroWorkflowError(
                "Goal Anchor must be enabled and confirmed before recording a drift check."
            )
        gpath = goal_state_path(root, workstream_id)
        stored = read_json(gpath)
        if phase.strip() != anchor["current_phase"]:
            raise ZeroWorkflowError("Phase must match the current plan.")
        if set(deliverables) - set(anchor["deliverable_ids"]) or set(acceptance) - set(anchor["acceptance_ids"]):
            raise ZeroWorkflowError("Unknown deliverable or acceptance ID.")
        if verdict == "aligned" and not (deliverables and acceptance and evidence):
            raise ZeroWorkflowError("An aligned check needs D#, A# and evidence file(s).")
        audit = {
            "evidence": _evidence_hashes(root, evidence or []),
            "goal_hashes": stored["confirmed_hashes"],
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


def finalize_check(root: Path, workstream_id: str | None = None) -> dict[str, Any]:
    anchor = inspect_goal_state(root, workstream_id)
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

    cfg = load_config(root)
    if module_enabled(cfg, "continuity") and cfg.get("status_writable"):
        issues = continuity_issues(root)
        blockers.extend(issues)
        if not issues:
            active = load_index(root)["active"]
            if workstream_id is not None:
                active = [row for row in active if row["id"] == safe_id(workstream_id)]
            if active:
                blockers.append(f"Active or blocked workstreams remain ({len(active)}).")

    latest = anchor.get("latest_audit")
    if not latest:
        blockers.append("No drift-check audit has been recorded.")
    elif latest.get("verdict") != "aligned":
        blockers.append(f"Latest drift-check verdict is '{latest.get('verdict')}', expected 'aligned'.")
    else:
        if latest.get("phase") != anchor["current_phase"]:
            blockers.append("Phase changed after the last audit.")
        if (set(latest.get("deliverables", [])) != set(anchor["deliverable_ids"])
                or set(latest.get("acceptance", [])) != set(anchor["acceptance_ids"])):
            blockers.append("The final audit must cover every deliverable and acceptance criterion.")
        hashes = latest.get("evidence")
        if not hashes or not isinstance(hashes, dict) or latest.get("goal_hashes") != anchor["confirmed_hashes"]:
            blockers.append("Repeat the audit with evidence files.")
        else:
            try:
                if hashes != _evidence_hashes(root, list(hashes)):
                    blockers.append("Evidence has changed since the audit.")
            except (OSError, ZeroWorkflowError) as exc:
                blockers.append(str(exc))
    return {"ready": len(blockers) == 0, "mode": anchor.get("mode", "finite"), "blockers": blockers}
