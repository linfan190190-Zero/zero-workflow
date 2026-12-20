"""Read-only environment, installation, launcher, and runtime checks for Zero Dex panel guidance."""
from __future__ import annotations

import json
import os
import platform
import re
import shlex
import subprocess
import sys
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import Any

from . import __version__
from .distribution import (
    ACCOUNT_RUNTIME_FILES,
    CORE_RUNTIME_FILES,
    GUIDANCE_DOC_FILES,
    PANEL_CHECK_RUNTIME_FILES,
    PANEL_LAUNCHER_FILES,
    PANEL_STATIC_FILES,
)
from .errors import ZeroWorkflowError
from .paths import atomic_write_json, file_lock, user_global_home, utc_now

MIN_PYTHON = (3, 10)
_PANEL_CHECK_REQUIRED_SINCE = (2, 6, 3)
VALID_PANEL_CHOICES = ("configured", "temporary", "declined")

_VERSION_RE = re.compile(r'__version__\s*=\s*["\'](\d+\.\d+(?:\.\d+)*)["\']')
_PANEL_URL_RE = re.compile(r"http://127\.0\.0\.1:([0-9]{1,5})/#token=([\w-]{32,64})")
_TEMP_DIR_NAMES = {"temp", "tmp", "downloads", "download"}


def _default_home() -> Path:
    return (Path.home() / ".zero-workflow").resolve()


def _is_isolated_home(home: Path) -> bool:
    return home != _default_home()


def _platform_name() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform


def _has_display() -> bool:
    if sys.platform in ("win32", "darwin"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _read_json_readonly(path: Path) -> tuple[Any, str | None]:
    if not path.exists():
        return None, "missing"
    if not path.is_file():
        return None, "not_a_file"
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except (OSError, ValueError):
        return None, "invalid_json"


def _read_version_from_dir(directory: Path) -> str | None:
    init_file = directory / "src" / "zero_workflow" / "__init__.py"
    if not init_file.is_file():
        return None
    try:
        text = init_file.read_text(encoding="utf-8", errors="replace")[:4096]
    except OSError:
        return None
    match = _VERSION_RE.search(text)
    return match.group(1) if match else None


def _parse_version(raw: str | None) -> tuple[int, ...] | None:
    if not raw or not isinstance(raw, str):
        return None
    parts = raw.strip().split(".")
    if not parts or not all(part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)


def compare_panel_versions(running_ver: str | None, target_ver: str | None) -> tuple[str, bool, bool]:
    """Compare running service version against target version.

    Same-major newer versions (e.g. 2.6.4 vs 2.6.3) are compatible and reusable.
    Older, cross-major, or unparseable versions are never blindly treated as compatible.
    """
    r = _parse_version(running_ver)
    t = _parse_version(target_ver)
    if r is None or t is None:
        return "unknown", False, False
    if r[0] != t[0]:
        return ("running_newer_major" if r[0] > t[0] else "running_older_major"), False, False
    width = max(len(r), len(t))
    rn = r + (0,) * (width - len(r))
    tn = t + (0,) * (width - len(t))
    if rn == tn:
        return "equal", True, True
    if rn > tn:
        return "running_newer", False, True
    return "running_older", False, False


def _static_temp_roots() -> list[Path]:
    """Resolve known temp/download directories purely from env vars and fixed paths (zero disk writes)."""
    candidates: list[Path] = [Path.home() / "Downloads"]
    for key in ("TMPDIR", "TEMP", "TMP"):
        val = os.environ.get(key)
        if val:
            candidates.append(Path(val))
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            candidates.append(Path(local_app) / "Temp")
    else:
        candidates.extend([Path("/tmp"), Path("/var/tmp")])
    out: list[Path] = []
    for item in candidates:
        try:
            out.append(item.resolve())
        except OSError:
            continue
    return out


def _is_temp_or_download_dir(path: Path, home: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path

    if _is_isolated_home(home):
        try:
            rel_home = resolved.relative_to(home)
            return any(part.lower() in _TEMP_DIR_NAMES for part in rel_home.parts)
        except ValueError:
            pass
        try:
            rel_sandbox = resolved.relative_to(home.parent)
            return any(part.lower() in _TEMP_DIR_NAMES for part in rel_sandbox.parts)
        except ValueError:
            pass
        return any(part.lower() in _TEMP_DIR_NAMES for part in resolved.parts)

    for root in _static_temp_roots():
        try:
            resolved.relative_to(root)
            return True
        except ValueError:
            continue
    return any(part.lower() in _TEMP_DIR_NAMES for part in resolved.parts)


def _check_nonempty_files(directory: Path, rels: tuple[str, ...]) -> tuple[list[str], list[str]]:
    missing: list[str] = []
    empty: list[str] = []
    for rel in rels:
        p = directory / rel
        try:
            if not p.is_file():
                missing.append(rel)
            elif p.stat().st_size <= 0:
                empty.append(rel)
        except OSError:
            missing.append(rel)
    return missing, empty


def _classify_directory(directory: Path, home: Path, *, is_current: bool = False) -> dict[str, Any]:
    exists = directory.exists() and directory.is_dir()
    if not exists:
        return {
            "path": str(directory),
            "exists": False,
            "kind": "missing",
            "complete": False,
            "is_source_repo": False,
            "in_temp_dir": _is_temp_or_download_dir(directory, home),
            "version": None,
            "verification": "static_files_only",
            "panel_module": {
                "available": False,
                "core_present": False,
                "launchers_present": False,
                "assets_present": False,
                "missing": list(CORE_RUNTIME_FILES + PANEL_LAUNCHER_FILES + PANEL_STATIC_FILES),
                "empty": [],
            },
            "accounts_module": {
                "available": False,
                "missing": list(ACCOUNT_RUNTIME_FILES),
                "empty": [],
            },
            "guidance_docs": {
                "available": False,
                "missing": list(GUIDANCE_DOC_FILES),
                "empty": [],
            },
            "missing_components": list(
                CORE_RUNTIME_FILES + PANEL_LAUNCHER_FILES + PANEL_STATIC_FILES + ACCOUNT_RUNTIME_FILES
            ),
            "icons": {"ico": False, "svg": False},
        }

    parsed_version = _read_version_from_dir(directory)
    parsed_tuple = _parse_version(parsed_version)
    version_valid = parsed_tuple is not None
    needs_panel_check_runtime = (
        parsed_tuple is not None
        and (parsed_tuple + (0,) * max(0, 3 - len(parsed_tuple)))[:3] >= _PANEL_CHECK_REQUIRED_SINCE
    )
    required_core = CORE_RUNTIME_FILES + (PANEL_CHECK_RUNTIME_FILES if needs_panel_check_runtime else ())

    missing_core, empty_core = _check_nonempty_files(directory, required_core)
    missing_launchers, empty_launchers = _check_nonempty_files(directory, PANEL_LAUNCHER_FILES)
    missing_assets, empty_assets = _check_nonempty_files(directory, PANEL_STATIC_FILES)
    missing_accounts, empty_accounts = _check_nonempty_files(directory, ACCOUNT_RUNTIME_FILES)
    missing_docs, empty_docs = _check_nonempty_files(directory, GUIDANCE_DOC_FILES)

    if not version_valid and "src/zero_workflow/__init__.py" not in missing_core + empty_core:
        empty_core.append("src/zero_workflow/__init__.py")

    is_skill_bundle = directory.name == "scripts" and (directory.parent / "SKILL.md").is_file()
    is_ag_plugin = False
    if is_skill_bundle:
        try:
            is_ag_plugin = (directory.parents[2] / "plugin.json").is_file()
        except IndexError:
            is_ag_plugin = False

    is_source_repo = (
        not is_skill_bundle
        and (
            (directory / ".git").exists()
            or (directory / "cli" / "package_dex.py").is_file()
            or (directory / "tests").is_dir()
        )
    )

    core_present = not missing_core and not empty_core and version_valid
    launchers_present = not missing_launchers and not empty_launchers
    assets_present = not missing_assets and not empty_assets
    panel_available = core_present and launchers_present and assets_present
    accounts_available = not missing_accounts and not empty_accounts
    docs_available = not missing_docs and not empty_docs

    # Runtime completeness depends strictly on runnable panel + core + account files,
    # never failing an older working installation solely for missing newer guidance docs.
    complete = panel_available and accounts_available

    if is_ag_plugin:
        kind = "antigravity_plugin"
    elif is_skill_bundle:
        kind = "project_skill"
    elif is_source_repo:
        kind = "source_repo"
    elif complete:
        kind = "complete_install"
    else:
        kind = "incomplete"

    ico_path = directory / "core" / "panel" / "dex.ico"
    svg_path = directory / "core" / "panel" / "dex.svg"
    ico_ok = ico_path.is_file() and ico_path.stat().st_size > 0
    svg_ok = svg_path.is_file() and svg_path.stat().st_size > 0

    return {
        "path": str(directory.resolve()),
        "exists": True,
        "kind": kind,
        "complete": complete,
        "is_source_repo": is_source_repo,
        "in_temp_dir": _is_temp_or_download_dir(directory, home),
        "version": parsed_version if parsed_version else (__version__ if is_current else None),
        "verification": "static_files_only",
        "panel_module": {
            "available": panel_available,
            "core_present": core_present,
            "launchers_present": launchers_present,
            "assets_present": assets_present,
            "missing": missing_core + missing_launchers + missing_assets,
            "empty": empty_core + empty_launchers + empty_assets,
        },
        "accounts_module": {
            "available": accounts_available,
            "missing": missing_accounts,
            "empty": empty_accounts,
        },
        "guidance_docs": {
            "available": docs_available,
            "missing": missing_docs,
            "empty": empty_docs,
        },
        "missing_components": (
            missing_core + empty_core
            + missing_launchers + empty_launchers
            + missing_assets + empty_assets
            + missing_accounts + empty_accounts
        ),
        "icons": {"ico": ico_ok, "svg": svg_ok},
    }


def _detect_desktop(home: Path) -> dict[str, Any]:
    override = os.environ.get("ZERO_WORKFLOW_DESKTOP")
    if override is not None:
        cleaned = override.strip()
        if not cleaned:
            return {"status": "missing", "path": None, "reason": "desktop_unavailable"}
        candidate = Path(cleaned).expanduser()
        if candidate.is_dir():
            return {"status": "available", "path": str(candidate.resolve())}
        return {"status": "missing", "path": str(candidate), "reason": "directory_missing"}

    if _is_isolated_home(home):
        candidate = home / "Desktop"
        if candidate.is_dir():
            return {"status": "available", "path": str(candidate.resolve())}
        return {"status": "missing", "path": str(candidate), "reason": "directory_missing"}

    if sys.platform == "win32":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(260)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) != 0 or not buf.value:
                return {"status": "uncertain", "path": None, "reason": "shell_folder_unavailable"}
            candidate = Path(buf.value)
            if candidate.is_dir():
                return {"status": "available", "path": str(candidate.resolve())}
            return {"status": "missing", "path": str(candidate), "reason": "directory_missing"}
        except OSError:
            return {"status": "uncertain", "path": None, "reason": "shell_folder_unavailable"}

    if sys.platform == "darwin":
        candidate = Path.home() / "Desktop"
        if candidate.is_dir():
            return {"status": "available", "path": str(candidate.resolve())}
        return {"status": "missing", "path": str(candidate), "reason": "directory_missing"}

    candidate = Path.home() / "Desktop"
    user_dirs = Path.home() / ".config" / "user-dirs.dirs"
    if user_dirs.is_file():
        try:
            for line in user_dirs.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if stripped.startswith("XDG_DESKTOP_DIR="):
                    val = stripped.split("=", 1)[1].strip().strip('"').strip("'")
                    val = val.replace("$HOME", str(Path.home()))
                    parsed = Path(val)
                    if parsed.is_absolute() and parsed != Path.home():
                        candidate = parsed
                    break
        except OSError:
            pass
    if candidate.is_dir():
        return {"status": "available", "path": str(candidate.resolve()), "has_display": _has_display()}
    return {"status": "missing", "path": str(candidate), "reason": "directory_missing", "has_display": _has_display()}


def _is_on_desktop(path: Path, desktop_info: dict[str, Any]) -> bool:
    if desktop_info.get("status") != "available" or not desktop_info.get("path"):
        return False
    try:
        return path.parent.resolve() == Path(desktop_info["path"]).resolve()
    except OSError:
        return False


def _read_windows_lnk(link: Path) -> dict[str, Any] | None:
    """Inspect a Windows .lnk shortcut strictly read-only via WScript.Shell."""
    script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$shell = New-Object -ComObject WScript.Shell
$lnk = $shell.CreateShortcut($env:DEX_LINK)
[pscustomobject]@{
    target_path = [string]$lnk.TargetPath
    working_dir = [string]$lnk.WorkingDirectory
    icon_location = [string]$lnk.IconLocation
} | ConvertTo-Json -Compress
"""
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            env=dict(os.environ, DEX_LINK=str(link)),
            timeout=8,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        data = json.loads(proc.stdout.strip() or "{}")
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _icon_path_valid(icon_location: str) -> bool | None:
    raw = (icon_location or "").strip()
    if not raw:
        return None
    path_part = raw.rsplit(",", 1)[0].strip().strip('"')
    if not path_part:
        return None
    p = Path(path_part)
    try:
        return p.is_file() and p.stat().st_size > 0
    except OSError:
        return False


def _extract_script_target(text: str, suffix: str) -> tuple[Path | None, str | None]:
    """Extract referenced launcher script path and optional icon path from .command/.desktop/.cmd."""
    icon_raw: str | None = None
    if suffix == ".desktop":
        exec_line = None
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("Exec="):
                exec_line = s[5:].strip()
            elif s.startswith("Icon="):
                icon_raw = s[5:].strip()
        if not exec_line:
            return None, icon_raw
        unescaped = exec_line.replace("%%", "%").replace("\\\\", "\\")
        try:
            tokens = shlex.split(unescaped)
        except ValueError:
            tokens = unescaped.split()
        for tok in reversed(tokens):
            if tok.endswith(("start-panel.sh", "open_panel.py")):
                return Path(tok), icon_raw
        return None, icon_raw

    if suffix == ".command":
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            try:
                tokens = shlex.split(s)
            except ValueError:
                tokens = s.split()
            for tok in reversed(tokens):
                if tok.endswith(("start-panel.sh", "open_panel.py")):
                    return Path(tok), None
        return None, None

    match = re.search(r'["\']?([A-Za-z]:\\[^"\r\n]+?(?:start-panel\.cmd|open_panel\.py))["\']?', text, re.IGNORECASE)
    if match:
        return Path(match.group(1)), None
    rel_match = re.search(r'%~dp0([^"\r\n]+?(?:start-panel\.cmd|open_panel\.py))', text, re.IGNORECASE)
    if rel_match:
        return Path(rel_match.group(1).lstrip("\\/")), None
    return None, None


def _inspect_single_launcher(link: Path, desktop_info: dict[str, Any], home: Path) -> dict[str, Any]:
    on_desktop = _is_on_desktop(link, desktop_info)
    base: dict[str, Any] = {
        "path": str(link),
        "exists": True,
        "on_desktop": on_desktop,
        "status": "uncertain",
        "verified": None,
        "target_path": None,
        "target_install_dir": None,
        "target_complete": None,
        "target_is_source_repo": None,
        "icon_valid": None,
        "reason": None,
    }
    if not link.is_file():
        return dict(base, status="conflict", verified=False, reason="not_a_file")

    suffix = link.suffix.lower()
    if suffix == ".lnk":
        try:
            header = link.read_bytes()[:4]
        except OSError:
            return dict(base, status="uncertain", verified=None, reason="unreadable")
        if header != b"\x4c\x00\x00\x00":
            return dict(base, status="conflict", verified=False, reason="not_a_shortcut")
        if sys.platform != "win32":
            return dict(base, status="uncertain", verified=None, reason="non_windows_lnk")
        info = _read_windows_lnk(link)
        if info is None:
            return dict(base, status="uncertain", verified=None, reason="shortcut_inspection_unavailable")
        target_raw = (info.get("target_path") or "").strip()
        if not target_raw:
            return dict(base, status="broken", verified=False, reason="empty_target")
        target = Path(target_raw)
        base["target_path"] = str(target)
        base["icon_valid"] = _icon_path_valid(info.get("icon_location", ""))
        if target.name.lower() not in {"start-panel.cmd", "zero dex.cmd", "zero dex.exe"}:
            return dict(base, status="conflict", verified=False, reason="different_target")
        if not target.is_file():
            return dict(base, status="broken", verified=False, reason="target_missing")
        install_dir = target.parent
        install_info = _classify_directory(install_dir, home)
        base["target_install_dir"] = install_info["path"]
        base["target_complete"] = install_info["complete"]
        base["target_is_source_repo"] = install_info["is_source_repo"]
        if not install_info["complete"]:
            return dict(base, status="broken", verified=False, reason="target_incomplete")
        if install_info["in_temp_dir"]:
            return dict(base, status="broken", verified=False, reason="target_in_temp_dir")
        return dict(base, status="verified", verified=True, reason=None)

    try:
        raw = link.read_bytes()[:8192]
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return dict(base, status="conflict", verified=False, reason="unrecognized_file")

    if not any(marker in text for marker in ("start-panel.sh", "start-panel.cmd", "open_panel.py")):
        return dict(base, status="conflict", verified=False, reason="different_target")

    target, icon_raw = _extract_script_target(text, suffix)
    if icon_raw is not None:
        base["icon_valid"] = _icon_path_valid(icon_raw)
    if sys.platform != "win32" and suffix in (".command", ".desktop") and not os.access(link, os.X_OK):
        return dict(base, status="broken", verified=False, reason="not_executable",
                    target_path=str(target) if target else None)
    if target is None:
        return dict(base, status="uncertain", verified=None, reason="target_unparsed")
    if not target.is_absolute():
        target = (link.parent / target).resolve()
    base["target_path"] = str(target)
    if not target.is_file():
        return dict(base, status="broken", verified=False, reason="target_missing")
    install_dir = target.parent.parent if target.name == "open_panel.py" else target.parent
    install_info = _classify_directory(install_dir, home)
    base["target_install_dir"] = install_info["path"]
    base["target_complete"] = install_info["complete"]
    base["target_is_source_repo"] = install_info["is_source_repo"]
    if not install_info["complete"]:
        return dict(base, status="broken", verified=False, reason="target_incomplete")
    if install_info["in_temp_dir"]:
        return dict(base, status="broken", verified=False, reason="target_in_temp_dir")
    return dict(base, status="verified", verified=True, reason=None)


def _inspect_launcher(desktop_info: dict[str, Any], pref: dict[str, Any], home: Path) -> dict[str, Any]:
    """Inspect only desktop shortcuts or an explicitly recorded launcher path (never app menu items)."""
    candidates: list[Path] = []
    if pref.get("launcher_path"):
        candidates.append(Path(pref["launcher_path"]))
    if desktop_info["status"] == "available" and desktop_info.get("path"):
        desktop = Path(desktop_info["path"])
        if sys.platform == "win32":
            candidates.extend([desktop / "Zero Dex.lnk", desktop / "Zero Dex.cmd"])
        elif sys.platform == "darwin":
            candidates.append(desktop / "Zero Dex.command")
        else:
            candidates.append(desktop / "Zero Dex.desktop")

    seen: set[str] = set()
    unique_candidates: list[Path] = []
    for cand in candidates:
        key = str(cand)
        if key not in seen:
            seen.add(key)
            unique_candidates.append(cand)

    for cand in unique_candidates:
        if cand.exists() or cand.is_symlink():
            return _inspect_single_launcher(cand, desktop_info, home)

    expected = str(unique_candidates[0]) if unique_candidates else None
    if desktop_info["status"] == "uncertain" and not pref.get("launcher_path"):
        return {
            "path": expected,
            "exists": None,
            "on_desktop": None,
            "status": "uncertain",
            "verified": None,
            "target_path": None,
            "target_install_dir": None,
            "target_complete": None,
            "target_is_source_repo": None,
            "icon_valid": None,
            "reason": "desktop_uncertain",
        }
    return {
        "path": expected,
        "exists": False,
        "on_desktop": False,
        "status": "missing",
        "verified": False,
        "target_path": None,
        "target_install_dir": None,
        "target_complete": None,
        "target_is_source_repo": None,
        "icon_valid": None,
        "reason": "desktop_missing" if desktop_info["status"] == "missing" else "not_created",
    }


def _inspect_running(home: Path, target_version: str | None) -> dict[str, Any]:
    """Check local panel server health strictly read-only, never exposing the session token."""
    marker = home / "panel.json"
    record, err = _read_json_readonly(marker)
    base: dict[str, Any] = {
        "status": "stopped",
        "running": False,
        "origin": None,
        "port": None,
        "version": None,
        "compared_against": target_version,
        "version_relation": None,
        "version_matches": None,
        "compatible_with_target": None,
        "connected": None,
        "stale_record": False,
        "reason": None,
    }
    if err == "missing":
        return base
    if err is not None or not isinstance(record, dict):
        return dict(base, status="uncertain", running=None, stale_record=True, reason="invalid_record")
    url = record.get("url")
    if not isinstance(url, str):
        return dict(base, status="uncertain", running=None, stale_record=True, reason="invalid_url")
    match = _PANEL_URL_RE.fullmatch(url)
    if not match:
        return dict(base, status="uncertain", running=None, stale_record=True, reason="invalid_url")

    port = int(match.group(1))
    token = match.group(2)
    origin = f"http://127.0.0.1:{port}"
    conn = HTTPConnection("127.0.0.1", port, timeout=3.0)
    try:
        conn.request("GET", "/api/instance", headers={"X-Local-Token": token})
        resp = conn.getresponse()
        body = resp.read()
        if resp.status == 200:
            payload = json.loads(body.decode("utf-8"))
            ver = payload.get("version") if isinstance(payload, dict) else None
            if isinstance(ver, str) and ver:
                relation, matches, compatible = compare_panel_versions(ver, target_version)
                return dict(
                    base,
                    status="running",
                    running=True,
                    origin=origin,
                    port=port,
                    version=ver,
                    version_relation=relation,
                    version_matches=matches,
                    compatible_with_target=compatible,
                    connected=bool(record.get("connected", False)),
                    stale_record=False,
                )
            return dict(base, status="uncertain", running=None, origin=origin, port=port,
                        stale_record=None, reason="unexpected_response")
        if resp.status in (401, 403):
            return dict(base, status="stopped", running=False, stale_record=True, reason="token_rejected")
        return dict(base, status="uncertain", running=None, origin=origin, port=port,
                    stale_record=None, reason=f"http_{resp.status}")
    except ConnectionRefusedError:
        return dict(base, status="stopped", running=False, stale_record=True, reason="not_listening")
    except (OSError, ValueError, HTTPException):
        return dict(base, status="uncertain", running=None, origin=origin, port=port,
                    stale_record=None, reason="probe_failed")
    finally:
        conn.close()


def read_panel_preference(home: Path | None = None) -> dict[str, Any]:
    """Read local desktop-panel onboarding preference from dex.json without modifying files."""
    target_home = home or user_global_home()
    data, err = _read_json_readonly(target_home / "dex.json")
    if err == "missing":
        return {
            "set": False,
            "status": "unset",
            "choice": None,
            "install_dir": None,
            "launcher_path": None,
            "updated_at": None,
        }
    if err is not None or not isinstance(data, dict):
        return {
            "set": None,
            "status": "uncertain",
            "choice": None,
            "install_dir": None,
            "launcher_path": None,
            "updated_at": None,
            "reason": "invalid_dex_json",
        }
    entry = data.get("desktop_panel")
    if entry is None:
        return {
            "set": False,
            "status": "unset",
            "choice": None,
            "install_dir": None,
            "launcher_path": None,
            "updated_at": None,
        }
    if not isinstance(entry, dict) or entry.get("choice") not in VALID_PANEL_CHOICES:
        return {
            "set": None,
            "status": "uncertain",
            "choice": None,
            "install_dir": None,
            "launcher_path": None,
            "updated_at": None,
            "reason": "invalid_preference",
        }
    return {
        "set": True,
        "status": "set",
        "choice": entry["choice"],
        "install_dir": entry.get("install_dir") if isinstance(entry.get("install_dir"), str) else None,
        "launcher_path": entry.get("launcher_path") if isinstance(entry.get("launcher_path"), str) else None,
        "updated_at": entry.get("updated_at") if isinstance(entry.get("updated_at"), str) else None,
    }


def save_panel_preference(
    choice: str,
    *,
    install_dir: str | None = None,
    launcher_path: str | None = None,
) -> dict[str, Any]:
    """Persist the user's explicit desktop-panel onboarding choice in local dex.json only."""
    from .config import check_writer

    check_writer()
    if choice != "clear" and choice not in VALID_PANEL_CHOICES:
        raise ZeroWorkflowError(f"无效的面板选择：{choice}。应为 configured、temporary、declined 或 clear。")
    if choice in ("temporary", "declined", "clear") and (install_dir or launcher_path):
        raise ZeroWorkflowError("仅本次打开、暂时不用或清除偏好时，不可保存永久安装目录或快捷方式路径。")

    norm_install = str(Path(install_dir).expanduser().resolve()) if install_dir else None
    norm_launcher = str(Path(launcher_path).expanduser().resolve()) if launcher_path else None

    home = user_global_home()
    dex_file = home / "dex.json"
    with file_lock(home / "dex.lock"):
        prefs: dict[str, Any] = {}
        if dex_file.exists():
            raw, err = _read_json_readonly(dex_file)
            if err is not None or not isinstance(raw, dict):
                raise ZeroWorkflowError(f"无法安全更新本机偏好文件：{dex_file}")
            prefs = dict(raw)
        if choice == "clear":
            prefs.pop("desktop_panel", None)
        else:
            prefs["desktop_panel"] = {
                "choice": choice,
                "install_dir": norm_install,
                "launcher_path": norm_launcher,
                "updated_at": utc_now(),
            }
        atomic_write_json(dex_file, prefs)
    return read_panel_preference(home)


def _candidate_install_dirs(
    home: Path,
    pref: dict[str, Any],
    launcher: dict[str, Any],
) -> list[Path]:
    raw: list[Path] = []
    if pref.get("install_dir"):
        raw.append(Path(pref["install_dir"]))
    if launcher.get("target_install_dir"):
        raw.append(Path(launcher["target_install_dir"]))
    raw.extend([home / "app", home / "desktop-app"])
    if not _is_isolated_home(home):
        if sys.platform == "win32":
            local_app = os.environ.get("LOCALAPPDATA")
            if local_app:
                raw.extend([Path(local_app) / "ZeroDex", Path(local_app) / "Zero Dex"])
        elif sys.platform == "darwin":
            raw.extend([
                Path.home() / "Applications" / "Zero Dex",
                Path.home() / "Library" / "Application Support" / "Zero Dex",
            ])
        else:
            raw.append(Path.home() / ".local" / "share" / "zero-dex")

    seen: set[str] = set()
    unique: list[Path] = []
    for item in raw:
        try:
            key = str(item.resolve())
        except OSError:
            key = str(item)
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def panel_check(*, install_dir: str | Path | None = None) -> dict[str, Any]:
    """Strictly read-only diagnostic snapshot for Agent-led desktop panel onboarding and repair."""
    home = user_global_home()
    current_root = Path(__file__).resolve().parents[2]
    current = _classify_directory(current_root, home, is_current=True)
    pref = read_panel_preference(home)
    desktop_info = _detect_desktop(home)
    launcher = _inspect_launcher(desktop_info, pref, home)

    extra_path = Path(install_dir).expanduser() if install_dir else None
    checked = _classify_directory(extra_path, home) if extra_path is not None else None

    candidates: list[dict[str, Any]] = []
    for cand in _candidate_install_dirs(home, pref, launcher):
        if cand.exists() and cand.is_dir():
            candidates.append(_classify_directory(cand, home))

    permanent_install = next(
        (
            item
            for item in candidates
            if item["complete"] and not item["is_source_repo"] and not item["in_temp_dir"]
        ),
        None,
    )
    if permanent_install is None and current["complete"] and not current["is_source_repo"] and not current["in_temp_dir"]:
        permanent_install = current

    # Compare running service version against explicit --install-dir target when provided,
    # otherwise against the permanent install or current CLI version.
    target_version = (
        checked["version"]
        if (checked is not None and checked["version"])
        else (permanent_install["version"] if (permanent_install and permanent_install["version"]) else __version__)
    )
    running = _inspect_running(home, target_version)

    complete_available = bool(
        current["complete"]
        or (checked is not None and checked["complete"])
        or any(item["complete"] for item in candidates)
    )

    has_desktop_shortcut = launcher["status"] == "verified" and launcher["on_desktop"] is True
    has_permanent_install = permanent_install is not None
    panel_running = running["status"] == "running"
    has_usable_panel = has_desktop_shortcut or has_permanent_install or panel_running

    if has_desktop_shortcut:
        should_ask = False
        guidance_reason = "already_verified"
    elif panel_running:
        should_ask = False
        guidance_reason = "already_running_no_shortcut"
    elif has_permanent_install:
        should_ask = False
        guidance_reason = "permanent_install_no_shortcut"
    elif pref["set"] is None:
        should_ask = False
        guidance_reason = "preference_uncertain"
    elif pref["set"] is True:
        should_ask = False
        if pref["choice"] == "configured":
            guidance_reason = (
                "launcher_needs_repair"
                if launcher["status"] in ("broken", "conflict")
                else "configured_without_launcher"
            )
        elif pref["choice"] == "temporary":
            guidance_reason = "remembered_temporary"
        else:
            guidance_reason = "remembered_declined"
    else:
        should_ask = True
        guidance_reason = "ask_first_time"

    icon_source = permanent_install or (checked if checked and checked["exists"] else current)

    return {
        "version": __version__,
        "platform": {
            "system": sys.platform,
            "name": _platform_name(),
            "release": platform.release(),
            "machine": platform.machine(),
            "has_display": _has_display(),
        },
        "python": {
            "version": ".".join(str(part) for part in sys.version_info[:3]),
            "executable": sys.executable,
            "compatible": sys.version_info >= MIN_PYTHON,
            "minimum": f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]}",
        },
        "invocation": {
            "kind": current["kind"],
            "path": current["path"],
            "complete": current["complete"],
            "is_source_repo": current["is_source_repo"],
            "in_temp_dir": current["in_temp_dir"],
        },
        "installation": {
            "current": current,
            "checked_dir": checked,
            "candidates": candidates,
            "permanent_install": permanent_install,
            "complete_available": complete_available,
            "source_repo_detected": current["is_source_repo"] or any(item["is_source_repo"] for item in candidates),
        },
        "panel_module": current["panel_module"],
        "accounts_module": current["accounts_module"],
        "guidance_docs": current["guidance_docs"],
        "running": running,
        "desktop": desktop_info,
        "launcher": launcher,
        "icons": {
            "ico": icon_source["icons"]["ico"],
            "svg": icon_source["icons"]["svg"],
            "launcher_icon": launcher["icon_valid"],
        },
        "preference": pref,
        "guidance": {
            "has_usable_panel": has_usable_panel,
            "has_desktop_shortcut": has_desktop_shortcut,
            "has_permanent_install": has_permanent_install,
            "has_verified_panel": has_desktop_shortcut,
            "panel_running": panel_running,
            "should_ask_onboarding": should_ask,
            "reason": guidance_reason,
        },
    }
