"""Path confinement, atomic file operations, locking, and managed block helpers."""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .errors import SecurityBoundaryError, ZeroWorkflowError

ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def source_repo_root() -> Path:
    """Locate the Zero Workflow source repository root (contains core/ and src/)."""
    env_home = os.environ.get("ZERO_WORKFLOW_SOURCE_ROOT")
    if env_home:
        candidate = Path(env_home).expanduser().resolve()
        if (candidate / "core").is_dir():
            return candidate
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "core" / "schema" / "slots.template.json").is_file():
            return parent
    raise ZeroWorkflowError(f"Cannot locate Zero Workflow core directory from {here}")


def user_global_home() -> Path:
    """Per-user Zero Workflow home for host templates (overrideable for tests)."""
    override = os.environ.get("ZERO_WORKFLOW_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".zero-workflow").resolve()


def discover_project_root(explicit_root: str | None = None) -> Path:
    """Resolve an exact project root without silently climbing outside explicit targets."""
    if explicit_root:
        root = Path(explicit_root).expanduser().resolve()
        if not root.exists():
            raise ZeroWorkflowError(f"Project root does not exist: {root}")
        if not root.is_dir():
            raise ZeroWorkflowError(f"Project root is not a directory: {root}")
        return root

    cwd = Path.cwd().resolve()
    for candidate in (cwd, *cwd.parents):
        if (candidate / ".zero-workflow" / "config.json").is_file():
            return candidate
        if (candidate / ".git").exists():
            return candidate
    return cwd


def ensure_within(root: Path, target: Path) -> Path:
    """Ensure target resolves inside root to prevent path traversal."""
    resolved_root = root.resolve()
    resolved_target = target.resolve()
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise SecurityBoundaryError(
            f"Path escapes project root boundary: {resolved_target} not within {resolved_root}"
        ) from exc
    return resolved_target


def relative_posix(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def safe_id(raw: str) -> str:
    cleaned = raw.strip().lower()
    if not cleaned or not ID_PATTERN.match(cleaned):
        raise ZeroWorkflowError(
            f"Invalid identifier '{raw}'. Use lowercase letters, digits, hyphens, or underscores."
        )
    return cleaned


def atomic_write_text(path: Path, content: str) -> None:
    atomic_write_bytes(path, content.replace("\r\n", "\n").encode("utf-8"))


def atomic_write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.replace(tmp_path, path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


def atomic_write_json(path: Path, payload: Any) -> None:
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ZeroWorkflowError(f"Corrupted JSON in {path}: {exc}") from exc
    except OSError as exc:
        raise ZeroWorkflowError(f"Unable to read {path}: {exc}") from exc


@contextlib.contextmanager
def rollback_on_error(*paths: Path) -> Iterator[None]:
    """Restore exact preimages after a failed locked multi-file update."""
    originals = {p: p.read_bytes() if p.exists() else None for p in paths}
    try:
        yield
    except BaseException as exc:
        failed = []
        for path, data in reversed(list(originals.items())):
            try:
                if data is None:
                    path.unlink(missing_ok=True)
                elif not path.exists() or path.read_bytes() != data:
                    atomic_write_bytes(path, data)
            except OSError:
                failed.append(str(path))
        if failed:
            raise ZeroWorkflowError(f"Partial update. Inspect these files before retrying: {failed}") from exc
        raise


def _lock_owner_gone(path: Path) -> bool:
    try:
        pid = int(read_json(path)["pid"])
        if pid <= 0:
            return False
        if os.name == "nt":
            # os.kill(pid, 0) on Windows would terminate the process.
            import ctypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.restype = ctypes.c_void_p
            handle = kernel.OpenProcess(0x100000, False, pid)
            if not handle:
                return ctypes.get_last_error() == 87
            kernel.CloseHandle(ctypes.c_void_p(handle))
        else:
            os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except (ZeroWorkflowError, TypeError, ValueError, KeyError, OverflowError, OSError):
        return False
    return False


_held = threading.local()


@contextlib.contextmanager
def file_lock(lock_path: Path, timeout: float = 15.0, stale_after: float = 1800.0) -> Iterator[None]:
    """Allow the state helpers to join the same thread's configuration transaction."""
    key = (os.getpid(), lock_path.resolve())
    owned = getattr(_held, "state", None)
    if owned == key and lock_path.name == ".state.lock":
        yield
        return
    with _exclusive_lock(lock_path, timeout, stale_after):
        if lock_path.name == ".state.lock":
            _held.state = key
        try:
            yield
        finally:
            _held.state = owned


@contextlib.contextmanager
def _exclusive_lock(lock_path: Path, timeout: float = 15.0, stale_after: float = 1800.0) -> Iterator[None]:
    """Cross-platform exclusive lockfile with stale lock cleanup."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps({"pid": os.getpid(), "created_at": utc_now()}))
            break
        except FileExistsError:
            try:
                age = time.time() - lock_path.stat().st_mtime
                if age > stale_after and _lock_owner_gone(lock_path):
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise ZeroWorkflowError(f"Timed out waiting for lock: {lock_path}")
            time.sleep(0.05)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            lock_path.unlink()


def ensure_gitignore_entries(root: Path, entries: list[str]) -> bool:
    """Append missing ignore rules to <root>/.gitignore without touching existing lines."""
    gitignore = ensure_within(root, root / ".gitignore")
    existing_lines: list[str] = []
    if gitignore.exists():
        existing_lines = gitignore.read_text(encoding="utf-8", errors="replace").splitlines()
    existing_set = {line.strip() for line in existing_lines}
    missing = [entry for entry in entries if entry.strip() not in existing_set]
    if not missing:
        return False
    out = list(existing_lines)
    if out and out[-1].strip() != "":
        out.append("")
    out.append("# Zero Workflow (local per-host state & scratch zone)")
    out.extend(missing)
    atomic_write_text(gitignore, "\n".join(out) + "\n")
    return True


def upsert_managed_block(path: Path, start_marker: str, end_marker: str, body: str) -> None:
    """Insert or replace a managed section while preserving every exterior byte."""
    block = f"{start_marker}\n{body.strip()}\n{end_marker}"
    if not path.exists():
        atomic_write_text(path, block + "\n")
        return
    original = path.read_bytes().decode("utf-8")
    if original.count(start_marker) > 1 or original.count(end_marker) > 1:
        raise ZeroWorkflowError(f"Duplicate managed markers in {path}; refusing to overwrite.")
    start_idx = original.find(start_marker)
    end_idx = original.find(end_marker)
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        updated = original[:start_idx] + block + original[end_idx + len(end_marker) :]
        atomic_write_bytes(path, updated.encode("utf-8"))
        return
    if start_idx != -1 or end_idx != -1:
        raise ZeroWorkflowError(f"Malformed managed markers in {path}; refusing to overwrite.")
    suffix = "\n\n" if original and not original.endswith("\n\n") else ("\n" if original and not original.endswith("\n") else "")
    atomic_write_bytes(path, (original + suffix + block + "\n").encode("utf-8"))
