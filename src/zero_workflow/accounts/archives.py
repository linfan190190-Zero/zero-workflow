"""Benign config archive, restore, delete and reset for Zero Dex managed CLI profiles."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
try:
    import tomllib
except ImportError:
    tomllib = None

from ..client_runtime import HOME_KEYS, profile_dir
from ..errors import ZeroWorkflowError
from .core.audit import utc_now_iso
from .core.paths import PathGuard, validate_platform_id
from .inventory import _name, reference

ARCHIVE_KIND = "profile_config"
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 1024 * 1024
MAX_STR_VALUE_LEN = 128

# Strict benign config allowlist per managed CLI platform. Never archive auth, tokens, or user data.
BENIGN_ALLOWLIST: dict[str, tuple[str, ...]] = {
    "codex": ("config.toml",),
    "claude": ("settings.json",),
}

# Strict per-platform whitelist of benign preference keys and their allowed primitive types.
_BENIGN_FIELDS: dict[str, dict[str, type]] = {
    "codex": {
        "model": str,
        "model_reasoning_effort": str,
        "model_reasoning_summary": str,
        "model_verbosity": str,
        "personality": str,
        "theme": str,
        "language": str,
        "hide_agent_reasoning": bool,
        "show_raw_agent_reasoning": bool,
        "check_for_update_on_startup": bool,
        "suppress_unstable_features_warning": bool,
        "disable_paste_burst": bool,
        "animations": bool,
    },
    "claude": {
        "model": str,
        "effortLevel": str,
        "theme": str,
        "language": str,
        "alwaysThinkingEnabled": bool,
        "includeCoAuthoredBy": bool,
        "verbose": bool,
        "showTurnDuration": bool,
        "terminalProgressBarEnabled": bool,
        "prefersReducedMotion": bool,
        "respectGitignore": bool,
        "cleanupPeriodDays": int,
        "autoUpdatesChannel": str,
        "outputStyle": str,
        "spinnerTipsEnabled": bool,
        "fastMode": bool,
    },
}

_SHA256_RE = re.compile(r"[0-9a-f]{64}")

_SECRET_PATTERN = re.compile(
    r"(?:(?<![A-Za-z0-9_-])(?:sk-ant-[A-Za-z0-9_-]{10,}|sk-[A-Za-z0-9_-]{20,}|"
    r"ghp_[A-Za-z0-9]{20,}|AIza[A-Za-z0-9_-]{20,})|"
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|"
    r"(?<![A-Za-z0-9_])Bearer\s+[A-Za-z0-9._~+/=-]{16,}|"
    r"(?<![A-Za-z0-9_])(?:openai_api_key|codex_api_key|anthropic_api_key|anthropic_auth_token|"
    r"claude_code_oauth_token|primaryapikey|oauthaccount|refresh_token|access_token|"
    r"id_token|session_token|client_secret|api_key)\s*[\"']?\s*[:=]\s*[\"']?[^\s\"',}{\]]{4,})",
    re.I,
)


def _is_link_or_junction(path: Path) -> bool:
    try:
        if os.path.islink(path):
            return True
        isjunction = getattr(os.path, "isjunction", None)
        if callable(isjunction) and isjunction(path):
            return True
        if os.name == "nt":
            st = os.lstat(path)
            if getattr(st, "st_file_attributes", 0) & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
                return True
    except OSError:
        return False
    return False


def _assert_no_links_within(target: Path, boundary: Path, guard: PathGuard) -> Path:
    guard.assert_writable(target, must_within=boundary)
    if _is_link_or_junction(boundary):
        raise ZeroWorkflowError("数据目录包含符号链接或目录联接，已阻止操作。")
    boundary_abs = Path(os.path.abspath(str(boundary)))
    target_abs = Path(os.path.abspath(str(target)))
    try:
        rel = target_abs.relative_to(boundary_abs)
    except ValueError as exc:
        raise ZeroWorkflowError("目标路径超出账号托管目录范围。") from exc
    cur = boundary_abs
    for part in rel.parts:
        cur = cur / part
        if _is_link_or_junction(cur):
            raise ZeroWorkflowError("检测到符号链接或目录联接，已阻止操作。")
    boundary_real = boundary_abs.resolve(strict=False)
    target_real = target_abs.resolve(strict=False)
    if not target_real.is_relative_to(boundary_real):
        raise ZeroWorkflowError("目标路径解析越界，已阻止操作。")
    return target_abs


def _check_tree_no_links(directory: Path) -> None:
    if _is_link_or_junction(directory):
        raise ZeroWorkflowError("检测到符号链接或目录联接，已阻止操作。")
    if not directory.exists():
        return
    stack = [directory]
    while stack:
        current = stack.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                p = Path(entry.path)
                if _is_link_or_junction(p):
                    raise ZeroWorkflowError("目录内包含符号链接或目录联接，已阻止操作。")
                if entry.is_dir(follow_symlinks=False):
                    stack.append(p)


def _make_owner_writable(path: Path) -> None:
    if _is_link_or_junction(path):
        raise PermissionError(f"Refusing chmod on link/junction: {path}")
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        raise PermissionError(f"Refusing chmod on symlink: {path}")
    if stat.S_ISREG(st.st_mode) and st.st_nlink > 1:
        raise PermissionError(f"Refusing chmod on hard-linked file: {path}")
    mode = stat.S_IMODE(st.st_mode) | stat.S_IWRITE | stat.S_IREAD
    if stat.S_ISDIR(st.st_mode):
        mode |= stat.S_IEXEC
    os.chmod(path, mode)


def _unlink_link_or_junction(path: Path) -> None:
    if os.path.islink(path):
        try:
            path.unlink()
        except (PermissionError, IsADirectoryError):
            if os.name == "nt":
                os.rmdir(path)
            else:
                raise
    else:
        os.rmdir(path)


def rmtree_guarded(target: Path, guard: PathGuard, *, must_within: Path) -> None:
    """Safely remove a directory strictly inside must_within without following links or junctions."""
    if not target.exists() and not _is_link_or_junction(target):
        return
    bound_abs = Path(os.path.abspath(str(must_within)))
    target_abs = Path(os.path.abspath(str(target)))
    if target_abs == bound_abs:
        raise ZeroWorkflowError("禁止删除托管根目录。")
    guard.assert_writable(target_abs, must_within=bound_abs)
    if _is_link_or_junction(target_abs):
        _unlink_link_or_junction(target_abs)
        return
    _assert_no_links_within(target_abs, bound_abs, guard)

    def _remove_dir(folder: Path) -> None:
        with os.scandir(folder) as entries:
            items = [(Path(e.path), e.is_dir(follow_symlinks=False)) for e in entries]
        for child, is_dir in items:
            if _is_link_or_junction(child):
                _unlink_link_or_junction(child)
            elif is_dir:
                _remove_dir(child)
            else:
                try:
                    child.unlink()
                except PermissionError:
                    _make_owner_writable(child)
                    child.unlink()
        try:
            os.rmdir(folder)
        except PermissionError:
            _make_owner_writable(folder)
            os.rmdir(folder)

    _remove_dir(target_abs)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_seg(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(text or "").strip()).strip("-")
    return cleaned[:32] or "backup"


def _nonneg_int(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _strict_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj: dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate JSON key: {key}")
        obj[key] = value
    return obj


def _reject_json_constant(value: str):
    raise ValueError(f"Invalid JSON constant: {value}")


def _read_strict_regular_file(path: Path, *, max_bytes: int, label: str) -> bytes:
    if _is_link_or_junction(path):
        raise ZeroWorkflowError(f"{label}为符号链接或目录联接，已阻止操作。")
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise ZeroWorkflowError(f"无法读取{label}。") from exc
    if stat.S_ISLNK(st.st_mode):
        raise ZeroWorkflowError(f"{label}为符号链接，已阻止操作。")
    if not stat.S_ISREG(st.st_mode):
        raise ZeroWorkflowError(f"{label}不是普通文件，已阻止操作。")
    if st.st_nlink > 1:
        raise ZeroWorkflowError(f"{label}为硬链接文件，已阻止操作。")
    if st.st_size > max_bytes:
        raise ZeroWorkflowError(f"{label}体积超出常规配置限制，已阻止操作。")
    try:
        with path.open("rb") as fh:
            fst = os.fstat(fh.fileno())
            if not stat.S_ISREG(fst.st_mode) or fst.st_nlink > 1:
                raise ZeroWorkflowError(f"{label}不是安全的普通文件，已阻止操作。")
            if st.st_ino and fst.st_ino and (st.st_dev != fst.st_dev or st.st_ino != fst.st_ino):
                raise ZeroWorkflowError(f"{label}在读取过程中发生变化，已阻止操作。")
            raw = fh.read(max_bytes + 1)
    except ZeroWorkflowError:
        raise
    except OSError as exc:
        raise ZeroWorkflowError(f"无法读取{label}。") from exc
    if len(raw) > max_bytes:
        raise ZeroWorkflowError(f"{label}体积超出常规配置限制，已阻止操作。")
    return raw


def _validate_benign_config(pid: str, rel: str, raw: bytes) -> None:
    if rel not in BENIGN_ALLOWLIST.get(pid, ()):
        raise ZeroWorkflowError(f"配置文件 {rel} 不在白名单内，已阻止操作。")
    if b"\x00" in raw:
        raise ZeroWorkflowError(f"配置文件 {rel} 包含非法二进制内容，已阻止操作。")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ZeroWorkflowError(f"配置文件 {rel} 不是有效的 UTF-8 文本，已阻止操作。") from exc
    if _SECRET_PATTERN.search(text):
        raise ZeroWorkflowError(f"配置文件 {rel} 疑似包含密钥或凭据内容，已阻止操作。")

    if pid == "codex" and rel == "config.toml":
        if tomllib is None:
            raise ZeroWorkflowError(f"当前 Python 环境缺少 tomllib（需 Python 3.11+），无法校验配置文件 {rel}，已阻止操作。")
        try:
            parsed = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise ZeroWorkflowError(f"配置文件 {rel} 的 TOML 格式无效，已阻止操作。") from exc
    elif pid == "claude" and rel == "settings.json":
        try:
            parsed = json.loads(
                text,
                object_pairs_hook=_strict_json_object,
                parse_constant=_reject_json_constant,
            )
        except ValueError as exc:
            raise ZeroWorkflowError(f"配置文件 {rel} 的 JSON 格式无效，已阻止操作。") from exc
    else:
        raise ZeroWorkflowError(f"配置文件 {rel} 不受支持，已阻止操作。")

    if not isinstance(parsed, dict):
        raise ZeroWorkflowError(f"配置文件 {rel} 顶层结构必须为对象，已阻止操作。")

    allowed_fields = _BENIGN_FIELDS.get(pid, {})
    for key, value in parsed.items():
        if key not in allowed_fields:
            if isinstance(value, dict):
                raise ZeroWorkflowError(f"配置文件 {rel} 包含未授权配置节或对象（{key}），已阻止操作。")
            raise ZeroWorkflowError(f"配置文件 {rel} 包含未授权配置项（{key}），已阻止操作。")
        expected_type = allowed_fields[key]
        if type(value) is not expected_type:
            raise ZeroWorkflowError(f"配置文件 {rel} 的配置项 {key} 值类型不安全或不受支持，已阻止操作。")
        if expected_type is str:
            if len(value) > MAX_STR_VALUE_LEN:
                raise ZeroWorkflowError(f"配置文件 {rel} 的配置项 {key} 文本过长，已阻止操作。")
            if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
                raise ZeroWorkflowError(f"配置文件 {rel} 的配置项 {key} 包含非法控制字符，已阻止操作。")
            if _SECRET_PATTERN.search(value):
                raise ZeroWorkflowError(f"配置文件 {rel} 的配置项 {key} 疑似包含凭据内容，已阻止操作。")
        elif expected_type is int and not (0 <= value <= 10_000_000):
            raise ZeroWorkflowError(f"配置文件 {rel} 的配置项 {key} 数值超出安全范围，已阻止操作。")


def _write_json_atomic(path: Path, data: dict, guard: PathGuard, *, must_within: Path) -> None:
    _assert_no_links_within(path, must_within, guard)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{secrets.token_hex(4)}.tmp"
    _assert_no_links_within(tmp, must_within, guard)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        raise


def _require_private_profile(env, guard: PathGuard, pid: str, row: dict) -> tuple[Path, Path]:
    pid = validate_platform_id(pid)
    if pid not in HOME_KEYS or not isinstance(row, dict) or row.get("login_mode") != "private":
        raise ZeroWorkflowError("仅支持对 Zero Dex 管理的独立 CLI 账号执行此操作。")
    cli_dir = profile_dir(env.data_root, pid, row)
    slot_dir = cli_dir.parent
    _assert_no_links_within(slot_dir, env.profiles_dir, guard)
    _assert_no_links_within(cli_dir, env.profiles_dir, guard)
    return slot_dir, cli_dir


def _resolve_archive_dir(env, guard: PathGuard, pid: str, archive_id: str) -> Path:
    pid = validate_platform_id(pid)
    cleaned = str(archive_id or "").strip()
    if not cleaned or not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", cleaned) or cleaned in (".", "..") or cleaned.startswith("."):
        raise ZeroWorkflowError("归档标识无效。")
    candidate = env.archives_dir / pid / cleaned
    _assert_no_links_within(candidate, env.archives_dir, guard)
    return candidate


def create_profile_archive(env, guard: PathGuard, pid: str, row: dict, *,
                           reason: str = "manual_backup", allow_empty: bool = False) -> dict | None:
    """Archive allowlisted benign config files only from a Zero Dex managed private CLI profile."""
    _, cli_dir = _require_private_profile(env, guard, pid, row)
    allowed = BENIGN_ALLOWLIST.get(pid, ())
    collected: list[tuple[str, bytes, str]] = []
    skipped_sensitive: list[str] = []
    total_bytes = 0

    if cli_dir.exists():
        if not cli_dir.is_dir():
            raise ZeroWorkflowError("独立账号配置目录异常。")
        for rel in allowed:
            src = cli_dir / rel
            try:
                os.lstat(src)
            except FileNotFoundError:
                continue
            except OSError:
                pass
            raw = _read_strict_regular_file(src, max_bytes=MAX_FILE_BYTES, label=rel)
            if total_bytes + len(raw) > MAX_TOTAL_BYTES:
                raise ZeroWorkflowError(f"配置文件 {rel} 体积超出常规配置限制，已阻止归档。")
            _validate_benign_config(pid, rel, raw)
            total_bytes += len(raw)
            collected.append((rel, raw, _sha256_bytes(raw)))

    if not collected:
        if allow_empty:
            return None
        if skipped_sensitive:
            raise ZeroWorkflowError("检测到配置文件包含凭据或密钥内容，已跳过；当前没有可安全归档的常规配置。")
        raise ZeroWorkflowError("该独立账号目录中暂无可归档的常规配置文件（仅归档白名单配置，不含凭据与对话记录）。")

    platform_archives = env.archives_dir / pid
    _assert_no_links_within(platform_archives, env.archives_dir, guard)
    platform_archives.mkdir(parents=True, exist_ok=True)

    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    archive_id = f"{ts}_{_safe_seg(reason)}_{secrets.token_hex(4)}"
    archive_dir = _resolve_archive_dir(env, guard, pid, archive_id)
    staging_dir = platform_archives / f".staging-{secrets.token_hex(6)}"
    _assert_no_links_within(staging_dir, env.archives_dir, guard)

    try:
        payload_dir = staging_dir / "payload"
        payload_dir.mkdir(parents=True, exist_ok=False)
        files_manifest = []
        for rel, raw, digest in collected:
            dst = payload_dir / rel
            _assert_no_links_within(dst, staging_dir, guard)
            with dst.open("xb") as fh:
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            staged_raw = _read_strict_regular_file(dst, max_bytes=MAX_FILE_BYTES, label=rel)
            if staged_raw != raw or _sha256_bytes(staged_raw) != digest:
                raise ZeroWorkflowError(f"暂存归档文件 {rel} 校验失败，已阻止归档。")
            files_manifest.append({"rel_path": rel, "size": len(raw), "sha256": digest})
        manifest = {
            "schema_version": 2,
            "archive_id": archive_id,
            "platform": pid,
            "archive_kind": ARCHIVE_KIND,
            "benign_only": True,
            "restorable_to_profile": True,
            "restorable_to_live": False,
            "reason": reason,
            "account_id": row["id"],
            "account_name": row.get("email") or row.get("name") or "独立账号",
            "created_at": utc_now_iso(),
            "file_count": len(files_manifest),
            "failed_count": 0,
            "total_bytes": total_bytes,
            "skipped_sensitive": skipped_sensitive,
            "files": files_manifest,
        }
        _write_json_atomic(staging_dir / "manifest.json", manifest, guard, must_within=env.archives_dir)
        os.replace(staging_dir, archive_dir)
    except Exception:
        if staging_dir.exists():
            rmtree_guarded(staging_dir, guard, must_within=env.archives_dir)
        raise

    return {
        "ref": reference(archive_id),
        "archive_id": archive_id,
        "file_count": len(collected),
        "total_bytes": total_bytes,
        "skipped_sensitive": skipped_sensitive,
        "message": f"已归档 {len(collected)} 个配置文件（不含登录凭据与对话记录）",
    }


def list_archives(env, guard: PathGuard, pid: str) -> list[dict]:
    """List managed profile archives and safely surface legacy archives as read-only/non-restorable."""
    pid = validate_platform_id(pid)
    if not env.archives_dir.exists() or _is_link_or_junction(env.archives_dir):
        return []
    pdir = env.archives_dir / pid
    if not pdir.exists() or _is_link_or_junction(pdir) or not pdir.is_dir():
        return []
    _assert_no_links_within(pdir, env.archives_dir, guard)

    items = []
    for adir in pdir.iterdir():
        if adir.name.startswith(".") or _is_link_or_junction(adir) or not adir.is_dir():
            continue
        manifest_file = adir / "manifest.json"
        if (not manifest_file.is_file() or _is_link_or_junction(manifest_file)
                or manifest_file.resolve().parent != adir.resolve()):
            continue
        try:
            raw = manifest_file.read_bytes()
            if len(raw) > MAX_TOTAL_BYTES:
                continue
            data = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("archive_id") != adir.name or data.get("platform") != pid:
            continue
        is_profile_cfg = data.get("archive_kind") == ARCHIVE_KIND and data.get("benign_only") is True
        file_count = _nonneg_int(data.get("file_count"))
        raw_failed = data.get("failed_count")
        failed_count = 0 if raw_failed is None else _nonneg_int(raw_failed)
        total_bytes = _nonneg_int(data.get("total_bytes"))
        raw_name = data.get("account_name")
        raw_reason = data.get("reason")
        raw_date = data.get("created_at")
        files = []
        if is_profile_cfg and isinstance(data.get("files"), list):
            files = [f["rel_path"] for f in data["files"]
                     if isinstance(f, dict) and isinstance(f.get("rel_path"), str)]
        items.append({
            "ref": reference(adir.name),
            "archive_id": adir.name,
            "name": _name(raw_name if isinstance(raw_name, str) and raw_name else "未命名账号"),
            "account_ref": reference(data["account_id"]) if isinstance(data.get("account_id"), str) and data["account_id"] else "",
            "reason": raw_reason if isinstance(raw_reason, str) else "",
            "date": raw_date if isinstance(raw_date, str) else "",
            "count": file_count or 0,
            "size": total_bytes or 0,
            "files": files,
            "legacy": not is_profile_cfg,
            "restorable": bool(is_profile_cfg and file_count is not None and file_count > 0 and failed_count == 0),
        })
    items.sort(key=lambda r: (r["date"], r["archive_id"]), reverse=True)
    return items


def find_archive_id(env, guard: PathGuard, pid: str, archive_ref: str) -> str:
    if not isinstance(archive_ref, str) or not archive_ref:
        raise ZeroWorkflowError("请选择有效的归档记录。")
    for item in list_archives(env, guard, pid):
        if item["ref"] == archive_ref:
            return item["archive_id"]
    raise ZeroWorkflowError("该归档已变化或不存在，请刷新列表。")


def restore_profile_archive(env, guard: PathGuard, pid: str, archive_id: str, target_row: dict) -> dict:
    """Restore verified benign config files into a standby managed private CLI profile with pre-backup and rollback."""
    slot_dir, cli_dir = _require_private_profile(env, guard, pid, target_row)
    archive_dir = _resolve_archive_dir(env, guard, pid, archive_id)
    manifest_file = archive_dir / "manifest.json"
    if not manifest_file.is_file() or _is_link_or_junction(manifest_file):
        raise ZeroWorkflowError("归档清单缺失或损坏。")
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ZeroWorkflowError("归档清单无法读取。") from exc
    if not isinstance(manifest, dict) or manifest.get("archive_id") != archive_id or manifest.get("platform") != pid:
        raise ZeroWorkflowError("归档标识不匹配。")
    if manifest.get("archive_kind") != ARCHIVE_KIND or manifest.get("benign_only") is not True:
        raise ZeroWorkflowError("旧版归档不可直接恢复到独立 CLI 账号，请仅查阅或删除。")
    if manifest.get("failed_count") or not isinstance(manifest.get("files"), list) or not manifest["files"]:
        raise ZeroWorkflowError("归档为空或不完整，无法恢复。")

    payload_dir = archive_dir / "payload"
    if not payload_dir.is_dir() or _is_link_or_junction(payload_dir):
        raise ZeroWorkflowError("归档内容目录缺失或无效。")
    _check_tree_no_links(payload_dir)

    allowed = set(BENIGN_ALLOWLIST.get(pid, ()))
    expected: dict[str, str] = {}
    for entry in manifest["files"]:
        if not isinstance(entry, dict):
            raise ZeroWorkflowError("归档文件条目损坏。")
        rel = entry.get("rel_path")
        digest = entry.get("sha256")
        if not isinstance(rel, str) or rel not in allowed or not isinstance(digest, str):
            raise ZeroWorkflowError("归档包含非白名单文件，已阻止恢复。")
        expected[rel] = digest
    if len(expected) != manifest.get("file_count"):
        raise ZeroWorkflowError("归档文件数量与清单不一致。")

    verified: list[tuple[str, bytes]] = []
    seen: set[str] = set()
    total = 0
    for child in payload_dir.iterdir():
        if _is_link_or_junction(child) or not child.is_file():
            raise ZeroWorkflowError("归档内容包含非法目录或链接，已阻止恢复。")
        rel = child.name
        if rel not in expected:
            raise ZeroWorkflowError("归档包含清单外文件，已阻止恢复。")
        raw = _read_strict_regular_file(child, max_bytes=MAX_FILE_BYTES, label=rel)
        if total + len(raw) > MAX_TOTAL_BYTES:
            raise ZeroWorkflowError("归档文件体积超出限制，已阻止恢复。")
        if _sha256_bytes(raw) != expected[rel]:
            raise ZeroWorkflowError("归档文件校验失败，内容已被修改。")
        _validate_benign_config(pid, rel, raw)
        total += len(raw)
        seen.add(rel)
        verified.append((rel, raw))
    if seen != set(expected):
        raise ZeroWorkflowError("归档文件缺失，已阻止恢复。")

    pre_backup = create_profile_archive(env, guard, pid, target_row, reason="pre_restore_backup", allow_empty=True)

    cli_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    _assert_no_links_within(cli_dir, env.profiles_dir, guard)

    backups: dict[str, bytes | None] = {}
    for rel, _ in verified:
        dst = cli_dir / rel
        if _is_link_or_junction(dst):
            raise ZeroWorkflowError(f"目标配置文件 {rel} 为符号链接，已阻止覆盖。")
        _assert_no_links_within(dst, env.profiles_dir, guard)
        if dst.exists():
            if not dst.is_file():
                raise ZeroWorkflowError(f"目标配置路径 {rel} 不是普通文件，已阻止恢复。")
            backups[rel] = dst.read_bytes()
        else:
            backups[rel] = None

    applied: list[str] = []
    token = secrets.token_hex(4)
    rollback_errors: list[str] = []
    try:
        for rel, raw in verified:
            dst = cli_dir / rel
            tmp = cli_dir / f".{rel}.{token}.tmp"
            _assert_no_links_within(tmp, env.profiles_dir, guard)
            try:
                with tmp.open("wb") as fh:
                    fh.write(raw)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, dst)
                applied.append(rel)
            except Exception:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        rollback_errors.append(tmp.name)
                raise
    except Exception as exc:
        for rel in reversed(applied):
            dst = cli_dir / rel
            prev = backups.get(rel)
            rb = None
            try:
                if prev is None:
                    dst.unlink(missing_ok=True)
                else:
                    rb = cli_dir / f".{rel}.{token}.rb"
                    rb.write_bytes(prev)
                    os.replace(rb, dst)
            except Exception:
                rollback_errors.append(rel)
                if rb is not None and rb.exists():
                    try:
                        rb.unlink()
                    except OSError:
                        pass
        if rollback_errors:
            failed_list = "、".join(rollback_errors)
            raise ZeroWorkflowError(
                f"恢复配置失败，且回滚目标目录失败（{failed_list}），请检查文件占用或目录权限并核查目录状态。"
            ) from exc
        raise ZeroWorkflowError("恢复配置失败，已回滚目标目录。") from exc

    return {
        "restored_files": [rel for rel, _ in verified],
        "pre_backup_ref": pre_backup["ref"] if pre_backup else "",
        "message": f"已恢复 {len(verified)} 个常规配置文件（未复制或修改登录凭据）",
    }


def delete_archive(env, guard: PathGuard, pid: str, archive_id: str) -> dict:
    """Safely delete a validated non-legacy archive strictly inside env.archives_dir / pid."""
    archive_dir = _resolve_archive_dir(env, guard, pid, archive_id)
    if not archive_dir.exists() and not _is_link_or_junction(archive_dir):
        raise ZeroWorkflowError("该归档已不存在，请刷新列表。")
    if _is_link_or_junction(archive_dir):
        raise ZeroWorkflowError("归档目录为符号链接，已阻止操作。")
    matched = next(
        (item for item in list_archives(env, guard, pid) if item["archive_id"] == archive_dir.name),
        None,
    )
    if matched is None:
        raise ZeroWorkflowError("归档清单缺失或无效，无法验证归档类型，已阻止删除。")
    if matched.get("legacy"):
        raise ZeroWorkflowError("旧版归档仅支持只读查阅，不允许删除。")
    staged = archive_dir.parent / f".deleting-{secrets.token_hex(6)}"
    _assert_no_links_within(staged, env.archives_dir, guard)
    os.replace(archive_dir, staged)
    try:
        rmtree_guarded(staged, guard, must_within=env.archives_dir)
    except Exception as exc:
        rollback_failed = False
        if staged.exists() and not archive_dir.exists():
            try:
                os.replace(staged, archive_dir)
            except OSError:
                rollback_failed = True
        if rollback_failed or staged.exists():
            raise ZeroWorkflowError(
                "无法删除归档目录，且回滚恢复原目录失败，请检查文件占用或目录权限并手动核查归档目录。"
            ) from exc
        raise ZeroWorkflowError("无法删除归档目录，请检查文件占用或目录权限。") from exc
    return {"deleted": True, "message": "归档已删除"}


@contextmanager
def staged_reset_profile(env, guard: PathGuard, pid: str, row: dict):
    """Pre-backup benign configs and stage private CLI dir reset with full rollback on failure."""
    slot_dir, cli_dir = _require_private_profile(env, guard, pid, row)
    pre_backup = create_profile_archive(env, guard, pid, row, reason="pre_reset_backup", allow_empty=True)
    slot_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    staged = None
    if cli_dir.exists():
        _check_tree_no_links(cli_dir)
        staged = slot_dir / f".reset-prev-{secrets.token_hex(4)}"
        _assert_no_links_within(staged, env.profiles_dir, guard)
        os.replace(cli_dir, staged)
    try:
        cli_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
        yield pre_backup
    except Exception as exc:
        rollback_err = None
        try:
            if cli_dir.exists():
                rmtree_guarded(cli_dir, guard, must_within=env.profiles_dir)
            if staged is not None and staged.exists() and not cli_dir.exists():
                os.replace(staged, cli_dir)
        except Exception as rb_exc:
            rollback_err = rb_exc
        rollback_incomplete = (
            rollback_err is not None
            or (staged is not None and staged.exists())
            or (staged is None and cli_dir.exists())
        )
        if rollback_incomplete:
            detail = f"：{exc}" if str(exc) else ""
            raise ZeroWorkflowError(
                f"重置独立账号操作失败{detail}，且回滚恢复原配置目录失败，请检查文件占用或目录权限后手动核查目录状态。"
            ) from exc
        raise
    else:
        if staged is not None and staged.exists():
            try:
                rmtree_guarded(staged, guard, must_within=env.profiles_dir)
            except Exception as exc:
                raise ZeroWorkflowError(
                    "重置操作已提交，但清理旧配置目录失败（旧目录可能正被占用或无权限删除），请关闭占用程序后手动清理残留暂存目录。"
                ) from exc
