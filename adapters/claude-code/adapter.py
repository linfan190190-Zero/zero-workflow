"""Claude Code host adapter: repo-local skill + repo-scoped .claude/agents/zw-*.md.

Guarantees:
- Never modifies or overwrites user-global ~/.claude/agents/.
- Reads host-specific model bindings from .zero-workflow/hosts/claude-code/bindings.json.
- Enforces read-only tools (Read, Grep, Glob) for researcher and reviewer.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from zero_workflow.paths import atomic_write_text, ensure_within

READ_ONLY_TOOLS = "Read, Grep, Glob"
WRITE_TOOLS = "Bash, Read, Write, Edit, Grep, Glob"
ROLE_COLORS = {
    "researcher": "cyan",
    "builder": "yellow",
    "reviewer": "blue",
}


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


def _render_claude_agent(role_md_path: Path, slot_binding: dict[str, Any]) -> tuple[str, str]:
    meta, body = _parse_frontmatter(role_md_path.read_text(encoding="utf-8"))
    role = meta.get("role", role_md_path.stem)
    mode = meta.get("mode", "read-only")
    desc = meta.get("description", f"Zero Workflow {role} subagent.")
    tools = READ_ONLY_TOOLS if mode == "read-only" else WRITE_TOOLS
    color = ROLE_COLORS.get(role, "white")

    # Only write model field when bound to native Claude model; otherwise default to inherit
    bound_engine = slot_binding.get("engine")
    bound_model = slot_binding.get("model")
    model_value = bound_model if (bound_engine == "native" and bound_model) else "inherit"

    agent_name = f"zw-{role}"
    lines = [
        "---",
        f"name: {agent_name}",
        f"description: {desc}",
        f"tools: {tools}",
        f"model: {model_value}",
        f"color: {color}",
        "---",
        "",
        body.rstrip(),
        "",
    ]
    return agent_name, "\n".join(lines)


def sync_project(root: Path, source_root: Path, binding_path: Path) -> dict[str, Any]:
    """Install repo-local skill and namespaced .claude/agents/zw-*.md inside the shared repo."""
    skill_dir = ensure_within(root, root / ".agents" / "skills" / "zero-workflow")
    _copy_skill_bundle(source_root, skill_dir)

    bindings = json.loads(binding_path.read_text(encoding="utf-8")) if binding_path.is_file() else {"slots": {}}
    slots = bindings.get("slots", {})

    agents_dir = ensure_within(root, root / ".claude" / "agents")
    agents_dir.mkdir(parents=True, exist_ok=True)
    for stale in agents_dir.glob("zw-*.md"):
        stale.unlink(missing_ok=True)
    generated: list[str] = []
    for role_file in sorted((source_root / "core" / "roles").glob("*.md")):
        role_name = role_file.stem
        agent_name, rendered = _render_claude_agent(role_file, slots.get(role_name, {}))
        atomic_write_text(agents_dir / f"{agent_name}.md", rendered)
        generated.append(agent_name)

    return {
        "host": "claude-code",
        "skill_dir": str(skill_dir),
        "agents_dir": str(agents_dir),
        "agents": generated,
        "host_dir": str(binding_path.parent),
        "binding_file": str(binding_path),
        "global_claude_agents_touched": False,
    }
