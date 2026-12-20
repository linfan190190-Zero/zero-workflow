"""Antigravity host adapter: standalone toggleable plugin + repo-local skill sync.

Guarantees:
- No global always-on rules/AGENTS.md (zero intrusion into uninitialized chats).
- Global install creates no project-independent worker registrations.
- Syncs a self-contained CLI runtime inside the skill bundle for sandbox-safe execution.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from zero_workflow.paths import ensure_within
from zero_workflow.bundle import sync_bundle


def deploy_plugin(source_root: Path, target_dir: Path | None = None) -> dict[str, Any]:
    """Deploy standalone Antigravity user plugin without global always-on rules."""
    if target_dir is None:
        env_plugins = os.environ.get("ANTIGRAVITY_PLUGINS_DIR")
        base = Path(env_plugins).expanduser().resolve() if env_plugins else (Path.home() / ".gemini" / "config" / "plugins")
        plugin_dir = base / "zero-workflow"
    else:
        plugin_dir = target_dir.resolve()

    manifest_src = source_root / "adapters" / "antigravity" / "plugin.template.json"
    manifest = json.loads(manifest_src.read_text(encoding="utf-8"))
    extras = {
        "plugin.json": ("plugin.json", (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode()),
        "README.md": ("README.md", (source_root / "README.md").read_bytes()),
    }
    # Global bundle has no project role policy. Workers are created only via explicit dispatch.
    report = sync_bundle(plugin_dir, source_root, plugin=True, extras=extras, roles={})
    generated_agents = []
    return {
        "host": "antigravity",
        "plugin_dir": str(plugin_dir),
        "sync": report,
        "plugin_name": manifest["name"],
        "skills": ["zero-workflow"],
        "agents": generated_agents,
        "global_rules_injected": False,
    }


def sync_project(root: Path, source_root: Path, binding_path: Path) -> dict[str, Any]:
    """Wire repository-local skill bundle and managed AGENTS.md block for Antigravity."""
    skill_dir = ensure_within(root, root / ".agents" / "skills" / "zero-workflow")
    report = sync_bundle(root, source_root, snippet=True, roles={})
    return {
        "host": "antigravity",
        "skill_dir": str(skill_dir),
        "sync": report,
        "host_dir": str(binding_path.parent),
        "binding_file": str(binding_path),
    }
