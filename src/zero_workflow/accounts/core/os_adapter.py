"""唯一跨平台 OS 能力适配层（Windows / macOS / Linux）。

架构约束：
- 全仓库所有 OS 专属系统调用（winreg、ctypes、powershell、cmdkey、ps、scutil、security、secret-tool、
  文件管理器打开）统一收敛于本模块，严禁散落到 core/store.py 或 core/network.py。
- Fail-Closed 原则：进程或凭据探测发生执行错误时明确抛出异常，绝不静默返回空列表伪报“安全”。
- 诚实能力宣告：目标系统缺少底层工具时通过 capabilities 显式标记 supported=False，绝不空跑假装成功。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

try:
    import ctypes
    import winreg
except ImportError:  # pragma: no cover - non-Windows
    ctypes = None
    winreg = None


class ProcessProbeError(RuntimeError):
    """进程卫士探测失败时抛出（Fail-Closed，严禁假装 0 进程安全放行）。"""


class CredentialProbeError(RuntimeError):
    """系统凭据探测失败时抛出。"""


def parse_windows_process_json(
    raw_stdout: str,
    *,
    exact_names: List[str],
    patterns: List[str],
    self_pids: set[int],
    self_entrypoint: Optional[str] = None,
) -> List[Dict[str, Any]]:
    raw = (raw_stdout or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProcessProbeError(f"Windows 进程列表 JSON 解析失败：{exc}") from exc
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ProcessProbeError("Windows 进程列表返回结构异常")

    exact_lower = {name.lower() for name in exact_names}
    ep_lower = (self_entrypoint or "").lower()
    matched: List[Dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        pid = item.get("ProcessId")
        if not isinstance(pid, int) or pid in self_pids:
            continue
        name = str(item.get("Name") or "")
        cmdline = str(item.get("CommandLine") or "")
        name_l = name.lower()
        cmd_l = cmdline.lower()

        # 精确跳过本工具自身进程与本次 CIM 查询命令，绝不用宽泛目录名误杀用户在 zero-box 目录里打开的 CLI
        if "get-ciminstance win32_process" in cmd_l:
            continue
        if ep_lower and ep_lower in cmd_l and name_l in ("python.exe", "py.exe", "cmd.exe"):
            continue

        hit = False
        reason = ""
        if name_l in exact_lower:
            hit = True
            reason = "客户端进程"
        elif name_l in ("node.exe", "cmd.exe", "pwsh.exe", "powershell.exe") and patterns:
            for pat in patterns:
                if pat in cmd_l:
                    hit = True
                    reason = "CLI 进程"
                    break
        if hit:
            matched.append({"pid": pid, "name": name, "reason": reason, "cmdline_preview": cmdline[:140]})
    return matched


def parse_posix_process_lines(
    raw_stdout: str,
    *,
    exact_names: List[str],
    patterns: List[str],
    self_pids: set[int],
    self_entrypoint: Optional[str] = None,
) -> List[Dict[str, Any]]:
    exact_lower = {name.lower().removesuffix(".exe") for name in exact_names}
    ep_lower = (self_entrypoint or "").lower()
    matched: List[Dict[str, Any]] = []
    for line in (raw_stdout or "").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) < 2:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        if pid in self_pids:
            continue
        args = parts[1].strip()
        args_l = args.lower()
        first_token = args.split(None, 1)[0]
        first_base = Path(first_token).name.lower()

        if ep_lower and ep_lower in args_l and "python" in first_base:
            continue

        # 兼容 macOS 含空格的 .app/Contents/MacOS/<Name> 路径以及普通可执行名
        matched_exact = first_base in exact_lower or any(
            f"/macos/{name}" in args_l and (args_l.endswith(f"/macos/{name}") or f"/macos/{name} " in args_l)
            for name in exact_lower
        )
        matched_pattern = any(pat in args_l for pat in patterns)
        if matched_exact or matched_pattern:
            display_name = first_base
            if matched_exact and first_base not in exact_lower:
                for name in exact_lower:
                    if f"/macos/{name}" in args_l:
                        display_name = name
                        break
            matched.append(
                {
                    "pid": pid,
                    "name": display_name,
                    "reason": "客户端进程" if matched_exact else "CLI 进程",
                    "cmdline_preview": args[:140],
                }
            )
    return matched


class ProcessGuard:
    """跨平台 Fail-Closed 进程卫士。"""

    def __init__(
        self,
        *,
        lister: Optional[Callable[[List[str], List[str]], List[Dict[str, Any]]]] = None,
        killer: Optional[Callable[[List[int], bool], Dict[str, Any]]] = None,
        self_entrypoint: Optional[Path] = None,
        platform_name: Optional[str] = None,
    ) -> None:
        self._custom_lister = lister
        self._custom_killer = killer
        self._self_entrypoint = str(self_entrypoint.resolve()) if self_entrypoint else None
        self._platform = platform_name or sys.platform

    def _self_pids(self) -> set[int]:
        pids = {os.getpid()}
        try:
            pids.add(os.getppid())
        except OSError:
            pass
        return pids

    def list_matching_processes(
        self,
        exact_names: List[str],
        cmdline_patterns: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        patterns = [p.lower() for p in (cmdline_patterns or []) if p]
        if self._custom_lister is not None:
            return self._custom_lister(exact_names, patterns)
        if self._platform.startswith("win"):
            return self._list_windows(exact_names, patterns)
        return self._list_posix(exact_names, patterns)

    def _list_windows(self, exact_names: List[str], patterns: List[str]) -> List[Dict[str, Any]]:
        ps_script = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "Get-CimInstance Win32_Process | "
            "Select-Object ProcessId, Name, CommandLine | "
            "ConvertTo-Json -Compress"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=12,
                check=False,
            )
        except Exception as exc:  # noqa: BLE001
            raise ProcessProbeError(f"无法调用 PowerShell 检测运行中进程：{exc}") from exc
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise ProcessProbeError(f"Windows 进程探测失败（退出码 {proc.returncode}）：{err}")
        return parse_windows_process_json(
            proc.stdout or "",
            exact_names=exact_names,
            patterns=patterns,
            self_pids=self._self_pids(),
            self_entrypoint=self._self_entrypoint,
        )

    def _list_posix(self, exact_names: List[str], patterns: List[str]) -> List[Dict[str, Any]]:
        try:
            proc = subprocess.run(
                ["ps", "-eo", "pid=,args="],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                check=False,
            )
        except Exception as exc:  # noqa: BLE001
            raise ProcessProbeError(f"无法调用 ps 检测运行中进程：{exc}") from exc
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise ProcessProbeError(f"POSIX 进程探测失败（退出码 {proc.returncode}）：{err}")
        return parse_posix_process_lines(
            proc.stdout or "",
            exact_names=exact_names,
            patterns=patterns,
            self_pids=self._self_pids(),
            self_entrypoint=self._self_entrypoint,
        )

    def terminate_processes(self, pids: List[int], force: bool = False) -> Dict[str, Any]:
        if self._custom_killer is not None:
            return self._custom_killer(pids, force)
        closed: List[int] = []
        failed: List[Dict[str, Any]] = []
        for pid in pids:
            if self._platform.startswith("win"):
                cmd = ["taskkill", "/PID", str(pid), "/T"] + (["/F"] if force else [])
                try:
                    res = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=10, check=False)
                    err = (res.stderr or res.stdout or "").strip()
                    if res.returncode == 0 or "not found" in err.lower() or "没有找到" in err:
                        closed.append(pid)
                    else:
                        failed.append({"pid": pid, "error": err or f"exit={res.returncode}"})
                except Exception as exc:  # noqa: BLE001
                    failed.append({"pid": pid, "error": str(exc)})
            else:
                try:
                    os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
                    closed.append(pid)
                except ProcessLookupError:
                    closed.append(pid)
                except Exception as exc:  # noqa: BLE001
                    failed.append({"pid": pid, "error": str(exc)})
        return {"ok": len(failed) == 0, "closed": closed, "failed": failed}


_CMDKEY_PREFIX_RE = re.compile(r"^(?:LegacyGeneric|Domain|Generic|WindowsLive):target=", re.IGNORECASE)


def match_credential_target(target: str, rules: List[str]) -> bool:
    """精确白名单匹配系统凭据目标名，杜绝宽泛子串包含误删第三方凭据。

    规则约定：
    - 默认大小写不敏感精确全匹配（如 `"Claude Code-credentials"`）。
    - 仅当规则以 `*` 结尾且前缀非空时，按明确前缀匹配（如 `"Claude Code-credentials-*"`）。
    """
    target_l = (target or "").strip().lower()
    if not target_l:
        return False
    for raw_rule in rules:
        rule_l = (raw_rule or "").strip().lower()
        if not rule_l:
            continue
        if rule_l.endswith("*"):
            prefix = rule_l[:-1]
            if prefix and target_l.startswith(prefix):
                return True
        elif target_l == rule_l:
            return True
    return False


def parse_cmdkey_targets(raw_stdout: str, keywords: List[str]) -> List[str]:
    pattern = re.compile(r"^\s*(?:Target|目标)\s*[:：]\s*(.+?)\s*$", re.IGNORECASE)
    targets: List[str] = []
    seen: set[str] = set()
    for line in (raw_stdout or "").splitlines():
        m = pattern.match(line)
        if not m:
            continue
        # 剥离 Windows cmdkey /list 的展示类型前缀（如 LegacyGeneric:target=），确保 cmdkey /delete:<target> 可真实匹配删除
        target = _CMDKEY_PREFIX_RE.sub("", m.group(1).strip()).strip()
        target_l = target.lower()
        if target and target_l not in seen and match_credential_target(target, keywords):
            seen.add(target_l)
            targets.append(target)
    return targets


def parse_macos_keychain_services(raw_stdout: str, keywords: List[str]) -> List[str]:
    pattern = re.compile(r'"svce"<blob>="([^"]+)"')
    found: List[str] = []
    seen: set[str] = set()
    for m in pattern.finditer(raw_stdout or ""):
        svce = m.group(1).strip()
        svce_l = svce.lower()
        if svce and svce_l not in seen and match_credential_target(svce, keywords):
            seen.add(svce_l)
            found.append(svce)
    return found


class CredentialInspector:
    """跨平台系统凭据检查与清理：支持 Windows cmdkey、macOS Keychain、Linux secret-tool，并诚实宣告能力。"""

    def __init__(
        self,
        *,
        lister: Optional[Callable[[List[str]], List[str]]] = None,
        deleter: Optional[Callable[[str], bool]] = None,
        platform_name: Optional[str] = None,
    ) -> None:
        self._custom_lister = lister
        self._custom_deleter = deleter
        self._platform = platform_name or sys.platform

    def get_capabilities(self) -> Dict[str, Any]:
        if self._custom_lister is not None:
            return {"supported": True, "backend": "custom", "note": "自定义凭据适配器"}
        if self._platform.startswith("win"):
            return {"supported": True, "backend": "windows-cmdkey", "note": "支持 Windows 凭据管理器检测与白名单清理"}
        if self._platform == "darwin":
            has_sec = bool(shutil.which("security"))
            return {
                "supported": has_sec,
                "backend": "macos-keychain" if has_sec else "unavailable",
                "note": "支持 macOS Keychain 通用凭据检测与白名单清理" if has_sec else "未检测到 security CLI，无法自动清理 Keychain",
            }
        has_st = bool(shutil.which("secret-tool"))
        return {
            "supported": has_st,
            "backend": "linux-secret-tool" if has_st else "unavailable",
            "note": "支持 Linux secret-tool（libsecret）清理" if has_st else "未安装 secret-tool（libsecret-tools），切号前请手动确认系统密钥环无残留凭据",
        }

    def list_matching_targets(self, keywords: List[str]) -> List[str]:
        kws = [k.lower() for k in keywords if k]
        if self._custom_lister is not None:
            return self._custom_lister(kws)

        caps = self.get_capabilities()
        if not caps["supported"]:
            return []

        if self._platform.startswith("win"):
            try:
                proc = subprocess.run(["cmdkey", "/list"], capture_output=True, text=True, errors="replace", timeout=10, check=False)
            except Exception as exc:  # noqa: BLE001
                raise CredentialProbeError(f"无法调用 cmdkey 检测 Windows 凭据：{exc}") from exc
            if proc.returncode != 0:
                raise CredentialProbeError(f"cmdkey /list 执行失败（退出码 {proc.returncode}）")
            return parse_cmdkey_targets(proc.stdout or "", kws)

        if self._platform == "darwin":
            try:
                proc = subprocess.run(["security", "dump-keychain"], capture_output=True, text=True, errors="replace", timeout=10, check=False)
            except Exception as exc:  # noqa: BLE001
                raise CredentialProbeError(f"无法调用 security 读取 macOS Keychain 名称列表：{exc}") from exc
            if proc.returncode != 0:
                raise CredentialProbeError(f"security dump-keychain 执行失败（退出码 {proc.returncode}）")
            return parse_macos_keychain_services(proc.stdout or "", kws)

        # Linux secret-tool：仅探测精确 service 属性名（跳过通配符规则）
        found: List[str] = []
        for kw in keywords:
            cleaned = (kw or "").strip()
            if not cleaned or cleaned.endswith("*"):
                continue
            try:
                proc = subprocess.run(
                    ["secret-tool", "search", "service", cleaned],
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=6,
                    check=False,
                )
                if proc.returncode == 0 and (proc.stdout or "").strip():
                    found.append(cleaned)
            except Exception as exc:  # noqa: BLE001
                raise CredentialProbeError(f"secret-tool 查询失败：{exc}") from exc
        return found

    def clear_targets(self, targets: List[str], keywords: List[str]) -> Dict[str, Any]:
        caps = self.get_capabilities()
        if not caps["supported"]:
            return {
                "ok": False,
                "supported": False,
                "deleted": [],
                "failed": [{"target": "*", "error": caps["note"]}],
            }

        deleted: List[str] = []
        failed: List[Dict[str, str]] = []
        for target in targets:
            if not match_credential_target(target, keywords):
                failed.append({"target": target, "error": "安全拦截：目标名未命中平台精确凭据白名单"})
                continue
            if self._custom_deleter is not None:
                if self._custom_deleter(target):
                    deleted.append(target)
                else:
                    failed.append({"target": target, "error": "删除失败"})
                continue

            if self._platform.startswith("win"):
                cmd = ["cmdkey", f"/delete:{target}"]
            elif self._platform == "darwin":
                cmd = ["security", "delete-generic-password", "-s", target]
            else:
                cmd = ["secret-tool", "clear", "service", target]

            try:
                res = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=10, check=False)
                if res.returncode == 0:
                    deleted.append(target)
                else:
                    failed.append({"target": target, "error": (res.stderr or res.stdout or f"exit={res.returncode}").strip()})
            except Exception as exc:  # noqa: BLE001
                failed.append({"target": target, "error": str(exc)})

        return {"ok": len(failed) == 0, "supported": True, "deleted": deleted, "failed": failed}


def parse_macos_scutil_proxy(raw_stdout: str) -> Dict[str, Any]:
    """解析 macOS `scutil --proxy` 输出。"""
    kv: Dict[str, str] = {}
    for line in (raw_stdout or "").splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        kv[k.strip()] = v.strip()
    if kv.get("HTTPSEnable") == "1" and kv.get("HTTPSProxy") and kv.get("HTTPSPort"):
        return {"enabled": True, "server": f"http://{kv['HTTPSProxy']}:{kv['HTTPSPort']}"}
    if kv.get("HTTPEnable") == "1" and kv.get("HTTPProxy") and kv.get("HTTPPort"):
        return {"enabled": True, "server": f"http://{kv['HTTPProxy']}:{kv['HTTPPort']}"}
    if kv.get("SOCKSEnable") == "1" and kv.get("SOCKSProxy") and kv.get("SOCKSPort"):
        return {"enabled": True, "server": f"socks5://{kv['SOCKSProxy']}:{kv['SOCKSPort']}"}
    return {"enabled": False, "server": ""}


class SystemProxyAdapter:
    """统一收敛 Windows / macOS / Linux 系统代理读取与环境变量同步。"""

    def __init__(self, platform_name: Optional[str] = None) -> None:
        self._platform = platform_name or sys.platform

    def detect_default_proxy(self) -> str:
        for key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
            val = (os.environ.get(key) or "").strip()
            if val:
                return val if "://" in val else f"http://{val}"

        info = self.inspect_proxy_environment()
        sys_p = info.get("system_proxy") or {}
        if sys_p.get("enabled") and sys_p.get("server"):
            srv = str(sys_p["server"]).strip()
            return srv if "://" in srv else f"http://{srv}"
        return ""

    def inspect_proxy_environment(self) -> Dict[str, Any]:
        process_env = {
            "HTTP_PROXY": os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy") or "",
            "HTTPS_PROXY": os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or "",
            "ALL_PROXY": os.environ.get("ALL_PROXY") or os.environ.get("all_proxy") or "",
        }
        system_proxy: Dict[str, Any] = {"enabled": False, "server": ""}
        user_env = {"HTTP_PROXY": "", "HTTPS_PROXY": "", "ALL_PROXY": ""}
        probe_error = ""
        system_proxy_supported = False
        env_sync_supported = False

        if self._platform.startswith("win") and winreg is not None:
            system_proxy_supported = True
            env_sync_supported = True
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
                ) as key:
                    enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                    system_proxy["enabled"] = bool(enabled)
                    try:
                        server, _ = winreg.QueryValueEx(key, "ProxyServer")
                        server_str = str(server or "").strip()
                        if "=" in server_str:
                            for seg in server_str.split(";"):
                                if seg.lower().startswith(("https=", "http=")):
                                    server_str = seg.split("=", 1)[1].strip()
                                    break
                        system_proxy["server"] = server_str
                    except FileNotFoundError:
                        system_proxy["server"] = ""
            except OSError as exc:
                probe_error = f"读取 Windows 系统代理失败：{exc}"

            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment") as env_key:
                    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                        try:
                            val, _ = winreg.QueryValueEx(env_key, name)
                            user_env[name] = str(val)
                        except FileNotFoundError:
                            user_env[name] = ""
            except OSError as exc:
                probe_error = (probe_error + "；" if probe_error else "") + f"读取用户环境变量失败：{exc}"

        elif self._platform == "darwin" and shutil.which("scutil"):
            system_proxy_supported = True
            try:
                proc = subprocess.run(["scutil", "--proxy"], capture_output=True, text=True, errors="replace", timeout=5, check=False)
                if proc.returncode == 0:
                    system_proxy = parse_macos_scutil_proxy(proc.stdout or "")
                else:
                    probe_error = f"scutil --proxy 执行失败（exit={proc.returncode}）"
            except Exception as exc:  # noqa: BLE001
                probe_error = f"读取 macOS 系统代理失败：{exc}"

        cli_protected = bool(
            (user_env["HTTPS_PROXY"] or process_env["HTTPS_PROXY"])
            and (user_env["HTTP_PROXY"] or process_env["HTTP_PROXY"])
        )
        desktop_protected = bool(system_proxy_supported and system_proxy["enabled"] and system_proxy["server"])

        return {
            "os": self._platform,
            "system_proxy": system_proxy,
            "user_env": user_env,
            "process_env": process_env,
            "desktop_protected": desktop_protected,
            "cli_protected": cli_protected,
            "probe_error": probe_error,
            "capabilities": {
                "system_proxy_supported": system_proxy_supported,
                "env_sync_supported": env_sync_supported,
            },
        }

    def sync_user_proxy_env(self, proxy_url: str) -> Dict[str, Any]:
        proxy_url = (proxy_url or "").strip()
        if not proxy_url:
            raise ValueError("请先填写需要同步的代理地址")
        if "://" not in proxy_url:
            proxy_url = f"http://{proxy_url}"
        if not self._platform.startswith("win") or winreg is None:
            raise RuntimeError("自动写入系统用户级环境变量仅支持 Windows，macOS/Linux 请在 ~/.zshrc 或 ~/.bashrc 中配置。")

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment", 0, winreg.KEY_SET_VALUE) as env_key:
            for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                winreg.SetValueEx(env_key, name, 0, winreg.REG_SZ, proxy_url)
                os.environ[name] = proxy_url

        broadcast_warning = ""
        if ctypes is not None:
            try:
                res = ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 2000, None)
                if res == 0:
                    broadcast_warning = "（环境变量已写入，但桌面广播超时，请新开终端使其生效）"
            except Exception as exc:  # noqa: BLE001
                broadcast_warning = f"（环境变量已写入，但广播通知失败：{exc}）"

        return {
            "ok": True,
            "proxy_url": proxy_url,
            "note": f"已将用户级代理变量同步为 {proxy_url}{broadcast_warning}",
        }


def open_folder_in_os(folder: Path, *, platform_name: Optional[str] = None) -> None:
    plat = platform_name or sys.platform
    if plat.startswith("win"):
        subprocess.Popen(["explorer.exe", str(folder)])
    elif plat == "darwin":
        subprocess.Popen(["open", str(folder)])
    else:
        subprocess.Popen(["xdg-open", str(folder)])
