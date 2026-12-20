"""Cross-agent CLI dispatch. Native execution requires a separate host invocation."""

from __future__ import annotations

import signal
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from . import SUPPORTED_ENGINES, SUPPORTED_HOSTS, VALID_ROLES
from .bindings import load_bindings
from .bundle import active_roles
from .discovery import _find_binary
from .errors import SecurityBoundaryError, ZeroWorkflowError
from .paths import ensure_within, file_lock, source_repo_root, utc_now

WORKER_ENV_FLAG = "ZERO_WORKFLOW_WORKER"
EFFORT_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,32}$")

RunnerFn = Callable[..., subprocess.CompletedProcess[str]]


def _load_role_prompt(role: str) -> str:
    role_file = source_repo_root() / "core" / "roles" / f"{role}.md"
    if not role_file.is_file():
        raise ZeroWorkflowError(f"Role template not found: {role_file}")
    return role_file.read_text(encoding="utf-8")


def compose_worker_prompt(role: str, task_prompt: str, extra_constraints: str = "") -> str:
    role_doc = _load_role_prompt(role)
    guard = (
        "## Runtime Worker Guardrails\n"
        "- You were dispatched as a stateless leaf worker (`ZERO_WORKFLOW_WORKER=1`).\n"
        "- NEVER spawn another external agent CLI or invoke Zero Workflow orchestration recursively.\n"
        "- NEVER modify `PROJECT_STATUS.md` or `.zero-workflow/` state files; only the Brain persists state.\n"
        "- Return only the concise structured Hand-Back report defined in your role instructions.\n"
    )
    parts = [role_doc.strip(), guard.strip()]
    if extra_constraints.strip():
        parts.append("## Brain Scope Constraints\n" + extra_constraints.strip())
    parts.append("## Assigned Work Package\n" + task_prompt.strip())
    return "\n\n---\n\n".join(parts) + "\n"


def resolve_engine_binary(engine: str, binary_override: str | None = None) -> str:
    if engine == "claude-cli":
        found = _find_binary(("claude.cmd", "claude.exe", "claude"), binary_override)
    elif engine == "codex-cli":
        found = _find_binary(("codex.cmd", "codex.exe", "codex"), binary_override)
    elif engine == "agy-cli":
        found = _find_binary(("agy.exe", "agy.cmd", "agy"), binary_override)
    else:
        raise ZeroWorkflowError(f"Engine '{engine}' is not an external CLI engine.")
    if not found:
        raise ZeroWorkflowError(
            f"External engine '{engine}' CLI executable not found in PATH. "
            "Install the CLI or configure 'binary_path' via 'bind', or fall back to engine='native'."
        )
    return found


def build_cli_command(
    engine: str,
    binary: str,
    model: str,
    mode: str,
    cwd: Path,
    timeout: int,
    reasoning_effort: str | None = None,
    max_budget_usd: float | None = None,
    prompt: str | None = None,
) -> list[str]:
    """Construct exact, shell-free, Windows-safe headless command arrays with hard read-only locks."""
    if not model or not model.isprintable() or model.startswith("-") or model in {"inherit", "<codex-model>"}:
        raise ZeroWorkflowError("An external worker requires an explicit model identifier.")
    if timeout <= 0:
        raise ZeroWorkflowError("Timeout must be positive.")
    if max_budget_usd is not None and (engine != "claude-cli" or not 0 < max_budget_usd < float("inf")):
        raise ZeroWorkflowError("Only claude-cli supports a positive finite budget limit.")
    if mode not in ("read-only", "workspace-write"):
        raise ZeroWorkflowError(f"External worker mode must be 'read-only' or 'workspace-write', got '{mode}'.")
    if reasoning_effort is not None and not EFFORT_PATTERN.match(reasoning_effort):
        raise ZeroWorkflowError(
            f"Invalid reasoning_effort '{reasoning_effort}'. Use only ASCII letters, digits, '.', '_', or '-'."
        )

    if engine == "claude-cli":
        cmd = [
            binary,
            "-p",
            "--output-format",
            "json",
            "--disable-slash-commands",
            "--no-session-persistence",
        ]
        if model != "default":
            cmd.extend(["--model", model])
        if mode == "read-only":
            cmd.extend(["--permission-mode", "plan", "--allowedTools", "Read,Grep,Glob"])
        else:
            cmd.extend(["--permission-mode", "acceptEdits"])
        if reasoning_effort:
            cmd.extend(["--effort", reasoning_effort])
        if max_budget_usd is not None:
            cmd.extend(["--max-budget-usd", str(max_budget_usd)])
        return cmd

    if engine == "codex-cli":
        cmd = [
            binary,
            "-a",
            "never",
            "exec",
            "--json",
            "--ephemeral",
            "--skip-git-repo-check",
            "-C",
            str(cwd),
        ]
        if model != "default":
            cmd.extend(["-m", model])
        cmd.extend([
            "-s",
            "read-only" if mode == "read-only" else "workspace-write",
        ])
        if reasoning_effort:
            cmd.extend(["-c", f'model_reasoning_effort="{reasoning_effort}"'])
        cmd.append("-")  # Read full UTF-8 prompt from stdin
        return cmd

    if engine == "agy-cli":
        cmd = [
            binary,
            "--output-format",
            "json",
            "--disable-slash-commands",
            "--print-timeout",
            f"{timeout}s",
        ]
        if model != "default":
            cmd.extend(["--model", model])
        cmd.extend([
            "--mode",
            "plan" if mode == "read-only" else "accept-edits",
        ])
        if mode == "read-only":
            cmd.append("--sandbox")
        if reasoning_effort:
            cmd.extend(["--effort", reasoning_effort])
        if prompt is not None:
            cmd.append(f"-p={prompt}")
        return cmd

    raise ZeroWorkflowError(f"Unsupported external engine: {engine}")


def _extract_response_payload(engine: str, stdout_text: str) -> dict[str, Any]:
    raw = stdout_text.strip()
    if not raw:
        return {"format": "empty", "text": "", "raw_json": None}
    if engine == "codex-cli":
        # codex exec --json emits JSONL events
        events = []
        failed = False
        last_message = ""
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
                events.append(ev)
                if isinstance(ev, dict):
                    if ev.get("type") in {"error", "turn.failed"}:
                        failed = True
                    if ev.get("type") == "item.completed" and isinstance(ev.get("item"), dict):
                        txt = ev["item"].get("text")
                        if ev["item"].get("type") in (None, "agent_message") and isinstance(txt, str):
                            last_message = txt
            except json.JSONDecodeError:
                continue
        return {"format": "jsonl", "text": last_message.strip(), "failed": failed, "events_count": len(events)}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            text = parsed.get("result") or parsed.get("response") or parsed.get("output") or parsed.get("text") or ""
            return {"format": "json", "text": text.strip() if isinstance(text, str) else "", "raw_json": parsed,
                    "failed": bool(parsed.get("is_error") or parsed.get("error") or parsed.get("success") is False or
                                   (engine=="agy-cli" and parsed.get("status","SUCCESS")!="SUCCESS"))}
    except json.JSONDecodeError:
        pass
    return {"format": "text", "text": raw, "raw_json": None, "failed": True}


def _summary(text: str) -> str:
    # Retain only a short local excerpt, never the prompt, environment or raw event log.
    from .records import SECRET
    if SECRET.search(text) or re.search(r"(?i)(?:token|cookie|authorization|session)\s*[:=]",text):
        return "回复可能包含敏感内容，已隐藏。"
    return re.sub(r"\S+@\S+|[\w-]{36,}", "•••",text.strip())[:600]


def _append_dispatch_log(root: Path, host: str, entry: dict[str, Any]) -> None:
    log_path = ensure_within(root, root / ".zero-workflow" / "hosts" / host / "dispatch-log.jsonl")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(log_path.with_suffix(".lock")), log_path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _run_subprocess_tree(
    cmd: list[str],
    *,
    input_text: str | None,
    timeout: int,
    cwd: str,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    """Run a child command without a shell and terminate its full process tree on timeout."""
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
        cwd=cwd,
        env=env,
        start_new_session=os.name != "nt",
    )
    try:
        stdout, stderr = proc.communicate(input=input_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                shell=False,
                check=False,
            )
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout=stdout, stderr=stderr)


def _validate_worktree(root: Path, candidate: Path) -> Path:
    """Only a registered sibling checkout of the same repository counts as isolation."""
    def git_dir(where, flag):
        try:
            proc = subprocess.run(["git", "-C", str(where), "rev-parse", "--path-format=absolute", flag],
                                  capture_output=True, check=True, text=True, encoding="utf-8", timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            raise SecurityBoundaryError("Cannot identify Git worktree.") from exc
        return Path(proc.stdout.strip()).resolve()

    path = candidate.resolve()
    root = root.resolve()
    if (path == root or not path.is_dir() or git_dir(path, "--show-toplevel") != path
            or git_dir(root, "--show-toplevel") == path
            or git_dir(path, "--git-common-dir") != git_dir(root, "--git-common-dir")):
        raise SecurityBoundaryError("A distinct Git worktree of the same repository is required.")
    return path


def dispatch_worker(
    root: Path,
    host: str,
    role: str,
    task_prompt: str,
    engine_override: str | None = None,
    model_override: str | None = None,
    mode_override: str | None = None,
    effort_override: str | None = None,
    binary_override: str | None = None,
    worktree_path: Path | None = None,
    timeout: int = 600,
    max_budget_usd: float | None = None,
    dry_run: bool = False,
    runner: RunnerFn | None = None,
    test_directory: Path | None = None,
    task_title: str | None = None,
) -> dict[str, Any]:
    """Execute an external worker or return instructions for a native handoff."""
    # Lock 1: Anti-Recursion Guard
    if os.environ.get(WORKER_ENV_FLAG) == "1":
        raise SecurityBoundaryError(
            "Anti-recursion lock triggered: ZERO_WORKFLOW_WORKER=1 is active. "
            "Leaf workers are forbidden from dispatching nested agents."
        )

    if host not in SUPPORTED_HOSTS:
        raise ZeroWorkflowError(f"Unsupported host '{host}'.")
    if role not in VALID_ROLES or role == "brain":
        raise ZeroWorkflowError(f"Dispatch role must be a worker role (not 'brain'): {', '.join(r for r in VALID_ROLES if r != 'brain')}")

    if not (root / ".zero-workflow/config.json").is_file():
        raise ZeroWorkflowError("Project dispatch requires initialization.")
    if role not in active_roles(root):
        raise ZeroWorkflowError(f"Worker role '{role}' is not enabled for this project.")
    if not task_prompt.strip():
        raise ZeroWorkflowError("An empty task cannot be dispatched.")
    bindings = load_bindings(host, root=root)
    slot = bindings.get("slots", {}).get(role, {})
    bound_engine = slot.get("engine")
    engine = engine_override or bound_engine or "native"
    switched = engine != bound_engine
    model = model_override or (None if switched else slot.get("model"))
    if engine == "native" and not model:
        model = "inherit"
    mode = mode_override or slot.get("mode") or ("read-only" if role in ("researcher", "reviewer") else "workspace-write")
    if effort_override is not None:
        effort = effort_override or None
    elif switched or (model_override and model_override != slot.get("model")):
        effort = None
    else:
        effort = slot.get("reasoning_effort")
    if engine=="agy-cli" and re.search(r"-(low|medium|high|xhigh|max)$",model or ""):
        if effort and not model.endswith("-"+effort):
            raise ZeroWorkflowError("模型已包含思考档位，请勿另外指定不同档位。")
        effort=None
    binary_hint = binary_override or (None if switched else slot.get("binary_path"))

    if not engine or not model:
        raise ZeroWorkflowError(
            f"Role '{role}' is unbound for host '{host}'. Run 'discover --host {host}' and 'bind' first."
        )
    if engine not in SUPPORTED_ENGINES:
        raise ZeroWorkflowError(f"Unsupported engine '{engine}'.")

    # Enforce read-only roles at the command boundary.
    if role in ("researcher", "reviewer") and mode != "read-only":
        raise SecurityBoundaryError(f"Role '{role}' is strictly read-only and cannot run in '{mode}' mode.")

    if engine == "native":
        if worktree_path or max_budget_usd is not None:
            raise ZeroWorkflowError("Native handoff cannot enforce external worktree or budget settings.")
        return {
            "ok": bool(dry_run),
            "status": "requires_host",
            "dispatched": False,
            "dry_run": dry_run,
            "role_prompt": compose_worker_prompt(role, task_prompt) if not dry_run else None,
            "reasoning_effort": effort,
            "engine": "native",
            "host": host,
            "role": role,
            "model": model,
            "mode": mode,
            "instruction": (
                f"Role '{role}' is bound to native host execution (model='{model}', mode='{mode}'). "
                "Invoke using the active host's built-in subagent or /swarm mechanism."
            ),
        }

    exec_cwd = _validate_worktree(root, worktree_path) if worktree_path else root.resolve()
    if not exec_cwd.is_dir():
        raise ZeroWorkflowError(f"Execution directory does not exist: {exec_cwd}")

    if test_directory is not None:
        if mode != "read-only" or worktree_path or not binary_override:
            raise SecurityBoundaryError("连接测试只允许独立的只读目录和指定程序。")
        exec_cwd=test_directory
        full_prompt=task_prompt
    else:
        full_prompt = compose_worker_prompt(role, task_prompt)
    binary = binary_hint if (dry_run and binary_hint) else resolve_engine_binary(engine, binary_hint)
    prompt_arg = (f"<prompt:{len(full_prompt)} chars>" if dry_run else full_prompt) if engine == "agy-cli" else None
    cmd = build_cli_command(
        engine=engine,
        binary=binary,
        model=model,
        mode=mode,
        cwd=exec_cwd,
        timeout=timeout,
        reasoning_effort=effort,
        max_budget_usd=max_budget_usd,
        prompt=prompt_arg,
    )

    if os.name == "nt" and not dry_run and Path(binary).suffix.lower() in {".cmd", ".bat"}:
        if engine == "agy-cli" or not re.fullmatch(r"[A-Za-z0-9._:/-]+", model):
            raise SecurityBoundaryError("Use a direct executable instead of a batch wrapper for command-line prompt or model arguments.")
    from .client_runtime import cli_environment
    child_env = cli_environment({"codex-cli":"codex", "claude-cli":"claude", "agy-cli":"antigravity"}[engine])
    child_env[WORKER_ENV_FLAG] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "host": host,
            "role": role,
            "engine": engine,
            "model": model,
            "reasoning_effort": effort,
            "mode": mode,
            "cwd": str(exec_cwd),
            "command": cmd,
            "locks": {
                "anti_recursion_env": f"{WORKER_ENV_FLAG}=1",
                "write_serialized": mode == "workspace-write",
                "requested_read_only": mode == "read-only",
                "transport": "argv" if engine == "agy-cli" else "stdin",
                "utf8_stdin_bytes": 0 if engine == "agy-cli" else len(full_prompt.encode("utf-8")),
                "timeout_seconds": timeout,
            },
        }

    stdin_payload = None if engine == "agy-cli" else full_prompt
    start = time.monotonic()

    def _run_once() -> subprocess.CompletedProcess[str]:
        if runner is not None:
            return runner(
                cmd,
                input=stdin_payload,
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                shell=False,
                timeout=timeout,
                cwd=str(exec_cwd),
                env=child_env,
            )
        return _run_subprocess_tree(
            cmd,
            input_text=stdin_payload,
            timeout=timeout,
            cwd=str(exec_cwd),
            env=child_env,
        )

    title="跨客户端连接测试" if test_directory else _summary(task_title or "协作任务")[:72]
    # Serialize write jobs per checkout.
    try:
        if mode == "workspace-write":
            # Multiple hosts targeting the same checkout must acquire the very same lock.
            wlock = ensure_within(exec_cwd, exec_cwd / ".zero-workflow" / "hosts" / "workspace-write.lock")
            with file_lock(wlock, timeout=float(timeout)):
                proc = _run_once()
        else:
            proc = _run_once()
    except subprocess.TimeoutExpired:
        elapsed = round(time.monotonic() - start, 2)
        result = {
            "ok": False,
            "error_kind": "timeout",
            "host": host,
            "role": role,
            "engine": engine,
            "model": model,
            "elapsed_seconds": elapsed,
            "fallback_recommended": "native",
            "message": f"External engine '{engine}' timed out after {timeout}s.",
        }
        _append_dispatch_log(root, host, {"at": utc_now(), "title":title, **result})
        return result
    except OSError as exc:
        result = {
            "ok": False,
            "error_kind": "exec_os_error",
            "host": host,
            "role": role,
            "engine": engine,
            "model": model,
            "fallback_recommended": "native",
            "message": f"Failed to start '{engine}': {exc}",
        }
        _append_dispatch_log(root, host, {"at": utc_now(), "title":title, **result})
        return result

    elapsed = round(time.monotonic() - start, 2)
    payload = _extract_response_payload(engine, proc.stdout or "")
    stderr_excerpt = (proc.stderr or "").strip()[:800]

    # Classify common auth/verification failures cleanly
    raw = payload.get("raw_json")
    error = raw.get("error") if isinstance(raw, dict) else None
    combined_err = (stderr_excerpt + " " + str(error or "") + " " + payload.get("text", "")).lower()
    error_kind = None
    if proc.returncode != 0 or payload.get("failed"):
        if any(tok in combined_err for tok in ("verify", "verification", "auth", "unauthorized", "login", "token")):
            error_kind = "auth_or_verification_required"
        elif any(tok in combined_err for tok in ("quota", "rate limit", "budget", "credit")):
            error_kind = "quota_or_rate_limit"
        else:
            error_kind = "nonzero_exit" if proc.returncode else "invalid_or_failed_response"
    elif not payload.get("text"):
        error_kind = "missing_response"
    elif test_directory and "DEX-OK" not in payload["text"]:
        error_kind = "unexpected_response"
    ok = error_kind is None
    result = {
        "ok": ok,
        "dispatched": True,
        "status": "response_received" if ok else "failed",
        "verified": False,
        "host": host,
        "role": role,
        "engine": engine,
        "model": model,
        "reasoning_effort": effort,
        "mode": mode,
        "returncode": proc.returncode,
        "elapsed_seconds": elapsed,
        "response": payload,
        "stderr_excerpt": stderr_excerpt,
        "error_kind": error_kind,
        "fallback_recommended": None if ok else "native",
    }
    _append_dispatch_log(
        root,
        host,
        {
            "at": utc_now(),
            "role": role,
            "engine": engine,
            "model": model,
            "mode": mode,
            "ok": ok,
            "returncode": proc.returncode,
            "elapsed_seconds": elapsed,
            "title": title, "effort":effort,
            "summary": _summary(payload["text"]) if ok else "",
            "error_kind": error_kind,
        },
    )
    return result
