"""Repository hygiene, shelf alignment, and Anti-Demo boundary scanner."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .paths import ensure_within
from .state import DEFAULT_GITIGNORE_ENTRIES, detect_foreign_owner

IGNORED_TOP_DIRS = {
    ".git",
    ".github",
    ".vscode",
    ".idea",
    ".agents",
    ".agent",
    ".claude",
    ".codex",
    ".zero-workflow",
    ".project-continuity",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    "dist",
    "build",
    "_scratch",
}

STRAY_ROOT_PATTERNS = (
    re.compile(r".*\.(tmp|bak|log|orig|swp)$", re.IGNORECASE),
    re.compile(r"^(tmp|temp|scratch|debug|demo_quick|quick_test)(?:[_.-].*|$)", re.IGNORECASE),
)

SHELF_TOKEN_RE = re.compile(r"`([\w.-]+)/`")
SCRATCH_IMPORT_RE = re.compile(
    r"""^\s*(?:(?:from|import)\s+\.*_scratch\b|(?:import|export)\s+[^;\n]*?['"][^'"]*?\b_scratch\b)|\b(?:import|require)\s*\(\s*['"][^'"]*?\b_scratch\b""", re.MULTILINE)


def parse_registered_shelves(arch_file: Path) -> set[str]:
    """Extract registered top-level directory names from ARCHITECTURE.md."""
    text = arch_file.read_text(encoding="utf-8", errors="replace")
    shelves: set[str] = set()
    for match in SHELF_TOKEN_RE.finditer(text):
        top = match.group(1).strip("/").split("/")[0]
        if top:
            shelves.add(top)
    return shelves


def check_hygiene(root: Path) -> dict[str, Any]:
    """Run repository cleanliness, shelf alignment, gitignore, and _scratch boundary checks."""
    from .state import config_path,load_config,module_enabled
    cfg=load_config(root) if config_path(root).is_file() else {}
    strength=cfg.get("modules",{}).get("hygiene",{}).get("level","strict")
    issues: list[dict[str, str]] = []

    def add(level: str, code: str, message: str) -> None:
        if level=="error" and (strength=="loose" or (strength=="standard" and code=="unregistered_top_dirs")):
            level="warn"
        issues.append({"level": level, "code": code, "message": message})

    arch_file = ensure_within(root, root / "ARCHITECTURE.md")
    registered_shelves: set[str] = set()
    if not arch_file.is_file():
        add("warn", "missing_architecture", "ARCHITECTURE.md is missing; create a shelf map before adding modules.")
    else:
        registered_shelves = parse_registered_shelves(arch_file)
        if not registered_shelves:
            add("warn", "empty_architecture_shelves", "ARCHITECTURE.md lists no `dir/` shelves.")

    # 1. Compare actual top-level directories against registered shelves
    actual_top_dirs = sorted(
        p.name for p in root.iterdir() if p.is_dir() and p.name not in IGNORED_TOP_DIRS and not p.name.startswith(".")
    )
    if arch_file.is_file() and registered_shelves:
        unregistered = [d for d in actual_top_dirs if d not in registered_shelves]
        if unregistered:
            add(
                "error",
                "unregistered_top_dirs",
                f"Top-level directories not registered in ARCHITECTURE.md: {', '.join(unregistered)}",
            )

    # 2. Detect stray temporary files at repo root
    stray_files: list[str] = []
    for p in root.iterdir():
        if p.is_file() and any(pat.match(p.name) for pat in STRAY_ROOT_PATTERNS):
            stray_files.append(p.name)
    if stray_files:
        add("error", "stray_root_files", f"Stray temporary/debug files at repo root: {', '.join(sorted(stray_files))}")

    # 3. Verify gitignore covers _scratch/ and per-host folders
    gitignore = root / ".gitignore"
    if not gitignore.is_file():
        add("warn", "missing_gitignore", ".gitignore is missing; _scratch/ and .zero-workflow/hosts/ should be ignored.")
    else:
        lines = {line.strip() for line in gitignore.read_text(encoding="utf-8", errors="replace").splitlines()}
        missing_ignores = [entry for entry in DEFAULT_GITIGNORE_ENTRIES if entry not in lines
                           and (not cfg or entry=="_scratch/" or module_enabled(cfg,"collaboration" if "hosts" in entry else "continuity"))]
        if missing_ignores:
            add("warn", "incomplete_gitignore", f".gitignore is missing entries: {', '.join(missing_ignores)}")

    # 4. Check competing status authorities
    status_files = [name for name in ("PROJECT_STATUS.md", "CODEX_STATE.md", "STATE.md") if (root / name).is_file()]
    if len(status_files) > 1:
        add(
            "warn",
            "multiple_status_files",
            f"Multiple status files detected ({', '.join(status_files)}); maintain a single writable authority.",
        )

    foreign = detect_foreign_owner(root)
    if foreign and (root / ".zero-workflow" / "config.json").is_file():
        add("info", "readonly_foreign_owner", f"Coexisting with read-only foreign owner: {foreign['owner']}.")

    # 5. Ensure formal code does not import from _scratch/
    formal_code_roots = [root / d for d in ("src", "modules", "adapters", "lib", "app", "scripts", "cli") if (root / d).is_dir()]
    scratch_leaks: list[str] = []
    for base in formal_code_roots:
        for path in base.rglob("*"):
            if not path.is_symlink() and path.is_file() and path.suffix.lower() in (".py", ".js", ".ts", ".mjs", ".cjs", ".tsx", ".jsx", ".mts"):
                if not path.resolve().is_relative_to(root.resolve()) or any(p in IGNORED_TOP_DIRS for p in path.relative_to(root).parts):
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                if SCRATCH_IMPORT_RE.search(text):
                    scratch_leaks.append(path.relative_to(root).as_posix())
    if scratch_leaks:
        add(
            "error",
            "scratch_import_leak",
            f"Formal modules must never import from _scratch/: {', '.join(sorted(scratch_leaks))}",
        )

    counts = {
        "error": sum(1 for item in issues if item["level"] == "error"),
        "warn": sum(1 for item in issues if item["level"] == "warn"),
        "info": sum(1 for item in issues if item["level"] == "info"),
    }
    return {
        "passed": counts["error"] == 0,
        "root": str(root.resolve()),
        "registered_shelves": sorted(registered_shelves),
        "actual_top_dirs": actual_top_dirs,
        "issues": issues,
        "counts": counts,
    }
