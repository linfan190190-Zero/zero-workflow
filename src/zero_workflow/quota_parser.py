"""Standalone zero-token quota parsers and Claude OAuth quota reader.

Lives outside `zero_workflow.accounts` so project-embedded Skill panels (which exclude
account management modules) can still probe Codex, Claude Code, and Antigravity without
ImportError, while isolating per-token caches across account switches.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import http.client
import json
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

_CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
_CLAUDE_BETA_HEADER = "oauth-2025-04-20"
_CLAUDE_USER_AGENT = "claude-code/2.1.337"

_CACHE_LOCK = threading.Lock()
_QUOTA_CACHE: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
_CLAUDE_VERSION_CACHE: tuple[float, str] = (0.0, "")

_PROCESS = dict(
    encoding="utf-8",
    errors="replace",
    shell=False,
    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clamp_pct(value: Any) -> int | None:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num:  # NaN
        return None
    return max(0, min(100, int(round(num))))


def _iso_from_epoch(value: Any) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return ""
    if num <= 0:
        return ""
    if num > 1e11:
        num = num / 1000.0
    try:
        return datetime.fromtimestamp(num, timezone.utc).isoformat(timespec="seconds")
    except (OSError, OverflowError, ValueError):
        return ""


def _normalize_iso(value: Any) -> str:
    if isinstance(value, (int, float)):
        return _iso_from_epoch(value)
    if not isinstance(value, str) or not value.strip():
        return ""
    text = value.strip()
    if text.isdigit():
        return _iso_from_epoch(int(text))
    try:
        cleaned = text.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
    except ValueError:
        return ""


def _format_plan(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return ""
    cleaned = raw.strip()
    mapping = {
        "free": "Free",
        "plus": "Plus",
        "pro": "Pro",
        "max": "Max",
        "team": "Team",
        "enterprise": "Enterprise",
        "edu": "Edu",
        "default_claude_max_5x": "Max 5x",
        "default_claude_max_20x": "Max 20x",
        "default_claude_pro": "Pro",
    }
    return mapping.get(cleaned.lower(), cleaned[:24])


def empty_quota(error: str = "", source: str = "") -> dict[str, Any]:
    return {
        "available": False,
        "plan": "",
        "windows": [],
        "fetched_at": _utc_now_iso(),
        "source": source,
        "cached": False,
        "live": False,
        "error": error,
    }


def parse_codex_rate_limits(payload: Any) -> dict[str, Any]:
    """Parse Codex `account/rateLimits/read` JSON-RPC result."""
    if not isinstance(payload, dict):
        return empty_quota(source="codex_rpc")
    rl = payload.get("rateLimits")
    if not isinstance(rl, dict):
        by_id = payload.get("rateLimitsByLimitId")
        if isinstance(by_id, dict) and by_id:
            rl = by_id.get("codex") or next((v for v in by_id.values() if isinstance(v, dict)), None)
    if not isinstance(rl, dict):
        return empty_quota(source="codex_rpc")

    windows: list[dict[str, Any]] = []

    def add_window(obj: Any, default_id: str, default_win: str, default_label: str) -> None:
        if not isinstance(obj, dict):
            return
        used = _clamp_pct(obj.get("usedPercent"))
        if used is None:
            return
        mins = obj.get("windowDurationMins")
        win = default_win
        label = default_label
        if isinstance(mins, (int, float)) and mins > 0:
            if mins <= 420:
                win, label = "5h", "5 小时"
            elif mins >= 7200:
                win, label = "7d", "周限额"
            else:
                hours = max(1, int(round(mins / 60)))
                win, label = f"{hours}h", f"{hours} 小时"
        windows.append({
            "id": default_id,
            "group": "",
            "window": win,
            "label": label,
            "used_pct": used,
            "remaining_pct": 100 - used,
            "resets_at": _iso_from_epoch(obj.get("resetsAt")),
        })

    add_window(rl.get("primary"), "5h", "5h", "5 小时")
    add_window(rl.get("secondary"), "7d", "7d", "周限额")
    plan = _format_plan(rl.get("planType"))

    if not windows:
        return empty_quota(source="codex_rpc")

    return {
        "available": True,
        "plan": plan,
        "windows": windows,
        "fetched_at": _utc_now_iso(),
        "source": "codex_rpc",
        "cached": False,
        "live": True,
        "error": "",
    }


def parse_agy_usage(payload: Any) -> dict[str, Any]:
    """Parse `agy usage --json` output into normalized quota windows."""
    if not isinstance(payload, dict):
        return empty_quota(source="agy_cli")
    cmd = payload.get("command")
    data = cmd.get("data") if isinstance(cmd, dict) else None
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        return empty_quota(source="agy_cli")

    windows: list[dict[str, Any]] = []
    for grp in groups:
        if not isinstance(grp, dict):
            continue
        raw_name = str(grp.get("name") or "").strip()
        short_group = (
            "Gemini" if raw_name.lower().startswith("gemini")
            else "Claude/GPT" if "claude" in raw_name.lower() or "gpt" in raw_name.lower()
            else raw_name[:20]
        )
        buckets = grp.get("buckets")
        if not isinstance(buckets, list):
            continue
        for b in buckets:
            if not isinstance(b, dict):
                continue
            frac = b.get("remaining_fraction")
            if frac is None:
                continue
            try:
                rem = max(0, min(100, int(round(float(frac) * 100))))
            except (TypeError, ValueError):
                continue
            win_raw = str(b.get("window") or "").lower()
            win = "7d" if "week" in win_raw or "7d" in win_raw else "5h"
            label = "周限额" if win == "7d" else "5 小时"
            windows.append({
                "id": str(b.get("id") or f"{short_group}-{win}"),
                "group": short_group,
                "window": win,
                "label": f"{short_group} {label}" if short_group else label,
                "used_pct": 100 - rem,
                "remaining_pct": rem,
                "resets_at": _normalize_iso(b.get("reset_time")),
            })

    windows.sort(key=lambda w: (0 if w["group"] == "Gemini" else 1, 0 if w["window"] == "5h" else 1))

    if not windows:
        return empty_quota(source="agy_cli")

    return {
        "available": True,
        "plan": "",
        "windows": windows,
        "fetched_at": _utc_now_iso(),
        "source": "agy_cli",
        "cached": False,
        "live": True,
        "error": "",
    }


def parse_claude_usage(payload: Any, plan: str = "") -> dict[str, Any]:
    """Parse Anthropic `/api/oauth/usage` JSON payload."""
    if not isinstance(payload, dict):
        return empty_quota(source="claude_oauth")

    windows: list[dict[str, Any]] = []
    specs = (
        ("five_hour", "5h", "5h", "5 小时", ""),
        ("seven_day", "7d", "7d", "周限额", ""),
        ("seven_day_sonnet", "7d_sonnet", "7d", "Sonnet 周限", "Sonnet"),
        ("seven_day_opus", "7d_opus", "7d", "Opus 周限", "Opus"),
    )
    for key, wid, win, label, grp in specs:
        block = payload.get(key)
        if not isinstance(block, dict):
            continue
        used = _clamp_pct(block.get("utilization"))
        if used is None:
            continue
        windows.append({
            "id": wid,
            "group": grp,
            "window": win,
            "label": label,
            "used_pct": used,
            "remaining_pct": 100 - used,
            "resets_at": _normalize_iso(block.get("resets_at")),
        })

    if not windows:
        return empty_quota(source="claude_oauth")

    return {
        "available": True,
        "plan": _format_plan(plan),
        "windows": windows,
        "fetched_at": _utc_now_iso(),
        "source": "claude_oauth",
        "cached": False,
        "live": True,
        "error": "",
    }


def _parse_claude_cred_payload(raw: Any) -> tuple[str, str]:
    if not isinstance(raw, dict):
        return "", ""
    oauth = raw.get("claudeAiOauth")
    if not isinstance(oauth, dict):
        return "", ""
    token = str(oauth.get("accessToken") or "").strip()
    plan = str(oauth.get("subscriptionType") or oauth.get("rateLimitTier") or "").strip()
    expires_at = oauth.get("expiresAt")
    if isinstance(expires_at, (int, float)) and expires_at > 0:
        exp_sec = expires_at / 1000.0 if expires_at > 1e11 else float(expires_at)
        if exp_sec < time.time() - 60:
            return "", plan
    return token, plan


def _read_macos_claude_keychain() -> tuple[str, str]:
    """Read Claude Code OAuth credential JSON from macOS Keychain (never logged/exposed)."""
    if sys.platform != "darwin" or not shutil.which("security"):
        return "", ""
    try:
        proc = subprocess.run(
            ["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if proc.returncode != 0 or not (proc.stdout or "").strip():
            return "", ""
        raw = json.loads(proc.stdout.strip())
        return _parse_claude_cred_payload(raw)
    except (OSError, ValueError, subprocess.SubprocessError):
        return "", ""


def _read_claude_credentials(cred_path: Path, *, allow_macos_keychain: bool = False) -> tuple[str, str]:
    """Return (access_token, plan_hint) from file or macOS Keychain without leaking secrets."""
    try:
        if cred_path.is_file() and not cred_path.is_symlink():
            raw = json.loads(cred_path.read_text(encoding="utf-8", errors="replace"))
            token, plan = _parse_claude_cred_payload(raw)
            if token:
                return token, plan
    except (OSError, ValueError):
        pass
    if allow_macos_keychain:
        return _read_macos_claude_keychain()
    return "", ""


def _claude_user_agent(tool: Path | None) -> str:
    global _CLAUDE_VERSION_CACHE
    now = time.monotonic()
    if _CLAUDE_VERSION_CACHE[1] and now - _CLAUDE_VERSION_CACHE[0] < 3600:
        return _CLAUDE_VERSION_CACHE[1]
    ua = _CLAUDE_USER_AGENT
    if tool:
        try:
            proc = subprocess.run(
                [str(tool), "--version"],
                cwd=Path.home(),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=4,
                **_PROCESS,
            )
            if proc.returncode == 0:
                first = (proc.stdout or "").strip().split()
                if first and any(ch.isdigit() for ch in first[0]):
                    ua = f"claude-code/{first[0]}"
        except (OSError, subprocess.SubprocessError):
            pass
    _CLAUDE_VERSION_CACHE = (now, ua)
    return ua


def _open_proxied_socket_fallback(proxy_url: str, target_host: str, target_port: int, timeout: float) -> socket.socket:
    """Minimal HTTP CONNECT / SOCKS5 tunnel when accounts.core.network is unavailable."""
    parsed = urlsplit(proxy_url if "://" in proxy_url else f"http://{proxy_url}")
    scheme = (parsed.scheme or "http").lower()
    p_host = parsed.hostname or ""
    p_port = parsed.port or (1080 if scheme.startswith("socks") else 8080)
    sock = socket.create_connection((p_host, p_port), timeout=timeout)
    sock.settimeout(timeout)
    try:
        if scheme in ("socks5", "socks5h"):
            sock.sendall(b"\x05\x01\x00")
            ver = sock.recv(2)
            if len(ver) != 2 or ver[0] != 5 or ver[1] != 0:
                raise OSError("SOCKS5 handshake failed")
            host_b = target_host.encode("idna")
            sock.sendall(b"\x05\x01\x00\x03" + bytes([len(host_b)]) + host_b + struct.pack("!H", target_port))
            hdr = sock.recv(4)
            if len(hdr) != 4 or hdr[1] != 0:
                raise OSError("SOCKS5 connect rejected")
            atyp = hdr[3]
            if atyp == 1:
                sock.recv(6)
            elif atyp == 3:
                ln = sock.recv(1)[0]
                sock.recv(ln + 2)
            elif atyp == 4:
                sock.recv(18)
            return sock
        req = f"CONNECT {target_host}:{target_port} HTTP/1.1\r\nHost: {target_host}:{target_port}\r\n\r\n".encode("ascii")
        sock.sendall(req)
        buf = b""
        while b"\r\n\r\n" not in buf and len(buf) < 8192:
            chunk = sock.recv(1024)
            if not chunk:
                break
            buf += chunk
        first_line = buf.split(b"\r\n", 1)[0]
        if b" 200" not in first_line:
            raise OSError("HTTP proxy CONNECT failed")
        return sock
    except Exception:
        sock.close()
        raise


def _https_get_json(url: str, headers: dict[str, str], proxy_url: str = "", timeout: float = 8.0) -> tuple[int, Any]:
    """Direct or HTTP/SOCKS5 proxied HTTPS GET returning (status_code, parsed_json)."""
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    port = parsed.port or 443
    path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    ctx = ssl.create_default_context()

    raw_sock = None
    conn: http.client.HTTPSConnection | None = None
    try:
        if proxy_url:
            try:
                from .accounts.core.network import NetworkGuard
                sock = NetworkGuard()._open_proxied_socket(proxy_url, host, port, timeout)
            except ModuleNotFoundError:
                sock = _open_proxied_socket_fallback(proxy_url, host, port, timeout)
            raw_sock = ctx.wrap_socket(sock, server_hostname=host)
            raw_sock.settimeout(timeout)
            conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
            conn.sock = raw_sock
        else:
            conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        body = resp.read(256 * 1024).decode("utf-8", errors="replace")
        try:
            data = json.loads(body) if body.strip() else {}
        except ValueError:
            data = {}
        return resp.status, data
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
        elif raw_sock is not None:
            try:
                raw_sock.close()
            except OSError:
                pass


def fetch_claude_quota(
    cred_path: Path,
    *,
    proxy_url: str = "",
    tool: Path | None = None,
    cache_key: str = "default",
    force: bool = False,
    allow_macos_keychain: bool = False,
    http_get=None,
) -> dict[str, Any]:
    """Query Claude OAuth usage with per-token fingerprint caching to prevent cross-account bleed."""
    token, plan = _read_claude_credentials(cred_path, allow_macos_keychain=allow_macos_keychain)
    if not token:
        return empty_quota("未找到有效 OAuth 凭据或已过期", source="claude_oauth")

    token_fp = hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]
    key = ("claude", cache_key, token_fp)
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _QUOTA_CACHE.get(key)
        if cached:
            age = now - cached[0]
            min_age = 15.0 if force else 180.0
            if age < min_age:
                res = deepcopy(cached[1])
                res["cached"] = True
                res["live"] = False
                return res

    headers = {
        "Authorization": f"Bearer {token}",
        "anthropic-beta": _CLAUDE_BETA_HEADER,
        "User-Agent": _claude_user_agent(tool),
        "Accept": "application/json",
    }
    getter = http_get or _https_get_json
    try:
        status, data = getter(_CLAUDE_USAGE_URL, headers, proxy_url=proxy_url, timeout=8.0)
    except OSError:
        return empty_quota("无法连接额度服务，请检查网络或代理", source="claude_oauth")

    if status == 429:
        with _CACHE_LOCK:
            cached = _QUOTA_CACHE.get(key)
            if cached and cached[1].get("available"):
                res = deepcopy(cached[1])
                res["cached"] = True
                res["live"] = False
                res["error"] = "查询过于频繁，显示最近缓存"
                return res
        return empty_quota("额度接口频率受限，请稍后再试", source="claude_oauth")
    if status in (401, 403):
        return empty_quota("登录凭据已过期，请重新登录", source="claude_oauth")
    if status != 200:
        return empty_quota(f"额度查询失败（HTTP {status}）", source="claude_oauth")

    result = parse_claude_usage(data, plan=plan)
    if result.get("available"):
        with _CACHE_LOCK:
            _QUOTA_CACHE[key] = (time.monotonic(), deepcopy(result))
    return result


def clear_quota_cache(pid: str | None = None) -> None:
    with _CACHE_LOCK:
        if pid is None:
            _QUOTA_CACHE.clear()
        else:
            for k in list(_QUOTA_CACHE):
                if k[0] == pid:
                    del _QUOTA_CACHE[k]
