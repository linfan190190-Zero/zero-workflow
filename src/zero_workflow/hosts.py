"""Host adapter orchestration and repository diagnostics (doctor)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

from . import SUPPORTED_HOSTS
from .bindings import project_binding_path, load_bindings, sync_global_to_project_mirror
from .errors import ZeroWorkflowError
from .hygiene import check_hygiene
from .paths import source_repo_root
from .state import inspect_capabilities, load_config, continuity_issues, module_enabled
from .paths import rollback_on_error


def _load_adapter_module(host: str):
    if host not in SUPPORTED_HOSTS:
        raise ZeroWorkflowError(f"Unsupported host '{host}'. Supported: {', '.join(SUPPORTED_HOSTS)}")
    adapter_py = source_repo_root() / "adapters" / host / "adapter.py"
    if not adapter_py.is_file():
        raise ZeroWorkflowError(f"Adapter implementation missing: {adapter_py}")
    spec = importlib.util.spec_from_file_location(f"zw_adapter_{host.replace('-', '_')}", adapter_py)
    if spec is None or spec.loader is None:
        raise ZeroWorkflowError(f"Failed to load adapter spec: {adapter_py}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sync_project_hosts(root: Path, hosts: list[str]) -> dict[str, Any]:
    """Install/refresh host-specific directories inside ONE shared target repository."""
    results: dict[str, Any] = {}
    if not hosts:
        return results
    cfg = load_config(root)
    # Each adapter embeds the same bundle. Claude also renders any selected native roles.
    adapters={host:_load_adapter_module(host) for host in hosts}
    primary="claude-code" if "claude-code" in hosts else hosts[0]
    for host in [primary,*[h for h in adapters if h!=primary]]:
        mod = adapters[host]
        mirror = (sync_global_to_project_mirror(root, host) if module_enabled(cfg,"collaboration") else project_binding_path(root,host))
        if host==primary:
            res=mod.sync_project(root=root,source_root=source_repo_root(),binding_path=mirror)
        else:
            res={"host":host,"binding_file":str(mirror),"host_dir":str(mirror.parent),
                 "skill_dir":results[primary]["skill_dir"],"shared_bundle":primary}
        results[host] = res
    return results


def deploy_host_plugin(host: str, target_dir: Path | None = None) -> dict[str, Any]:
    """Deploy a machine-level host bundle (e.g. Antigravity standalone plugin)."""
    mod = _load_adapter_module(host)
    if not hasattr(mod, "deploy_plugin"):
        raise ZeroWorkflowError(f"Host '{host}' uses repository-scoped sync ('init --hosts {host}'), not a global plugin.")
    return mod.deploy_plugin(source_root=source_repo_root(), target_dir=target_dir)


def diagnose_project(root: Path, host: str | None = None) -> dict[str, Any]:
    """Run holistic diagnostics across continuity state, hygiene, and host bindings."""
    checks: list[dict[str, str]] = []

    def add(level: str, code: str, message: str) -> None:
        checks.append({"level": level, "code": code, "message": message})

    caps = inspect_capabilities(root)
    if not caps["initialized"]:
        add("error", "not_initialized", f"Zero Workflow is not initialized in {root}.")
    else:
        add("ok", "initialized", f"Initialized project '{caps.get('project_name')}' (adapter={caps.get('status_adapter')}).")
        cfg=load_config(root)
        if cfg.get("schema_version")==2:
            add("info","legacy","旧版配置，请预览迁移。")
        if module_enabled(cfg,"continuity"):
            if not caps["status_writable"]:
                add("info","readonly_status_adapter",f"已有状态管理 {cfg['status_adapter']}，未接管。")
            for issue in continuity_issues(root):
                add("error","continuity",issue)
        if module_enabled(cfg,"hygiene"):
            for item in check_hygiene(root)["issues"]:
                add(item["level"],f"hygiene:{item['code']}",item["message"])
        if module_enabled(cfg,"goals"):
            from .goals import inspect_goal_state
            try:
                anchor=inspect_goal_state(root)
                if anchor.get("quarantined"):
                    add("warn","goals","目标未确认或内容有变化，请复核。")
            except ZeroWorkflowError as exc:
                add("error","goals",str(exc))
        if module_enabled(cfg,"collaboration"):
            for h in [host] if host else cfg.get("hosts",[]):
                try:
                    slots=load_bindings(h,root=root)["slots"]
                    for role in cfg.get("modules",{}).get("collaboration",{}).get("roles",[]):
                        engine=slots.get(role,{}).get("engine") or "native"
                        add("info",f"bindings:{h}:{role}",f"{h} / {role} · {engine}，调用前核实可用性")
                except ZeroWorkflowError as exc:
                    add("error",f"bindings:{h}",str(exc))

    counts = {
        "error": sum(1 for c in checks if c["level"] == "error"),
        "warn": sum(1 for c in checks if c["level"] == "warn"),
        "ok": sum(1 for c in checks if c["level"] == "ok"),
        "info": sum(1 for c in checks if c["level"] == "info"),
    }
    return {"root": str(root.resolve()), "checks": checks, "counts": counts}

def change_binding(root, host, role, *, scope="project", remove=False, **kw):
    from .bindings import bind_role, unbind_role, global_binding_path
    import os
    if os.environ.get("ZERO_WORKFLOW_WORKER")=="1":
        raise ZeroWorkflowError("子代理不可修改岗位配置。")
    paths=[]
    if scope!="global":
        cfg=load_config(root)
        if cfg.get("schema_version")!=3 or not module_enabled(cfg,"collaboration"):
            raise ZeroWorkflowError("多 Agent 协作未开启。")
        if role not in cfg["modules"]["collaboration"]["roles"]:
            raise ZeroWorkflowError("请先启用对应的协作岗位。主会话无需绑定。")
        paths.append(project_binding_path(root,host))
    if scope!="project":
        paths.append(global_binding_path(host))
    with rollback_on_error(*paths):
        fn = unbind_role if remove else bind_role
        result=fn(host=host,role=role,root=root if scope!="global" else None,scope=scope,**kw)
        if scope!="global" and host=="claude-code" and host in cfg.get("hosts",[]):
            sync_project_hosts(root,[host])
        return result
