"""安全文件操作原语：防符号链接逃逸拷贝、原子目录切换（staging）与严格 JSON 读写。"""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .paths import PathGuard, PathSecurityError


def _is_link_or_junction(path: str) -> bool:
    if os.path.islink(path):
        return True
    isjunction = getattr(os.path, "isjunction", None)
    return bool(isjunction(path)) if callable(isjunction) else False


def _add_owner_perms(path: str, extra_bits: int) -> None:
    if _is_link_or_junction(path):
        raise PermissionError(f"拒绝修改符号链接或挂载点权限：{path}")
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        raise PermissionError(f"拒绝修改符号链接权限：{path}")
    mode = stat.S_IMODE(st.st_mode) | extra_bits
    if stat.S_ISDIR(st.st_mode):
        mode |= stat.S_IEXEC
    os.chmod(path, mode)


def rmtree_safe(target: Path, *, ignore_errors: bool = False) -> None:
    """兼容 Python 3.9–3.14 的安全目录删除：按位补齐只读权限，严禁越界修改外部父目录或跟随软链/Junction。"""
    if ignore_errors:
        try:
            rmtree_safe(target, ignore_errors=False)
        except OSError:
            pass
        return

    target_abs = os.path.normcase(os.path.abspath(str(target)))
    target_prefix = target_abs + os.sep

    def _within_target(candidate_abs: str) -> bool:
        return candidate_abs == target_abs or candidate_abs.startswith(target_prefix)

    def _on_remove_error(func: Callable[..., Any], path: str, _exc_info: Any) -> None:
        if _is_link_or_junction(path):
            raise PermissionError(f"拒绝修改符号链接或挂载点权限：{path}")
        path_abs = os.path.normcase(os.path.abspath(path))
        if not _within_target(path_abs):
            raise PermissionError(f"拒绝修改目标目录之外的路径权限：{path}")
        _add_owner_perms(path, stat.S_IWRITE | stat.S_IREAD)
        if path_abs != target_abs:
            parent = os.path.dirname(path)
            if parent:
                parent_abs = os.path.normcase(os.path.abspath(parent))
                if _within_target(parent_abs) and not _is_link_or_junction(parent):
                    try:
                        _add_owner_perms(parent, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
                    except OSError:
                        pass
        func(path)

    if sys.version_info >= (3, 12):
        shutil.rmtree(target, onexc=_on_remove_error)
    else:
        shutil.rmtree(target, onerror=_on_remove_error)


class JsonReadError(RuntimeError):
    """文件存在但无法读取或 JSON 解析失败时抛出，避免上层误当空配置覆盖原文件。"""


def dir_stats(path: Path, *, skip_names: Optional[Set[str]] = None) -> Tuple[int, int]:
    """只读统计文件数与总字节数（不跟随符号链接，防止越界扫描）。"""
    if not path.exists() or path.is_symlink():
        return 0, 0
    if path.is_file():
        try:
            return 1, path.stat().st_size
        except OSError:
            return 1, 0
    skip = {s.lower() for s in (skip_names or set())}
    count = 0
    total = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        root_p = Path(root)
        # 顶层跳过显式排除目录，同时剪枝所有符号链接目录
        kept_dirs: List[str] = []
        for d in dirs:
            if root_p == path and d.lower() in skip:
                continue
            if (root_p / d).is_symlink():
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs
        for fname in files:
            fpath = root_p / fname
            if fpath.is_symlink():
                continue
            count += 1
            try:
                total += fpath.stat().st_size
            except OSError:
                pass
    return count, total


def copy_file_safe(src: Path, dst: Path, path_guard: PathGuard, *, must_within: Optional[Path] = None) -> None:
    """安全拷贝单个普通文件（拒绝拷贝符号链接防止吸入白名单外部文件）。"""
    if src.is_symlink():
        raise PathSecurityError(f"安全拦截：拒绝拷贝符号链接文件 -> {src}")
    path_guard.assert_writable(dst, must_within=must_within)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def copy_tree_no_symlinks(src: Path, dst: Path, path_guard: PathGuard, *, must_within: Optional[Path] = None) -> None:
    """递归拷贝普通目录与普通文件到空/新建 dst，跳过一切符号链接以防止外部文件泄漏。"""
    if src.is_symlink():
        raise PathSecurityError(f"安全拦截：拒绝拷贝符号链接目录 -> {src}")
    path_guard.assert_writable(dst, must_within=must_within)
    dst.mkdir(parents=True, exist_ok=True)
    for root, dirs, files in os.walk(src, followlinks=False):
        root_p = Path(root)
        dirs[:] = [d for d in dirs if not (root_p / d).is_symlink()]
        rel_dir = root_p.relative_to(src)
        target_dir = dst / rel_dir
        path_guard.assert_writable(target_dir, must_within=must_within)
        target_dir.mkdir(parents=True, exist_ok=True)
        for fname in files:
            src_file = root_p / fname
            if src_file.is_symlink():
                continue
            dst_file = target_dir / fname
            path_guard.assert_writable(dst_file, must_within=must_within)
            shutil.copy2(src_file, dst_file)


def copy_tree_replace(src: Path, dst: Path, path_guard: PathGuard, *, must_within: Optional[Path] = None) -> None:
    """原子级安全替换目录：先拷贝至同级临时 staging，成功后切换，中途出错绝不损坏原目录。"""
    if not src.exists():
        return
    if src.is_symlink():
        raise PathSecurityError(f"安全拦截：拒绝拷贝符号链接目录 -> {src}")
    atomic_replace_dir(
        dst,
        lambda staging: copy_tree_no_symlinks(src, staging, path_guard, must_within=staging),
        path_guard,
        must_within=must_within,
    )


def atomic_replace_dir(
    target_dir: Path,
    populate_fn: Callable[[Path], None],
    path_guard: PathGuard,
    *,
    must_within: Optional[Path] = None,
) -> None:
    """先在同级 .staging 目录完整写入新内容，再原子替换 target_dir；失败自动回滚保留原目录。"""
    path_guard.assert_writable(target_dir, must_within=must_within)
    target_dir.parent.mkdir(parents=True, exist_ok=True)

    token = uuid.uuid4().hex[:8]
    staging = target_dir.parent / f".{target_dir.name}.staging-{token}"
    backup = target_dir.parent / f".{target_dir.name}.prev-{token}"
    use_sibling_swap = path_guard.is_writable(staging, must_within=must_within)

    if not use_sibling_swap:
        # 目标目录直属于非白名单父目录（如 ~/.gemini/antigravity/conversations 或 AppData\Roaming\Codex）：
        # 先在 data_root\.staging 内完成组装验证，避免半成品污染，再安全覆盖目标目录内部。
        staging_root = path_guard.env.data_root / ".staging"
        staging = staging_root / f"{target_dir.name}-{token}"
        path_guard.assert_writable(staging)
        try:
            staging.mkdir(parents=True, exist_ok=False)
            populate_fn(staging)
            if target_dir.exists() or target_dir.is_symlink():
                remove_path_safe(target_dir, path_guard, must_within=must_within)
            copy_tree_no_symlinks(staging, target_dir, path_guard, must_within=must_within)
        finally:
            if staging.exists():
                rmtree_safe(staging, ignore_errors=True)
        return

    path_guard.assert_writable(staging, must_within=must_within)

    try:
        staging.mkdir(parents=True, exist_ok=False)
        populate_fn(staging)
    except Exception:
        if staging.exists():
            rmtree_safe(staging, ignore_errors=True)
        raise

    had_existing = target_dir.exists() or target_dir.is_symlink()
    try:
        if had_existing:
            if target_dir.is_symlink():
                target_dir.unlink()
                had_existing = False
            else:
                os.replace(target_dir, backup)
        os.replace(staging, target_dir)
    except Exception:
        # 替换失败时尽量恢复原目录
        if had_existing and backup.exists() and not target_dir.exists():
            try:
                os.replace(backup, target_dir)
            except OSError:
                pass
        if staging.exists():
            rmtree_safe(staging, ignore_errors=True)
        raise
    else:
        if backup.exists():
            rmtree_safe(backup, ignore_errors=True)


def remove_path_safe(target: Path, path_guard: PathGuard, *, must_within: Optional[Path] = None) -> bool:
    """安全删除白名单内的文件、目录或指向白名单内的符号链接（绝不递归删除符号链接目标）。"""
    if not target.exists() and not target.is_symlink() and not _is_link_or_junction(str(target)):
        return False
    if target.is_symlink() or _is_link_or_junction(str(target)):
        # 仅删除链接/挂载点本身前校验其父目录可写，不跟随外部目标
        path_guard.assert_writable(target.parent, must_within=must_within)
        if target.is_symlink():
            target.unlink()
        else:
            os.rmdir(target)
        return True
    path_guard.assert_writable(target, must_within=must_within)
    if target.is_file():
        try:
            target.unlink()
        except PermissionError:
            _add_owner_perms(str(target), stat.S_IWRITE | stat.S_IREAD)
            target.unlink()
    elif target.is_dir():
        rmtree_safe(target)
    return True


def clear_dir_contents_safe(
    directory: Path,
    path_guard: PathGuard,
    *,
    skip_names: Optional[Set[str]] = None,
    must_within: Optional[Path] = None,
) -> List[str]:
    """清空目录内部子项，保留目录壳子本身及显式跳过的子目录。"""
    touched: List[str] = []
    if not directory.exists() or not directory.is_dir() or directory.is_symlink():
        return touched
    skip = {s.lower() for s in (skip_names or set())}
    for child in list(directory.iterdir()):
        if child.name.lower() in skip:
            continue
        if remove_path_safe(child, path_guard, must_within=must_within):
            touched.append(str(child))
    return touched


def read_json_strict(path: Path) -> Optional[Dict[str, Any]]:
    """读取 JSON 对象：文件不存在返回 None；文件存在但不可读或 JSON 损坏时明确抛出 JsonReadError。"""
    if not path.exists():
        return None
    if path.is_symlink():
        raise PathSecurityError(f"安全拦截：拒绝读取符号链接配置文件 -> {path}")
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise JsonReadError(f"无法读取配置文件 {path}：{exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise JsonReadError(f"配置文件 JSON 格式损坏 {path}：{exc}") from exc
    if not isinstance(data, dict):
        raise JsonReadError(f"配置文件顶层必须为 JSON 对象：{path}")
    return data


def read_json_inspect(path: Path) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """只读体检用 JSON 读取：返回 (data_or_None, error_msg_or_None)，绝不静默丢弃异常信息。"""
    try:
        return read_json_strict(path), None
    except (JsonReadError, PathSecurityError) as exc:
        return None, str(exc)


def write_json_atomic(path: Path, data: Dict[str, Any], path_guard: PathGuard, *, must_within: Optional[Path] = None) -> None:
    """原子写入 JSON 文件；若父目录不在白名单内（如 ~/.claude.json 直属 $HOME），直接受控覆写目标文件并 fsync。"""
    path_guard.assert_writable(path, must_within=must_within)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    tmp_path = path.parent / f".{path.name}.{uuid.uuid4().hex[:8]}.tmp"

    if path_guard.is_writable(tmp_path, must_within=must_within):
        try:
            with tmp_path.open("w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, path)
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise
    else:
        with path.open("w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())


def mask_email(email: str) -> str:
    email = (email or "").strip()
    if not email:
        return ""
    if "@" not in email:
        return email[:2] + "***" if len(email) > 2 else "***"
    local, domain = email.split("@", 1)
    masked_local = (local[0] + "*") if len(local) <= 2 else (local[:2] + "***" + local[-1])
    return f"{masked_local}@{domain}"
