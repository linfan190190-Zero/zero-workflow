"""Claude 平台声明式适配器（基于 LayeredProvider，支持 Claude Code CLI + Desktop 常规/MSIX/macOS/Linux）。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Tuple

from ..core.fs_ops import (
    dir_stats,
    mask_email,
    read_json_inspect,
    read_json_strict,
    write_json_atomic,
)
from ..endpoints import PROBES
from .base import IsolatedTarget, LayeredProvider, merge_mcp_servers, sanitize_mcp_servers

SHARED_SUBDIRS = ("skills", "agents", "plugins", "commands", "hooks")
SHARED_FILES = ("CLAUDE.md",)

SENSITIVE_ENV_KEYWORDS = ("token", "key", "secret", "auth", "cookie", "session", "password", "credential")
BLOCKED_SETTINGS_KEYS = {
    "apiKeyHelper",
    "awsAuthRefresh",
    "awsCredentialExport",
    "forceLoginMethod",
    "forceLoginOrgUUID",
    "oauthAccount",
}
IDENTITY_JSON_KEYS = ("oauthAccount", "userID", "machineID", "anonymousId", "firstStartTime", "numStartups")
DESKTOP_IDENTITY_MARKERS = ("Cookies", "Network", "Local Storage", "Session Storage", "Preferences", "Local State")

MSIX_SAFE_SUBPATHS = (
    ("msix_roaming_claude", "Claude 桌面端登录与配置 (Store)", Path("LocalCache") / "Roaming" / "Claude"),
    ("msix_local_claude", "Claude 桌面端本地缓存 (Store)", Path("LocalCache") / "Local" / "Claude"),
    ("msix_local_cli_nodejs", "Claude CLI 缓存 (Store)", Path("LocalCache") / "Local" / "claude-cli-nodejs"),
    ("msix_local_state", "Claude 桌面端状态数据 (Store)", Path("LocalState")),
    ("msix_roaming_state", "Claude 桌面端漫游数据 (Store)", Path("RoamingState")),
    ("msix_temp_state", "Claude 桌面端临时缓存 (Store)", Path("TempState")),
)


def sanitize_settings_json(raw_settings: Dict[str, Any]) -> Dict[str, Any]:
    cleaned: Dict[str, Any] = {}
    for key, val in raw_settings.items():
        if key in BLOCKED_SETTINGS_KEYS:
            continue
        if key == "env" and isinstance(val, dict):
            safe_env = {
                ek: ev for ek, ev in val.items() if not any(kw in ek.lower() for kw in SENSITIVE_ENV_KEYWORDS)
            }
            if safe_env:
                cleaned["env"] = safe_env
            continue
        cleaned[key] = val
    return cleaned


def _is_pure_mcp_json(path: Path) -> bool:
    data, err = read_json_inspect(path)
    return err is None and data is not None and all(k == "mcpServers" for k in data.keys())


def _dir_has_only_pure_desktop_mcp(directory: Path) -> bool:
    if not directory.is_dir() or directory.is_symlink():
        return False
    files: List[Path] = []
    for root, _dirs, filenames in os.walk(directory, followlinks=False):
        for fname in filenames:
            files.append(Path(root) / fname)
    return (
        len(files) == 1
        and files[0].parent == directory
        and files[0].name.lower() == "claude_desktop_config.json"
        and _is_pure_mcp_json(files[0])
    )


class ClaudeProvider(LayeredProvider):
    platform_id = "claude"
    short_name = "Claude"
    display_name = "Claude"
    description = "隔离 Claude Code CLI 与 Claude Desktop 登录态与设备指纹，自动继承 Skills、Plugins、CLAUDE.md 与 MCP。"
    process_names = ["Claude.exe", "claude.exe", "claude-desktop.exe", "Claude"]
    cli_cmdline_patterns = [
        "@anthropic-ai\\claude-code",
        "@anthropic-ai/claude-code",
        "\\npm\\claude",
        "/bin/claude",
        "claude-code\\cli",
        "claude.cmd",
    ]
    credential_keywords = [
        "Claude Code-credentials",
        "Claude Code-credentials-*",
        "Claude Safe Storage",
        "com.anthropic.claudefordesktop",
    ]
    ip_probe_endpoints = list(PROBES[platform_id].urls)
    ip_probe_precision = PROBES[platform_id].precision
    connectivity_probe_url = PROBES[platform_id].connectivity
    ip_probe_note = "优先通过 api.anthropic.com / claude.ai 探测，直接命中 Clash 的 Claude 分流规则。"

    @property
    def claude_home_dir(self) -> Path:
        return self.env.user_home / ".claude"

    @property
    def claude_root_json(self) -> Path:
        return self.env.user_home / ".claude.json"

    @property
    def roaming_desktop_dir(self) -> Path:
        return self.env.appdata_roaming / "Claude"

    @property
    def local_cli_nodejs_dir(self) -> Path:
        return self.env.appdata_local / "claude-cli-nodejs"

    @property
    def local_claude_dir(self) -> Path:
        return self.env.appdata_local / "Claude"

    @property
    def local_anthropic_desktop_dir(self) -> Path:
        return self.env.appdata_local / "AnthropicClaude"

    def discover_msix_packages(self) -> List[Path]:
        if not self.env.os_name.startswith("win"):
            return []
        packages_root = self.env.appdata_local / "Packages"
        if not packages_root.is_dir():
            return []
        try:
            return [item for item in sorted(packages_root.iterdir()) if item.is_dir() and item.name.lower().startswith("claude_")]
        except OSError:
            return []

    def _msix_entries(self) -> List[Tuple[str, str, Path]]:
        entries: List[Tuple[str, str, Path]] = []
        for idx, pkg_dir in enumerate(self.discover_msix_packages()):
            prefix = f"msix_{idx}_{pkg_dir.name}"
            for key_suffix, label, rel_sub in MSIX_SAFE_SUBPATHS:
                entries.append((f"{prefix}__{key_suffix}", label, pkg_dir / rel_sub))
        return entries

    def _desktop_config_paths(self) -> List[Path]:
        candidates: List[Path] = []
        if self.roaming_desktop_dir.exists():
            candidates.append(self.roaming_desktop_dir / "claude_desktop_config.json")
        for pkg_dir in self.discover_msix_packages():
            roaming_sub = pkg_dir / "LocalCache" / "Roaming" / "Claude"
            if roaming_sub.exists():
                candidates.append(roaming_sub / "claude_desktop_config.json")
        return candidates

    def register_managed_paths(self) -> List[Path]:
        roots = [
            self.claude_home_dir,
            self.claude_root_json,
            self.roaming_desktop_dir,
            self.local_cli_nodejs_dir,
            self.local_claude_dir,
            self.local_anthropic_desktop_dir,
            *[p for _k, _l, p in self._msix_entries()],
        ]
        for root in roots:
            self.path_guard.register_allowed_root(root)
        return roots

    def is_detected(self) -> bool:
        return (
            self.claude_home_dir.exists()
            or self.claude_root_json.exists()
            or self.roaming_desktop_dir.exists()
            or self.local_claude_dir.exists()
            or bool(self.discover_msix_packages())
        )

    def get_shared_dirs(self) -> List[Tuple[str, str, Path]]:
        return [(f"claude_home_{sub}", f"共享目录 .claude/{sub}/", self.claude_home_dir / sub) for sub in SHARED_SUBDIRS]

    def get_shared_files(self) -> List[Tuple[str, str, Path]]:
        return [(f"claude_home_{f}", f"全局规则 .claude/{f}", self.claude_home_dir / f) for f in SHARED_FILES]

    def missing_target(self, key: str):
        protected = {*SHARED_SUBDIRS, *SHARED_FILES, "settings.json"}
        return self.home_target(key, "claude_home__", self.claude_home_dir, protected)

    def get_isolated_targets(self) -> List[IsolatedTarget]:
        targets: List[IsolatedTarget] = [
            IsolatedTarget(
                key="claude_root_json",
                label="CLI 全局身份与设备配置",
                path=self.claude_root_json,
                note="含登录态与设备标识（剥离后单独保留 mcpServers）",
                ignore_when_clean=_is_pure_mcp_json,
            ),
            IsolatedTarget(
                key="claude_settings_json",
                label="Claude Code 账号设置",
                path=self.claude_home_dir / "settings.json",
            ),
        ]
        if self.claude_home_dir.is_dir():
            shared_lower = {*(d.lower() for d in SHARED_SUBDIRS), *(f.lower() for f in SHARED_FILES), "settings.json"}
            for child in sorted(self.claude_home_dir.iterdir(), key=lambda p: p.name.lower()):
                if child.name.lower() in shared_lower:
                    continue
                targets.append(IsolatedTarget(key=f"claude_home__{child.name}", label=f".claude/{child.name}", path=child))

        targets.extend(
            [
                IsolatedTarget(
                    key="roaming_desktop_claude",
                    label="Claude 桌面端用户数据",
                    path=self.roaming_desktop_dir,
                    keep_shell=True,
                    note="桌面端登录会话与缓存（保留纯净 MCP）",
                    ignore_when_clean=_dir_has_only_pure_desktop_mcp,
                ),
                IsolatedTarget(key="local_cli_nodejs", label="Claude CLI 本地缓存", path=self.local_cli_nodejs_dir),
                IsolatedTarget(key="local_claude", label="Claude 桌面端本地缓存", path=self.local_claude_dir),
                IsolatedTarget(key="local_anthropic_desktop", label="Anthropic Desktop 缓存", path=self.local_anthropic_desktop_dir),
            ]
        )
        for key, label, path in self._msix_entries():
            is_roam = key.endswith("__msix_roaming_claude")
            targets.append(
                IsolatedTarget(
                    key=key,
                    label=label,
                    path=path,
                    keep_shell=True,
                    ignore_when_clean=_dir_has_only_pure_desktop_mcp if is_roam else None,
                )
            )
        return targets

    def inspect_identity(self) -> Tuple[List[str], str]:
        markers: List[str] = []
        hint = ""
        root_json, root_err = read_json_inspect(self.claude_root_json)
        if root_err:
            markers.append(f".claude.json 读取异常（请先检查文件权限或格式）")
        root_dict = root_json or {}

        if (self.claude_home_dir / ".credentials.json").is_file():
            markers.append("OAuth 登录凭据 (.credentials.json)")
        for k in IDENTITY_JSON_KEYS:
            if k in root_dict and root_dict[k]:
                markers.append(f"CLI 账号与设备状态 ({k})")
        oauth_obj = root_dict.get("oauthAccount")
        if isinstance(oauth_obj, dict):
            raw_email = str(oauth_obj.get("emailAddress") or oauth_obj.get("email") or "")
            if raw_email:
                hint = mask_email(raw_email)

        # 同时检测桌面端登录态（修复仅使用 Claude Desktop 时 has_identity 漏判的问题）
        desktop_roots = [self.roaming_desktop_dir] + [
            pkg / "LocalCache" / "Roaming" / "Claude" for pkg in self.discover_msix_packages()
        ]
        for droot in desktop_roots:
            if not droot.is_dir():
                continue
            for mname in DESKTOP_IDENTITY_MARKERS:
                mp = droot / mname
                if mp.exists():
                    fc, _ = dir_stats(mp)
                    if fc > 0:
                        markers.append(f"Claude 桌面端会话数据 ({mname})")
                        break
        return markers, hint

    def inspect_live_extra_shared(self) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        sp = self.claude_home_dir / "settings.json"
        if sp.is_file():
            items.append({"name": "非敏感偏好设置 (settings.json)", "path": str(sp), "file_count": 1, "bytes": sp.stat().st_size})
        root_dict, _ = read_json_inspect(self.claude_root_json)
        cli_mcp = (root_dict or {}).get("mcpServers")
        if isinstance(cli_mcp, dict) and cli_mcp:
            items.append({"name": f"CLI MCP 配置（{len(cli_mcp)} 项）", "path": str(self.claude_root_json), "file_count": len(cli_mcp), "bytes": 0})
        for cfg_path in self._desktop_config_paths():
            d_dict, _ = read_json_inspect(cfg_path)
            d_mcp = (d_dict or {}).get("mcpServers")
            if isinstance(d_mcp, dict) and d_mcp:
                items.append({"name": f"桌面端 MCP 配置（{len(d_mcp)} 项）", "path": str(cfg_path), "file_count": len(d_mcp), "bytes": 0})
        return items

    def extract_extra_shared(self, shared_dir: Path) -> List[str]:
        extracted: List[str] = []
        raw_settings = read_json_strict(self.claude_home_dir / "settings.json")
        if raw_settings is not None:
            write_json_atomic(shared_dir / "settings_sanitized.json", sanitize_settings_json(raw_settings), self.path_guard, must_within=self.env.shared_dir)
            extracted.append("settings.json (已脱敏)")

        root_json = read_json_strict(self.claude_root_json)
        if root_json and isinstance(root_json.get("mcpServers"), dict) and root_json["mcpServers"]:
            safe_cli_mcp, _ = sanitize_mcp_servers(root_json["mcpServers"])
            if safe_cli_mcp:
                write_json_atomic(shared_dir / "cli_mcp_servers.json", {"mcpServers": safe_cli_mcp}, self.path_guard, must_within=self.env.shared_dir)
                extracted.append(f"CLI MCP ({len(safe_cli_mcp)} 项，已脱敏)")

        merged_desktop_mcp: Dict[str, Any] = {}
        recorded_targets: List[str] = []
        for cfg_path in self._desktop_config_paths():
            djson = read_json_strict(cfg_path)
            if djson and isinstance(djson.get("mcpServers"), dict) and djson["mcpServers"]:
                safe_d_mcp, _ = sanitize_mcp_servers(djson["mcpServers"])
                merged_desktop_mcp.update(safe_d_mcp)
                recorded_targets.append(str(cfg_path))
        if merged_desktop_mcp:
            write_json_atomic(
                shared_dir / "desktop_mcp_servers.json",
                {"mcpServers": merged_desktop_mcp, "target_configs": recorded_targets},
                self.path_guard,
                must_within=self.env.shared_dir,
            )
            extracted.append(f"Desktop MCP ({len(merged_desktop_mcp)} 项，已脱敏)")
        return extracted

    def inspect_extra_shared(self, shared_dir: Path) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        sp = shared_dir / "settings_sanitized.json"
        if sp.is_file():
            sdata, _ = read_json_inspect(sp)
            items.append({"name": "settings.json（已脱敏）", "kind": "json", "file_count": 1, "bytes": sp.stat().st_size, "preview": sorted((sdata or {}).keys())})
        for fname, title in (("cli_mcp_servers.json", "CLI MCP 配置"), ("desktop_mcp_servers.json", "桌面端 MCP 配置")):
            mp = shared_dir / fname
            if mp.is_file():
                mdata, _ = read_json_inspect(mp)
                servers = (mdata or {}).get("mcpServers", {})
                items.append({"name": title, "kind": "json", "file_count": len(servers), "bytes": mp.stat().st_size, "preview": sorted(servers.keys())})
        return items

    def has_login_material(self) -> bool:
        creds, _ = read_json_inspect(self.claude_home_dir / ".credentials.json")
        root, _ = read_json_inspect(self.claude_root_json)
        return bool((creds or {}).get("claudeAiOauth") or (root or {}).get("oauthAccount"))

    def inherited_configs(self) -> Dict[str, Path]:
        paths = {"settings": self.claude_home_dir / "settings.json", "cli": self.claude_root_json,
                 "desktop": self.roaming_desktop_dir / "claude_desktop_config.json"}
        for package in self.discover_msix_packages():
            paths[package.name] = package / "LocalCache/Roaming/Claude/claude_desktop_config.json"
        return paths

    def apply_extra_shared(self, shared_dir: Path, *, refresh=frozenset()) -> List[str]:
        touched: List[str] = []
        sp = shared_dir / "settings_sanitized.json"
        dst = self.claude_home_dir / "settings.json"
        if sp.is_file() and (not dst.exists() or dst in refresh):
            sanitized = read_json_strict(sp)
            if sanitized is not None:
                write_json_atomic(dst, sanitize_settings_json(sanitized), self.path_guard)
                touched.append(str(dst))

        cli_mcp_file = shared_dir / "cli_mcp_servers.json"
        if cli_mcp_file.is_file():
            raw_shared_mcp = (read_json_strict(cli_mcp_file) or {}).get("mcpServers")
            if isinstance(raw_shared_mcp, dict) and raw_shared_mcp:
                safe_shared_mcp, _ = sanitize_mcp_servers(raw_shared_mcp)
                if safe_shared_mcp:
                    current_root = read_json_strict(self.claude_root_json) or {}
                    existing = None if self.claude_root_json in refresh else current_root.get("mcpServers")
                    merged = merge_mcp_servers(existing, safe_shared_mcp)
                    if merged != current_root.get("mcpServers"):
                        current_root["mcpServers"] = merged
                        write_json_atomic(self.claude_root_json, current_root, self.path_guard)
                        touched.append(str(self.claude_root_json))

        desktop_mcp_file = shared_dir / "desktop_mcp_servers.json"
        if desktop_mcp_file.is_file():
            payload = read_json_strict(desktop_mcp_file) or {}
            raw_d_servers = payload.get("mcpServers")
            if isinstance(raw_d_servers, dict) and raw_d_servers:
                safe_d_servers, _ = sanitize_mcp_servers(raw_d_servers)
                if safe_d_servers:
                    # 合并当前探测到的 Desktop 路径与提取时记录的目标路径（确保非 MSIX / macOS / Linux 洗白后不丢 MCP）
                    candidate_paths = list(self._desktop_config_paths())
                    for saved_str in payload.get("target_configs") or []:
                        sp_path = Path(saved_str)
                        if self.path_guard.is_writable(sp_path) and sp_path not in candidate_paths:
                            candidate_paths.append(sp_path)
                    for cfg_path in candidate_paths:
                        current_cfg = read_json_strict(cfg_path) or {}
                        existing = None if cfg_path in refresh else current_cfg.get("mcpServers")
                        merged = merge_mcp_servers(existing, safe_d_servers)
                        if merged != current_cfg.get("mcpServers"):
                            current_cfg["mcpServers"] = merged
                            write_json_atomic(cfg_path, current_cfg, self.path_guard)
                            touched.append(str(cfg_path))
        return touched
