"""Local Zero Dex launchers. Neither PATH, project data nor form fields supply commands."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path, PureWindowsPath

from . import discovery
from .errors import ZeroWorkflowError

_NAMES = ("Codex", "Claude Code", "Antigravity")
_COMMANDS = ("codex", "claude", "agy")
_PACKAGES = ("OpenAI.Codex_2p2nqsd0c76g0!App", "Claude_pzs8sxrjxfjjc!Claude", "")


def _msix_installed(family: str):
    # Alias directories alone can remain on disk after an uninstall.
    import ctypes as ct
    count, size = ct.c_ulong(), ct.c_ulong()
    try:
        result = ct.WinDLL("kernel32").GetPackagesByPackageFamily(
            family, ct.byref(count), None, ct.byref(size), None)
        return result == 122 and count.value > 0  # ERROR_INSUFFICIENT_BUFFER on a size query
    except (AttributeError, OSError):
        return False


def _windows_paths(home: Path, index: int):
    local = home / "AppData/Local"
    npm = home / "AppData/Roaming/npm/node_modules"
    app = ("Codex", "Claude", "Antigravity")[index]
    program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    desktops = [base / app / (app + ".exe") for base in (local / "Programs", program_files)]
    if index < 2:
        # The package family directories survive MSIX upgrades. Avoid versioned binaries.
        family = _PACKAGES[index].split("!")[0]
        package = local / "Microsoft/WindowsApps" / family
        if _msix_installed(family) and package.is_dir():
            desktops.insert(0, package)
    command = _COMMANDS[index] + ".exe"
    tools = [home / ".local/bin" / command, local / _COMMANDS[index] / "bin" / command]
    if index == 0:
        vendor = npm / "@openai/codex/node_modules/@openai"
        for arch, target in (("x64", "x86_64"), ("arm64", "aarch64")):
            base = vendor / f"codex-win32-{arch}/vendor/{target}-pc-windows-msvc"
            tools.extend((base / "bin/codex.exe", base / "codex/codex.exe"))
    elif index == 1:
        tools.append(npm / "@anthropic-ai/claude-code/bin/claude.exe")
        tools.append(home / "AppData/Roaming/npm/claude.cmd")
    if index == 0:
        tools.append(home / "AppData/Roaming/npm/codex.cmd")
    return desktops, tools


def _locations(index: int, root=None):
    home = Path.home()
    if os.name == "nt":
        desktops, tools = _windows_paths(home, index)
    else:
        if sys.platform == "darwin":
            app_names = (("Codex.app", "ChatGPT.app"), ("Claude.app",), ("Antigravity.app",))[index]
            desktops = [base / app for base in (Path("/Applications"), home / "Applications") for app in app_names]
        else:
            desktops = []
        tools = [
            base / _COMMANDS[index]
            for base in (home / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin"), Path("/usr/bin"),
                         home / ".volta/bin", home / ".pnpm")
        ]
    # Safely append PATH-resolved CLI (e.g. nvm/fnm/volta/custom installs);
    # project-directory binaries are still rejected by `excluded` below.
    cmd_candidates = (_COMMANDS[index] + ".exe", _COMMANDS[index] + ".cmd", _COMMANDS[index]) if os.name == "nt" else (_COMMANDS[index],)
    for cmd_name in cmd_candidates:
        hit = shutil.which(cmd_name)
        if hit:
            p = Path(hit)
            if p not in tools:
                tools.append(p)
    excluded = Path(root).resolve() if root else None

    def first(paths, desktop=False):
        for path in paths:
            try:
                if not path.is_absolute():
                    continue
                if not (desktop and path.suffix.lower() != ".exe" and path.is_dir()) and not (path.is_file() and os.access(path, os.X_OK)):
                    continue
                actual = path.resolve(strict=True)
                if excluded and actual.is_relative_to(excluded):
                    continue
                if os.name == "nt" and (path != actual or str(actual).startswith("\\\\")):
                    continue
                return path
            except (OSError, RuntimeError):
                continue
        return None

    return first(desktops, True), first(tools)


def _windows_processes():
    """Query executable paths only. Do not read process arguments, titles, or environments."""
    import ctypes as ct
    from ctypes import wintypes as wt

    kernel = ct.WinDLL("kernel32")
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    query = kernel.QueryFullProcessImageNameW
    query.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, wt.LPDWORD]
    pids = (wt.DWORD * 8192)()
    size = wt.DWORD()
    if not kernel.K32EnumProcesses(pids, ct.sizeof(pids), ct.byref(size)) or size.value == ct.sizeof(pids):
        return None
    result = set()
    image = ct.create_unicode_buffer(2048)
    for pid in pids[:size.value // ct.sizeof(wt.DWORD)]:
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if handle:
            try:
                length = wt.DWORD(len(image))
                if query(handle, 0, image, ct.byref(length)):
                    result.add(image.value.lower())
            finally:
                kernel.CloseHandle(handle)
    return result or None


def _posix_processes():
    """Passive POSIX process scan for macOS/Linux desktop and CLI status."""
    try:
        proc = subprocess.run(
            ["ps", "-eo", "args="],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4,
            check=False,
        )
        if proc.returncode != 0:
            return None
        lines = [line.strip().lower() for line in (proc.stdout or "").splitlines() if line.strip()]
        return lines or None
    except (OSError, subprocess.SubprocessError):
        return None


def _running(path, processes):
    if processes is None:
        return None
    if not path:
        return False
    target = str(path).lower()
    if isinstance(processes, set):
        return target in processes
    # POSIX list of command lines (normalize path separator for cross-OS testability)
    posix_target = (path.as_posix() if isinstance(path, Path) else str(path).replace("\\", "/")).lower()
    name = Path(posix_target).name
    if posix_target.endswith(".app"):
        bundle_marker = posix_target + "/contents/macos/"
        return any(bundle_marker in line for line in processes)
    return any(posix_target in line or line.startswith(name + " ") or line == name for line in processes)


def _desktop_running(index, desktop, processes):
    """MSIX also bundles a separate CLI under app/resources. Never count that helper."""
    if processes is None or not desktop or not _PACKAGES[index] or desktop.suffix.lower() == ".exe":
        return _running(desktop, processes)
    family = _PACKAGES[index].split("!")[0].lower()
    if desktop.name.lower() != family:
        return _running(desktop, processes)
    package, publisher = family.rsplit("_", 1)
    names = ("chatgpt.exe", "codex.exe") if index == 0 else ("claude.exe",)
    for proc in processes:
        executable = PureWindowsPath(proc)
        if executable.name not in names:
            continue
        folder = executable.parent
        if folder.name == "app":
            folder = folder.parent
        if (folder.parent.name == "windowsapps" and folder.name.startswith(package + "_")
                and folder.name.endswith("_" + publisher)):
            return True
    return False


def local_models(index):
    """Cheap, passive metadata only. The panel separately requests client_catalog.probe."""
    try:
        if index == 0:
            return discovery._discover_codex_models()
        if index == 1:
            return discovery._discover_claude_models()
        info = discovery._discover_antigravity_models(None)
        return dict(models=info["real_models"], default_model=info["cli_default_model"])
    except (ValueError, TypeError, OSError, RecursionError):
        return {}


def clients() -> list[dict]:
    try:
        processes = _windows_processes() if os.name == "nt" else _posix_processes()
    except (AttributeError, OSError):
        processes = None
    rows = []
    for index, name in enumerate(_NAMES):
        desktop, tool = _locations(index)
        info = local_models(index)
        running = _desktop_running(index, desktop, processes)
        # None of these desktop apps exposes a supported non-secret session query.
        # A process, a stored profile or a working CLI cannot establish GUI login.
        desktop_auth = dict(state="unknown", method="", label="", email="")
        rows.append(dict(name=name, installed=bool(desktop), desktop=bool(desktop),
                         cli=bool(tool), path=str(desktop or ""), cli_path=str(tool or ""),
                         running=running, desktop_running=running, desktop_auth=desktop_auth,
                         cli_running=_running(tool, processes), models=info.get("models", []),
                         model=info.get("default_model") or ""))
    return rows


def launch_client(index, root=None) -> dict:
    """Open the client, without passing a workspace, model, prompt, or shell command."""
    if type(index) is not int or index not in range(len(_NAMES)):
        raise ZeroWorkflowError("请选择已知客户端。")
    desktop, _ = _locations(index, root)
    if not desktop:
        raise ZeroWorkflowError("未找到可安全启动的桌面客户端，请检查安装位置。")
    if os.name == "nt":
        if desktop.is_dir():
            if not _PACKAGES[index] or desktop.name != _PACKAGES[index].split("!")[0]:
                raise ZeroWorkflowError("无法确认桌面应用的安装位置。")
            import ctypes as ct
            directory = ct.create_unicode_buffer(1024)
            if not 0 < ct.WinDLL("kernel32").GetWindowsDirectoryW(directory, len(directory)) < len(directory):
                raise ZeroWorkflowError("无法找到 Windows 桌面启动器。")
            explorer = Path(directory.value) / "explorer.exe"
            args = [str(explorer), "shell:AppsFolder\\" + _PACKAGES[index]]
        else:
            args = [str(desktop)]
    elif sys.platform == "darwin":
        args = ["/usr/bin/open", str(desktop)]
    elif desktop.is_file() and os.access(desktop, os.X_OK):
        args = [str(desktop)]
    else:
        raise ZeroWorkflowError("当前系统暂不支持启动桌面应用。")
    try:
        subprocess.Popen(args, cwd=str(Path.home()), shell=False, close_fds=True)
    except OSError as exc:
        raise ZeroWorkflowError("未能启动桌面客户端，请检查安装。") from exc
    return {"ok": True, "name": _NAMES[index], "kind": "desktop"}
