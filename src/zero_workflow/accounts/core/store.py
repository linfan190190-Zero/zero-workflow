"""线程安全、原子落盘的多平台状态仓库（显式字段白名单防篡改，强制校验 PathGuard 与平台标识）。"""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .audit import utc_now_iso
from .network import DEFAULT_IP_ENDPOINTS, validate_http_url
from .paths import PathGuard, validate_platform_id

VALID_STATUSES = {"active", "standby", "cooldown", "locked", "disabled"}
VALID_NETWORK_MODES = {"auto", "proxy", "system", "off"}
USER_EDITABLE_ACCOUNT_FIELDS = {"name", "status", "proxy_url", "expected_ip", "node_label", "notes"}


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", text.strip()).strip("-").lower()
    suffix = uuid.uuid4().hex[:6]
    return f"{cleaned[:24]}-{suffix}" if cleaned else f"slot-{suffix}"


def _empty_platform_state() -> Dict[str, Any]:
    return {
        "initialized": False,
        "initialized_at": None,
        "active_account_id": None,
        "accounts": [],
    }


def _default_settings_template(initial_proxy: str = "") -> Dict[str, Any]:
    return {
        "network_mode": "auto",
        "default_proxy_url": initial_proxy,
        "ip_fence_enabled": True,
        "strict_block_unknown_ip": False,
        "ip_check_endpoints": list(DEFAULT_IP_ENDPOINTS),
        "platform_ip_endpoints": {},
        "banned_ips": [],
        "theme": "dark",
    }


class AppStore:
    """线程安全、原子落盘的状态仓库；所有路径写入受 PathGuard 边界约束。"""

    def __init__(
        self,
        state_file: Path,
        profiles_dir: Path,
        path_guard: PathGuard,
        *,
        default_proxy_detector: Optional[Callable[[], str]] = None,
    ) -> None:
        self.state_file = state_file
        self.profiles_dir = profiles_dir
        self.path_guard = path_guard
        self._proxy_detector = default_proxy_detector
        self._lock = threading.RLock()
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        with self._lock:
            if not self.state_file.exists():
                initial_proxy = self._proxy_detector() if self._proxy_detector else ""
                state = {
                    "schema_version": 2,
                    "updated_at": utc_now_iso(),
                    "settings": _default_settings_template(initial_proxy),
                    "platforms": {},
                }
                self._write_atomic(state)

    def _load(self) -> Dict[str, Any]:
        with self._lock:
            if not self.state_file.exists():
                self._ensure_initialized()
            raw = self.state_file.read_text(encoding="utf-8")
            state = json.loads(raw)
            if not isinstance(state, dict):
                raise RuntimeError("state.json 结构损坏：顶层必须为对象")
            settings = state.setdefault("settings", {})
            for key, val in _default_settings_template().items():
                settings.setdefault(key, deepcopy(val))
            platforms = state.setdefault("platforms", {})
            for pdata in platforms.values():
                if isinstance(pdata, dict):
                    for acct in pdata.get("accounts", []):
                        if isinstance(acct, dict):
                            acct.setdefault("node_label", "")
            return state

    def _write_atomic(self, state: Dict[str, Any]) -> None:
        self.path_guard.assert_writable(self.state_file)
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        state["updated_at"] = utc_now_iso()
        tmp_path = self.state_file.with_suffix(".json.tmp")
        self.path_guard.assert_writable(tmp_path)
        payload = json.dumps(state, ensure_ascii=False, indent=2)
        with tmp_path.open("w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, self.state_file)

    def _ensure_platform(self, state: Dict[str, Any], platform: str) -> Dict[str, Any]:
        pid = validate_platform_id(platform)
        if pid not in state["platforms"]:
            state["platforms"][pid] = _empty_platform_state()
        return state["platforms"][pid]

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            return deepcopy(self._load())

    def get_settings(self) -> Dict[str, Any]:
        return self.get_state()["settings"]

    def update_settings(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            state = self._load()
            settings = state["settings"]
            if "network_mode" in updates:
                mode = str(updates["network_mode"] or "auto").strip().lower()
                if mode not in VALID_NETWORK_MODES:
                    raise ValueError(f"无效网络模式：{mode}")
                settings["network_mode"] = mode
            if "default_proxy_url" in updates:
                proxy = str(updates["default_proxy_url"] or "").strip()
                if proxy and "://" not in proxy:
                    proxy = f"http://{proxy}"
                settings["default_proxy_url"] = proxy
            if "ip_fence_enabled" in updates:
                settings["ip_fence_enabled"] = bool(updates["ip_fence_enabled"])
            if settings.get("network_mode") == "off":
                settings["ip_fence_enabled"] = False
            if "strict_block_unknown_ip" in updates:
                settings["strict_block_unknown_ip"] = bool(updates["strict_block_unknown_ip"])
            if "theme" in updates and str(updates["theme"]) in ("dark", "light"):
                settings["theme"] = str(updates["theme"])
            if "ip_check_endpoints" in updates:
                raw_eps = updates["ip_check_endpoints"]
                if not isinstance(raw_eps, list):
                    raise ValueError("ip_check_endpoints 必须为 URL 字符串列表")
                cleaned: List[str] = []
                for u in raw_eps:
                    if not isinstance(u, str):
                        raise ValueError("ip_check_endpoints 中的每一项必须为字符串")
                    if u.strip():
                        cleaned.append(validate_http_url(u))
                if cleaned:
                    settings["ip_check_endpoints"] = cleaned
            if "platform_ip_endpoints" in updates:
                raw_map = updates["platform_ip_endpoints"]
                if not isinstance(raw_map, dict):
                    raise ValueError("platform_ip_endpoints 必须为平台映射对象")
                current_map = dict(settings.get("platform_ip_endpoints") or {})
                for raw_pid, raw_urls in raw_map.items():
                    pid = validate_platform_id(str(raw_pid))
                    if raw_urls is None or raw_urls == "" or raw_urls == []:
                        current_map.pop(pid, None)
                        continue
                    if isinstance(raw_urls, str):
                        url_list = [raw_urls]
                    elif isinstance(raw_urls, list):
                        url_list = raw_urls
                    else:
                        raise ValueError(f"平台 {pid} 的检测地址必须为字符串或字符串列表")
                    cleaned_urls: List[str] = []
                    for u in url_list:
                        if not isinstance(u, str):
                            raise ValueError(f"平台 {pid} 的检测地址列表元素必须为字符串")
                        if u.strip():
                            cleaned_urls.append(validate_http_url(u))
                    if cleaned_urls:
                        current_map[pid] = cleaned_urls
                    else:
                        current_map.pop(pid, None)
                settings["platform_ip_endpoints"] = current_map
            self._write_atomic(state)
            return deepcopy(settings)

    def add_banned_ip(self, ip: str, reason: str = "封存账号 IP") -> List[Dict[str, Any]]:
        ip = ip.strip()
        if not ip:
            raise ValueError("IP 地址不能为空")
        with self._lock:
            state = self._load()
            banned: List[Dict[str, Any]] = state["settings"]["banned_ips"]
            for item in banned:
                if item.get("ip") == ip:
                    item["reason"] = reason or item.get("reason", "")
                    self._write_atomic(state)
                    return deepcopy(banned)
            banned.append({"ip": ip, "reason": reason, "added_at": utc_now_iso()})
            self._write_atomic(state)
            return deepcopy(banned)

    def remove_banned_ip(self, ip: str) -> List[Dict[str, Any]]:
        ip = ip.strip()
        with self._lock:
            state = self._load()
            state["settings"]["banned_ips"] = [
                item for item in state["settings"]["banned_ips"] if item.get("ip") != ip
            ]
            self._write_atomic(state)
            return deepcopy(state["settings"]["banned_ips"])

    def get_platform_state(self, platform: str) -> Dict[str, Any]:
        pid = validate_platform_id(platform)
        with self._lock:
            state = self._load()
            return deepcopy(state["platforms"].get(pid, _empty_platform_state()))

    def mark_platform_initialized(self, platform: str, active_account_id: Optional[str] = None) -> Dict[str, Any]:
        pid = validate_platform_id(platform)
        with self._lock:
            state = self._load()
            pstate = self._ensure_platform(state, pid)
            pstate["initialized"] = True
            pstate["initialized_at"] = utc_now_iso()
            pstate["active_account_id"] = active_account_id
            self._write_atomic(state)
            return deepcopy(pstate)

    def create_account(
        self,
        platform: str,
        name: str,
        *,
        status: str = "standby",
        proxy_url: Optional[str] = None,
        expected_ip: str = "",
        node_label: str = "",
        notes: str = "",
    ) -> Dict[str, Any]:
        pid = validate_platform_id(platform)
        name = name.strip()
        if not name:
            raise ValueError("账号名称不能为空")
        if status not in VALID_STATUSES:
            raise ValueError(f"非法状态：{status}")

        with self._lock:
            state = self._load()
            pstate = self._ensure_platform(state, pid)
            if any(a["name"].lower() == name.lower() for a in pstate["accounts"]):
                raise ValueError(f"已存在同名账号：{name}")

            acct_id = _slugify(name)
            slot_path = self.get_slot_dir(pid, acct_id)
            slot_path.mkdir(parents=True, exist_ok=True)

            resolved_proxy = (proxy_url if proxy_url is not None else "").strip()
            if resolved_proxy and "://" not in resolved_proxy:
                resolved_proxy = f"http://{resolved_proxy}"

            account = {
                "id": acct_id,
                "name": name,
                "platform": pid,
                "status": status,
                "proxy_url": resolved_proxy,
                "expected_ip": expected_ip.strip(),
                "node_label": node_label.strip(),
                "last_verified_ip": "",
                "notes": notes.strip(),
                "created_at": utc_now_iso(),
                "last_used_at": None,
                "has_snapshot": False,
            }
            pstate["accounts"].append(account)
            self._write_atomic(state)
            return deepcopy(account)

    def get_account(self, platform: str, account_id: str) -> Dict[str, Any]:
        pstate = self.get_platform_state(platform)
        for acct in pstate["accounts"]:
            if acct["id"] == account_id:
                return deepcopy(acct)
        raise KeyError(f"未找到账号：{account_id}")

    def update_account_user_fields(self, platform: str, account_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        """仅允许更新用户可编辑字段（白名单过滤，杜绝外部 HTTP 请求篡改内部状态字段）。"""
        filtered = {k: v for k, v in updates.items() if k in USER_EDITABLE_ACCOUNT_FIELDS}
        return self._update_account_internal(platform, account_id, filtered)

    def update_account_runtime(self, platform: str, account_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        """仅供内部编排器更新运行时元数据（has_snapshot / last_verified_ip / expected_ip / last_used_at）。"""
        allowed_runtime = {"has_snapshot", "last_verified_ip", "expected_ip", "last_used_at"}
        filtered = {k: v for k, v in updates.items() if k in allowed_runtime}
        return self._update_account_internal(platform, account_id, filtered)

    def _update_account_internal(self, platform: str, account_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        pid = validate_platform_id(platform)
        with self._lock:
            state = self._load()
            pstate = self._ensure_platform(state, pid)
            target = next((a for a in pstate["accounts"] if a["id"] == account_id), None)
            if target is None:
                raise KeyError(f"未找到账号：{account_id}")

            if "name" in updates:
                new_name = str(updates["name"]).strip()
                if not new_name:
                    raise ValueError("账号名称不能为空")
                if any(a["id"] != account_id and a["name"].lower() == new_name.lower() for a in pstate["accounts"]):
                    raise ValueError(f"已存在同名账号：{new_name}")
                target["name"] = new_name
            if "status" in updates:
                new_status = str(updates["status"])
                if new_status not in VALID_STATUSES:
                    raise ValueError(f"非法状态：{new_status}")
                target["status"] = new_status
            if "proxy_url" in updates:
                proxy = str(updates["proxy_url"] or "").strip()
                if proxy and "://" not in proxy:
                    proxy = f"http://{proxy}"
                target["proxy_url"] = proxy
            if "expected_ip" in updates:
                target["expected_ip"] = str(updates["expected_ip"] or "").strip()
            if "node_label" in updates:
                target["node_label"] = str(updates["node_label"] or "").strip()
            if "last_verified_ip" in updates:
                target["last_verified_ip"] = str(updates["last_verified_ip"] or "").strip()
            if "notes" in updates:
                target["notes"] = str(updates["notes"] or "").strip()
            if "last_used_at" in updates:
                target["last_used_at"] = updates["last_used_at"]
            if "has_snapshot" in updates:
                target["has_snapshot"] = bool(updates["has_snapshot"])

            self._write_atomic(state)
            return deepcopy(target)

    def profile_change(self, platform, change):
        """Commit a single validated profile operation, including active selection."""
        pid = validate_platform_id(platform)
        with self._lock:
            state = self._load()
            result = change(self._ensure_platform(state, pid))
            self._write_atomic(state)
            return result

    def set_active_account(self, platform: str, account_id: Optional[str]) -> None:
        pid = validate_platform_id(platform)
        with self._lock:
            state = self._load()
            pstate = self._ensure_platform(state, pid)
            prev_id = pstate.get("active_account_id")
            for acct in pstate["accounts"]:
                if acct["id"] == prev_id and acct["status"] == "active" and prev_id != account_id:
                    acct["status"] = "standby"
                if account_id is not None and acct["id"] == account_id:
                    acct["status"] = "active"
                    acct["last_used_at"] = utc_now_iso()
            pstate["active_account_id"] = account_id
            self._write_atomic(state)

    def delete_account(self, platform: str, account_id: str, confirm_name: str) -> Dict[str, Any]:
        pid = validate_platform_id(platform)
        with self._lock:
            state = self._load()
            pstate = self._ensure_platform(state, pid)
            if pstate.get("active_account_id") == account_id:
                raise ValueError("无法删除当前正在使用的账号，请先切换到其他账号。")
            target = next((a for a in pstate["accounts"] if a["id"] == account_id), None)
            if target is None:
                raise KeyError(f"未找到账号：{account_id}")
            if confirm_name.strip() != target["name"]:
                raise ValueError("二次确认失败：输入的账号名称不匹配。")
            pstate["accounts"] = [a for a in pstate["accounts"] if a["id"] != account_id]
            self._write_atomic(state)
            return deepcopy(target)

    def get_slot_dir(self, platform: str, account_id: str) -> Path:
        pid = validate_platform_id(platform)
        cleaned_id = str(account_id or "").strip()
        if not cleaned_id or cleaned_id in (".", "..") or "/" in cleaned_id or "\\" in cleaned_id or ".." in cleaned_id:
            raise ValueError(f"非法的账号 ID：{account_id}")
        slot_dir = self.profiles_dir / pid / cleaned_id
        self.path_guard.assert_writable(slot_dir, must_within=self.profiles_dir)
        return slot_dir
