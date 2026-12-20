"""Panel operations on existing project roles. Connection tests never use project code or commands."""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

from . import SUPPORTED_HOSTS, VALID_ROLES
from .bindings import ENGINES, load_bindings
from .config import configure, enabled, require
from .errors import ZeroWorkflowError
from .paths import ensure_within

TEST_TASK = ("这是一次独立的跨客户端只读连接测试。禁止使用任何工具或读写文件。"
             "最终目标：同目录的项目只显示一次。本阶段目标：检查去重结果。"
             "实际结果：同一目录昨天由 Codex 使用，今天由 Antigravity 使用，面板显示两行。"
             "仅用一行中文回复，以 DEX-OK 开头，说明应显示几行及最近使用的客户端。")


def assign(root, data):
    cfg = require(root, 6)
    role, engine = data["role"], data["engine"]
    if not cfg["host"] or role not in VALID_ROLES[1:]:
        raise ZeroWorkflowError("请选择主客户端和协作岗位。")
    slot = dict(engine=engine, model=data["model"], reasoning_effort=data.get("effort"))
    roles = cfg["modules"]["collaboration"]["roles"]
    changes = dict(roles=roles if role in roles else [*roles,role])
    configure(root, enabled(cfg),
              changes, assignment=dict(role=role, **slot))


def recent_runs(root, limit=20):
    """Read just the tail of each host's existing append-only project log."""
    rows=[]
    keys=("at","role","engine","model","elapsed_seconds","error_kind","ok","title","summary","effort")
    for host in SUPPORTED_HOSTS:
        path=ensure_within(root, root/".zero-workflow"/"hosts"/host/"dispatch-log.jsonl")
        if not path.is_file():
            continue
        with path.open("rb") as stream:
            stream.seek(max(0,path.stat().st_size-256*1024))
            lines=stream.read().splitlines()[-limit:]
        for line in lines:
            try:
                row=json.loads(line)
            except (ValueError,UnicodeError):
                continue
            if isinstance(row,dict) and isinstance(row.get("at"),str):
                rows.append(dict(host=host,**{k:row.get(k) for k in keys}))
    return sorted(rows,key=lambda r:r["at"],reverse=True)[:limit]


def test_role(root, data):
    from .clients import _locations
    from .dispatch import dispatch_worker
    cfg=require(root,6)
    host,role=cfg["host"],data["role"]
    if (not host or data.get("root")!=str(root) or data.get("revision")!=cfg["revision"]
            or role not in cfg["modules"]["collaboration"]["roles"]):
        raise ZeroWorkflowError("项目或岗位发生变化，请刷新后重试。")
    slot=load_bindings(host,root)["slots"][role]
    engine,model=slot.get("engine") or "native",slot.get("model") or "inherit"
    if engine=="native":
        return dict(ok=False,native=True,message="内置岗位由当前对话的 AI 调用。请在对话中点名该岗位进行测试。")
    if engine not in ENGINES or not re.fullmatch(r"[\w][\w. :/@+\[\]-]{0,119}",model):
        raise ZeroWorkflowError("请先为岗位指定有效的模型。")
    effort=slot.get("reasoning_effort") or ""
    if [engine,model,effort]!=[data.get(k,"") for k in ("engine","model","effort")]:
        raise ZeroWorkflowError("岗位模型已变化，请刷新后重新检查。")
    exe=_locations(ENGINES.index(engine),root)[1]
    if not exe:
        raise ZeroWorkflowError("未找到可安全调用的命令行工具。")
    send=data.get("confirm") is True
    # Do not inherit a project-provided binary_path, working directory, or custom test prompt.
    with tempfile.TemporaryDirectory(prefix="dex-check-") as folder:
        result=dispatch_worker(root,host,role,TEST_TASK,mode_override="read-only",timeout=300,
                               engine_override=engine,model_override=model,effort_override=effort,
                               binary_override=str(exe),dry_run=not send,test_directory=Path(folder))
    if not send:
        return dict(ok=True,message="岗位、模型参数和命令行路径检查通过。尚未发送测试任务。")
    return dict(ok=result["ok"],error_kind=result.get("error_kind"),elapsed=result["elapsed_seconds"],
                runs=recent_runs(root))
