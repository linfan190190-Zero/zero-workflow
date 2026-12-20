"""Codex host adapter: repository-local .agents/skills/zero-workflow + managed AGENTS.md block.

Guarantees:
- Zero lifecycle hooks and zero global plugin pollution.
- Preserves all exterior bytes in AGENTS.md outside the Zero Workflow managed block.
- Uses dedicated .zero-workflow/hosts/codex/ folder for local engine/model bindings.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from zero_workflow.paths import ensure_within
from zero_workflow.bundle import sync_bundle


def sync_project(root: Path, source_root: Path, binding_path: Path) -> dict[str, Any]:
    """Wire repository-local skill and managed AGENTS.md block for Codex."""
    skill_dir = ensure_within(root, root / ".agents" / "skills" / "zero-workflow")
    report = sync_bundle(root, source_root, snippet=True, roles={})
    return {
        "host": "codex",
        "skill_dir": str(skill_dir),
        "sync": report,
        "agents_md": str(root / "AGENTS.md"),
        "host_dir": str(binding_path.parent),
        "binding_file": str(binding_path),
        "hooks_installed": False,
    }
