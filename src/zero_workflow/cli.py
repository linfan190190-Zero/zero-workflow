"""Unified CLI for Zero Workflow."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import SUPPORTED_ENGINES, SUPPORTED_HOSTS, VALID_MODES, VALID_ROLES, __version__
from .bindings import load_bindings
from .config import menu, configure, check_writer, require, select_ids
from .hosts import change_binding
from .records import lessons, save_lesson, ledger
from .state import repair_index, load_config
from .bundle import remove_managed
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
    p_init.add_argument("--summary")
    p_init.add_argument("--handoffs", choices=("private", "shared"))
    p_init.add_argument("--status-file")
    p_init.add_argument(
        "--hosts",
        default=None,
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
        p_cp.add_argument("--decision", action="append")
        p_cp.add_argument("--blocker", action="append")
        p_cp.add_argument("--clear-blockers",action="store_true")
        p_cp.add_argument("--reference", action="append")
        p_cp.add_argument("--deliverable", action="append")
        p_cp.add_argument("--phase")
        p_cp.add_argument("--acceptance", action="append")
        p_cp.add_argument("--alignment")

    p_fin = sub.add_parser("finish", help="Archive a workstream into recent outcomes")
    p_fin.add_argument("--id", required=True)
    p_fin.add_argument("--summary", required=True)
    p_fin.add_argument("--state", choices=VALID_FINISH_STATES, default="completed")

    sub.add_parser("init-goals", help="Create goal templates").add_argument("--id")
    sub.add_parser("confirm-goals", help="Lock confirmed goal anchor definitions").add_argument("--id")

    p_anchor = sub.add_parser("anchor", help="Inspect Goal Anchor confirmation and quarantine status")
    p_anchor.add_argument("--json", action="store_true")

    p_drift = sub.add_parser("drift-check", help="Record one bounded Goal Drift Check")
    p_drift.add_argument("--deliverable", action="append", default=[])
    p_drift.add_argument("--phase", required=True)
    p_drift.add_argument("--acceptance", action="append", default=[])
    p_drift.add_argument("--priority-next", required=True)
    p_drift.add_argument("--verdict", choices=("aligned", "warning", "drifted"), required=True)
    p_anchor.add_argument("--id")
    p_drift.add_argument("--id")
    p_drift.add_argument("--evidence",action="append")
    p_drift.add_argument("--risk", action="append", default=[])

    sub.add_parser("finalize-check", help="Check finalization gate").add_argument("--id")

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
    p_bind.add_argument("--scope", choices=("both", "project", "global"), default="project")
    p_bind.add_argument("--json", action="store_true")

    p_show = sub.add_parser("show-bindings", help="Show current engine/model bindings for a host")
    p_show.add_argument("--host", choices=SUPPORTED_HOSTS, required=True)
    p_show.add_argument("--json", action="store_true")

    p_disp = sub.add_parser("dispatch", help="Dispatch a work package to a bound worker (supports cross-agent CLIs)")
    p_disp.add_argument("--title", help="Short task label for local collaboration history")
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

    for cmd in ("modules","explain"):
        sub.add_parser(cmd).add_argument("--json",action="store_true")
    for cmd in ("init","configure","migrate","enable","disable","profile","config"):
        p=p_init if cmd=="init" else sub.add_parser(cmd)
        if cmd in ("enable","disable","profile","config"):
            p.add_argument("value",nargs="?" if cmd=="config" else None)
        p.add_argument("--modules","--profile",dest="selection",help="A, B, C, reuse, none, or 1+2")
        p.add_argument("--host",choices=SUPPORTED_HOSTS)
        p.add_argument("--roles",help="Comma-separated enabled workers or none")
        p.add_argument("--review",choices=("self","independent","cross"))
        p.add_argument("--policy",choices=("manual","auto","fixed"))
        p.add_argument("--level",choices=("standard","loose","strict"))
        p.add_argument("--dry-run",action="store_true")
        p.add_argument("--confirm",action="store_true")
        p.add_argument("--json",action="store_true")
    for cmd in ("repair","uninstall","upgrade","restore-config"):
        p=sub.add_parser(cmd)
        p.add_argument("--confirm",action="store_true")
        p.add_argument("--dry-run",action="store_true")
    p=sub.add_parser("unbind")
    p.add_argument("--host",choices=SUPPORTED_HOSTS,required=True)
    p.add_argument("--role",choices=VALID_ROLES,required=True)
    p.add_argument("--scope",choices=("project","global","both"),default="project")
    sub.add_parser("panel").add_argument("--no-browser",action="store_true")
    p_check = sub.add_parser("panel-check", help="Read-only check of Zero Dex panel, launcher, and runtime state")
    p_check.add_argument("--install-dir", help="Optional candidate installation directory to inspect")
    p_check.add_argument("--json", action="store_true")
    p_pref = sub.add_parser("panel-preference", help="Read or save local Zero Dex desktop panel onboarding choice")
    p_pref.add_argument("--choice", choices=("configured", "temporary", "declined", "clear"))
    p_pref.add_argument("--install-dir", help="Verified permanent installation directory (configured only)")
    p_pref.add_argument("--launcher-path", help="Verified launcher/shortcut path (configured only)")
    p_pref.add_argument("--json", action="store_true")
    p=sub.add_parser("experience")
    p.add_argument("action",choices=("list","save","archive","promote","history"))
    p.add_argument("--scope",choices=("project","personal","all"))
    p.add_argument("--confirm",action="store_true")
    for arg in ("id","query","title","context","kind","body","evidence","status"):
        p.add_argument("--"+arg)
    for cmd in ("release","review"):
        p=sub.add_parser(cmd)
        p.add_argument("action",choices=("list","record"))
        for arg in ("summary","evidence","artifact","rollback","verdict","reviewer"):
            p.add_argument("--"+arg)
    return parser


def _print_output(data: Any, as_json: bool) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def configuration_command(root,args):
    current=menu(root)
    cmd=args.command
    if cmd in ("modules","explain") or (cmd=="config" and args.value in (None,"show")):
        return current
    if cmd=="config" and args.value!="set":
        raise ZeroWorkflowError("使用 config show 或 config set。")
    selection=args.selection
    if cmd in ("enable","disable","profile"):
        ids=set(current["enabled"])
        delta=set(select_ids(args.value,current["previous"]))
        selection=sorted(ids|delta if cmd=="enable" else ids-delta if cmd=="disable" else delta)
    if selection is None:
        if cmd=="init" or not current["initialized"]:
            return current
        selection=current["enabled"]
    ids=select_ids(selection,current["previous"])
    if getattr(args,"no_goals",False) and 2 in ids:
        ids.remove(2)
    edits={k:v for k,v in vars(args).items() if k in ("host","review","level","policy") and v is not None}
    if args.roles is not None:
        edits["roles"]=[] if args.roles=="none" else args.roles.split(",")
    hosts=None
    if getattr(args,"hosts",None) is not None:
        hosts=[h.strip() for h in args.hosts.split(",") if h.strip()]
    if cmd=="migrate" and args.confirm and args.selection is None:
        raise ZeroWorkflowError("请明确指定迁移后的选择，例如 --modules 1+2。")
    if cmd=="migrate" and not current["legacy"]:
        raise ZeroWorkflowError("没有旧版项目需要迁移。")
    return configure(root,ids,edits,hosts=hosts,
                     **{k:getattr(args,k,None) for k in ("name","summary","handoffs","status_file","force")},
                     migrate=cmd=="migrate" and args.confirm,
                     dry_run=args.dry_run or (cmd=="migrate" and not args.confirm))


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    raw = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(_normalize_root_arg(raw))
    try:
        cmd=args.command
        if cmd == "panel-check":
            from .panel_check import panel_check
            _print_output(panel_check(install_dir=args.install_dir), True)
            return 0
        if cmd == "panel-preference":
            from .panel_check import read_panel_preference, save_panel_preference
            if args.choice is None:
                _print_output(read_panel_preference(), True)
            else:
                _print_output(
                    save_panel_preference(
                        args.choice,
                        install_dir=args.install_dir,
                        launcher_path=args.launcher_path,
                    ),
                    True,
                )
            return 0
        if cmd not in ("modules","capabilities","resume","doctor","explain","anchor","hygiene-check","finalize-check","show-bindings"):
            check_writer()
        if args.command == "discover":
            target=discover_project_root(args.root)
            info=menu(target)
            selected=info["settings"]["roles"] if 6 in info["enabled"] else []
            res = discover_environment(args.host,roles=selected)
            _print_output(res, True)
            return 0

        if args.command == "sync-host" and not args.repo_only:
            target = Path(args.target_dir).expanduser().resolve() if args.target_dir else None
            res = deploy_host_plugin(args.host, target_dir=target)
            _print_output(res, True)
            return 0

        root = discover_project_root(args.root)

        if cmd in ("modules","explain","init","config","configure","enable","disable","profile","migrate"):
            _print_output(configuration_command(root,args),True)
            return 0
        if cmd=="panel":
            from .panel import serve
            serve(root,not args.no_browser)
            return 0
        if cmd in ("repair","upgrade","uninstall","restore-config"):
            preview=args.dry_run or not args.confirm
            if cmd=="restore-config":
                from .config import restore_config
                result=restore_config(root,dry_run=preview)
            elif cmd=="repair":
                require(root,1)
                result=repair_index(root,dry_run=preview)
            elif cmd=="uninstall":
                if load_config(root)["schema_version"]!=3:
                    raise ZeroWorkflowError("请先迁移旧版，避免误删未托管的用户文件。")
                manifest=root/".agents/skills/zero-workflow/.managed.json"
                result=remove_managed(root,dry_run=preview) if manifest.is_file() else dict(files=[],dry_run=preview,preserved=["未托管的文件均保留"])
                if not preview:
                    configure(root,[],hosts=[])
            else:
                load_config(root)
                result=configure(root,menu(root)["enabled"],dry_run=preview)
            _print_output(result,True)
            return 0
        if cmd=="experience":
            d=vars(args).copy()
            if args.action in ("list","history"):
                result=lessons(root,args.query or "",args.scope or "all",args.action=="history")
                if args.id:
                    result=[r for r in result if r["id"]==args.id]
            else:
                d["scope"]=args.scope or "project"
                result=save_lesson(root,d,action="experience" if args.action=="save" else args.action)
            _print_output(result,True)
            return 0
        if cmd in ("review","release"):
            _print_output(ledger(root,cmd,vars(args) if args.action=="record" else None),True)
            return 0
        if cmd in ("checkpoint","handoff","finish"):
            require(root,1)
        if cmd in ("init-goals","confirm-goals","drift-check"):
            require(root,2)
        if cmd=="hygiene-check":
            require(root,3)
        if cmd in ("dispatch","show-bindings"):
            cfg=require(root,6)
            if cmd=="dispatch" and args.role not in cfg["modules"]["collaboration"]["roles"]:
                raise ZeroWorkflowError("对应岗位未启用。")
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
                blockers=[] if args.clear_blockers else args.blocker,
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
            _print_output(init_goals(root,args.id), True)
            return 0

        if args.command == "confirm-goals":
            _print_output(confirm_goals(root,args.id), True)
            return 0

        if args.command == "anchor":
            _print_output(inspect_goal_state(root,args.id), True)
            return 0

        if args.command == "drift-check":
            res = record_drift_check(
                root=root,
                deliverables=args.deliverable,
                phase=args.phase,
                acceptance=args.acceptance,
                priority_next=args.priority_next,
                verdict=args.verdict,
                risks=args.risk, evidence=args.evidence, workstream_id=args.id,
            )
            _print_output(res, True)
            return 0

        if args.command == "finalize-check":
            res = finalize_check(root,args.id)
            _print_output(res, True)
            return 0 if res["ready"] else 2

        if args.command == "hygiene-check":
            res = check_hygiene(root)
            _print_output(res, True)
            return 0 if res["passed"] else 2

        if cmd in ("bind","unbind"):
            kw=dict(engine=args.engine,model=args.model,mode=args.mode,reasoning_effort=args.reasoning_effort,
                    binary_path=args.binary_path) if cmd=="bind" else {}
            _print_output(change_binding(root,args.host,args.role,scope=args.scope,remove=cmd=="unbind",**kw),True)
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
                task_title=args.title,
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
            load_config(root)
            _print_output(configure(root,menu(root)["enabled"],{"host":args.host}), True)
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
