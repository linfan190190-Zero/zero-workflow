"""Two-dimensional bootstrap discovery: real local CLI engines, available models, and reasoning effort levels."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import SUPPORTED_HOSTS, VALID_ROLES
from .errors import ZeroWorkflowError

def _find_binary(names: tuple[str, ...], custom_path: str | None = None) -> str | None:
    if custom_path:
        p = Path(custom_path).expanduser()
        if p.is_file():
            return str(p.resolve())
        return None
    for name in names:
        hit = shutil.which(name)
        if hit:
            # Avoid PowerShell .ps1 wrapper on Windows when .cmd sibling exists
            if hit.lower().endswith(".ps1"):
                cmd_sibling = Path(hit).with_suffix(".cmd")
                if cmd_sibling.is_file():
                    return str(cmd_sibling)
            return hit
    return None


def _safe_read_text(path: Path) -> tuple[str | None, bool]:
    """Return (content, blocked_by_sandbox). Never fabricates missing files."""
    try:
        return path.read_text(encoding="utf-8", errors="replace"), False
    except FileNotFoundError:
        return None, False
    except PermissionError:
        return None, True
    except OSError:
        return None, True


def _probe_agy_cli_models(agy_bin: str | None) -> tuple[list[str], str]:
    """Query real account-available Antigravity models via `agy models` when agy CLI is installed."""
    if not agy_bin:
        return [], "agy_cli_not_installed"
    try:
        proc = subprocess.run(
            [agy_bin, "models"],
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            shell=False,
            stdin=subprocess.DEVNULL,
            cwd=Path.home(),
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return [], "agy_models_probe_failed"

    if proc.returncode != 0:
        return [], "agy_models_probe_failed"

    raw = (proc.stdout or "").strip()
    if not raw:
        return [], "agy_models_empty"

    models = list(agy_model_labels(raw))
    return models, ("agy_cli_models" if models else "agy_models_unparsed")


def agy_model_labels(raw: str) -> dict[str, str]:
    """Use the actual slug for dispatch. Keep its display name and effort together."""
    labels = {}

    def add(slug, name=None):
        if not isinstance(slug, str) or not re.fullmatch(r"[a-zA-Z0-9][\w./:+-]{0,118}", slug):
            return
        if slug.lower() in {"id", "models", "model", "slug", "warning", "error"}:
            return
        labels[slug] = name.strip()[:120] if isinstance(name, str) and name.strip() else slug

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        for line in raw.splitlines():
            columns = re.split(r"\t|\s{2,}", line.strip().lstrip("-*•").strip(), maxsplit=1)
            add(*columns)
    else:
        rows = parsed.get("models", []) if isinstance(parsed, dict) else parsed
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict):
                add(row.get("id") or row.get("slug") or row.get("name"),
                    row.get("displayName") or row.get("display_name") or row.get("name"))
            elif isinstance(row, str):
                add(row.strip())
    return labels


def _discover_codex_models() -> dict[str, Any]:
    """Read Codex local model cache and config.toml if accessible (fails open in sandboxes)."""
    codex_dir = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
    models: list[str] = []
    default_model: str | None = None
    default_effort: str | None = None
    effort_levels: list[str] = []
    by_model: dict[str,list[str]] = {}
    source = "not_found"
    sandbox_restricted = False

    cfg_text, cfg_blocked = _safe_read_text(codex_dir / "config.toml")
    if cfg_blocked:
        sandbox_restricted = True
    if cfg_text:
        source = str(codex_dir / "config.toml")
        cfg_text = re.split(r"(?m)^\s*\[", cfg_text, maxsplit=1)[0]
        m_model = re.search(r'^\s*model\s*=\s*"([^"]+)"', cfg_text, re.MULTILINE)
        m_effort = re.search(r'^\s*model_reasoning_effort\s*=\s*"([^"]+)"', cfg_text, re.MULTILINE)
        if m_model:
            default_model = m_model.group(1)
            models.append(default_model)
        if m_effort:
            default_effort = m_effort.group(1)

    cache_text, cache_blocked = _safe_read_text(codex_dir / "models_cache.json")
    if cache_blocked:
        sandbox_restricted = True
    if cache_text:
        try:
            cache_obj = json.loads(cache_text)
            items = cache_obj.get("models", cache_obj) if isinstance(cache_obj, dict) else cache_obj
            discovered_efforts: list[str] = []
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        slug = item.get("slug") or item.get("id") or item.get("model")
                        if slug and str(slug) not in models:
                            models.append(str(slug))
                        effs = item.get("supported_reasoning_levels") or item.get("reasoning_levels")
                        if isinstance(effs, list):
                            for ef in effs:
                                ef_val = ef.get("effort") if isinstance(ef, dict) else ef
                                if isinstance(ef_val, str) and slug:
                                    by_model.setdefault(str(slug), []).append(ef_val)
                                if isinstance(ef_val, str) and ef_val not in discovered_efforts:
                                    discovered_efforts.append(ef_val)
                    elif isinstance(item, str) and item not in models:
                        models.append(item)
            if discovered_efforts:
                effort_levels = discovered_efforts
            source = str(codex_dir / "models_cache.json")
        except json.JSONDecodeError:
            pass

    if sandbox_restricted and source == "not_found":
        source = "unavailable_or_sandboxed"

    return {
        "models": models[:25],
        "default_model": default_model,
        "default_effort": default_effort,
        "effort_levels": effort_levels,
        "efforts_by_model": by_model,
        "source": source,
        "sandbox_restricted": sandbox_restricted,
    }


def _discover_claude_models() -> dict[str, Any]:
    claude_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude")))
    aliases = []
    configured_model: str | None = None
    default_effort: str | None = None
    source = "not_found"
    allowed = None
    settings_text, blocked = _safe_read_text(claude_dir / "settings.json")
    if settings_text:
        try:
            data = json.loads(settings_text)
            if isinstance(data, dict):
                if data.get("model"):
                    configured_model = str(data["model"])
                    if configured_model not in aliases:
                        aliases.insert(0, configured_model)
                    source = str(claude_dir / "settings.json")
                if isinstance(data.get("availableModels"), list):
                    allowed = [m for m in data["availableModels"] if isinstance(m, str)]
                eff = data.get("effortLevel") or data.get("reasoningEffort")
                if isinstance(eff, str) and eff.strip():
                    default_effort = eff.strip()
        except json.JSONDecodeError:
            pass
    return {
        "models": aliases,
        "allowed_models": allowed,
        "default_model": configured_model,
        "default_effort": default_effort,
        "effort_levels": [],
        "source": source,
        "sandbox_restricted": blocked,
    }


def _discover_antigravity_models(agy_bin: str | None) -> dict[str, Any]:
    cli_settings = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
    configured_model: str | None = None
    settings_text, blocked = _safe_read_text(cli_settings)
    if settings_text:
        try:
            data = json.loads(settings_text)
            if isinstance(data, dict) and data.get("model"):
                configured_model = str(data["model"])
        except json.JSONDecodeError:
            pass

    real_models, probe_source = _probe_agy_cli_models(agy_bin)
    if configured_model and configured_model not in real_models:
        real_models.insert(0, configured_model)

    return {
        "real_models": real_models,
        "source": probe_source,
        "cli_default_model": configured_model,
        "subagent_default": "inherit",
        "swarm_hint": "In /swarm mode, call swarm(action='models', all=true) to read all real Antigravity client models.",
        "sandbox_restricted": blocked,
    }


def discover_environment(
    host: str,
    custom_binaries: dict[str, str] | None = None,
    roles: list[str] | None = None,
) -> dict[str, Any]:
    """Probe real installed engines, models, and effort levels without fabricating capabilities."""
    if host not in SUPPORTED_HOSTS:
        raise ZeroWorkflowError(f"Unsupported host '{host}'. Supported: {', '.join(SUPPORTED_HOSTS)}")

    custom = custom_binaries or {}
    claude_bin = _find_binary(("claude.cmd", "claude.exe", "claude"), custom.get("claude-cli"))
    codex_bin = _find_binary(("codex.cmd", "codex.exe", "codex"), custom.get("codex-cli"))
    agy_bin = _find_binary(("agy.cmd", "agy.exe", "agy"), custom.get("agy-cli"))

    claude_info = _discover_claude_models()
    codex_info = _discover_codex_models()
    agy_info = _discover_antigravity_models(agy_bin)

    # Check if user-global ~/.zero-workflow home is readable/writable (sandbox indicator)
    home_blocked = False
    try:
        (Path.home() / ".zero-workflow").stat()
    except FileNotFoundError:
        home_blocked = False
    except PermissionError:
        home_blocked = True
    except OSError:
        home_blocked = True

    sandbox_restricted = bool(
        home_blocked
        or claude_info["sandbox_restricted"]
        or codex_info["sandbox_restricted"]
        or agy_info["sandbox_restricted"]
    )

    native_models = (
        agy_info["real_models"]
        if host == "antigravity"
        else (claude_info["models"] if host == "claude-code" else codex_info["models"])
    )
    native_efforts = (
        []
        if host == "antigravity"
        else (claude_info["effort_levels"] if host == "claude-code" else codex_info["effort_levels"])
    )

    engines: dict[str, Any] = {
        "native": {
            "available": True,
            "requires_host_confirmation": True,
            "kind": "client",
            "host": host,
            "models": native_models,
            "subagent_default": "inherit",
            "effort_levels": native_efforts,
            "details": (
                agy_info if host == "antigravity" else (claude_info if host == "claude-code" else codex_info)
            ),
        },
        "claude-cli": {
            "available": claude_bin is not None,
            "kind": "cli",
            "binary": claude_bin,
            "models": claude_info["models"] if claude_bin else [],
            "default_model": claude_info["default_model"] if claude_bin else None,
            "effort_levels": claude_info["effort_levels"] if claude_bin else [],
            "default_effort": claude_info["default_effort"] if claude_bin else None,
            "source": claude_info["source"],
        },
        "codex-cli": {
            "available": codex_bin is not None,
            "kind": "cli",
            "binary": codex_bin,
            "models": codex_info["models"] if codex_bin else [],
            "default_model": codex_info["default_model"] if codex_bin else None,
            "effort_levels": codex_info["effort_levels"] if codex_bin else [],
            "default_effort": codex_info["default_effort"] if codex_bin else None,
            "source": codex_info["source"],
        },
        "agy-cli": {
            "available": agy_bin is not None,
            "kind": "cli",
            "binary": agy_bin,
            "models": agy_info["real_models"] if agy_bin else [],
            "default_model": agy_info["cli_default_model"] if agy_bin else None,
            "effort_levels": [],
            "source": agy_info["source"],
        },
    }

    engines["codex-cli"]["efforts_by_model"] = codex_info["efforts_by_model"]
    for engine, details in engines.items():
        details["account_access"] = "unverified"
        details["detection"] = "caller_selected" if engine == "native" else ("installed" if details["available"] else "not_found")
    # Build a clean list containing ONLY detected/usable agents for user-facing display
    available_agents: list[dict[str, Any]] = [
        {
            "engine": "native",
            "name": {"antigravity": "Antigravity", "claude-code": "Claude Code", "codex": "Codex"}[host],
            "kind": "client",
            "models": native_models,
            "effort_levels": native_efforts,
        }
    ]
    for eng_id, display_name in (
        ("agy-cli", "Antigravity CLI (agy)"),
        ("claude-cli", "Claude Code"),
        ("codex-cli", "Codex"),
    ):
        eng = engines[eng_id]
        if eng["available"]:
            available_agents.append(
                {
                    "engine": eng_id,
                    "name": display_name,
                    "kind": "cli",
                    "binary": eng["binary"],
                    "models": eng["models"],
                    "default_model": eng.get("default_model"),
                    "effort_levels": eng.get("effort_levels", []),
                    "efforts_by_model": eng.get("efforts_by_model", {}),
                    "default_effort": eng.get("default_effort"),
                }
            )
    for item in available_agents:
        item["detection"] = engines[item["engine"]]["detection"]
        item["account_access"] = "unverified"
    # A local cache is neither evidence of an installed client nor of account entitlements.
    selected = VALID_ROLES if roles is None else roles
    if any(role not in VALID_ROLES for role in selected):
        raise ZeroWorkflowError("Unknown role.")
    recommendations = {
        role: {"engine": "native", "model": "inherit", "reasoning_effort": None,
               "mode": {"brain": "orchestrator", "builder": "workspace-write"}.get(role, "read-only")}
        for role in selected
    }
    return {
        "host": host,
        "sandbox_restricted": sandbox_restricted,
        "available_agents": available_agents,
        "engines": engines,
        "recommended_matrix": recommendations,
        "collaboration_note": (
            "原生代理取决于当前客户端。模型列表来自本地配置、缓存或探测，账号权限尚未确认。若要跨软件协作"
            "或单独指定精确模型与思考程度，需安装对应 CLI（或在 /swarm 中直接分配）。"
        ),
        "note": "Only display detected agents from available_agents to the user. Confirm before running 'bind'.",
    }
