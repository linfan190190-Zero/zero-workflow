"""Zero-token real-time quota readers for Codex, Claude Code, and Antigravity.

Reuses standalone parsers from `zero_workflow.quota_parser` and adds standby-slot
lookup for Zero Dex multi-account views.
"""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from typing import Any

from .. import __version__
from ..quota_parser import (
    _https_get_json,
    clear_quota_cache,
    empty_quota,
    fetch_claude_quota as _fetch_claude_quota_impl,
    parse_agy_usage,
    parse_claude_usage,
    parse_codex_rate_limits,
)

_PROCESS = dict(
    encoding="utf-8",
    errors="replace",
    shell=False,
    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
)


def fetch_claude_quota(
    cred_path: Path,
    *,
    proxy_url: str = "",
    tool: Path | None = None,
    cache_key: str = "default",
    force: bool = False,
    allow_macos_keychain: bool = False,
) -> dict[str, Any]:
    """Query Claude OAuth usage via shared quota_parser (honoring local module patches)."""
    return _fetch_claude_quota_impl(
        cred_path,
        proxy_url=proxy_url,
        tool=tool,
        cache_key=cache_key,
        force=force,
        allow_macos_keychain=allow_macos_keychain,
        http_get=_https_get_json,
    )


def fetch_codex_quota_via_rpc(tool: Path, env: dict[str, str]) -> dict[str, Any]:
    """Query Codex rate limits using an isolated `codex app-server` stdio session."""
    try:
        with subprocess.Popen(
            [str(tool), "app-server"],
            cwd=Path.home(),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            **_PROCESS,
        ) as proc:
            def rpc(num: int | None, method: str, params: dict[str, Any]) -> dict[str, Any]:
                msg: dict[str, Any] = {"method": method, "params": params}
                if num is not None:
                    msg["id"] = num
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()
                if num is None:
                    return {}
                for line in proc.stdout:
                    ev = json.loads(line)
                    if ev.get("id") == num:
                        return ev.get("result") or {}
                return {}

            timer = threading.Timer(12, proc.kill)
            timer.start()
            try:
                rpc(1, "initialize", {"clientInfo": {"name": "zerodex", "title": "Zero Dex", "version": __version__}})
                rpc(None, "initialized", {})
                result = rpc(2, "account/rateLimits/read", {})
                return parse_codex_rate_limits(result)
            finally:
                try:
                    if proc.stdin:
                        proc.stdin.close()
                    proc.wait(timeout=2)
                except (subprocess.TimeoutExpired, OSError):
                    proc.kill()
                finally:
                    timer.cancel()
    except (OSError, ValueError, subprocess.SubprocessError):
        return empty_quota("未能读取 Codex 实时额度", source="codex_rpc")


def fetch_agy_quota(tool: Path, env: dict[str, str]) -> dict[str, Any]:
    """Query Antigravity quota via `agy usage --json`."""
    try:
        proc = subprocess.run(
            [str(tool), "usage", "--json"],
            cwd=Path.home(),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=18,
            **_PROCESS,
        )
        if proc.returncode != 0:
            return empty_quota("未能读取 Antigravity 额度", source="agy_cli")
        parsed = json.loads(proc.stdout)
        return parse_agy_usage(parsed)
    except (OSError, ValueError, subprocess.SubprocessError):
        return empty_quota("未能读取 Antigravity 额度", source="agy_cli")


def _find_slot_codex_auth(data_root: Path, account_id: str) -> Path | None:
    slot = data_root / "profiles" / "codex" / account_id
    for candidate in (
        slot / "items" / "codex_home__auth.json",
        slot / "cli" / "auth.json",
    ):
        if candidate.is_file() and not candidate.is_symlink():
            return candidate
    return None


def _find_slot_claude_creds(data_root: Path, account_id: str) -> Path | None:
    slot = data_root / "profiles" / "claude" / account_id
    for candidate in (
        slot / "items" / "claude_home__.credentials.json",
        slot / "macos_keychain.json",
        slot / "cli" / ".credentials.json",
    ):
        if candidate.is_file() and not candidate.is_symlink():
            return candidate
    return None


def fetch_profile_quota(
    index: int,
    profile: dict[str, Any],
    data_root: Path,
    *,
    active: bool,
    tool: Path | None,
    proxy_url: str = "",
    force: bool = False,
) -> dict[str, Any]:
    """Fetch live quota for either the active account or a standby slot without switching."""
    pid = ("codex", "claude", "antigravity")[index]
    account_id = str(profile.get("id") or "default")

    def _base_env() -> dict[str, str]:
        env = os.environ.copy()
        if proxy_url:
            for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                env[k] = env[k.lower()] = proxy_url
        return env

    if pid == "codex":
        if not tool:
            return empty_quota("未安装 Codex CLI", source="codex_rpc")
        if active:
            return fetch_codex_quota_via_rpc(tool, _base_env())
        auth_file = _find_slot_codex_auth(data_root, account_id)
        if not auth_file:
            return empty_quota("备用账号尚未保存登录快照", source="codex_rpc")
        with tempfile.TemporaryDirectory(prefix="zd-codex-q-") as tmp:
            tmp_dir = Path(tmp)
            shutil.copy2(auth_file, tmp_dir / "auth.json")
            env = _base_env()
            env["CODEX_HOME"] = str(tmp_dir)
            for k in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"):
                env.pop(k, None)
            return fetch_codex_quota_via_rpc(tool, env)

    if pid == "claude":
        if active:
            claude_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))
            cred_path = claude_dir / ".credentials.json"
            return fetch_claude_quota(
                cred_path,
                proxy_url=proxy_url,
                tool=tool,
                cache_key=account_id,
                force=force,
                allow_macos_keychain=True,
            )
        found = _find_slot_claude_creds(data_root, account_id)
        if not found:
            return empty_quota("备用账号尚未保存 OAuth 凭据", source="claude_oauth")
        return fetch_claude_quota(found, proxy_url=proxy_url, tool=tool, cache_key=account_id, force=force)

    # Antigravity: only live active session can be queried directly via agy CLI.
    if active:
        if not tool:
            return empty_quota("未安装 Antigravity CLI", source="agy_cli")
        return fetch_agy_quota(tool, _base_env())

    cached = profile.get("quota")
    if isinstance(cached, dict) and cached.get("available"):
        res = deepcopy(cached)
        res["cached"] = True
        res["live"] = False
        res["stale_reason"] = "standby_cached"
        return res
    return empty_quota("切换后自动刷新该账号额度", source="agy_cli")
