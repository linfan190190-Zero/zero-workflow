"""Remove managed profiles under the registry lock. Never accept a path from the UI."""
import os
import secrets

from ..errors import ZeroWorkflowError
from .archives import (_assert_no_links_within, _check_tree_no_links, _require_private_profile,
                       create_profile_archive, rmtree_guarded)
from .inventory import pending_cleanup, reference


def _purge(env, guard, path):
    _assert_no_links_within(path, env.profiles_dir, guard)
    _check_tree_no_links(path)
    rmtree_guarded(path, guard, must_within=env.profiles_dir)


def retry_cleanup(env, guard, pid, platform, ticket):
    parent = env.profiles_dir / pid
    _assert_no_links_within(parent, env.profiles_dir, guard)
    for candidate, slot in pending_cleanup(env, pid, platform):
        if candidate != ticket:
            continue
        try:
            _purge(env, guard, slot)
        except OSError:
            raise ZeroWorkflowError("文件仍被占用，请关闭相关 CLI 后重试。") from None
        return {"cleaned": True}
    raise ZeroWorkflowError("未找到待清理目录，请刷新列表。")


def remove_profile(env, guard, pid, row, commit):
    mode = row.get("login_mode")
    if mode == "manual":
        return commit()
    if mode == "private":
        slot, cli = _require_private_profile(env, guard, pid, row)
    else:
        ident = str(row.get("id") or "").strip()
        if not ident or "/" in ident or "\\" in ident or ".." in ident:
            return commit()
        slot = env.profiles_dir / pid / ident
        _assert_no_links_within(slot, env.profiles_dir, guard)
        cli = None
    try:
        slot.lstat()
    except FileNotFoundError:
        return commit()
    _check_tree_no_links(slot)
    # A cancelled login often leaves only runtime files. No preferences to archive.
    backup = None
    if cli is not None and cli.exists():
        try:
            backup = create_profile_archive(env, guard, pid, row, reason="pre_delete_backup", allow_empty=True)
        except OSError:
            raise ZeroWorkflowError("备份设置失败，账号尚未删除。") from None
    staged = slot.with_name(f".deleting-{row['id']}-{secrets.token_hex(8)}")
    _assert_no_links_within(staged, env.profiles_dir, guard)
    try:
        os.replace(slot, staged)
    except OSError as exc:
        if getattr(exc, "winerror", 0) in (32, 33):
            raise ZeroWorkflowError("账号目录正被占用，请关闭相关 CLI 后重试。") from None
        raise ZeroWorkflowError("无法移动账号目录，请检查占用或权限。账号尚未删除。") from None
    try:
        result = commit()
    except Exception as exc:
        try:
            if slot.exists():
                raise FileExistsError
            os.replace(staged, slot)
        except OSError:
            raise ZeroWorkflowError("写入记录和还原目录均失败，请保留临时目录。") from exc
        raise ZeroWorkflowError("写入账号记录失败，原目录已恢复。") from exc
    if backup:
        result["pre_backup_ref"] = backup["ref"]
    try:
        _purge(env, guard, staged)
    except (OSError, ZeroWorkflowError):
        result["cleanup_ticket"] = reference(staged.name)
    return result
