"""The desktop shell stores preferences separately from every project's rules."""
from __future__ import annotations

import getpass
import os
import subprocess
import sys
from pathlib import Path

from .config import enabled, local_data
from .errors import ZeroWorkflowError
from .paths import atomic_write_json, file_lock, user_global_home
from .state import config_path, load_config, load_index


def preferences(**updates):
    home = user_global_home()
    with file_lock(home / "dex.lock"):
        prefs = local_data("dex")
        if "visit" in updates:
            root = updates.pop("visit")
            prefs["recent"] = [root] + [s for s in prefs.get("recent", []) if s != root][:99]
        prefs.update(updates)
        atomic_write_json(home / "dex.json", prefs)
    return prefs


def recent_projects(selected):
    registry = local_data("projects")
    recent = local_data("dex").get("recent", [])
    keys = dict.fromkeys(([str(selected)] if selected else []) + recent + list(registry))
    result = []
    for key in keys:
        folder = Path(key)
        row = dict(root=key, name=registry.get(key) or folder.name, task="", host="", updated="")
        result.append(row)
        try:
            if not folder.is_absolute() or not folder.is_dir():
                row["task_hint"] = "目录不可用"
                continue
            if not config_path(folder).is_file():
                continue
            cfg = load_config(folder)
            row.update(name=cfg.get("project_name") or row["name"], host=cfg.get("host", ""),
                       updated=cfg.get("updated_at", ""), task_hint="已配置项目")
            if 1 in enabled(cfg) and cfg.get("status_writable"):
                index = load_index(folder)
                entries = index["active"] + index["recent_outcomes"]
                if entries:
                    def stamp(item):
                        return item.get("updated_at") or item.get("finished_at", "")
                    last = max(entries, key=stamp)
                    row.update(task=last["title"], updated=max(stamp(last), row["updated"]))
        except (ValueError, TypeError, OSError, KeyError, AttributeError, ZeroWorkflowError):
            row["task_hint"] = "项目记录需要检查"
    from .project_sync import merge_recent
    return merge_recent(result, selected)


def desktop():
    from .clients import clients
    prefs = local_data("dex")
    items = clients()
    try:
        from .accounts import box_summary
        summary = box_summary()
    except ModuleNotFoundError:
        summary = dict(available=False,clients=[],error="请从 Zero Dex 桌面入口管理账号。项目内的 Skill 不包含账号管理引擎。")
    except (OSError, ValueError, ZeroWorkflowError, subprocess.SubprocessError):
        summary = dict(available=False, clients=[], error="无法读取本机账号记录。")
    return dict(language=prefs.get("language", "zh-CN"), clients=items, box=summary, user=getpass.getuser(), dark=prefs.get("dark", False))


def handle_desktop(root, data):
    action = data["action"]
    if action.startswith("sync-"):
        from .project_sync import sync_action
        return sync_action(data, recent_projects(root))
    if action.startswith("profile-"):
        try:
            from .accounts.profiles import profile_action
        except ModuleNotFoundError:
            raise ZeroWorkflowError("请从 Zero Dex 桌面入口管理账号。") from None
        from .client_catalog import (
            invalidate_cache,
            known_email,
            login_profile,
            logout_profile,
            prepare_profile_removal,
            query_profile_quota,
            verify_profile,
        )
        return profile_action(
            data,
            login=login_profile,
            verify=verify_profile,
            known_email=known_email,
            logout=logout_profile,
            prepare_removal=prepare_profile_removal,
            quota_fn=query_profile_quota,
            invalidate_cache=invalidate_cache,
        )
    if action == "language" and data.get("language") in ("zh-CN", "en-US"):
        return {"language": preferences(language=data["language"])["language"]}
    if action == "appearance" and type(data.get("dark")) is bool:
        preferences(dark=data["dark"])
        return dict(dark=data["dark"])
    if action == "open-folder":
        if not root or data.get("root") != str(root) or not root.is_dir():
            raise ZeroWorkflowError("当前项目不可用，请重新选择文件夹。")
        if os.name == "nt":
            os.startfile(str(root))
        else:
            subprocess.Popen(["/usr/bin/open" if sys.platform == "darwin" else "/usr/bin/xdg-open", str(root)])
        return dict(ok=True)
    index = data.get("client")
    if type(index) is int and index in range(3):
        if action == "probe":
            from .client_catalog import probe
            return probe(index,force=data.get("force") is True)
        if action == "launch":
            from .clients import launch_client
            return launch_client(index, root)
    raise ZeroWorkflowError("操作或参数无效。")
