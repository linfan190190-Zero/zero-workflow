"""User-local CLI execution context. Project bindings never contain identities or routes."""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from .errors import ZeroWorkflowError
from .paths import read_json

PLATFORMS = ("codex", "claude", "antigravity")
HOME_KEYS = {"codex": "CODEX_HOME", "claude": "CLAUDE_CONFIG_DIR"}


def data_directory():
    custom = (os.getenv("ZERO_BOX_DATA_DIR") or os.getenv("ZEROBOX_DATA_DIR") or "").strip()
    if custom:
        path = Path(custom).expanduser()
        if not path.is_absolute():
            raise ZeroWorkflowError("请使用完整的账号数据目录路径。")
        return path.resolve()
    if os.name == "nt":
        return Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData/Local") / "ZeroBox"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/ZeroBox"
    return Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share") / "zero-box"


def proxy_address(value):
    if value == "":
        return ""
    try:
        if isinstance(value, str) and len(value) <= 300 and re.fullmatch(
                r"(?:http|socks5)://(?:[a-zA-Z0-9._-]+|\[[0-9a-fA-F:]+\]):[0-9]{1,5}/?", value):
            if urlsplit(value).port:
                return value.rstrip("/")
    except ValueError:
        pass
    raise ZeroWorkflowError("请填写 HTTP 或 SOCKS5 代理地址和端口，不要包含密码或路径。")


def active_profile(pid):
    path = data_directory() / "state.json"
    if not path.exists():
        return {}
    if path.is_symlink() or path.stat().st_size > 4 * 1024 * 1024:
        raise ZeroWorkflowError("无法核对当前账号，请检查本机账号数据。")
    state = read_json(path)
    if state.get("schema_version") != 2:
        raise ZeroWorkflowError("请先检查账号文件版本。")
    platform = state.get("platforms", {}).get(pid, {})
    return next((r for r in platform.get("accounts", [])
                 if r.get("id") == platform.get("active_account_id") and r.get("login_mode")), {})


def profile_dir(root, pid, row):
    ident = row.get("id", "")
    if pid not in HOME_KEYS or not re.fullmatch(r"[a-z0-9_-]{1,48}", ident):
        raise ZeroWorkflowError("账号记录无效，请重新选择。")
    path = root / "profiles" / pid / ident / "cli"
    if path.resolve() != path.absolute():
        raise ZeroWorkflowError("账号目录已被重定向，无法使用。")
    return path


def cli_environment(pid, row=None, *, root=None):
    """Build a per-child environment. Do not write to the user's system settings."""
    env = os.environ.copy()
    if row is None:
        row = active_profile(pid)
    if row.get("login_mode") == "private":
        path = profile_dir(root or data_directory(), pid, row)
        if not path.is_dir():
            raise ZeroWorkflowError("该账号的本地登录目录不可用，请重新登录。")
        env[HOME_KEYS[pid]] = str(path)
        for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL") if pid=="codex" else (
                "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_BASE_URL"):
            env.pop(key, None)
    proxy = proxy_address(row.get("proxy_url", ""))
    if proxy:
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = proxy
    return env
