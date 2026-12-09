"""Two-dimensional bootstrap discovery: real local CLI engines, available models, and reasoning effort levels."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import SUPPORTED_HOSTS
from .errors import ZeroWorkflowError

WINDOWS_PREFERRED_EXTS = (".cmd", ".exe", ".bat")

CLAUDE_EFFORT_LEVELS = ["low", "medium", "high", "max"]
CODEX_EFFORT_LEVELS = ["low", "medium", "high", "xhigh"]


def _find_binary(names: tuple[str, ...], custom_path: str | None = None) -> str | None:
    if custom_path:
        p = Path(custom_path).expanduser()
        if p.is_file():
            return str(p.resolve())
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
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return [], "agy_models_probe_failed"

    if proc.returncode != 0:
        return [], "agy_models_probe_failed"

    raw = (proc.stdout or "").strip()
    if not raw:
        return [], "agy_models_empty"

    # Try JSON first if `agy models` emits JSON
    try:
        parsed = json.loads(raw)
        items = parsed.get("models", parsed) if isinstance(parsed, dict) else parsed
        if isinstance(items, list):
            found: list[str] = []
            for item in items:
                if isinstance(item, dict):
                    label = item.get("displayName") or item.get("name") or item.get("slug") or item.get("id")
                    if label and str(label) not in found:
                        found.append(str(label))
                elif isinstance(item, str) and item.strip() and item.strip() not in found:
                    found.append(item.strip())
            if found:
                return found[:30], "agy_cli_models"
    except json.JSONDecodeError:
        pass

    # Fallback: parse clean text lines from `agy models`
    found_lines: list[str] = []
    for line in raw.splitlines():
        cleaned = line.strip().lstrip("-*•").strip()
        if not cleaned or cleaned.lower().startswith(("available models", "models:", "id ", "---", "===")):
            continue
        # Take the model identifier before tab or multi-space display columns
        token = re.split(r"\t|\s{2,}", cleaned, maxsplit=1)[0].strip()
        if token and token not in found_lines:
            found_lines.append(token)
    return found_lines[:30], ("agy_cli_models" if found_lines else "agy_models_unparsed")


def _discover_codex_models() -> dict[str, Any]:
    """Read Codex local model cache and config.toml if accessible (fails open in sandboxes)."""
    codex_dir = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
    models: list[str] = []
    default_model: str | None = None
    default_effort: str | None = None
    effort_levels: list[str] = list(CODEX_EFFORT_LEVELS)
    source = "not_found"
    sandbox_restricted = False

    cfg_text, cfg_blocked = _safe_read_text(codex_dir / "config.toml")
    if cfg_blocked:
        sandbox_restricted = True
    if cfg_text:
        source = str(codex_dir / "config.toml")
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
        "source": source,
        "sandbox_restricted": sandbox_restricted,
    }


def _discover_claude_models() -> dict[str, Any]:
    claude_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude")))
    aliases = ["opus", "sonnet", "haiku"]
    configured_model: str | None = None
    default_effort: str | None = None
    source = "official_cli_aliases"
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
                eff = data.get("effortLevel") or data.get("reasoningEffort")
                if isinstance(eff, str) and eff.strip():
                    default_effort = eff.strip()
        except json.JSONDecodeError:
            pass
    return {
        "models": aliases,
        "default_model": configured_model,
        "default_effort": default_effort,
        "effort_levels": list(CLAUDE_EFFORT_LEVELS),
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
                    "default_effort": eng.get("default_effort"),
                }
            )
    # If Codex Desktop/App is installed (real local models_cache/config found) without CLI in PATH
    if not engines["codex-cli"]["available"] and host != "codex" and codex_info["models"]:
        available_agents.append(
            {
                "engine": "codex-client",
                "name": "Codex",
                "kind": "client_only",
                "binary": None,
                "models": codex_info["models"],
                "default_model": codex_info["default_model"],
                "effort_levels": codex_info["effort_levels"],
                "default_effort": codex_info["default_effort"],
                "note": "检测到 Codex 客户端与真实模型，但未装 CLI，暂不可从当前客户端直接派活（安装 codex CLI 后即可跨软件联动）。",
            }
        )

    recommendations = _build_recommendations(host, engines, codex_info, claude_info)
    return {
        "host": host,
        "sandbox_restricted": sandbox_restricted,
        "available_agents": available_agents,
        "engines": engines,
        "recommended_matrix": recommendations,
        "collaboration_note": (
            "当前客户端可直接调动自身内置代理；若要跨软件联动（如让 Antigravity、Claude Code、Codex 互相派活）"
            "或单独指定精确模型与思考程度，需安装对应 CLI（或在 /swarm 中直接分配）。"
        ),
        "note": "Only display detected agents from available_agents to the user. Confirm before running 'bind'.",
    }


def _build_recommendations(
    host: str,
    engines: dict[str, Any],
    codex_info: dict[str, Any],
    claude_info: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Build concrete 4-role recommendations tailored to actually detected engines."""
    claude_opus = claude_info["default_model"] if (claude_info["default_model"] and "opus" in claude_info["default_model"].lower()) else "opus"
    codex_primary = codex_info["default_model"] or (codex_info["models"][0] if codex_info["models"] else None)

    if host == "antigravity":
        rec: dict[str, dict[str, Any]] = {
            "brain": {"engine": "native", "model": "inherit", "reasoning_effort": None, "mode": "orchestrator"},
            "researcher": {"engine": "native", "model": "inherit", "reasoning_effort": None, "mode": "read-only"},
            "builder": {"engine": "native", "model": "inherit", "reasoning_effort": None, "mode": "workspace-write"},
            "reviewer": {"engine": "native", "model": "inherit", "reasoning_effort": None, "mode": "read-only"},
        }
        if engines["codex-cli"]["available"] and codex_primary:
            rec["builder"] = {
                "engine": "codex-cli",
                "model": codex_primary,
                "reasoning_effort": codex_info["default_effort"] or "high",
                "mode": "workspace-write",
            }
        if engines["claude-cli"]["available"]:
            rec["reviewer"] = {
                "engine": "claude-cli",
                "model": claude_opus,
                "reasoning_effort": claude_info["default_effort"] or "high",
                "mode": "read-only",
            }
        return rec

    if host == "claude-code":
        rec = {
            "brain": {"engine": "native", "model": claude_opus, "reasoning_effort": "high", "mode": "orchestrator"},
            "researcher": {"engine": "native", "model": "haiku", "reasoning_effort": "low", "mode": "read-only"},
            "builder": {"engine": "native", "model": "sonnet", "reasoning_effort": "medium", "mode": "workspace-write"},
            "reviewer": {"engine": "native", "model": claude_opus, "reasoning_effort": "high", "mode": "read-only"},
        }
        if engines["codex-cli"]["available"] and codex_primary:
            rec["reviewer"] = {
                "engine": "codex-cli",
                "model": codex_primary,
                "reasoning_effort": codex_info["default_effort"] or "high",
                "mode": "read-only",
            }
        return rec

    # codex host
    primary = codex_primary or "<codex-model>"
    rec = {
        "brain": {"engine": "native", "model": primary, "reasoning_effort": "high", "mode": "orchestrator"},
        "researcher": {"engine": "native", "model": primary, "reasoning_effort": "low", "mode": "read-only"},
        "builder": {"engine": "native", "model": primary, "reasoning_effort": "medium", "mode": "workspace-write"},
        "reviewer": {"engine": "native", "model": primary, "reasoning_effort": "high", "mode": "read-only"},
    }
    if engines["claude-cli"]["available"]:
        rec["reviewer"] = {
            "engine": "claude-cli",
            "model": claude_opus,
            "reasoning_effort": "high",
            "mode": "read-only",
        }
    return rec
