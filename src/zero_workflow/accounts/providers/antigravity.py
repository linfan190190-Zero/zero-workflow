"""Google Antigravity 声明式适配器（基于 LayeredProvider，硬性保护 scratch 项目区与运行时目录）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Tuple

from ..core.fs_ops import read_json_inspect, read_json_strict, write_json_atomic
from ..endpoints import PROBES
from .base import IsolatedTarget, LayeredProvider, merge_mcp_servers, sanitize_mcp_servers

AGY_HOME_ISOLATED_ITEMS = (
    "installation_id",
    "antigravity_state.pbtxt",
    "agyhub_summaries_proto.pb",
    "conversation_summaries.db",
    "conversation_summaries.db-shm",
    "conversation_summaries.db-wal",
    "conversations",
    "brain",
    "annotations",
    "chapter_titles",
    "presence",
    "cache",
    "crashes",
    "plugin_data",
    "sidecar_data",
    "persistent_terminals",
)

AGY_CLI_ISOLATED_ITEMS = (
    "installation_id",
    "jetski_state.pbtxt",
    "jetbox_summaries_proto.pb",
    "conversation_summaries.db",
    "conversation_summaries.db-shm",
    "conversation_summaries.db-wal",
    "conversations",
    "brain",
    "cache",
    "crashes",
    "implicit",
    "log",
    "plugin_data",
    "presence",
    "updater",
    "cli.log",
    "last_check.timestamp",
)

DESKTOP_SKIP_NAMES = {"bin", "logs"}
SHARED_CONFIG_SUBDIRS = ("plugins", "sidecars")
SHARED_CONFIG_FILES = ("GEMINI.md", "config.json")


class AntigravityProvider(LayeredProvider):
    platform_id = "antigravity"
    short_name = "Antigravity"
    display_name = "Google Antigravity"
    description = "隔离 Antigravity 桌面端与 CLI 登录态、设备标识及会话记录，自动继承 Plugins、GEMINI.md、MCP 与全局 Skills。"
    process_names = ["Antigravity.exe", "agy.exe", "Antigravity", "agy"]
    cli_cmdline_patterns = ["\\agy\\bin\\agy", "/bin/agy", "antigravity-cli"]
    credential_keywords = [
        "Antigravity",
        "Antigravity Safe Storage",
        "com.google.antigravity",
        "antigravity-cli",
    ]
    ip_probe_endpoints = list(PROBES[platform_id].urls)
    ip_probe_precision = PROBES[platform_id].precision
    connectivity_probe_url = PROBES[platform_id].connectivity
    ip_probe_note = (
        "Google 自研前端（antigravity.google / cloudcode-pa.googleapis.com）不提供匿名回显 IP 接口；"
        "默认探测当前代理出口并同步核验 antigravity.google 连通性。若 Clash 为其单独分流，可在高级选项填入同分流组检测地址或为账号配置独立端口。"
    )

    @property
    def gemini_root(self) -> Path:
        return self.env.user_home / ".gemini"

    @property
    def agy_home_dir(self) -> Path:
        return self.gemini_root / "antigravity"

    @property
    def agy_cli_dir(self) -> Path:
        return self.gemini_root / "antigravity-cli"

    @property
    def gemini_config_dir(self) -> Path:
        return self.gemini_root / "config"

    @property
    def desktop_roaming_dir(self) -> Path:
        return self.env.appdata_roaming / "Antigravity"

    @property
    def scratch_dir(self) -> Path:
        return self.agy_home_dir / "scratch"

    def register_managed_paths(self) -> List[Path]:
        # 将宽泛父目录与运行时/用户项目区全部锁定在 Provider 内部，零污染 core/paths.py
        self.path_guard.register_broad_reject_root(self.gemini_root)
        self.path_guard.register_broad_reject_root(self.agy_home_dir)
        for runtime_name in ("scratch", "builtin", "bin", "lib", "daemon"):
            self.path_guard.register_forbidden_root(self.agy_home_dir / runtime_name)
        self.path_guard.register_forbidden_root(self.agy_cli_dir / "builtin")
        self.path_guard.register_forbidden_root(self.desktop_roaming_dir / "bin")

        roots: List[Path] = [
            self.gemini_config_dir,
            self.desktop_roaming_dir,
            *[self.agy_home_dir / n for n in AGY_HOME_ISOLATED_ITEMS],
            *[self.agy_cli_dir / n for n in AGY_CLI_ISOLATED_ITEMS],
        ]
        for root in roots:
            self.path_guard.register_allowed_root(root)
        return roots

    def is_detected(self) -> bool:
        return self.agy_home_dir.exists() or self.desktop_roaming_dir.exists() or self.agy_cli_dir.exists()

    def protected_ecosystem_entries(self) -> List[Dict[str, str]]:
        return [
            {
                "label": "Antigravity Scratch 项目区",
                "path": str(self.scratch_dir),
                "description": "本地代码项目目录，物理禁止扫描与改动",
            }
        ]

    def get_shared_dirs(self) -> List[Tuple[str, str, Path]]:
        return [(f"gemini_cfg_{s}", f"共享目录 .gemini/config/{s}/", self.gemini_config_dir / s) for s in SHARED_CONFIG_SUBDIRS]

    def get_shared_files(self) -> List[Tuple[str, str, Path]]:
        return [(f"gemini_cfg_{f}", f"共享配置 .gemini/config/{f}", self.gemini_config_dir / f) for f in SHARED_CONFIG_FILES]

    def get_isolated_targets(self) -> List[IsolatedTarget]:
        targets: List[IsolatedTarget] = [
            IsolatedTarget(
                key="agy_desktop",
                label="Antigravity 桌面端登录会话与缓存",
                path=self.desktop_roaming_dir,
                keep_shell=True,
                skip_names=set(DESKTOP_SKIP_NAMES),
                note="自动跳过 bin/ 与 logs/",
            )
        ]
        for name in AGY_HOME_ISOLATED_ITEMS:
            targets.append(IsolatedTarget(key=f"agy_home__{name}", label=f"antigravity/{name}", path=self.agy_home_dir / name))
        for name in AGY_CLI_ISOLATED_ITEMS:
            targets.append(IsolatedTarget(key=f"agy_cli__{name}", label=f"antigravity-cli/{name}", path=self.agy_cli_dir / name))
        targets.append(
            IsolatedTarget(
                key="gemini_cfg__mcp_config.json",
                label="Antigravity MCP 配置 (mcp_config.json)",
                path=self.gemini_config_dir / "mcp_config.json",
                note="按账号隔离保存完整 MCP 密钥，跨账号仅继承脱敏结构",
            )
        )
        return targets

    def inspect_live_extra_shared(self) -> List[Dict[str, Any]]:
        mcp_path = self.gemini_config_dir / "mcp_config.json"
        if not mcp_path.is_file():
            return []
        data, _ = read_json_inspect(mcp_path)
        servers = (data or {}).get("mcpServers")
        if isinstance(servers, dict) and servers:
            return [{"name": f"MCP 配置（{len(servers)} 项）", "path": str(mcp_path), "file_count": len(servers), "bytes": mcp_path.stat().st_size}]
        return []

    def extract_extra_shared(self, shared_dir: Path) -> List[str]:
        mcp_path = self.gemini_config_dir / "mcp_config.json"
        raw = read_json_strict(mcp_path)
        if not raw or not isinstance(raw.get("mcpServers"), dict) or not raw["mcpServers"]:
            return []
        safe_servers, _ = sanitize_mcp_servers(raw["mcpServers"])
        if not safe_servers:
            return []
        write_json_atomic(
            shared_dir / "mcp_config_sanitized.json",
            {"mcpServers": safe_servers},
            self.path_guard,
            must_within=self.env.shared_dir,
        )
        return [f"mcp_config.json ({len(safe_servers)} 项，已脱敏)"]

    def inspect_extra_shared(self, shared_dir: Path) -> List[Dict[str, Any]]:
        mp = shared_dir / "mcp_config_sanitized.json"
        if not mp.is_file():
            return []
        data, _ = read_json_inspect(mp)
        servers = (data or {}).get("mcpServers", {})
        return [{"name": "MCP 配置（已脱敏）", "kind": "json", "file_count": len(servers), "bytes": mp.stat().st_size, "preview": sorted(servers.keys())}]

    def has_login_material(self) -> bool:
        return ((self.agy_cli_dir / "jetski_state.pbtxt").is_file()
                or (self.agy_home_dir / "antigravity_state.pbtxt").is_file()
                or (self.desktop_roaming_dir / "credential-user-scope").exists())

    def inherited_configs(self) -> Dict[str, Path]:
        return {"mcp": self.gemini_config_dir / "mcp_config.json"}

    def apply_extra_shared(self, shared_dir: Path, *, refresh=frozenset()) -> List[str]:
        mp = shared_dir / "mcp_config_sanitized.json"
        if not mp.is_file():
            return []
        raw_shared = (read_json_strict(mp) or {}).get("mcpServers")
        if not isinstance(raw_shared, dict) or not raw_shared:
            return []
        safe_shared, _ = sanitize_mcp_servers(raw_shared)
        if not safe_shared:
            return []
        dst = self.gemini_config_dir / "mcp_config.json"
        current = read_json_strict(dst) or {}
        existing = None if dst in refresh else current.get("mcpServers")
        current["mcpServers"] = merge_mcp_servers(existing, safe_shared)
        write_json_atomic(dst, current, self.path_guard)
        return [str(dst)]

    def inspect_identity(self) -> Tuple[List[str], str]:
        markers: List[str] = []
        if (self.agy_home_dir / "installation_id").is_file():
            markers.append("设备标识 (.gemini/antigravity/installation_id)")
        if (self.agy_home_dir / "antigravity_state.pbtxt").is_file():
            markers.append("账号运行状态 (antigravity_state.pbtxt)")
        if (self.desktop_roaming_dir / "Network").exists() or (self.desktop_roaming_dir / "credential-user-scope").exists():
            markers.append("桌面端登录会话与 Cookie")
        if (self.agy_cli_dir / "installation_id").is_file():
            markers.append("CLI 登录状态 (antigravity-cli)")
        return markers, ("已检测到本地登录态" if markers else "")

    def extra_protected_preview(self) -> List[Dict[str, str]]:
        return [
            {"label": "Antigravity 程序运行时（builtin / bin / lib / daemon）", "path": str(self.agy_home_dir)},
            {"label": "Antigravity 桌面端运行时（bin）", "path": str(self.desktop_roaming_dir / "bin")},
        ]
