"""Codex 平台声明式适配器（基于 LayeredProvider，支持 Codex CLI 与 Codex Desktop）。"""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Tuple

from ..core.fs_ops import copy_file_safe, dir_stats, mask_email, read_json_inspect
from ..core.paths import PathSecurityError
from ..endpoints import PROBES
from .base import IsolatedTarget, LayeredProvider

SHARED_SUBDIRS = ("skills", "agents", "plugins", "rules")
SHARED_FILES = ("AGENTS.md",)
RUNTIME_EXEMPT_NAMES = {".sandbox", ".sandbox-bin", "vendor_imports"}
IDENTITY_FILENAMES = (
    "auth.json",
    "cap_sid",
    "installation_id",
    ".codex-global-state.json",
    "credentials",
    "secrets",
    ".sandbox-secrets",
)

_SENSITIVE_TOML_KEY_RE = re.compile(
    r"^\s*([A-Za-z0-9_.-]*(?:api_key|access_token|refresh_token|bearer_token|secret_key|secret|token|password|passwd|auth|credential)[A-Za-z0-9_.-]*)\s*=",
    re.IGNORECASE,
)
_INLINE_TABLE_LINE_RE = re.compile(r"^(\s*[A-Za-z0-9_.-]+\s*=\s*\{)(.*)(\}\s*(?:#.*)?)$")
_INLINE_SENSITIVE_PAIR_RE = re.compile(
    r'["\']?[A-Za-z0-9_.-]*(?:api_key|access_token|refresh_token|bearer_token|secret_key|secret|token|password|passwd|auth|credential)[A-Za-z0-9_.-]*["\']?\s*=\s*(?:"(?:\\.|[^"\\])*"|\'[^\']*\'|[^,}]+)',
    re.IGNORECASE,
)


def _sanitize_inline_table_line(line: str) -> str:
    m = _INLINE_TABLE_LINE_RE.match(line)
    if not m:
        return line
    prefix, body, suffix = m.groups()
    if not _INLINE_SENSITIVE_PAIR_RE.search(body):
        return line
    cleaned = _INLINE_SENSITIVE_PAIR_RE.sub("", body)
    # 清理移除敏感键值后残留的多余逗号
    parts = [seg.strip() for seg in cleaned.split(",") if seg.strip()]
    joined = f" {', '.join(parts)} " if parts else ""
    return f"{prefix}{joined}{suffix}"


def sanitize_config_toml(raw_text: str) -> str:
    kept: List[str] = []
    for line in raw_text.splitlines():
        if _SENSITIVE_TOML_KEY_RE.match(line):
            continue
        kept.append(_sanitize_inline_table_line(line))
    return "\n".join(kept).rstrip() + ("\n" if kept else "")


class CodexProvider(LayeredProvider):
    platform_id = "codex"
    short_name = "Codex"
    display_name = "Codex"
    description = "隔离 Codex CLI / Desktop 登录凭证、设备标识与会话数据库，自动继承 Skills、Rules、AGENTS.md 与插件/MCP 配置。"
    process_names = [
        "codex.exe",
        "ChatGPT.exe",  # The Windows MSIX desktop host can share the Codex profile.
        "codex-windows-sandbox-service.exe",
        "codex-computer-use-swift.exe",
        "codex",
    ]
    cli_cmdline_patterns = ["@openai\\codex", "@openai/codex", "\\npm\\codex", "/bin/codex", "codex.cmd"]
    credential_keywords = ["Codex Auth", "codex-cli", "openai-codex", "com.openai.codex", "OpenAI Codex"]
    ip_probe_endpoints = list(PROBES[platform_id].urls)
    ip_probe_precision = PROBES[platform_id].precision
    connectivity_probe_url = PROBES[platform_id].connectivity
    ip_probe_note = "优先通过 api.openai.com / auth.openai.com 探测（不走 chatgpt.com），直接命中 OpenAI 分流规则。"

    @property
    def codex_home_dir(self) -> Path:
        return self.env.user_home / ".codex"

    @property
    def roaming_codex_dir(self) -> Path:
        return self.env.appdata_roaming / "Codex"

    @property
    def local_codex_dir(self) -> Path:
        return self.env.appdata_local / "Codex"

    def register_managed_paths(self) -> List[Path]:
        roots = [self.codex_home_dir, self.roaming_codex_dir, self.local_codex_dir]
        for root in roots:
            self.path_guard.register_allowed_root(root)
        return roots

    def is_detected(self) -> bool:
        return self.codex_home_dir.exists() or self.roaming_codex_dir.exists() or self.local_codex_dir.exists()

    def get_shared_dirs(self) -> List[Tuple[str, str, Path]]:
        return [(f"codex_home_{sub}", f"共享目录 .codex/{sub}/", self.codex_home_dir / sub) for sub in SHARED_SUBDIRS]

    def get_shared_files(self) -> List[Tuple[str, str, Path]]:
        return [(f"codex_home_{f}", f"全局规则 .codex/{f}", self.codex_home_dir / f) for f in SHARED_FILES]

    def missing_target(self, key: str):
        protected = {*SHARED_SUBDIRS, *SHARED_FILES, *RUNTIME_EXEMPT_NAMES}
        return self.home_target(key, "codex_home__", self.codex_home_dir, protected)

    def get_isolated_targets(self) -> List[IsolatedTarget]:
        targets: List[IsolatedTarget] = []
        if self.codex_home_dir.is_dir():
            keep_lower = {
                *(d.lower() for d in SHARED_SUBDIRS),
                *(f.lower() for f in SHARED_FILES),
                *(r.lower() for r in RUNTIME_EXEMPT_NAMES),
            }
            for child in sorted(self.codex_home_dir.iterdir(), key=lambda p: p.name.lower()):
                if child.name.lower() in keep_lower:
                    continue
                targets.append(IsolatedTarget(key=f"codex_home__{child.name}", label=f".codex/{child.name}", path=child))

        targets.extend(
            [
                IsolatedTarget(key="roaming_codex", label="Codex 桌面端配置缓存", path=self.roaming_codex_dir),
                IsolatedTarget(key="local_codex", label="Codex 本地缓存", path=self.local_codex_dir),
            ]
        )
        return targets

    def inspect_identity(self) -> Tuple[List[str], str]:
        markers: List[str] = []
        for fname in IDENTITY_FILENAMES:
            p = self.codex_home_dir / fname
            if p.exists():
                fc, _ = dir_stats(p)
                if fc > 0:
                    markers.append(f".codex/{fname}")

        hint = ""
        auth_data, _ = read_json_inspect(self.codex_home_dir / "auth.json")
        auth_dict = auth_data or {}
        for key in ("email", "account_email", "user_email"):
            val = auth_dict.get(key)
            if isinstance(val, str) and val.strip():
                hint = mask_email(val)
                break
        if not hint:
            tokens = auth_dict.get("tokens")
            if isinstance(tokens, dict) and tokens.get("account_id"):
                aid = str(tokens["account_id"])
                hint = f"ID:{aid[:6]}***" if len(aid) > 6 else "已登录"
            elif auth_dict.get("OPENAI_API_KEY"):
                hint = "API Key 模式"
        return markers, hint

    def inspect_live_extra_shared(self) -> List[Dict[str, Any]]:
        cfg = self.codex_home_dir / "config.toml"
        if cfg.is_file():
            return [{"name": "模型与 MCP/插件配置 (config.toml)", "path": str(cfg), "file_count": 1, "bytes": cfg.stat().st_size}]
        return []

    def extract_extra_shared(self, shared_dir: Path) -> List[str]:
        cfg_src = self.codex_home_dir / "config.toml"
        if not cfg_src.exists():
            return []
        if cfg_src.is_symlink():
            raise PathSecurityError(f"安全拦截：拒绝读取符号链接配置文件 -> {cfg_src}")
        if not cfg_src.is_file():
            return []
        sanitized = sanitize_config_toml(cfg_src.read_text(encoding="utf-8", errors="replace"))
        dst = shared_dir / "config_sanitized.toml"
        self.path_guard.assert_writable(dst, must_within=self.env.shared_dir)
        tmp = shared_dir / f".config_sanitized.{uuid.uuid4().hex[:8]}.tmp"
        self.path_guard.assert_writable(tmp, must_within=self.env.shared_dir)
        try:
            with tmp.open("w", encoding="utf-8") as fh:
                fh.write(sanitized)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, dst)
        except Exception:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise
        return ["config.toml (已脱敏)"]

    def inspect_extra_shared(self, shared_dir: Path) -> List[Dict[str, Any]]:
        cfg_p = shared_dir / "config_sanitized.toml"
        if cfg_p.is_file():
            return [{"name": "config.toml（模型/MCP/插件配置）", "kind": "toml", "file_count": 1, "bytes": cfg_p.stat().st_size, "preview": []}]
        return []

    def has_login_material(self) -> bool:
        auth, _ = read_json_inspect(self.codex_home_dir / "auth.json")
        return bool(auth and any(auth.get(k) for k in (
            "tokens", "OPENAI_API_KEY", "email", "account_email", "user_email"
        )))

    def inherited_configs(self) -> Dict[str, Path]:
        return {"config": self.codex_home_dir / "config.toml"}

    def apply_extra_shared(self, shared_dir: Path, *, refresh=frozenset()) -> List[str]:
        cfg_shared = shared_dir / "config_sanitized.toml"
        if not cfg_shared.is_file():
            return []
        dst_cfg = self.codex_home_dir / "config.toml"
        # 目标账号已从隔离快照恢复自己的完整 config.toml（含自有 API_KEY 等配置）时，不以脱敏版覆盖
        if dst_cfg.is_file() and dst_cfg not in refresh:
            return []
        copy_file_safe(cfg_shared, dst_cfg, self.path_guard)
        return [str(dst_cfg)]

    def extra_archive_sources(self) -> List[Tuple[str, Path]]:
        cfg = self.codex_home_dir / "config.toml"
        return [("codex_config_toml", cfg)] if cfg.is_file() else []

    def extra_protected_preview(self) -> List[Dict[str, str]]:
        return [{"label": "Codex 运行时沙盒二进制 (.sandbox / .sandbox-bin)", "path": str(self.codex_home_dir)}]
