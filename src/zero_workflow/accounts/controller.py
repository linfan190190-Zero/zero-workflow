"""Explicit same-origin actions. Return only display fields, never raw provider objects."""
from __future__ import annotations

import re

from ..errors import ZeroWorkflowError
from .core.archive import ArchiveManager
from .core.paths import PathGuard
from .core.switcher import OperationBlockedError, SwitcherService
from .inventory import PLATFORMS, _name, environment, read_registry, reference
from .locking import BoxBusy, exclusive_store
from .providers.registry import ProviderRegistry


def _archives(env, guard, pid):
    manager = ArchiveManager(env.archives_dir, guard)
    return manager.list_archives(pid)


def _label(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > 40
            or not value.isprintable() or re.search(r"@|://|[a-zA-Z0-9_.+-]{20,}|\d{7,}", value)):
        raise ZeroWorkflowError("请填写简短别名，不要填写邮箱、密码或密钥。")
    return value.strip()


def _resolve_ref(rows, code, key):
    for item in rows:
        if reference(item[key]) == code:
            return item
    raise ZeroWorkflowError("这条记录已变化，请刷新后重新选择。")


def _read(action, env, guard, pid):
    if action == "box-archives":
        return {"items": [
            dict(ref=reference(row["archive_id"]), name=_name(row.get("account_name") or "本机环境"),
                 date=row["created_at"], count=int(row["file_count"]), size=int(row["total_bytes"]),
                 restorable=bool(row.get("restorable_to_live") and row["file_count"] and not row.get("failed_count")))
            for row in _archives(env, guard, pid)
        ]}
    provider = ProviderRegistry(env, guard).get(pid)
    shared = guard.assert_writable(env.shared_dir / pid, must_within=env.data_root)
    rows = provider.inspect_shared_assets(shared)["items"]
    return {"items": [dict(name=item["name"], count=item["file_count"]) for item in rows]}


def _write(action, env, guard, pid, data):
    platforms, revision = read_registry(env.state_file)
    if data.get("revision") != revision:
        raise ZeroWorkflowError("本机账号记录已更新，请刷新后再操作。")
    platform = platforms.get(pid, {})
    accounts = platform.get("accounts", [])
    if action in ("box-create", "box-rename"):
        name = _label(data.get("name"))
        if any(row["name"].casefold() == name.casefold() for row in accounts):
            raise ZeroWorkflowError("这个别名已经存在，请换一个。")
    if action in ("box-rename", "box-switch"):
        row = _resolve_ref(accounts, data.get("ref"), "id")
    if action == "box-restore":
        archive = _resolve_ref(_archives(env, guard, pid), data.get("ref"), "archive_id")
    if action == "box-create" and data.get("current") and platform.get("active_account_id"):
        raise ZeroWorkflowError("已有当前环境，请直接修改它的别名。")

    registry = ProviderRegistry(env, guard)
    service = SwitcherService(env, path_guard=guard, registry=registry)
    if action == "box-create":
        entry = service.create_account(platform=pid, name=name)
        if data.get("current") is True:
            # Label only. Do not snapshot, log in, or switch while registering a name.
            service.store.mark_platform_initialized(pid, active_account_id=entry["id"])
        return "已登记本机环境" if data.get("current") is True else "已添加备用环境"
    if action == "box-rename":
        service.update_account(platform=pid, account_id=row["id"], updates={"name":name})
        return "已修改别名"
    if action == "box-switch":
        if row["id"] == platform.get("active_account_id"):
            raise ZeroWorkflowError("已经是当前环境。")
        result = service.switch_account(platform=pid, target_account_id=row["id"])
        if result["warnings"]:
            return "已切换，部分系统登录信息无法处理，请核对实际登录状态。"
        return "请在客户端登录新账号" if result["is_fresh_blank_slot"] else "已切换环境，请在客户端核对账号"
    if action == "box-restore":
        service.restore_archive(platform=pid, archive_id=archive["archive_id"])
        return "已恢复备份，请重新打开客户端确认登录状态"
    if action == "box-backup":
        result = service.create_manual_archive(pid)
        return "已备份 " + str(result["file_count"]) + " 个文件" if result["file_count"] else "当前没有可备份的环境文件"
    if action in ("box-extract", "box-apply"):
        service.sync_shared_assets(pid, direction=action.removeprefix("box-"))
        return "共享工具已更新"
    raise ZeroWorkflowError("未知账号操作。")


def box_action(data):
    index, action = data.get("client"), data.get("action")
    if type(index) is not int or index not in range(len(PLATFORMS)):
        raise ZeroWorkflowError("请选择客户端。")
    pid = PLATFORMS[index]
    try:
        env = environment()
        guard = PathGuard(env)
        if action in ("box-archives", "box-shared"):
            return _read(action, env, guard, pid)
        if (action not in ("box-create","box-rename","box-switch","box-backup","box-restore","box-extract","box-apply")
                or data.get("confirm") is not True):
            raise ZeroWorkflowError("请核对操作内容并确认。")
        guard.assert_writable(env.data_root)
        with exclusive_store(env.data_root):
            return {"message":_write(action, env, guard, pid, data)}
    except ZeroWorkflowError:
        raise
    except BoxBusy:
        raise ZeroWorkflowError("其他窗口正在使用账号目录，请先结束原服务或稍后重试。") from None
    except OperationBlockedError as exc:
        reason = {
            "INVALID_SNAPSHOT":"目标环境快照损坏或缺失，已保留当前环境。请先核对备份。",
            "ACCOUNT_LOCKED":"当前账号已锁定或停用。",
            "PROCESSES_RUNNING":"请先保存工作并完全退出对应的客户端和命令行，再重试。",
            "PROCESS_PROBE_FAILED":"无法确认客户端已退出，已停止操作。",
            "IP_FENCE_BLOCKED":"网络安全检查没有通过，请核对网络和原账号设置。",
            "ARCHIVE_INCOMPLETE":"部分文件无法备份，请完全退出客户端再试。",
        }.get(exc.code, "账号保护检查未通过，请检查客户端和本机备份。")
        raise ZeroWorkflowError(reason) from None
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        raise ZeroWorkflowError("账号操作未完成，请检查本机记录、归档完整性与目录权限。") from None
