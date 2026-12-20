"""Shared source allowlist and static runtime requirements for Zero Dex. Never copy user data."""
from pathlib import Path

CORE_RUNTIME_FILES = (
    "src/zero_workflow/__init__.py",
    "src/zero_workflow/errors.py",
    "src/zero_workflow/paths.py",
    "src/zero_workflow/state.py",
    "src/zero_workflow/goals.py",
    "src/zero_workflow/hygiene.py",
    "src/zero_workflow/discovery.py",
    "src/zero_workflow/bindings.py",
    "src/zero_workflow/dispatch.py",
    "src/zero_workflow/hosts.py",
    "src/zero_workflow/config.py",
    "src/zero_workflow/records.py",
    "src/zero_workflow/bundle.py",
    "src/zero_workflow/clients.py",
    "src/zero_workflow/client_catalog.py",
    "src/zero_workflow/client_runtime.py",
    "src/zero_workflow/project_sync.py",
    "src/zero_workflow/quota_parser.py",
    "src/zero_workflow/collaboration.py",
    "src/zero_workflow/dex.py",
    "src/zero_workflow/panel.py",
    "src/zero_workflow/cli.py",
)

PANEL_LAUNCHER_FILES = (
    "cli/open_panel.py",
    "cli/zero_workflow.py",
    "start-panel.cmd",
    "start-panel.sh",
)

PANEL_STATIC_FILES = (
    "core/panel/index.html",
    "core/panel/panel.css",
    "core/panel/dex.css",
    "core/panel/dex.ico",
    *("core/panel/" + name + ".js" for name in
      ("language", "ui", "panel", "projects", "box", "book", "sync", "catalog", "team", "handoff")),
    *("core/panel/" + name + ".svg" for name in
      ("dex", "openai", "claude-color", "antigravity-color")),
)

ACCOUNT_RUNTIME_FILES = tuple(
    "src/zero_workflow/accounts/" + name + ".py"
    for name in (
        "__init__", "profiles", "cleanup", "archives", "inventory", "locking", "endpoints",
        "quota", "env_switch",
        "core/__init__", "core/audit", "core/fs_ops", "core/network", "core/os_adapter",
        "core/paths", "core/provider_contract", "core/store",
        "providers/__init__", "providers/base", "providers/claude", "providers/codex",
        "providers/antigravity", "providers/registry",
    )
)

PANEL_CHECK_RUNTIME_FILES = (
    "src/zero_workflow/distribution.py",
    "src/zero_workflow/panel_check.py",
)

GUIDANCE_DOC_FILES = (
    "core/skills/zero-workflow/SKILL.md",
    "core/skills/zero-workflow/references/onboarding.md",
    "core/skills/zero-workflow/references/desktop-panel.md",
)

INCLUDE = (
    "README.md", "ARCHITECTURE.md", "LICENSE", "start-panel.cmd", "start-panel.sh",
    "cli/open_panel.py", "cli/zero_workflow.py", "src/zero_workflow/*.py",
    "src/zero_workflow/accounts/LICENSE.md",
    *ACCOUNT_RUNTIME_FILES,
    "core/panel/*", "core/roles/*.md", "core/templates/*.md", "core/schema/*.json",
    "core/skills/zero-workflow/**/*.md", "adapters/*/adapter.py",
    "adapters/antigravity/plugin.template.json", "adapters/legacy-1.2.1.json",
)


def distribution_files(source: Path):
    files = {}
    for pattern in INCLUDE:
        for path in source.glob(pattern):
            rel = path.relative_to(source)
            if not path.is_file() or any(part.startswith(".") for part in rel.parts):
                continue
            if path.resolve() != path or (pattern == "core/panel/*" and
                    path.suffix not in (".js", ".css", ".svg", ".ico", ".html", ".md")):
                raise ValueError(f"Unexpected asset: {rel}")
            files[rel.as_posix()] = path
    return files
