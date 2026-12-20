"""Lightweight, atomic whole-environment switcher for Zero Dex accounts.

Reuses the battle-tested platform path definitions and safety primitives from
accounts/providers and accounts/core without exposing Zero Box's heavy manual
archive/shared-asset workflows to the user:
  - Always preserves shared assets (Skills, Plugins, Agents, Rules, CLAUDE.md,
    AGENTS.md, sanitized MCP/settings) automatically and honestly reports status.
  - Checks running processes before touching live files; performs graceful exit
    with re-check first, and requires explicit user confirmation before force kill.
  - Fails closed on missing/corrupt snapshots and protects legacy `cli/` slots.
  - Snapshots the outgoing account atomically before clearing credentials and
    restoring the target account (or entering a clean blank slot for sign-in).
  - Rolls back automatically if restoring the target slot OR committing account
    registry state (`on_commit`) fails mid-way.
"""
from __future__ import annotations

import getpass
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any, Callable

from ..errors import ZeroWorkflowError
from ..quota_parser import clear_quota_cache
from .core.os_adapter import (
    CredentialInspector,
    CredentialProbeError,
    ProcessGuard,
    ProcessProbeError,
)
from .core.paths import EnvironmentPaths, PathGuard
from .providers.registry import ProviderRegistry


def _provider(env: EnvironmentPaths, guard: PathGuard, pid: str):
    registry = ProviderRegistry(env, guard)
    if not registry.has(pid):
        raise ZeroWorkflowError(f"不支持的平台：{pid}")
    return registry.get(pid)


def _process_guard(env: EnvironmentPaths) -> ProcessGuard:
    return ProcessGuard(platform_name=env.os_name)


def inspect_running_processes(env: EnvironmentPaths, guard: PathGuard, pid: str) -> list[dict[str, Any]]:
    provider = _provider(env, guard, pid)
    try:
        return _process_guard(env).list_matching_processes(
            provider.process_names, provider.cli_cmdline_patterns
        )
    except ProcessProbeError as exc:
        raise ZeroWorkflowError(f"无法确认 {provider.short_name} 是否已退出，已安全中止操作。") from exc


def close_running_processes(
    env: EnvironmentPaths,
    guard: PathGuard,
    pid: str,
    *,
    force: bool = False,
    wait_timeout: float = 5.0,
    poll_interval: float = 0.25,
) -> dict[str, Any]:
    """Attempt graceful or forced process exit, then poll until processes are gone."""
    pg = _process_guard(env)
    running = inspect_running_processes(env, guard, pid)
    if not running:
        return {"ok": True, "closed": [], "remaining": []}
    pg.terminate_processes([p["pid"] for p in running], force=force)
    deadline = time.monotonic() + max(0.0, wait_timeout)
    remaining = inspect_running_processes(env, guard, pid)
    while remaining and time.monotonic() < deadline:
        sleep_for = min(poll_interval, max(0.0, deadline - time.monotonic()))
        if sleep_for > 0:
            time.sleep(sleep_for)
        remaining = inspect_running_processes(env, guard, pid)
    return {"ok": not remaining, "closed": running, "remaining": remaining}


_MACOS_CLAUDE_KEYCHAIN_SERVICE = "Claude Code-credentials"


def _save_macos_claude_keychain(env: EnvironmentPaths, guard: PathGuard, sdir: Path) -> bool:
    """Snapshot macOS Claude Code Keychain OAuth payload into the slot with 0600 permissions."""
    if env.os_name != "darwin" or not shutil.which("security"):
        return False
    try:
        proc = subprocess.run(
            ["security", "find-generic-password", "-s", _MACOS_CLAUDE_KEYCHAIN_SERVICE, "-w"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        payload = (proc.stdout or "").strip()
        if proc.returncode != 0 or not payload:
            return False
        dst = sdir / "macos_keychain.json"
        guard.assert_writable(dst, must_within=env.profiles_dir)
        sdir.mkdir(parents=True, exist_ok=True)
        tmp = sdir / ".macos_keychain.tmp"
        guard.assert_writable(tmp, must_within=env.profiles_dir)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, payload.encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp, dst)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _restore_macos_claude_keychain(env: EnvironmentPaths, guard: PathGuard, sdir: Path) -> bool:
    """Restore previously snapshotted macOS Claude Code Keychain OAuth payload."""
    if env.os_name != "darwin" or not shutil.which("security"):
        return False
    src = sdir / "macos_keychain.json"
    if not src.is_file() or src.is_symlink():
        return False
    try:
        guard.assert_writable(src, must_within=env.profiles_dir)
        payload = src.read_text(encoding="utf-8", errors="replace").strip()
        if not payload:
            return False
        account = getpass.getuser() or "claude"
        proc = subprocess.run(
            ["security", "add-generic-password", "-U", "-a", account, "-s", _MACOS_CLAUDE_KEYCHAIN_SERVICE, "-w", payload],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _clear_system_credentials(env: EnvironmentPaths, provider) -> list[str]:
    warnings: list[str] = []
    inspector = CredentialInspector(platform_name=env.os_name)
    caps = inspector.get_capabilities()
    if not caps.get("supported"):
        return warnings
    try:
        matched = inspector.list_matching_targets(provider.credential_keywords)
    except CredentialProbeError:
        warnings.append("系统凭据检查未完成，如客户端仍显示旧账号请在应用内退出后重新登录。")
        return warnings
    if not matched:
        return warnings
    res = inspector.clear_targets(matched, provider.credential_keywords)
    if not res.get("ok"):
        warnings.append("部分系统凭据未能自动清除，如客户端仍显示旧账号请在应用内退出。")
    return warnings


def slot_dir(env: EnvironmentPaths, guard: PathGuard, pid: str, account_id: str) -> Path:
    cleaned = str(account_id or "").strip()
    if not cleaned or cleaned in (".", "..") or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ZeroWorkflowError("无效的账号槽位标识。")
    target = env.profiles_dir / pid / cleaned
    guard.assert_writable(target, must_within=env.profiles_dir)
    return target


def slot_has_snapshot(env: EnvironmentPaths, guard: PathGuard, pid: str, account_id: str) -> bool:
    try:
        sdir = slot_dir(env, guard, pid, account_id)
        return (sdir / "slot_meta.json").is_file()
    except (OSError, ZeroWorkflowError):
        return False


def _format_processes(processes: list[dict[str, Any]], fallback_name: str) -> list[dict[str, Any]]:
    return [
        {"pid": p.get("pid"), "name": p.get("name") or fallback_name}
        for p in processes
    ]


def _config_digest(path: Path) -> str | None:
    if path.is_symlink() or not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def switch_live_environment(
    env: EnvironmentPaths,
    guard: PathGuard,
    pid: str,
    *,
    current_id: str | None,
    target_id: str,
    target_expected_snapshot: bool = False,
    target_inherited: dict[str, str] | None = None,
    target_auth_state: str = "",
    auto_close: bool = False,
    force_close: bool = False,
    clear_credentials: bool = True,
    on_commit: Callable[[dict[str, Any]], Any] | None = None,
    close_wait_timeout: float = 5.0,
) -> dict[str, Any]:
    """Atomically swap the machine's live environment for `pid` from `current_id` to `target_id`.

    Returns:
      - `{"needs_close": True, "needs_force_close": False, "switched": False, "processes": [...]}`
        if client processes are running and `auto_close` is False.
      - `{"needs_close": True, "needs_force_close": True, "switched": False, "processes": [...]}`
        if graceful exit timed out with remaining processes and `force_close` is False.
      - Otherwise `{"needs_close": False, "needs_force_close": False, "switched": True,
        "is_fresh_blank_slot": bool, "saved_current": bool, "shared_preserved": bool,
        "warnings": [...], "committed": <on_commit result>}`.
    """
    provider = _provider(env, guard, pid)
    running = inspect_running_processes(env, guard, pid)
    if running:
        if not auto_close:
            return {
                "needs_close": True,
                "needs_force_close": False,
                "switched": False,
                "processes": _format_processes(running, provider.short_name),
                "platform_name": provider.short_name,
            }
        if not force_close:
            graceful = close_running_processes(
                env, guard, pid, force=False, wait_timeout=close_wait_timeout
            )
            if not graceful["ok"]:
                return {
                    "needs_close": True,
                    "needs_force_close": True,
                    "switched": False,
                    "processes": _format_processes(graceful["remaining"], provider.short_name),
                    "platform_name": provider.short_name,
                }
        else:
            forced = close_running_processes(
                env, guard, pid, force=True, wait_timeout=close_wait_timeout
            )
            if not forced["ok"]:
                raise ZeroWorkflowError(f"部分 {provider.short_name} 进程无法自动关闭，请先手动退出客户端后重试。")

    # Fail-closed validation of target and outgoing slots BEFORE touching live files.
    target_slot = slot_dir(env, guard, pid, target_id)
    if (target_slot / "cli").exists() or (target_slot / "cli").is_symlink():
        raise ZeroWorkflowError("目标账号包含旧版独立 CLI 目录（cli/），不支持整机环境切换。")

    meta_file = target_slot / "slot_meta.json"
    items_dir = target_slot / "items"
    keychain_file = target_slot / "macos_keychain.json"
    target_has_meta = meta_file.is_file() and not meta_file.is_symlink()
    target_has_artifacts = target_slot.exists() and any(target_slot.iterdir())

    if target_expected_snapshot and not target_has_meta:
        raise ZeroWorkflowError("目标账号的本地环境快照清单缺失或已损坏，已保留当前环境。")
    if not target_has_meta and target_has_artifacts:
        raise ZeroWorkflowError("目标账号目录存在残缺快照文件（缺少清单），为防数据丢失已保留当前环境。")

    # Older registries sometimes marked an empty manifest as populated. Validate
    # its entries against the payload before deciding whether login is needed.
    restore_plan = []
    has_keychain = pid == "claude" and env.os_name == "darwin" and keychain_file.is_file() and not keychain_file.is_symlink()
    if target_has_meta:
        try:
            restore_plan = provider.prepare_slot(target_slot, items_dir.exists())
            if not restore_plan and not has_keychain and any(p != meta_file for p in target_slot.iterdir()):
                raise ValueError("空快照中存在未登记的文件。")
        except Exception as exc:
            raise ZeroWorkflowError(f"目标账号的本地环境快照损坏或不完整，已保留当前环境：{exc}") from exc
    target_has_snap = bool(restore_plan) or has_keychain

    current_slot: Path | None = None
    if current_id and current_id != target_id:
        current_slot = slot_dir(env, guard, pid, current_id)
        if (current_slot / "cli").exists() or (current_slot / "cli").is_symlink():
            raise ZeroWorkflowError("当前账号包含旧版独立 CLI 目录（cli/），禁止用整机快照覆盖。")

    shared_dir = env.shared_dir / pid
    guard.assert_writable(shared_dir, must_within=env.data_root)
    warnings: list[str] = []

    # 1. Silently extract shared assets (Skills / Plugins / Agents / Rules / sanitized MCP)
    #    so switching or entering a blank slot preserves tools without leaking secrets.
    shared_extracted_ok = True
    try:
        provider.extract_shared_assets(shared_dir)
    except Exception:
        shared_extracted_ok = False
        warnings.append("部分共享配置未能提前同步，原有共享目录将保持原地不变。")

    # 2. Snapshot current live environment into outgoing account's slot and verify rollback plan.
    saved_current = False
    rollback_plan = None
    if current_slot is not None:
        try:
            captured = provider.save_isolated_slot(current_slot)
            saved_keychain = _save_macos_claude_keychain(env, guard, current_slot) if pid == "claude" else False
            saved_current = bool(captured) or saved_keychain
            rollback_plan = provider.prepare_slot(current_slot, (current_slot / "items").exists())
        except Exception as exc:
            raise ZeroWorkflowError(f"保存当前账号环境失败，未执行切换：{exc}") from exc

    # 3. Clean live identity files + optional OS credentials, restore target slot,
    #    re-apply shared assets, and commit registry state atomically.
    shared_applied_ok = True
    try:
        provider.wipe_isolated_state()
        if clear_credentials:
            warnings.extend(_clear_system_credentials(env, provider))
        if target_has_snap:
            provider.restore_isolated_slot(target_slot, plan=restore_plan)
        restored_keychain = pid == "claude" and _restore_macos_claude_keychain(env, guard, target_slot)
        # A settings-only snapshot is still restorable, but must not skip sign-in.
        has_login = restored_keychain or provider.has_login_material()
        needs_login = not has_login and not (target_has_snap and target_auth_state == "in")
        inherited = {}
        try:
            # Only a previously seeded, byte-identical file may be replaced.
            # Missing provenance (including 2.6.1 profiles) preserves the user's copy.
            configs = provider.inherited_configs() if needs_login else {}
            previous = target_inherited if isinstance(target_inherited, dict) else {}
            refresh = {p for key, p in configs.items() if shared_extracted_ok
                       and previous.get(key) and _config_digest(p) == previous[key]}
            missing = {p for p in configs.values() if not p.exists() and not p.is_symlink()}
            written = provider.apply_shared_assets(shared_dir, refresh=refresh)
            for key, path in configs.items():
                if path in refresh or (path in missing and str(path) in written):
                    digest = _config_digest(path)
                    if digest:
                        inherited[key] = digest
        except Exception:
            shared_applied_ok = False
            warnings.append("部分共享配置恢复受限，请检查 Skills 与 MCP 目录。")

        result: dict[str, Any] = {
            "needs_close": False,
            "needs_force_close": False,
            "switched": True,
            "is_fresh_blank_slot": needs_login,
            "restored_snapshot": target_has_snap,
            "inherited_configs": inherited,
            "saved_current": saved_current,
            "shared_preserved": shared_extracted_ok and shared_applied_ok,
            "warnings": warnings,
        }
        if on_commit is not None:
            result["committed"] = on_commit(result)
    except Exception as exc:
        # Automatic rollback to outgoing account so a failure in restore OR state commit
        # never leaves the machine stripped of the outgoing account's login files.
        rollback_errors: list[str] = []
        if current_slot is not None and (current_slot / "slot_meta.json").is_file():
            try:
                provider.wipe_isolated_state()
            except Exception as rb_exc:
                rollback_errors.append(f"清理现场失败：{rb_exc}")
            try:
                provider.restore_isolated_slot(current_slot, plan=rollback_plan)
            except Exception as rb_exc:
                rollback_errors.append(f"恢复原账号快照失败：{rb_exc}")
            if pid == "claude":
                try:
                    _restore_macos_claude_keychain(env, guard, current_slot)
                except Exception as rb_exc:
                    rollback_errors.append(f"恢复 macOS 凭据失败：{rb_exc}")
            try:
                provider.apply_shared_assets(shared_dir)
            except Exception as rb_exc:
                rollback_errors.append(f"恢复共享配置失败：{rb_exc}")
        clear_quota_cache(pid)
        if rollback_errors:
            raise ZeroWorkflowError(
                f"切换环境失败（{exc}），且自动回滚未完全成功（{'；'.join(rollback_errors)}），原账号快照保存在 {current_slot}。"
            ) from exc
        raise ZeroWorkflowError(f"切换环境时发生异常，已自动回滚到原账号：{exc}") from exc

    clear_quota_cache(pid)
    return result


def inspect_live_identity(env: EnvironmentPaths, guard: PathGuard, pid: str) -> dict[str, Any]:
    """Passive, read-only inspection of live environment state."""
    provider = _provider(env, guard, pid)
    info = provider.inspect_live_state()
    return {
        "detected": bool(info.get("detected")),
        "has_identity": bool(info.get("has_identity")),
        "identity_hint": str(info.get("identity_hint") or ""),
    }
