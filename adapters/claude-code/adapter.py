"""Claude Code host adapter: repo-local skill + repo-scoped .claude/agents/zw-*.md.

Guarantees:
- Never modifies or overwrites user-global ~/.claude/agents/.
- Reads host-specific model bindings from .zero-workflow/hosts/claude-code/bindings.json.
- Enforces read-only tools (Read, Grep, Glob) for researcher and reviewer.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from zero_workflow.paths import ensure_within
from zero_workflow.bundle import sync_bundle, active_roles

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


def _render_claude_agent(role_md_path: Path, slot_binding: dict[str, Any]) -> tuple[str, str]:
    meta, body = _parse_frontmatter(role_md_path.read_text(encoding="utf-8"))
    role = meta.get("role", role_md_path.stem)
    mode = meta.get("mode", "read-only")
    desc = meta.get("description", f"Zero Workflow {role} subagent.")
    tools = READ_ONLY_TOOLS if mode == "read-only" or slot_binding.get("mode") == "read-only" else WRITE_TOOLS
    color = ROLE_COLORS.get(role, "white")

    # Only write model field when bound to native Claude model; otherwise default to inherit
    bound_engine = slot_binding.get("engine")
    bound_model = slot_binding.get("model")
    model_value = bound_model if (bound_engine == "native" and bound_model) else "inherit"

    if not re.fullmatch(r"[a-zA-Z0-9./_-]+", model_value):
        model_value = json.dumps(model_value, ensure_ascii=False)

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
    active = active_roles(root)
    bindings = json.loads(binding_path.read_text(encoding="utf-8")) if active and binding_path.is_file() else {"slots": {}}
    slots = bindings.get("slots", {})
    agents_dir = ensure_within(root, root / ".claude" / "agents")
    roles = {}
    for role in sorted(active):
        slot = slots.get(role, {})
        if slot.get("engine") not in (None, "native"):
            continue
        role_file = source_root / "core" / "roles" / (role + ".md")
        _, rendered = _render_claude_agent(role_file, slot)
        roles[role] = rendered.encode()
    report = sync_bundle(root, source_root, roles=roles, snippet=True)
    generated = ["zw-" + role for role in roles]

    return {
        "host": "claude-code",
        "skill_dir": str(skill_dir),
        "sync": report,
        "agents_dir": str(agents_dir),
        "agents": generated,
        "host_dir": str(binding_path.parent),
        "binding_file": str(binding_path),
        "global_claude_agents_touched": False,
    }
