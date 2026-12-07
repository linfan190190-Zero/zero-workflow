"""Antigravity host adapter: standalone toggleable plugin + repo-local skill sync.

Guarantees:
- No global always-on rules/AGENTS.md (zero intrusion into uninitialized chats).
- Plugin agents enforce read-only toolsets at runtime for researcher & reviewer.
- Syncs a self-contained CLI runtime inside the skill bundle for sandbox-safe execution.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

from zero_workflow.paths import atomic_write_text, ensure_within, upsert_managed_block

AGENTS_START = "<!-- zero-workflow:agents:start -->"
AGENTS_END = "<!-- zero-workflow:agents:end -->"

READ_ONLY_TOOLS = ["view_file", "grep_search", "find_by_name", "list_dir"]
WRITE_TOOLS = [
    "view_file",
    "write_to_file",
    "replace_file_content",
    "grep_search",
    "find_by_name",
    "list_dir",
    "run_command",
]


def _parse_frontmatter(md_text: str) -> tuple[dict[str, str], str]:
    lines = md_text.replace("\r\n", "\n").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, md_text
    meta: dict[str, str] = {}
    end_idx = 0
    current_key: str | None = None
    for idx in range(1, len(lines)):
        line = lines[idx]
        if line.strip() == "---":
            end_idx = idx
            break
        if ":" in line and not line.startswith(" "):
            key, val = line.split(":", 1)
            key = key.strip()
            val = val.strip()
            if val in (">-", ">", "|", "|-"):
                meta[key] = ""
                current_key = key
            else:
                meta[key] = val.strip('"').strip("'")
                current_key = None
        elif current_key and line.startswith(" "):
            prev = meta[current_key]
            meta[current_key] = (prev + " " + line.strip()).strip()
    body = "\n".join(lines[end_idx + 1 :]).lstrip("\n")
    return meta, body


def _copy_skill_bundle(source_root: Path, dest_skill_dir: Path) -> None:
    src_skill = source_root / "core" / "skills" / "zero-workflow"
    dest_skill_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_skill / "SKILL.md", dest_skill_dir / "SKILL.md")

    ref_dst = dest_skill_dir / "references"
    if ref_dst.exists():
        shutil.rmtree(ref_dst)
    shutil.copytree(src_skill / "references", ref_dst)

    # Bundle self-contained scripts/ so the CLI works inside strict workspace sandboxes
    scripts_dst = dest_skill_dir / "scripts"
    if scripts_dst.exists():
        shutil.rmtree(scripts_dst)
    scripts_dst.mkdir(parents=True, exist_ok=True)
    cli_src = source_root / "cli" / "zero_workflow.py"
    if not cli_src.is_file():
        cli_src = source_root / "zero_workflow.py"
    shutil.copy2(cli_src, scripts_dst / "zero_workflow.py")
    shutil.copytree(
        source_root / "src",
        scripts_dst / "src",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    shutil.copytree(
        source_root / "core",
        scripts_dst / "core",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    if (source_root / "adapters").is_dir():
        shutil.copytree(
            source_root / "adapters",
            scripts_dst / "adapters",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )


def _render_antigravity_agent(role_md_path: Path) -> tuple[str, str]:
    meta, body = _parse_frontmatter(role_md_path.read_text(encoding="utf-8"))
    role = meta.get("role", role_md_path.stem)
    mode = meta.get("mode", "read-only")
    desc = meta.get("description", f"Zero Workflow {role} subagent.")
    tools = READ_ONLY_TOOLS if mode == "read-only" else WRITE_TOOLS

    agent_name = f"zw-{role}"
    lines = [
        "---",
        f"name: {agent_name}",
        f'description: "{desc}"',
        "tools:",
        *[f"  - {t}" for t in tools],
        "mainAgent: false",
        "subagent: true",
    ]
    if mode != "read-only":
        lines.append("commandExecutionPolicy: auto")
    lines.extend(["---", "", body.rstrip(), ""])
    return agent_name, "\n".join(lines)


def deploy_plugin(source_root: Path, target_dir: Path | None = None) -> dict[str, Any]:
    """Deploy standalone Antigravity user plugin without global always-on rules."""
    if target_dir is None:
        env_plugins = os.environ.get("ANTIGRAVITY_PLUGINS_DIR")
        base = Path(env_plugins).expanduser().resolve() if env_plugins else (Path.home() / ".gemini" / "config" / "plugins")
        plugin_dir = base / "zero-workflow"
    else:
        plugin_dir = target_dir.resolve()

    plugin_dir.mkdir(parents=True, exist_ok=True)
    manifest_src = source_root / "adapters" / "antigravity" / "plugin.template.json"
    manifest = json.loads(manifest_src.read_text(encoding="utf-8"))
    atomic_write_text(plugin_dir / "plugin.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    shutil.copy2(source_root / "README.md", plugin_dir / "README.md")

    # Explicitly remove rules/ if left over so plugin never injects global always-on rules
    rules_dir = plugin_dir / "rules"
    if rules_dir.exists():
        shutil.rmtree(rules_dir)

    _copy_skill_bundle(source_root, plugin_dir / "skills" / "zero-workflow")

    agents_dir = plugin_dir / "agents"
    if agents_dir.exists():
        shutil.rmtree(agents_dir)
    agents_dir.mkdir(parents=True, exist_ok=True)
    generated_agents: list[str] = []
    for role_file in sorted((source_root / "core" / "roles").glob("*.md")):
        agent_name, rendered = _render_antigravity_agent(role_file)
        atomic_write_text(agents_dir / f"{agent_name}.md", rendered)
        generated_agents.append(agent_name)

    return {
        "host": "antigravity",
        "plugin_dir": str(plugin_dir),
        "plugin_name": manifest["name"],
        "skills": ["zero-workflow"],
        "agents": generated_agents,
        "global_rules_injected": False,
    }


def sync_project(root: Path, source_root: Path, binding_path: Path) -> dict[str, Any]:
    """Wire repository-local skill bundle and managed AGENTS.md block for Antigravity."""
    skill_dir = ensure_within(root, root / ".agents" / "skills" / "zero-workflow")
    _copy_skill_bundle(source_root, skill_dir)

    snippet = (source_root / "core" / "templates" / "AGENTS.snippet.md").read_text(encoding="utf-8")
    upsert_managed_block(ensure_within(root, root / "AGENTS.md"), AGENTS_START, AGENTS_END, snippet)

    return {
        "host": "antigravity",
        "skill_dir": str(skill_dir),
        "host_dir": str(binding_path.parent),
        "binding_file": str(binding_path),
    }
