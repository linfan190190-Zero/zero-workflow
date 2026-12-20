"""Client discovery and explicit interactive sign-in. Probes never submit prompts."""
from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
import os
from pathlib import Path

from . import clients, discovery, __version__
from .client_runtime import PLATFORMS, active_profile, cli_environment
from .errors import ZeroWorkflowError

_HINTS = (
    "在终端运行 codex login，按提示完成授权后重新检测。",
    "在终端运行 claude auth login，按提示完成授权后重新检测。",
    "在终端运行 agy login，按提示登录后重新检测。",
)
_locks = [threading.Lock() for _ in _HINTS]
_cache = {}
# Keep handles, not PIDs. Only an owned, profile-specific sign-in may be cancelled.
_pending_logins = [{} for _ in _HINTS]
_PROCESS = dict(encoding="utf-8", errors="replace", shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _status(state="unknown", method="", email=None):
    """Expose only an explicit account email to the authenticated local panel."""
    address = ""
    if state == "in" and isinstance(email, str) and len(email) <= 254:
        if re.fullmatch(r"[\w.+-]{1,64}@[\w-]+(?:\.[\w-]+)+", email):
            address = email
    return dict(state=state, method=method, label="", email=address)


def _failure(message, returncode=None):
    text = (message or "").lower()
    if "expired" in text or "已过期" in text:
        return _status("expired")
    if any(v in text for v in ("not logged in", "not signed in", "unauthenticated",
                               "please log in", "login required", "please sign in", "未登录")):
        return _status("out")
    if returncode not in (None, 0):
        return _status("error")
    return _status()


def _run(tool, *args, env, timeout=10):
    return subprocess.run([str(tool), *args], cwd=Path.home(), env=env, **_PROCESS,
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)


def _codex_rpc(tool, env):
    """Single stdio session, no threads created in Codex, no request to refresh tokens."""
    with subprocess.Popen([str(tool), "app-server"], cwd=Path.home(), env=env, **_PROCESS,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        def rpc(number, method, params):
            msg = {"method": method, "params": params}
            if number:
                msg["id"] = number
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            if number:
                for line in proc.stdout:
                    event = json.loads(line)
                    if event.get("id") == number:
                        return event.get("result") or {}
                raise OSError("Codex CLI unavailable")

        # Keep stdin open for the responses. Closing the pipe early drops outstanding requests.
        timer = threading.Timer(12, proc.kill)
        timer.start()
        try:
            rpc(1, "initialize", {"clientInfo": {"name": "zerodex", "title": "Zero Dex", "version": __version__}})
            rpc(None, "initialized", {})
            account = rpc(2, "account/read", {"refreshToken": False})
            models = rpc(3, "model/list", {"limit": 100})
            try:
                rate_limits = rpc(4, "account/rateLimits/read", {})
            except (OSError, ValueError):
                rate_limits = {}
            return account, models.get("data", []), rate_limits
        finally:
            try:
                proc.stdin.close()
                proc.wait(timeout=2)
            except (subprocess.TimeoutExpired, OSError):
                proc.kill()
            finally:
                timer.cancel()


def _codex(tool, row, config, env):
    try:
        rpc_result = _codex_rpc(tool, env)
        if len(rpc_result) == 3:
            info, models, rate_limits = rpc_result
        else:
            info, models = rpc_result
            rate_limits = {}
    except (OSError, ValueError, subprocess.SubprocessError):
        info, models, rate_limits = {}, [], {}
    if rate_limits:
        from .quota_parser import parse_codex_rate_limits
        quota = parse_codex_rate_limits(rate_limits)
        if quota.get("available"):
            row["quota"] = quota
    account = info.get("account")
    if isinstance(account, dict) and account.get("type"):
        method = {"chatgpt": "ChatGPT", "apiKey": "API Key", "amazonBedrock": "Amazon Bedrock"}
        row["auth"] = _status("in", method.get(account["type"], "Codex CLI"), account.get("email"))
    elif "account" in info and info.get("requiresOpenaiAuth") is True:
        row["auth"] = _status("out")
    else:
        result = _run(tool, "login", "status", env=env)
        message = result.stdout + result.stderr
        row["auth"] = (_status("in", "ChatGPT" if "chatgpt" in message.lower() else "Codex CLI")
                       if result.returncode == 0 and "logged in" in message.lower() and "not logged" not in message.lower()
                       else _failure(message, result.returncode))
    labels, levels = {}, {}
    for item in models:
        slug = item.get("model") or item.get("id")
        if not slug or item.get("hidden"):
            continue
        labels[slug] = item.get("displayName") or slug
        levels[slug] = [v["reasoningEffort"] for v in item.get("supportedReasoningEfforts", [])
                        if isinstance(v, dict) and isinstance(v.get("reasoningEffort"), str)]
        if item.get("isDefault") and not row["model"]:
            row["model"] = slug
    if labels:
        row.update(models=list(labels), labels=labels, source="Codex CLI 模型列表", efforts_by_model=levels)
    else:
        row["warning"] = "未能获取在线模型，仅显示本机候选。"


def _claude(tool, row, config, env):
    allowed = config.get("allowed_models")
    aliases = {
        "opus": "Claude Opus（别名 · 权限未验证）",
        "sonnet": "Claude Sonnet（别名 · 权限未验证）",
        "haiku": "Claude Haiku（别名 · 权限未验证）",
    }
    models = list(dict.fromkeys(row["models"] + list(aliases))) if allowed is None else allowed
    labels = {key: aliases.get(key, f"{key}（本地配置 · 权限未验证）") for key in models}
    row.update(models=models, labels=labels,
               source="Claude 常用别名（权限未验证，不消耗额度探测）" if allowed is None
               else "Claude 本机允许列表（权限未验证，不消耗额度探测）")
    if allowed is not None and row["model"] not in models:
        row["model"] = ""
    response = _run(tool, "auth", "status", "--json", env=env)
    try:
        data = json.loads(response.stdout)
    except ValueError:
        row["auth"] = _failure(response.stderr + response.stdout, response.returncode)
        return
    if data.get("loggedIn") is True and response.returncode == 0:
        method = {"oauth_token": "OAuth", "claude.ai": "Claude", "api_key": "API Key"}
        kind = data.get("authMethod")
        row["auth"] = _status("in", method.get(kind, "Claude CLI"), data.get("email"))
        if kind == "oauth_token" and (env.get("ANTHROPIC_AUTH_TOKEN") or env.get("CLAUDE_CODE_OAUTH_TOKEN")):
            row["auth"]["source"] = "environment"
            row["auth"]["method"] = "Token"
            row["auth"]["email"] = ""
        elif kind != "api_key" and isinstance(tool, Path) and tool.is_file():
            claude_dir = Path(env.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))
            cred_file = claude_dir / ".credentials.json"
            if cred_file.is_file() or sys.platform == "darwin":
                from .quota_parser import fetch_claude_quota
                proxy = env.get("HTTPS_PROXY") or env.get("HTTP_PROXY") or ""
                quota = fetch_claude_quota(
                    cred_file,
                    proxy_url=proxy,
                    tool=tool,
                    cache_key=str(claude_dir),
                    allow_macos_keychain=(sys.platform == "darwin"),
                )
                if quota.get("available"):
                    row["quota"] = quota
    elif data.get("loggedIn") is False:
        row["auth"] = _status("out")
    elif response.returncode != 0:
        row["auth"] = _failure(response.stderr + response.stdout, response.returncode)


_AGY_USAGE_SUPPORT: dict[str, bool] = {}


def _antigravity(tool, row, config, env):
    parallel = isinstance(tool, Path) and tool.is_file()
    if parallel:
        tool_key = str(tool)
        has_usage = _AGY_USAGE_SUPPORT.get(tool_key)
        if has_usage is None:
            help_text = _run(tool, "--help", env=env)
            has_usage = bool(re.search(r"(?m)^\s*usage\s+Show account quota", help_text.stdout + help_text.stderr))
            _AGY_USAGE_SUPPORT[tool_key] = has_usage
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_models = pool.submit(_run, tool, "models", env=env, timeout=22)
            f_usage = pool.submit(_run, tool, "usage", "--json", env=env, timeout=18) if has_usage else None
            result = f_models.result()
            usage = f_usage.result() if f_usage is not None else None
    else:
        result = _run(tool, "models", timeout=22, env=env)
        usage = None

    labels = discovery.agy_model_labels(result.stdout) if result.returncode == 0 else {}
    if labels:
        row.update(models=list(labels), labels=labels, source="Antigravity CLI 模型列表")
    else:
        row["warning"] = "未能读取 Antigravity 模型列表。"
        row["auth"] = _failure(result.stderr + result.stdout, result.returncode)
        if row["auth"]["state"] in ("out", "expired"):
            return

    if not parallel:
        # 'models' can be cached. Confirm a session separately via the CLI's quota command.
        # Older agy versions may interpret an unknown subcommand as a prompt.
        help_text = _run(tool, "--help", env=env)
        if not re.search(r"(?m)^\s*usage\s+Show account quota", help_text.stdout + help_text.stderr):
            return
        usage = _run(tool, "usage", "--json", timeout=18, env=env)
    elif usage is None:
        return

    if usage.returncode:
        row["auth"] = _failure(usage.stderr + usage.stdout, usage.returncode)
        return
    parsed = json.loads(usage.stdout)
    if parsed.get("status") == "SUCCESS" and parsed.get("command", {}).get("name") == "usage":
        data = parsed["command"].get("data") or {}
        row["auth"] = _status("in", "Antigravity CLI", data.get("email") if isinstance(data, dict) else None)
        from .quota_parser import parse_agy_usage
        quota = parse_agy_usage(parsed)
        if quota.get("available"):
            row["quota"] = quota
    else:
        row["auth"] = _failure(usage.stderr + usage.stdout, 1)


def _probe(index, profile, root=None):
    env = cli_environment(PLATFORMS[index], profile, root=root)
    _, tool = clients._locations(index)
    config = {} if profile.get("login_mode")=="private" else clients.local_models(index)
    default, models = config.get("default_model") or "", config.get("models", [])
    levels = config.get("efforts_by_model", {})
    row = dict(auth=_status(), models=models, model=default, efforts_by_model=levels, labels={},
               source="本机配置或缓存" if models else "暂无模型", warning="", login_hint=_HINTS[index])
    if not tool:
        row.update(auth=_status("missing"), warning="未检测到命令行工具，无法确认协作登录状态。",
                   login_hint="请先安装对应的命令行工具。")
        return row
    try:
        (_codex, _claude, _antigravity)[index](tool, row, config, env)
    except subprocess.TimeoutExpired:
        row["auth"] = _status("error")
        row["warning"] = "命令行查询超时，稍后可重新检测。"
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        row["auth"] = _status("error")
        row["warning"] = "客户端没有返回可识别的信息，请检查命令行版本。"
    if row["auth"]["state"] == "unknown":
        row["login_hint"] = "可先在客户端核对命令行登录状态，随后重新检测。"
        if not row["warning"]:
            row["warning"] = "暂时无法确认命令行登录状态。"
    elif row["auth"]["state"] == "error" and not row["warning"]:
        row["warning"] = "命令行状态检测失败，请稍后重试。"
    return row


def probe(index: int, force: bool = False) -> dict:
    """Serialize only same-provider requests. Shorter retry window after failure."""
    if type(index) is not int or index not in range(len(_locks)):
        raise ZeroWorkflowError("请选择已知的客户端。")
    requested = time.monotonic()
    with _locks[index]:
        profile = active_profile(PLATFORMS[index])
        key = (profile.get("id"), profile.get("proxy_url"))
        stamp, previous, row = _cache.get(index, (0, None, None))
        if row and previous == key and (stamp >= requested or
                    (not force and requested - stamp < (30 if row["warning"] else 300))):
            return deepcopy(row)
        row = _probe(index, profile)
        _cache[index] = (time.monotonic(), key, deepcopy(row))
        return row



def known_email(index):
    """Use only a recent, explicit default CLI identity. Never guess from the desktop."""
    stamp, key, row = _cache.get(index, (0, None, None))
    if row and key == (None, None) and time.monotonic()-stamp < 300:
        return row["auth"].get("email", "")
    return ""


def invalidate_cache(index=None):
    from .quota_parser import clear_quota_cache
    if index is None:
        _cache.clear()
        clear_quota_cache(None)
    else:
        _cache.pop(index, None)
        if 0 <= index < len(PLATFORMS):
            clear_quota_cache(PLATFORMS[index])


def query_profile_quota(index, profile, root, *, active=False, force=False):
    """Fetch real-time quota for the active or standby profile without switching."""
    _, tool = clients._locations(index)
    proxy = str(profile.get("proxy_url") or "")
    from .accounts.quota import fetch_profile_quota
    with _locks[index]:
        return fetch_profile_quota(
            index, profile, root, active=active, tool=tool, proxy_url=proxy, force=force
        )


def verify_profile(index, profile, root):
    with _locks[index]:
        return _probe(index, profile, root)["auth"]


def login_profile(index, profile, root):
    """Only called by the explicit CLI login button, never during discovery."""
    _, tool = clients._locations(index)
    if not tool:
        raise ZeroWorkflowError("未检测到 CLI。请先安装，或直接在桌面客户端登录。")
    args = ("auth", "login") if index == 1 else ("login",)
    with _locks[index]:
        env = cli_environment(PLATFORMS[index], profile, root=root)
        key = (root, profile["id"]) if profile.get("login_mode") == "private" else None
        jobs = _pending_logins[index]
        for old in list(jobs):
            if jobs[old].poll() is not None:
                del jobs[old]
        if key in jobs:
            return {"message": "登录窗口已打开，请在原窗口继续。"}
        if os.name == "nt":
            proc = subprocess.Popen([str(tool), *args], cwd=Path.home(), env=env, shell=False,
                                    creationflags=subprocess.CREATE_NEW_CONSOLE)
            if key:
                jobs[key] = proc
            return {"message": "已打开官方登录程序，请按提示完成授权。"}
        cmd_line = " ".join(shlex.quote(str(p)) for p in (tool, *args))
        if profile.get("login_mode") == "private":
            home_key = "CODEX_HOME" if index == 0 else ("CLAUDE_CONFIG_DIR" if index == 1 else "")
            if home_key and env.get(home_key):
                cmd_line = f"{home_key}={shlex.quote(env[home_key])} {cmd_line}"
        if sys.platform == "darwin":
            escaped = cmd_line.replace("\\", "\\\\").replace('"', '\\"')
            script = f'tell application "Terminal"\nactivate\ndo script "{escaped}"\nend tell'
            subprocess.Popen(["/usr/bin/osascript", "-e", script], cwd=Path.home(), shell=False)
            return {"message": "已在 macOS 终端打开官方登录程序，请按提示完成授权。"}
        for term, flag in (("x-terminal-emulator", "-e"), ("gnome-terminal", "--"), ("konsole", "-e"), ("xfce4-terminal", "-e")):
            term_bin = shutil.which(term)
            if term_bin:
                subprocess.Popen([term_bin, flag, str(tool), *args], cwd=Path.home(), env=env, shell=False)
                return {"message": "已在终端打开官方登录程序，请按提示完成授权。"}
        raise ZeroWorkflowError(f"未检测到图形终端，请手动在终端执行：{_HINTS[index]}")

@contextmanager
def prepare_profile_removal(index, profile, root):
    """Serialize with in-flight CLI probes until the private directory is detached."""
    if profile.get("login_mode") != "private":
        yield
        return
    with _locks[index]:
        key = (root, profile["id"])
        jobs = _pending_logins[index]
        proc = jobs.get(key)
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                if proc.poll() is None:
                    raise ZeroWorkflowError("请关闭该账号的登录窗口后重试。") from None
            del jobs[key]
        yield


_LOGOUT_ARGS = (("logout",), ("auth", "logout"), ("logout",))


def logout_profile(index, profile, root, expected_email):
    """Only sign out the explicitly selected CLI, never manipulate desktop credentials."""
    with _locks[index]:
        _, tool = clients._locations(index)
        if not tool:
            raise ZeroWorkflowError("未安装命令行工具。")
        env = cli_environment(PLATFORMS[index], profile, root=root)
        _cache.pop(index, None)
        auth = _probe(index, profile, root)["auth"]
        if auth["state"] == "out":
            return "out"
        if auth["state"] not in ("in", "expired"):
            raise ZeroWorkflowError("无法核对当前登录，已取消退出。")
        if auth.get("source") == "environment":
            raise ZeroWorkflowError("CLI 使用环境变量中的令牌，退出登录不会停用它。")
        if (auth.get("email") or "").casefold() != expected_email.casefold():
            raise ZeroWorkflowError("登录账号已变化，请刷新后重试。")
        if auth.get("method") == "API Key":
            raise ZeroWorkflowError("此登录由 API 密钥提供，请在密钥来源处管理。")
        try:
            result = _run(tool, *_LOGOUT_ARGS[index], env=env, timeout=20)
        except (OSError, subprocess.SubprocessError):
            raise ZeroWorkflowError("退出命令未完成，请刷新登录状态。") from None
        state = _probe(index, profile, root)["auth"]["state"]
        if state != "out" and result.returncode:
            raise ZeroWorkflowError("退出命令未成功，请在官方 CLI 中核对。")
        return state
