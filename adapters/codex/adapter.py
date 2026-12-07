"""Codex host adapter: repository-local .agents/skills/zero-workflow + managed AGENTS.md block.

Guarantees:
- Zero lifecycle hooks and zero global plugin pollution.
- Preserves all exterior bytes in AGENTS.md outside the Zero Workflow managed block.
- Uses dedicated .zero-workflow/hosts/codex/ folder for local engine/model bindings.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from zero_workflow.paths import ensure_within, upsert_managed_block

AGENTS_START = "<!-- zero-workflow:agents:start -->"
AGENTS_END = "<!-- zero-workflow:agents:end -->"


def _copy_skill_bundle(source_root: Path, dest_skill_dir: Path) -> None:
    src_skill = source_root / "core" / "skills" / "zero-workflow"
    dest_skill_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_skill / "SKILL.md", dest_skill_dir / "SKILL.md")

    ref_dst = dest_skill_dir / "references"
    if ref_dst.exists():
        shutil.rmtree(ref_dst)
    shutil.copytree(src_skill / "references", ref_dst)

    scripts_dst = dest_skill_dir / "scripts"
    if scripts_dst.exists():
        shutil.rmtree(scripts_dst)
    scripts_dst.mkdir(parents=True, exist_ok=True)
    cli_src = source_root / "cli" / "zero_workflow.py"
    if not cli_src.is_file():
        cli_src = source_root / "zero_workflow.py"
    shutil.copy2(cli_src, scripts_dst / "zero_workflow.py")
    shutil.copytree(source_root / "src", scripts_dst / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(source_root / "core", scripts_dst / "core", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    if (source_root / "adapters").is_dir():
        shutil.copytree(
            source_root / "adapters", scripts_dst / "adapters", ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
        )


def sync_project(root: Path, source_root: Path, binding_path: Path) -> dict[str, Any]:
    """Wire repository-local skill and managed AGENTS.md block for Codex."""
    skill_dir = ensure_within(root, root / ".agents" / "skills" / "zero-workflow")
    _copy_skill_bundle(source_root, skill_dir)

    snippet = (source_root / "core" / "templates" / "AGENTS.snippet.md").read_text(encoding="utf-8")
    upsert_managed_block(ensure_within(root, root / "AGENTS.md"), AGENTS_START, AGENTS_END, snippet)

    return {
        "host": "codex",
        "skill_dir": str(skill_dir),
        "agents_md": str(root / "AGENTS.md"),
        "host_dir": str(binding_path.parent),
        "binding_file": str(binding_path),
        "hooks_installed": False,
    }
