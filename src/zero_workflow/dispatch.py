"""Cross-agent CLI dispatcher with 5 hard safety locks."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from . import SUPPORTED_ENGINES, SUPPORTED_HOSTS, VALID_ROLES
from .bindings import load_bindings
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
        found = _find_binary(("agy.cmd", "agy.exe", "agy"), binary_override)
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
            "--model",
            model,
        ]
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
            "-m",
            model,
            "-s",
            "read-only" if mode == "read-only" else "workspace-write",
        ]
        if reasoning_effort:
            cmd.extend(["-c", f'model_reasoning_effort="{reasoning_effort}"'])
        cmd.append("-")  # Read full UTF-8 prompt from stdin
        return cmd

    if engine == "agy-cli":
        cmd = [
            binary,
            "--output-format",
            "json",
            "--print-timeout",
            f"{timeout}s",
            "--model",
            model,
            "--mode",
            "plan" if mode == "read-only" else "accept-edits",
        ]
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
        last_message = ""
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
                events.append(ev)
                if isinstance(ev, dict):
                    if ev.get("type") == "item.completed" and isinstance(ev.get("item"), dict):
                        txt = ev["item"].get("text")
                        if isinstance(txt, str):
                            last_message = txt
                    elif isinstance(ev.get("message"), str):
                        last_message = ev["message"]
            except json.JSONDecodeError:
                continue
        return {"format": "jsonl", "text": last_message or raw, "events_count": len(events)}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            text = parsed.get("result") or parsed.get("response") or parsed.get("output") or raw
            return {"format": "json", "text": str(text), "raw_json": parsed}
    except json.JSONDecodeError:
        pass
    return {"format": "text", "text": raw, "raw_json": None}


def _append_dispatch_log(root: Path, host: str, entry: dict[str, Any]) -> None:
    log_path = ensure_within(root, root / ".zero-workflow" / "hosts" / host / "dispatch-log.jsonl")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8", newline="\n") as handle:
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
            proc.kill()
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout=stdout, stderr=stderr)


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
) -> dict[str, Any]:
    """Execute one worker task via bound engine with all 5 hard safety locks."""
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

    bindings = load_bindings(host, root=root)
    slot = bindings.get("slots", {}).get(role, {})
    bound_engine = slot.get("engine")
    engine = engine_override or bound_engine
    model = model_override or slot.get("model")
    mode = mode_override or slot.get("mode") or ("read-only" if role in ("researcher", "reviewer") else "workspace-write")
    if effort_override is not None:
        effort = effort_override
    elif engine_override and engine_override != bound_engine:
        effort = None
    else:
        effort = slot.get("reasoning_effort")
    binary_hint = binary_override or slot.get("binary_path")

    if not engine or not model:
        raise ZeroWorkflowError(
            f"Role '{role}' is unbound for host '{host}'. Run 'discover --host {host}' and 'bind' first."
        )
    if engine not in SUPPORTED_ENGINES:
        raise ZeroWorkflowError(f"Unsupported engine '{engine}'.")

    # Enforce read-only roles cannot be silently escalated unless explicitly requested
    if role in ("researcher", "reviewer") and mode != "read-only":
        raise SecurityBoundaryError(f"Role '{role}' is strictly read-only and cannot run in '{mode}' mode.")

    if engine == "native":
        return {
            "ok": True,
            "dispatched": False,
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

    exec_cwd = worktree_path.resolve() if worktree_path else root.resolve()
    if not exec_cwd.is_dir():
        raise ZeroWorkflowError(f"Execution directory does not exist: {exec_cwd}")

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

    child_env = dict(os.environ)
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
                "write_serialized": mode == "workspace-write" and worktree_path is None,
                "enforced_read_only": mode == "read-only",
                "utf8_stdin_bytes": len(full_prompt.encode("utf-8")),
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

    # Lock 2: Write serialization unless running in an isolated Git worktree
    try:
        if mode == "workspace-write" and worktree_path is None:
            wlock = ensure_within(root, root / ".zero-workflow" / "hosts" / host / "workspace-write.lock")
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
        _append_dispatch_log(root, host, {"at": utc_now(), **result})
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
        _append_dispatch_log(root, host, {"at": utc_now(), **result})
        return result

    elapsed = round(time.monotonic() - start, 2)
    payload = _extract_response_payload(engine, proc.stdout or "")
    stderr_excerpt = (proc.stderr or "").strip()[:800]

    # Classify common auth/verification failures cleanly
    combined_err = (stderr_excerpt + " " + payload.get("text", "")).lower()
    error_kind = None
    if proc.returncode != 0:
        if any(tok in combined_err for tok in ("verify", "verification", "auth", "unauthorized", "login", "token")):
            error_kind = "auth_or_verification_required"
        elif any(tok in combined_err for tok in ("quota", "rate limit", "budget", "credit")):
            error_kind = "quota_or_rate_limit"
        else:
            error_kind = "nonzero_exit"

    ok = proc.returncode == 0
    result = {
        "ok": ok,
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
            "error_kind": error_kind,
        },
    )
    return result
