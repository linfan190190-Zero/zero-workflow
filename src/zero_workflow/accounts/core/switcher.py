"""账号与环境管理（严格单向依赖 + 操作互斥锁 + Fail-Closed 安全校验）。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from .archive import (
    ARCHIVE_KIND_LIVE,
    ArchiveIncompleteError,
    ArchiveManager,
)
from .audit import AuditLogger
from .network import NetworkGuard
from .os_adapter import (
    CredentialInspector,
    CredentialProbeError,
    ProcessGuard,
    ProcessProbeError,
    SystemProxyAdapter,
)
from .paths import EnvironmentPaths, PathGuard
from .provider_contract import ProviderContract, ProviderRegistryContract
from .store import AppStore


class OperationBlockedError(RuntimeError):
    """安全围栏（IP 撞车、进程探测失败/未关闭、归档不完整、账号锁定等）主动拦截操作时抛出。"""

    def __init__(self, message: str, *, code: str = "BLOCKED", details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


class SwitcherService:
    """唯一对外业务门面：Web 层与测试仅调用本类，绝不绕过直连底层存储或文件系统。"""

    def __init__(
        self,
        env: EnvironmentPaths,
        *,
        path_guard: PathGuard,
        registry: ProviderRegistryContract,
        network: Optional[NetworkGuard] = None,
        process_guard: Optional[ProcessGuard] = None,
        credentials: Optional[CredentialInspector] = None,
        proxy_adapter: Optional[SystemProxyAdapter] = None,
    ) -> None:
        self.env = env
        self.path_guard = path_guard
        self.registry = registry
        self.env.data_root.mkdir(parents=True, exist_ok=True)

        self._op_lock = threading.RLock()
        self.audit = AuditLogger(env.audit_log_file)
        self.proxy_adapter = proxy_adapter or SystemProxyAdapter(platform_name=env.os_name)
        self.network = network or NetworkGuard(proxy_adapter=self.proxy_adapter)
        self.store = AppStore(
            env.state_file,
            env.profiles_dir,
            self.path_guard,
            default_proxy_detector=self.network.detect_default_proxy,
        )
        self.archives = ArchiveManager(env.archives_dir, self.path_guard)
        self.process_guard = process_guard or ProcessGuard(
            self_entrypoint=env.app_root / "cli" / "open_panel.py",
            platform_name=env.os_name,
        )
        self.credentials = credentials or CredentialInspector(platform_name=env.os_name)

    def _resolve_platform(self, platform: Optional[str]) -> str:
        if platform:
            if not self.registry.has(platform):
                raise ValueError(f"未注册的平台适配器：{platform}")
            return platform
        return self.registry.default_platform_id()

    def _shared_dir(self, platform: str) -> Path:
        pid = self._resolve_platform(platform)
        return self.env.shared_dir / pid

    def _collect_extra_protected(self) -> List[Dict[str, str]]:
        extras: List[Dict[str, str]] = []
        for meta in self.registry.list_platforms():
            prov = self.registry.get(meta["platform_id"])
            extras.extend(prov.protected_ecosystem_entries())
        return extras

    def _ensure_processes_stopped(self, provider: ProviderContract, *, auto_close: bool, action_label: str) -> None:
        """Fail-Closed 进程卫士检查：探测异常立即拦截，存在残留进程按策略关闭或拦截。"""
        try:
            running = self.process_guard.list_matching_processes(
                provider.process_names, provider.cli_cmdline_patterns
            )
        except ProcessProbeError as exc:
            raise OperationBlockedError(
                f"进程卫士探测失败（无法确认 {provider.short_name} 是否已退出），为防数据损坏已安全中止：{exc}",
                code="PROCESS_PROBE_FAILED",
                details={"error": str(exc)},
            ) from exc

        if not running:
            return
        if not auto_close:
            raise OperationBlockedError(
                f"检测到 {len(running)} 个运行中的 {provider.short_name} 进程，{action_label}前请先关闭或勾选自动关闭。",
                code="PROCESSES_RUNNING",
                details={"running_processes": running},
            )
        close_res = self.process_guard.terminate_processes([p["pid"] for p in running], force=True)
        if not close_res["ok"]:
            raise OperationBlockedError(
                f"部分 {provider.short_name} 进程无法自动关闭，请先手动完全退出后重试。",
                code="PROCESS_CLOSE_FAILED",
                details=close_res,
            )

    def _clear_credentials_checked(self, provider: ProviderContract, *, enabled: bool) -> Dict[str, Any]:
        """诚实清理系统凭据：永不静默丢弃失败项，也不在不支持的 OS 上伪报成功。"""
        caps = self.credentials.get_capabilities()
        if not enabled:
            return {"ok": True, "supported": caps["supported"], "deleted": [], "failed": [], "warning": ""}
        if not caps["supported"]:
            return {
                "ok": False,
                "supported": False,
                "deleted": [],
                "failed": [],
                "warning": caps["note"],
            }
        try:
            matched = self.credentials.list_matching_targets(provider.credential_keywords)
        except CredentialProbeError as exc:
            return {
                "ok": False,
                "supported": True,
                "deleted": [],
                "failed": [{"target": "*", "error": str(exc)}],
                "warning": f"系统凭据探测失败：{exc}",
            }
        if not matched:
            return {"ok": True, "supported": True, "deleted": [], "failed": [], "warning": ""}
        res = self.credentials.clear_targets(matched, provider.credential_keywords)
        warning = ""
        if not res.get("ok"):
            warning = f"部分系统凭据未能自动删除（{len(res.get('failed', []))} 项），请在系统凭据管理器中手动复核。"
        return {
            "ok": bool(res.get("ok")),
            "supported": True,
            "deleted": res.get("deleted", []),
            "failed": res.get("failed", []),
            "warning": warning,
        }

    def _create_archive_guarded(
        self,
        *,
        platform: str,
        reason: str,
        account_id: Optional[str],
        account_name: str,
        sources: List[Any],
        archive_kind: str = ARCHIVE_KIND_LIVE,
        extra_metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        try:
            return self.archives.create_archive(
                platform=platform,
                reason=reason,
                account_id=account_id,
                account_name=account_name,
                sources=sources,
                archive_kind=archive_kind,
                strict=True,
                extra_metadata=extra_metadata,
            )
        except ArchiveIncompleteError as exc:
            raise OperationBlockedError(
                str(exc),
                code="ARCHIVE_INCOMPLETE",
                details={"failed_files": exc.failed_files},
            ) from exc

    def create_account(
        self,
        *,
        platform: Optional[str],
        name: str,
        status: str = "standby",
        proxy_url: Optional[str] = None,
        expected_ip: str = "",
        node_label: str = "",
        notes: str = "",
    ) -> Dict[str, Any]:
        pid = self._resolve_platform(platform)
        with self._op_lock:
            acct = self.store.create_account(
                pid,
                name,
                status=status,
                proxy_url=proxy_url,
                expected_ip=expected_ip,
                node_label=node_label,
                notes=notes,
            )
            self.audit.record(
                "create_account",
                "ok",
                platform=pid,
                account_id=acct["id"],
                account_name=acct["name"],
                message=f"新建账号槽位「{acct['name']}」",
            )
            return acct

    def update_account(self, *, platform: Optional[str], account_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        pid = self._resolve_platform(platform)
        with self._op_lock:
            acct = self.store.update_account_user_fields(pid, account_id, updates)
            self.audit.record(
                "update_account",
                "ok",
                platform=pid,
                account_id=acct["id"],
                account_name=acct["name"],
                message=f"更新账号「{acct['name']}」",
            )
            return acct

    def _resolve_ip_probe_config(
        self,
        platform: Optional[str],
        settings: Dict[str, Any],
        *,
        has_account_proxy: bool = False,
    ) -> Dict[str, Any]:
        pid = self._resolve_platform(platform)
        provider = self.registry.get(pid)
        custom_map = settings.get("platform_ip_endpoints") or {}
        custom_urls = [u for u in (custom_map.get(pid) or []) if str(u).strip()]
        if custom_urls:
            return {
                "platform": pid,
                "endpoints": list(custom_urls),
                "probe_precision": "custom",
                "connectivity_url": provider.connectivity_probe_url,
            }
        if provider.ip_probe_endpoints:
            precision = provider.ip_probe_precision
            if has_account_proxy and precision == "generic_proxy":
                precision = "dedicated_proxy"
            return {
                "platform": pid,
                "endpoints": list(provider.ip_probe_endpoints),
                "probe_precision": precision,
                "connectivity_url": provider.connectivity_probe_url,
            }
        return {
            "platform": pid,
            "endpoints": list(settings.get("ip_check_endpoints") or []),
            "probe_precision": "dedicated_proxy" if has_account_proxy else "generic_proxy",
            "connectivity_url": provider.connectivity_probe_url,
        }

    def sync_shared_assets(self, platform: Optional[str], direction: str = "extract") -> Dict[str, Any]:
        pid = self._resolve_platform(platform)
        provider = self.registry.get(pid)
        shared_dir = self._shared_dir(pid)
        with self._op_lock:
            if direction == "extract":
                res = provider.extract_shared_assets(shared_dir)
                self.audit.record(
                    "sync_shared_extract",
                    "ok",
                    platform=pid,
                    message=f"已同步共享资产：{', '.join(res['extracted']) or '无变更'}",
                    details=res,
                )
                return res
            if direction == "apply":
                self._ensure_processes_stopped(provider, auto_close=False, action_label="应用共享工具")
                touched = provider.apply_shared_assets(shared_dir)
                self.audit.record(
                    "sync_shared_apply",
                    "ok",
                    platform=pid,
                    touched_paths=touched,
                    message=f"已回注共享资产（{len(touched)} 项）",
                )
                return {"applied": touched}
            raise ValueError("direction 必须为 extract 或 apply")

    def create_manual_archive(self, platform: Optional[str], note: str = "手动备份") -> Dict[str, Any]:
        pid = self._resolve_platform(platform)
        provider = self.registry.get(pid)
        with self._op_lock:
            pstate = self.store.get_platform_state(pid)
            active_id = pstate.get("active_account_id")
            active_name = "当前本机环境"
            if active_id:
                try:
                    active_name = self.store.get_account(pid, active_id)["name"]
                except KeyError:
                    pass
            manifest = self._create_archive_guarded(
                platform=pid,
                reason="manual_backup",
                account_id=active_id,
                account_name=active_name,
                sources=provider.collect_archive_sources(),
                archive_kind=ARCHIVE_KIND_LIVE,
                extra_metadata={"note": note},
            )
            self.audit.record(
                "manual_archive",
                "ok",
                platform=pid,
                account_id=active_id,
                account_name=active_name,
                message=f"手动归档完成：{manifest['archive_id']}（{manifest['file_count']} 文件）",
            )
            return {k: v for k, v in manifest.items() if k != "files"}

    def switch_account(
        self,
        *,
        platform: Optional[str],
        target_account_id: str,
        auto_close_processes: bool = False,
        bind_ip_if_unbound: bool = False,
        override_ip_fence: bool = False,
        sync_user_proxy_env: bool = False,
        clear_system_credentials: bool = True,
    ) -> Dict[str, Any]:
        pid = self._resolve_platform(platform)
        provider = self.registry.get(pid)
        with self._op_lock:
            pstate = self.store.get_platform_state(pid)
            settings = self.store.get_settings()
            target = self.store.get_account(pid, target_account_id)

            if target["status"] in ("locked", "disabled"):
                raise OperationBlockedError(
                    f"账号「{target['name']}」已锁定，禁止切换激活以防关联牵连。",
                    code="ACCOUNT_LOCKED",
                    details={"account_id": target_account_id, "status": target["status"]},
                )

            # Reject a running client before the network check, then recheck after it.
            self._ensure_processes_stopped(provider, auto_close=auto_close_processes, action_label="切换账号")
            mode = str(settings.get("network_mode") or "auto").strip().lower()
            using_account_proxy = bool((target.get("proxy_url") or "").strip()) and mode != "system"
            probe = self._resolve_ip_probe_config(pid, settings, has_account_proxy=using_account_proxy)
            fence = self.network.evaluate_ip_fence(
                target_account=target,
                all_accounts=pstate["accounts"],
                settings=settings,
                endpoints=probe["endpoints"],
                probe_precision=probe["probe_precision"],
                connectivity_url=probe["connectivity_url"],
                platform=pid,
            )
            if not fence["allowed"] and not override_ip_fence:
                self.audit.record(
                    "switch_blocked_ip",
                    "blocked",
                    platform=pid,
                    account_id=target["id"],
                    account_name=target["name"],
                    ip_checked=fence.get("ip") or None,
                    message=fence["reason"],
                    details=fence,
                )
                raise OperationBlockedError(fence["reason"], code="IP_FENCE_BLOCKED", details=fence)

            self._ensure_processes_stopped(provider, auto_close=auto_close_processes, action_label="切换账号")

            current_active_id = pstate.get("active_account_id")
            current_active_name = "未登记环境"
            if current_active_id:
                try:
                    current_active_name = self.store.get_account(pid, current_active_id)["name"]
                except KeyError:
                    current_active_id = None

            target_slot = self.store.get_slot_dir(pid, target_account_id)
            try:
                plan = provider.prepare_slot(target_slot, bool(target.get("has_snapshot")))
            except (ValueError, OSError, TypeError, KeyError, RuntimeError, AttributeError) as exc:
                raise OperationBlockedError("目标快照不完整。", code="INVALID_SNAPSHOT") from exc
            live_before = provider.inspect_live_state()
            backup_manifest = self._create_archive_guarded(
                platform=pid,
                reason="pre_switch_backup",
                account_id=current_active_id or "pre-switch",
                account_name=current_active_name,
                sources=provider.collect_archive_sources(),
                archive_kind=ARCHIVE_KIND_LIVE,
                extra_metadata={"switching_to": target["name"], "verified_ip": fence.get("ip", "")},
            )

            shared_dir = self._shared_dir(pid)
            provider.extract_shared_assets(shared_dir)

            saved_prev_paths: List[str] = []
            if current_active_id and current_active_id != target_account_id:
                prev_slot = self.store.get_slot_dir(pid, current_active_id)
                saved_prev_paths = provider.save_isolated_slot(prev_slot)
                self.store.update_account_runtime(pid, current_active_id, {"has_snapshot": bool(saved_prev_paths)})
            elif current_active_id == target_account_id and (
                live_before.get("has_identity") or live_before.get("isolated_file_count", 0) > 0
            ):
                same_slot = self.store.get_slot_dir(pid, target_account_id)
                saved_prev_paths = provider.save_isolated_slot(same_slot)
                self.store.update_account_runtime(pid, target_account_id, {"has_snapshot": bool(saved_prev_paths)})

            wiped_paths = provider.wipe_isolated_state()
            cred_res = self._clear_credentials_checked(provider, enabled=clear_system_credentials)
            restored_paths = provider.restore_isolated_slot(target_slot, plan=plan)
            applied_shared = provider.apply_shared_assets(shared_dir)

            env_sync_res = None
            if sync_user_proxy_env:
                proxy_to_sync = (target.get("proxy_url") or settings.get("default_proxy_url") or "").strip()
                if proxy_to_sync:
                    env_sync_res = self.network.sync_user_proxy_env(proxy_to_sync)

            self.store.set_active_account(pid, target_account_id)
            if not pstate.get("initialized"):
                self.store.mark_platform_initialized(pid, active_account_id=target_account_id)

            checked_ip = fence.get("ip", "")
            runtime_updates: Dict[str, Any] = {}
            if checked_ip:
                runtime_updates["last_verified_ip"] = checked_ip
                if bind_ip_if_unbound and not (target.get("expected_ip") or "").strip():
                    runtime_updates["expected_ip"] = checked_ip
            if runtime_updates:
                self.store.update_account_runtime(pid, target_account_id, runtime_updates)

            warnings = [cred_res["warning"]] if cred_res.get("warning") else []
            self.audit.record(
                "switch_account",
                "ok" if not warnings else "partial_warning",
                platform=pid,
                account_id=target["id"],
                account_name=target["name"],
                ip_checked=checked_ip or None,
                touched_paths=sorted(set(saved_prev_paths + wiped_paths + restored_paths + applied_shared)),
                message=f"已从「{current_active_name}」切换至「{target['name']}」",
                details={
                    "pre_switch_archive_id": backup_manifest["archive_id"],
                    "ip_fence_verdict": fence["verdict"],
                    "is_fresh_blank_slot": len(restored_paths) == 0,
                    "credential_result": cred_res,
                    "warnings": warnings,
                },
            )
            return {
                "ok": True,
                "active_account": self.store.get_account(pid, target_account_id),
                "is_fresh_blank_slot": len(restored_paths) == 0,
                "pre_switch_archive": {k: v for k, v in backup_manifest.items() if k != "files"},
                "ip_fence": fence,
                "applied_shared_count": len(applied_shared),
                "credentials_cleared": cred_res.get("deleted", []),
                "warnings": warnings,
                "env_synced": env_sync_res,
            }

    def restore_archive(
        self,
        *,
        platform: Optional[str],
        archive_id: str,
        auto_close_processes: bool = False,
    ) -> Dict[str, Any]:
        pid = self._resolve_platform(platform)
        provider = self.registry.get(pid)
        with self._op_lock:
            manifest = self.archives.get_archive(pid, archive_id)
            if manifest.get("archive_kind") != ARCHIVE_KIND_LIVE or not manifest.get("restorable_to_live", True):
                raise OperationBlockedError(
                    "该归档属于「已删除槽位备份」，不能直接覆盖当前实时环境（可在归档目录中只读查阅或恢复文件）。",
                    code="ARCHIVE_NOT_LIVE_RESTORABLE",
                    details={"archive_id": archive_id, "archive_kind": manifest.get("archive_kind")},
                )

            self.archives.verify_payload(manifest)
            self._ensure_processes_stopped(provider, auto_close=auto_close_processes, action_label="回滚归档")

            archive_dir = Path(manifest["archive_dir"])
            safety_backup = self._create_archive_guarded(
                platform=pid,
                reason="pre_restore_backup",
                account_id=self.store.get_platform_state(pid).get("active_account_id"),
                account_name="回滚前保护备份",
                sources=provider.collect_archive_sources(),
                archive_kind=ARCHIVE_KIND_LIVE,
                extra_metadata={"restoring_archive_id": archive_id},
            )

            restored_paths = provider.restore_from_archive(archive_dir, manifest)
            restored_acct_id = manifest.get("account_id")
            active_to_set = None
            if restored_acct_id:
                try:
                    acct = self.store.get_account(pid, restored_acct_id)
                    if acct["status"] not in ("locked", "disabled"):
                        active_to_set = restored_acct_id
                except KeyError:
                    pass
            self.store.set_active_account(pid, active_to_set)

            self.audit.record(
                "restore_archive",
                "ok",
                platform=pid,
                account_id=restored_acct_id,
                account_name=manifest.get("account_name"),
                touched_paths=restored_paths,
                message=f"已回滚至归档 {archive_id}（保护备份：{safety_backup['archive_id']}）",
            )
            return {
                "ok": True,
                "restored_archive_id": archive_id,
                "safety_backup_id": safety_backup["archive_id"],
                "restored_paths": restored_paths,
            }
