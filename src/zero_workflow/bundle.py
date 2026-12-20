"""Shared, manifest-based host installation. No directory deletion or in-place self-copy."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from .errors import ZeroWorkflowError
from .paths import ensure_within, file_lock, read_json, source_repo_root

SKILL = ".agents/skills/zero-workflow"
START = "<!-- zero-workflow:agents:start -->"
END = "<!-- zero-workflow:agents:end -->"
WORKERS = ("builder", "reviewer", "researcher")


def active_roles(root: Path) -> set[str]:
    config = ensure_within(root, root / ".zero-workflow/config.json")
    if config.is_file():
        data = read_json(config)
        if data.get("schema_version") == 3:
            settings = data["modules"]["collaboration"]
            return set(settings.get("roles", ())) & set(WORKERS) if settings["enabled"] else set()
    return set(WORKERS)


def _digest(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def _path(root: Path, rel: str) -> Path:
    p = root / rel
    if ensure_within(root, p) != p or p.is_symlink():
        raise ZeroWorkflowError(f"Refusing to manage linked path: {p}")
    return p


def _files(src: Path, skill: str):
    # If this command is running inside a previously installed skill, never redistribute
    # custom files or absorb local changes into the installation manifest as our own.
    origin = src.parent / ".managed.json"
    inventory = None
    if src.name == "scripts" and origin.is_file():
        inventory = {path.split("/scripts/", 1)[1]: digest
                     for path, digest in read_json(origin)["files"].items() if "/scripts/" in path}
    for name in ("src", "core", "adapters"):
        for path in sorted((src / name).rglob("*")):
            if not path.is_file() or path.suffix not in {".py", ".md", ".json", ".js", ".css", ".html", ".svg", ".mjs", ".woff2", ".png", ".ico"}:
                continue
            rel = path.relative_to(src).as_posix()
            # Project mirrors never contain account management code.
            if skill==SKILL and rel.startswith("src/zero_workflow/accounts/"):
                continue
            body = _path(src, rel).read_bytes()
            if inventory is not None:
                digest = inventory.get(rel)
                if digest is None:
                    continue
                if _digest(body) != digest:
                    raise ZeroWorkflowError(f"Local runtime edited. Refresh using the source installation: {rel}")
            yield f"{skill}/scripts/{rel}", rel, body
            if rel.startswith("core/skills/zero-workflow/"):
                yield f"{skill}/{rel.removeprefix('core/skills/zero-workflow/')}", rel, body
    cli = src / "cli/zero_workflow.py"
    if not cli.is_file():
        cli = src / "zero_workflow.py"
    for name, key, path in (("zero_workflow.py", "cli/zero_workflow.py", cli), ("README.md", "README.md", src / "README.md")):
        content = path.read_bytes()
        if inventory is not None and inventory.get(name) != _digest(content):
            raise ZeroWorkflowError(f"Local runtime edited. Refresh using the source installation: {name}")
        yield f"{skill}/scripts/{name}", key, content


def _owned(rel: str, skill: str, plugin: bool) -> bool:
    if Path(rel).as_posix() != rel or ".." in Path(rel).parts:
        return False
    agents = "agents" if plugin else ".claude/agents"
    return (rel.startswith(skill + "/") or
            (plugin and rel in {"plugin.json", "README.md"}) or
            rel in {f"{agents}/zw-{role}.md" for role in WORKERS})


def _agents_block(root, src, legacy, previous, uninstall):
    path = _path(root, "AGENTS.md")
    raw = path.read_bytes() if path.is_file() else b""
    start = raw.find(START.encode())
    end = raw.find(END.encode())
    if raw.count(START.encode()) != raw.count(END.encode()) or end < start or raw.count(START.encode()) > 1:
        raise ZeroWorkflowError("Malformed AGENTS.md managed section.")
    snippet = "core/templates/AGENTS.snippet.md"
    block = START.encode() + b"\n" + (src / snippet).read_bytes().strip() + b"\n" + END.encode()
    if start >= 0:
        end += len(END)
        current = raw[start:end]
        old_snippet = current[len(START):-len(END)].strip() + b"\n"
        if (_digest(current) not in {previous.get("block"), _digest(block)}
                and _digest(old_snippet) != legacy.get(snippet)):
            raise ZeroWorkflowError("AGENTS.md managed section was edited; preserve or reconcile before syncing.")
        if uninstall:
            original_size = previous.get("original_size")
            if (isinstance(original_size, int) and 0 <= original_size <= start
                    and raw[original_size:start] in (b"", b"\n\n") and raw[end:] == b"\n"
                    and _digest(raw[:original_size]) == previous.get("original_hash")):
                return raw[:original_size] if original_size or previous.get("original_exists") else None
            return raw[:start] + raw[end:]
        new = raw[:start] + block + raw[end:]
    elif uninstall:
        return raw if path.is_file() else None
    else:
        previous.update(original_size=len(raw), original_exists=path.is_file(), original_hash=_digest(raw))
        new = raw + (b"\n\n" if raw else b"") + block + b"\n"
    previous["block"] = _digest(block)
    return new


def _install(root, src, *, plugin=False, roles=None, extras=None, snippet=False, uninstall=False, dry_run=False):
    root = root.resolve()
    src = src.resolve()
    skill = "skills/zero-workflow" if plugin else SKILL
    manifest = skill + "/.managed.json"
    manifest_path = _path(root, manifest)
    old = read_json(manifest_path) if manifest_path.is_file() else {}
    if uninstall and not old and not snippet:
        raise ZeroWorkflowError("No installation manifest. Migrate legacy files before uninstalling.")
    tracked = old.setdefault("files", {})
    legacy = read_json(src / "adapters/legacy-1.2.1.json")
    desired = {} if uninstall else {k: (key, data) for k, key, data in _files(src, skill)}
    desired.update(extras or {})
    if uninstall and snippet:
        # Legacy installations have no manifest. Only retire stock entry points,
        # never bulk-delete the project directory or a modified file.
        desired[skill + "/SKILL.md"]=("core/skills/zero-workflow/SKILL.md",None)
    if not uninstall or snippet:
        for rel in legacy:
            if rel.startswith(("src/", "core/", "adapters/")):
                desired.setdefault(f"{skill}/scripts/{rel}", (rel, None))
                if rel.startswith("core/skills/zero-workflow/"):
                    desired.setdefault(f"{skill}/{rel.removeprefix('core/skills/zero-workflow/')}", (rel, None))
    if roles is not None:
        folder = "agents" if plugin else ".claude/agents"
        host = "antigravity" if plugin else "claude-code"
        for role in WORKERS:
            rel = f"{folder}/zw-{role}.md"
            desired[rel] = (f"{host}/{role}", roles.get(role))

    writes: dict[str, bytes | None] = {}
    preserved = []
    for rel in sorted(set(tracked) | set(desired)):
        if not _owned(rel, skill, plugin):
            raise ZeroWorkflowError(f"Unexpected manifest path: {rel}")
        if not uninstall and rel not in desired:
            continue
        key, body = desired.get(rel, ("", None))
        path = _path(root, rel)
        current = path.read_bytes() if path.is_file() else None
        if current is not None and current != body:
            normalized = re.sub(rb"(?m)^model: [^\r\n]+", b"model: inherit", current) if key.startswith("claude-code/") else current
            if _digest(current) != tracked.get(rel) and _digest(normalized) != legacy.get(key):
                if body is not None:
                    raise ZeroWorkflowError(f"User-modified file preserved; merge before syncing: {path}")
                preserved.append(rel)
                tracked.pop(rel, None)
                continue
        if body is None:
            tracked.pop(rel, None)
        else:
            tracked[rel] = _digest(body)
        if current != body:
            writes[rel] = body

    if snippet or (uninstall and "block" in old):
        try:
            new = _agents_block(root, src, legacy, old, uninstall)
        except ZeroWorkflowError:
            if not uninstall:
                raise
            preserved.append("AGENTS.md")
        else:
            path = root / "AGENTS.md"
            if new != (path.read_bytes() if path.is_file() else None):
                writes["AGENTS.md"] = new
    serialized = (json.dumps(old, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    if (uninstall and manifest_path.exists()) or (not uninstall and (not manifest_path.exists() or manifest_path.read_bytes() != serialized)):
        writes[manifest] = None if uninstall else serialized
    if writes and not dry_run:
        _commit(root, writes)
    return {"dry_run": dry_run, "files": list(writes), "preserved": preserved}


def _commit(root: Path, writes: dict[str, bytes | None]):
    # Stage the entire update before changing the first file, including bundled self-updates.
    with tempfile.TemporaryDirectory(dir=root, prefix=".zw-stage-") as tmp:
        stage = Path(tmp)
        changes = []
        for i, (rel, data) in enumerate(writes.items()):
            target = _path(root, rel)
            staged = stage / f"{i}.new"
            backup = stage / f"{i}.old"
            if data is not None:
                staged.write_bytes(data)
            if target.is_file():
                backup.write_bytes(target.read_bytes())
            changes.append((target, staged, backup))
        done = []
        try:
            for target, staged, backup in changes:
                target.parent.mkdir(parents=True, exist_ok=True)
                if staged.is_file():
                    os.replace(staged, target)
                else:
                    target.unlink()
                done.append((target, backup))
        except BaseException:
            for target, backup in reversed(done):
                if backup.exists():
                    os.replace(backup, target)
                else:
                    target.unlink(missing_ok=True)
            raise


def sync_bundle(root: Path, src: Path, **kwargs):
    root.mkdir(parents=True, exist_ok=True)
    with file_lock(_path(root.resolve(), ".zw-install.lock")):
        return _install(root, src, **kwargs)


def remove_managed(root: Path, dry_run=False) -> dict:
    if dry_run:
        return _install(root, source_repo_root(), uninstall=True, dry_run=True)
    return sync_bundle(root, source_repo_root(), uninstall=True)

def detach_project(root: Path) -> dict:
    if (root/SKILL/".managed.json").is_file():
        return remove_managed(root)
    return sync_bundle(root,source_repo_root(),uninstall=True,snippet=True,roles={})
