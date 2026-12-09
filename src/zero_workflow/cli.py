"""Unified CLI for Zero Workflow."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import SUPPORTED_ENGINES, SUPPORTED_HOSTS, VALID_MODES, VALID_ROLES, __version__
from .bindings import bind_role, load_bindings
from .discovery import discover_environment
from .dispatch import dispatch_worker
from .errors import ZeroWorkflowError
from .goals import confirm_goals, finalize_check, init_goals, inspect_goal_state, record_drift_check
from .hosts import deploy_host_plugin, diagnose_project, sync_project_hosts
from .hygiene import check_hygiene
from .paths import discover_project_root
from .state import (
    VALID_FINISH_STATES,
    VALID_WORKSTREAM_STATES,
    checkpoint_workstream,
    finish_workstream,
    init_project,
    inspect_capabilities,
    resume_project,
)


def _normalize_root_arg(argv: list[str]) -> list[str]:
    """Allow --root to appear before or after the subcommand."""
    out: list[str] = []
    root_pair: list[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--root" and i + 1 < len(argv):
            root_pair = ["--root", argv[i + 1]]
            i += 2
            continue
        if tok.startswith("--root="):
            root_pair = [tok]
            i += 1
            continue
        out.append(tok)
        i += 1
    return root_pair + out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zero-workflow",
        description="Zero Workflow — product-grade multi-agent orchestration, continuity, and hygiene CLI.",
        allow_abbrev=False,
    )
    parser.add_argument("--root", help="Explicit target repository root")
    parser.add_argument("--version", action="version", version=f"zero-workflow {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize Zero Workflow inside one shared repository")
    p_init.add_argument("--name", help="Project display name")
    p_init.add_argument("--summary", default="")
    p_init.add_argument("--handoffs", choices=("private", "shared"), default="private")
    p_init.add_argument("--status-file", default="PROJECT_STATUS.md")
    p_init.add_argument(
        "--hosts",
        default="antigravity,claude-code,codex",
        help="Comma-separated hosts to wire inside this repository",
    )
    p_init.add_argument("--force", action="store_true", help="Back up and take over an existing status file")
    p_init.add_argument(
        "--no-goals",
        action="store_true",
        help="Skip creating default MISSION.md / PLAN.md / ACCEPTANCE.md drift-anchor templates",
    )

    p_caps = sub.add_parser("capabilities", help="Inspect read-only project capabilities")
    p_caps.add_argument("--json", action="store_true")

    p_resume = sub.add_parser("resume", help="List neutral workstream inventory or load one workstream by ID")
    p_resume.add_argument("--id", help="Exact active workstream ID")
    p_resume.add_argument("--json", action="store_true")

    for name in ("checkpoint", "handoff"):
        p_cp = sub.add_parser(name, help=f"{'Checkpoint and write handoff' if name == 'handoff' else 'Create or update one workstream'}")
        p_cp.add_argument("--id", required=True)
        p_cp.add_argument("--title", required=True)
        p_cp.add_argument("--goal", required=True)
        p_cp.add_argument("--summary", required=True)
        p_cp.add_argument("--next", dest="next_action", required=True)
        p_cp.add_argument("--state", choices=VALID_WORKSTREAM_STATES, default="active")
        p_cp.add_argument("--decision", action="append", default=[])
        p_cp.add_argument("--blocker", action="append", default=[])
        p_cp.add_argument("--reference", action="append", default=[])
        p_cp.add_argument("--deliverable", action="append", default=[])
        p_cp.add_argument("--phase")
        p_cp.add_argument("--acceptance", action="append", default=[])
        p_cp.add_argument("--alignment")

    p_fin = sub.add_parser("finish", help="Archive a workstream into recent outcomes")
    p_fin.add_argument("--id", required=True)
    p_fin.add_argument("--summary", required=True)
    p_fin.add_argument("--state", choices=VALID_FINISH_STATES, default="completed")

    sub.add_parser("init-goals", help="Create MISSION.md, PLAN.md, and ACCEPTANCE.md templates")
    sub.add_parser("confirm-goals", help="Lock confirmed goal anchor definitions")

    p_anchor = sub.add_parser("anchor", help="Inspect Goal Anchor confirmation and quarantine status")
    p_anchor.add_argument("--json", action="store_true")

    p_drift = sub.add_parser("drift-check", help="Record one bounded Goal Drift Check")
    p_drift.add_argument("--deliverable", action="append", default=[])
    p_drift.add_argument("--phase", required=True)
    p_drift.add_argument("--acceptance", action="append", default=[])
    p_drift.add_argument("--priority-next", required=True)
    p_drift.add_argument("--verdict", choices=("aligned", "warning", "drifted"), required=True)
    p_drift.add_argument("--risk", action="append", default=[])

    sub.add_parser("finalize-check", help="Check whether the project or milestone passes the finalization gate")

    p_hyg = sub.add_parser("hygiene-check", help="Run repository cleanliness and ARCHITECTURE.md shelf alignment checks")
    p_hyg.add_argument("--json", action="store_true")

    p_disc = sub.add_parser("discover", help="Discover installed local CLI engines and available host models")
    p_disc.add_argument("--host", choices=SUPPORTED_HOSTS, required=True)
    p_disc.add_argument("--json", action="store_true")

    p_bind = sub.add_parser("bind", help="Bind engine and model for one role under a host's isolated folder")
    p_bind.add_argument("--host", choices=SUPPORTED_HOSTS, required=True)
    p_bind.add_argument("--role", choices=VALID_ROLES, required=True)
    p_bind.add_argument("--engine", choices=SUPPORTED_ENGINES, required=True)
    p_bind.add_argument("--model", required=True)
    p_bind.add_argument("--mode", choices=VALID_MODES)
    p_bind.add_argument("--effort", dest="reasoning_effort")
    p_bind.add_argument("--binary", dest="binary_path")
    p_bind.add_argument("--scope", choices=("both", "project", "global"), default="both")
    p_bind.add_argument("--json", action="store_true")

    p_show = sub.add_parser("show-bindings", help="Show current engine/model bindings for a host")
    p_show.add_argument("--host", choices=SUPPORTED_HOSTS, required=True)
    p_show.add_argument("--json", action="store_true")

    p_disp = sub.add_parser("dispatch", help="Dispatch a work package to a bound worker (supports cross-agent CLIs)")
    p_disp.add_argument("--host", choices=SUPPORTED_HOSTS, required=True)
    p_disp.add_argument("--role", choices=[r for r in VALID_ROLES if r != "brain"], required=True)
    p_disp.add_argument("--prompt", help="Inline task prompt text")
    p_disp.add_argument("--prompt-file", help="Path to UTF-8 file containing the task prompt")
    p_disp.add_argument("--engine", choices=SUPPORTED_ENGINES)
    p_disp.add_argument("--model")
    p_disp.add_argument("--mode", choices=("read-only", "workspace-write"))
    p_disp.add_argument("--effort", dest="reasoning_effort")
    p_disp.add_argument("--binary")
    p_disp.add_argument("--worktree", help="Optional isolated Git worktree directory for parallel builds")
    p_disp.add_argument("--timeout", type=int, default=600)
    p_disp.add_argument("--max-budget-usd", type=float)
    p_disp.add_argument("--dry-run", action="store_true")
    p_disp.add_argument("--json", action="store_true")

    p_sync = sub.add_parser("sync-host", help="Deploy standalone host plugin (e.g. Antigravity) or refresh repo host files")
    p_sync.add_argument("--host", choices=SUPPORTED_HOSTS, required=True)
    p_sync.add_argument("--target-dir", help="Optional explicit plugin target directory")
    p_sync.add_argument("--repo-only", action="store_true", help="Only refresh host files inside --root repo")
    p_sync.add_argument("--json", action="store_true")

    p_doc = sub.add_parser("doctor", help="Run full project health, hygiene, and host-binding diagnostics")
    p_doc.add_argument("--host", choices=SUPPORTED_HOSTS)
    p_doc.add_argument("--json", action="store_true")

    return parser


def _print_output(data: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    raw = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(_normalize_root_arg(raw))
    try:
        if args.command == "discover":
            res = discover_environment(args.host)
            _print_output(res, True)
            return 0

        if args.command == "sync-host" and not args.repo_only:
            target = Path(args.target_dir).expanduser().resolve() if args.target_dir else None
            res = deploy_host_plugin(args.host, target_dir=target)
            _print_output(res, True)
            return 0

        root = discover_project_root(args.root)

        if args.command == "init":
            hosts = [h.strip() for h in args.hosts.split(",") if h.strip()]
            cfg = init_project(
                root=root,
                name=args.name,
                summary=args.summary,
                handoff_mode=args.handoffs,
                status_file=args.status_file,
                force=args.force,
            )
            goals_res = None if args.no_goals else init_goals(root)
            synced = sync_project_hosts(root, hosts)
            _print_output({"config": cfg, "goals": goals_res, "hosts": synced}, True)
            return 0

        if args.command == "capabilities":
            _print_output(inspect_capabilities(root), True)
            return 0

        if args.command == "resume":
            _print_output(resume_project(root, args.id), True)
            return 0

        if args.command in ("checkpoint", "handoff"):
            res = checkpoint_workstream(
                root=root,
                workstream_id=args.id,
                title=args.title,
                goal=args.goal,
                summary=args.summary,
                next_action=args.next_action,
                state=args.state,
                decisions=args.decision,
                blockers=args.blocker,
                references=args.reference,
                deliverables=args.deliverable,
                phase=args.phase,
                acceptance=args.acceptance,
                alignment=args.alignment,
                write_handoff=(args.command == "handoff"),
            )
            _print_output(res, True)
            return 0

        if args.command == "finish":
            _print_output(finish_workstream(root, args.id, args.summary, args.state), True)
            return 0

        if args.command == "init-goals":
            _print_output(init_goals(root), True)
            return 0

        if args.command == "confirm-goals":
            _print_output(confirm_goals(root), True)
            return 0

        if args.command == "anchor":
            _print_output(inspect_goal_state(root), True)
            return 0

        if args.command == "drift-check":
            res = record_drift_check(
                root=root,
                deliverables=args.deliverable,
                phase=args.phase,
                acceptance=args.acceptance,
                priority_next=args.priority_next,
                verdict=args.verdict,
                risks=args.risk,
            )
            _print_output(res, True)
            return 0

        if args.command == "finalize-check":
            res = finalize_check(root)
            _print_output(res, True)
            return 0 if res["ready"] else 2

        if args.command == "hygiene-check":
            res = check_hygiene(root)
            _print_output(res, True)
            return 0 if res["passed"] else 2

        if args.command == "bind":
            use_root = root if args.scope in ("both", "project") and (root / ".zero-workflow").is_dir() else None
            res = bind_role(
                host=args.host,
                role=args.role,
                engine=args.engine,
                model=args.model,
                mode=args.mode,
                reasoning_effort=args.reasoning_effort,
                binary_path=args.binary_path,
                root=use_root,
                scope=args.scope,
            )
            # If claude-code repo is initialized, refresh its repo-local zw-*.md model fields
            if args.host == "claude-code" and use_root is not None:
                sync_project_hosts(use_root, ["claude-code"])
            _print_output(res, True)
            return 0

        if args.command == "show-bindings":
            use_root = root if (root / ".zero-workflow").is_dir() else None
            _print_output(load_bindings(args.host, root=use_root), True)
            return 0

        if args.command == "dispatch":
            if args.prompt_file:
                prompt_text = Path(args.prompt_file).read_text(encoding="utf-8")
            elif args.prompt:
                prompt_text = args.prompt
            else:
                raise ZeroWorkflowError("Provide either --prompt or --prompt-file.")
            wt = Path(args.worktree).expanduser().resolve() if args.worktree else None
            res = dispatch_worker(
                root=root,
                host=args.host,
                role=args.role,
                task_prompt=prompt_text,
                engine_override=args.engine,
                model_override=args.model,
                mode_override=args.mode,
                effort_override=args.reasoning_effort,
                binary_override=args.binary,
                worktree_path=wt,
                timeout=args.timeout,
                max_budget_usd=args.max_budget_usd,
                dry_run=args.dry_run,
            )
            _print_output(res, True)
            return 0 if res.get("ok") else 2

        if args.command == "sync-host" and args.repo_only:
            _print_output(sync_project_hosts(root, [args.host]), True)
            return 0

        if args.command == "doctor":
            res = diagnose_project(root, host=args.host)
            _print_output(res, True)
            return 2 if res["counts"]["error"] else 0

        return 0
    except ZeroWorkflowError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"unexpected error: {exc}", file=sys.stderr)
        return 1
