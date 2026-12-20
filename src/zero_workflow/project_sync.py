"""Explicit, two-step import of client workspace metadata into a personal index."""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .config import local_data
from .errors import ZeroWorkflowError
from .paths import atomic_write_json, file_lock, user_global_home

_INDEX = "project-sync"
# The panel serializes requests. Keep only a few pending selections, never persist a preview.
_previews = {}


def _time(value):
    """Normalize seconds, milliseconds and client-specific ISO strings to sortable UTC."""
    try:
        if isinstance(value, (int, float)) or str(value).isdigit():
            n = float(value)
            if n <= 0:
                return ""
            dt = datetime.fromtimestamp(n / 1000 if n > 1e11 else n, timezone.utc)
        else:
            text = re.sub(r"(\.\d{6})\d+", r"\1", str(value)).replace("Z", "+00:00")
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")
    except (OSError, OverflowError, ValueError, TypeError):
        return ""


def _read_db(path, query):
    if not path.is_file():
        return
    # Follow an existing live WAL. Otherwise avoid creating journal sidecars.
    live = all(Path(str(path) + ext).is_file() for ext in ("-wal", "-shm"))
    uri = path.as_uri() + "?mode=ro" + ("" if live else "&immutable=1")
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        yield from query(db)


def _codex(db):
    fields = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
    stamps = [k for k in ("updated_at_ms", "updated_at", "created_at") if k in fields]
    stamp = "coalesce(" + ", ".join(stamps + ["NULL"]) + ")" if stamps else "NULL"
    where = "WHERE archived=0" if "archived" in fields else ""
    for path, date in db.execute(f"SELECT cwd,{stamp} FROM threads {where}"):
        yield path, _time(date)


def _antigravity(db):
    fields = {r[1] for r in db.execute("PRAGMA table_info(conversation_summaries)")}
    stamp = "last_user_input_time" if "last_user_input_time" in fields else "NULL"
    where = "WHERE coalesce(nesting_depth,0)=0" if "nesting_depth" in fields else ""
    for uris, user_time, modified in db.execute(
        f"SELECT workspace_uris,{stamp},last_modified_time FROM conversation_summaries {where}"
    ):
        if not uris:
            continue
        try:
            paths = json.loads(uris)
        except (ValueError, TypeError):
            paths = [uris]
        for path in paths if isinstance(paths, list) else [paths]:
            yield path, _time(user_time) or _time(modified)


def _claude(directory):
    # Only the generated project indices. Never inspect session logs or auth files.
    for path in directory.glob("*/sessions-index.json"):
        if path.is_symlink() or path.parent.is_symlink():
            continue
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
            original = obj.get("originalPath")
            for item in obj.get("entries") or [{}]:
                yield item.get("projectPath") or original, _time(item.get("modified") or item.get("fileMtime"))
        except (OSError, ValueError, AttributeError, TypeError):
            continue


def _sources():
    home = Path.home()
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    versions = [f for f in codex.glob("state_*.sqlite") if f.stem[6:].isdigit()]
    if versions:
        db = max(versions, key=lambda f: int(f.stem[6:]))
        yield "codex", _read_db(db, _codex)
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
    yield "claude-code", _claude(claude / "projects")
    for key in ("antigravity", "antigravity-cli"):
        db = home / ".gemini" / key / "conversation_summaries.db"
        yield "antigravity", _read_db(db, _antigravity)


def _excluded_roots():
    home = Path.home()
    roots = [home / name for name in (".codex", ".claude", ".gemini", ".agents", ".cache")]
    roots += [Path(os.environ[k]) for k in ("TEMP", "TMP", "TMPDIR", "WINDIR", "ProgramFiles",
                                          "CODEX_HOME", "CLAUDE_CONFIG_DIR") if os.environ.get(k)]
    if os.name != "nt":
        roots += [Path("/tmp"), Path("/var/tmp")]
    return [p.resolve() for p in roots + [user_global_home()]]


def _canonical(value):
    """Normalize file URIs, Windows long paths, symlinks and aliases. Skip network paths."""
    if not isinstance(value, str) or not value or "\0" in value:
        return None
    try:
        if value.lower().startswith("file:"):
            uri = urlsplit(value)
            if uri.netloc.lower() not in ("", "localhost") or uri.query or uri.fragment:
                return None
            value = unquote(uri.path)
            if os.name == "nt" and re.match(r"^/[a-zA-Z]:/", value):
                value = value[1:]
        value = value.removeprefix("\\\\?\\")
        if value.startswith(("\\\\", "//")):
            return None
        path = Path(value)
        if path.is_absolute() and path.parent != path:
            return path.resolve()
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def _discover():
    excluded = _excluded_roots()
    found, failures = {}, []
    skipped = duplicates = 0
    for host, entries in _sources():
        try:
            for raw, stamp in entries:
                root = _canonical(raw)
                if (not root or root == Path.home() or root.parent == root
                        or any(root.is_relative_to(base) for base in excluded)
                        or any(part.lower() in {".git", ".zero-workflow", "node_modules", "_scratch", ".venv"}
                               for part in root.parts) or not root.is_dir()):
                    skipped += 1
                    continue
                if root in found:
                    duplicates += 1
                    if stamp <= found[root]["last_used"]:
                        continue
                found[root] = dict(root=str(root), last_host=host, last_used=stamp)
        except (OSError, ValueError, sqlite3.Error):
            failures.append(host)
    return sorted(found.values(), key=lambda r: r["last_used"], reverse=True), duplicates, skipped, failures


def merge_recent(rows, selected):
    """Display a committed snapshot without probing any client or changing the primary host."""
    index = local_data(_INDEX)
    ignored = {Path(s) for s in index.get("ignored", [])}
    merged = {}
    for row in rows:
        key = _canonical(row["root"]) or Path(row["root"])
        if key not in ignored:
            merged.setdefault(key, dict(row))
    for item in index.get("items", []):
        key = Path(item["root"])
        if key in ignored or not key.is_dir():
            continue
        row = merged.setdefault(key, dict(root=str(key), name=key.name, task="", host="", updated=""))
        row.update(last_host=item["last_host"], last_used=item["last_used"])
        if not row["updated"]:
            row["updated"] = item["last_used"]
    return sorted(merged.values(), key=lambda r: r.get("last_used") or _time(r.get("updated")), reverse=True)


def _save(state, ignored):
    state.update(revision=secrets.token_urlsafe(18), ignored=sorted(map(str, ignored)))
    atomic_write_json(user_global_home() / f"{_INDEX}.json", state)


def restore_project(selected):
    """A manual folder choice overrides an earlier removal, including 2.1 hidden rows."""
    if not local_data(_INDEX).get("ignored"):
        return
    with file_lock(user_global_home() / "project-sync.lock"):
        state = local_data(_INDEX)
        ignored = set(map(Path, state.get("ignored", [])))
        if selected in ignored:
            _save(state, ignored - {selected})


def remove_projects(root, data, rows):
    """Remove only local list entries. Never change project files or the CLI registry."""
    if data.get("root") != (str(root) if root else ""):
        raise ZeroWorkflowError("当前项目已切换，请刷新后重试。")
    values = data.get("roots")
    visible = {row["root"] for row in rows}
    if (data.get("confirm") is not True or not isinstance(values, list) or not values
            or any(not isinstance(v, str) or v not in visible for v in values)):
        raise ZeroWorkflowError("请确认要从本机列表删除的项目。")
    keys = {_canonical(path) or Path(path) for path in values}
    with file_lock(user_global_home() / "project-sync.lock"):
        state = local_data(_INDEX)
        state["items"] = [item for item in state.get("items", []) if Path(item["root"]) not in keys]
        _save(state, set(map(Path, state.get("ignored", []))) | keys)
    return None if root in keys else root


def sync_action(data, rows=None):
    home = user_global_home()
    existing = {_canonical(row["root"]) or Path(row["root"])
                for row in (rows if rows is not None else merge_recent([], None))}
    if data["action"] == "sync-start":
        items, duplicates, skipped, failures = _discover()
        for item in items:
            item["existing"] = Path(item["root"]) in existing
        items.sort(key=lambda item: item["existing"])
        token = secrets.token_urlsafe(18)
        if len(_previews) >= 8:
            _previews.pop(next(iter(_previews)))
        _previews[token] = (home, time.monotonic(), local_data(_INDEX).get("revision"), items)
        return dict(token=token, duplicates=duplicates, skipped=skipped,
                    failures=sorted(set(failures)), items=items)
    if data["action"] != "sync-apply":
        raise ZeroWorkflowError("未知的项目同步操作。")
    token = data.get("token")
    preview = _previews.get(token) if isinstance(token, str) else None
    if not preview or preview[0] != home or time.monotonic() - preview[1] > 900:
        raise ZeroWorkflowError("同步预览已过期，请重新检测。")
    items = preview[3]
    selection = data.get("selection")
    if (not isinstance(selection, list) or not selection or
            any(type(i) is not int or not 0 <= i < len(items) or items[i]["existing"] for i in selection)):
        raise ZeroWorkflowError("请选择尚未添加的项目。")
    selected = set(selection)
    with file_lock(home / "project-sync.lock"):
        state = local_data(_INDEX)
        if state.get("revision") != preview[2]:
            raise ZeroWorkflowError("其他窗口已更新项目列表，请重新检测。")
        saved = {Path(r["root"]): r for r in state.get("items", [])}
        ignored = set(map(Path, state.get("ignored", [])))
        for i in sorted(selected):
            item = items[i]
            root = Path(item["root"])
            if root in existing or not root.is_dir() or _canonical(item["root"]) != root:
                raise ZeroWorkflowError("项目列表或目录已变化，请重新检测。")
            ignored.discard(root)
            saved[root] = {k:item[k] for k in ("root","last_host","last_used")}
        state["items"] = list(saved.values())
        _save(state, ignored)
        _previews.pop(token, None)
    return {"count": len(selected)}
