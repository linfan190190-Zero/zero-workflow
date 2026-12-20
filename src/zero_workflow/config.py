"""Single capability registry for CLI, agent and panel. No implicit project opt-in."""
from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

from . import SUPPORTED_HOSTS, VALID_ROLES, __version__
from .errors import ZeroWorkflowError
from .paths import (atomic_write_json, atomic_write_text, ensure_gitignore_entries, ensure_within,
                    file_lock, read_json, source_repo_root, user_global_home, utc_now)
from . import state

CAPABILITIES = [
    ("continuity", "项目记忆", "换对话、换账号或换 AI，都能从保存的进度接着做。比如 Codex 写到一半，Claude Code 接手就知道下一步做什么。"),
    ("goals", "目标防漂移", "对话长了，提醒 AI 回头看你最初的要求，别为了一个小问题反复折腾，白白花掉时间和 Token。"),
    ("hygiene", "仓库整洁", "把源码、配置、测试和临时文件分开放，提醒 AI 清理散落的文件，免得以后找不到该改哪里。"),
    ("experience", "经验积累", "记下踩过的坑和试过管用的办法。下次碰到同样的问题，AI 可以直接参考，少走弯路。"),
    ("review", "质量审查", "正式交付前，检查 AI 有没有用演示版糊弄过去、漏做功能，或把代码全堆在一起，导致以后改一处坏三处。"),
    ("collaboration", "多 Agent 协作", "让 Codex、Claude Code 和 Antigravity 按你的分工互相调用。比如一个查资料，一个写代码，另一个检查成果。"),
    ("release", "发布管理", "记下每次上线改了什么、测试过没有，以及出了问题怎么退回上一个能用的版本。"),
]
PANEL_FEATURES = [
    dict(name="多账号管理", description="在一个面板里查看 Codex、Claude Code 和 Antigravity 的账号和剩余额度。一个账号额度用完了，可以切换账号继续工作。"),
    dict(name="可视化管理面板", description="集中管理多个项目，调整功能开关、安排 AI 分工、查看进度和经验。需要时可打开面板，或按需创建桌面快捷方式。"),
]
MODULES = [dict(id=i, key=k, name=n, description=d) for i,(k,n,d) in enumerate(CAPABILITIES,1)]
KEYS = {str(m["id"]):m["key"] for m in MODULES}
PRESETS = {"minimal":[1], "standard":[1,2,3,4], "full":list(range(1,8))}
ALIASES = {"a":"minimal","b":"standard","c":"full"}
DEFAULTS = dict(level="standard", review="self", policy="manual", roles=[], stages={}, host="")
CHOICES = dict(level=("standard","loose","strict"), review=("self","independent","cross"),
               policy=("manual","auto","fixed"), host=("", *SUPPORTED_HOSTS))


def check_writer():
    if os.getenv("ZERO_WORKFLOW_WORKER") == "1":
        raise ZeroWorkflowError("子代理不可更改项目记录、配置或启动其他代理。")


def select_ids(value, previous=()):
    if isinstance(value, str):
        value = value.strip().lower()
        if value in ("reuse","沿用"):
            if not previous:
                raise ZeroWorkflowError("没有上次选择，请明确选择能力。")
            return list(previous)
        if value in ("none","off"):
            return []
        key = ALIASES.get(value,value)
        if key in PRESETS:
            return list(PRESETS[key])
        value = re.split(r"[+,，、\s]+",value)
    if not isinstance(value,(tuple,list)):
        raise ZeroWorkflowError("请指定 A/B/C 或数字组合，例如 1+2。")
    result = set()
    for item in value:
        if str(item) in KEYS:
            result.add(int(item))
        elif item in KEYS.values():
            result.add(list(KEYS.values()).index(item)+1)
        else:
            raise ZeroWorkflowError(f"未知能力 {item}。请使用 1–7。")
    return sorted(result)


def enabled(cfg):
    if cfg.get("schema_version")==2:
        return [1,3,5,6] + ([2] if cfg.get("goals_enabled") else [])
    return [m["id"] for m in MODULES if cfg.get("modules",{}).get(m["key"],{}).get("enabled") is True]


def require(root, number):
    cfg = state.load_config(root)
    if cfg.get("schema_version") != 3:
        raise ZeroWorkflowError("旧版项目请先预览并确认迁移。")
    if number not in enabled(cfg):
        raise ZeroWorkflowError(f"{MODULES[number-1]['name']}未开启。请先选择该能力。")
    return cfg


def settings_for(cfg):
    modules = cfg.get("modules",{})
    coll = modules.get("collaboration",{})
    return dict(level=modules.get("hygiene",{}).get("level","standard"),
                review=modules.get("review",{}).get("mode","self"),
                policy=coll.get("policy","manual"), roles=coll.get("roles",[]), stages=coll.get("stages",{}),
                host=cfg.get("host",""))


def local_data(name):
    path = user_global_home()/f"{name}.json"
    return read_json(path) if path.exists() else {}


def remember(root,cfg):
    home = user_global_home()
    with file_lock(home/"preferences.lock"):
        projects = local_data("projects")
        projects[str(root)] = cfg["project_name"]
        atomic_write_json(home/"projects.json", projects)
        prefs = local_data("preferences")
        prefs["previous"] = enabled(cfg)
        atomic_write_json(home/"preferences.json", prefs)


def menu(root):
    cfg = state.load_config(root) if state.config_path(root).exists() else {}
    ids = sorted(enabled(cfg))
    legacy = cfg.get("schema_version")==2
    settings=settings_for(cfg)
    if legacy:
        settings["host"]=next((h for h in SUPPORTED_HOSTS if (state.state_dir(root)/"hosts"/h).is_dir()),"")
        if not settings["host"] and (root/".agents/skills/zero-workflow/SKILL.md").exists():
            settings["host"]="claude-code" if (root/".claude/agents/zw-reviewer.md").exists() else "codex"
    return dict(root=str(root), initialized=bool(cfg), legacy=legacy, revision=cfg.get("revision"),
                version=__version__, name=cfg.get("project_name",root.name),
                enabled=ids, settings=settings,
                modules=MODULES, panel_features=PANEL_FEATURES, previous=local_data("preferences").get("previous",[]),
                choices={"A":"极简 1","B":"标准 1+2+3+4","C":"全部开启 1–7，可按需安排分工",
                         "custom":"回复数字组合或自然语言，随时可调整"},
                message=("旧版检测结果仅作迁移参考，尚未应用新版配置。" if legacy else
                         "已有选择，按项目配置工作。" if cfg else
                         "长期项目建议 B。首次选择前不创建文件、不探测模型。"))


def _settings(cfg, updates):
    s = settings_for(cfg)
    if set(updates)-set(DEFAULTS):
        raise ZeroWorkflowError("未知的配置项。")
    s.update(updates)
    for key,choices in CHOICES.items():
        if s[key] not in choices:
            raise ZeroWorkflowError(f"{key} 应为 {choices} 之一。")
    if not isinstance(s["roles"],list) or any(r not in VALID_ROLES[1:] for r in s["roles"]):
        raise ZeroWorkflowError("仅支持 researcher、builder 和 reviewer 岗位。")
    s["roles"] = list(dict.fromkeys(s["roles"]))
    stages = s["stages"]
    if not isinstance(stages,dict) or any(
        r not in VALID_ROLES[1:] or v not in ("planning","implementation","verification","delivery")
        for r,v in stages.items()
    ):
        raise ZeroWorkflowError("请选择有效的岗位和参与阶段。")
    s["stages"] = {r:stages[r] for r in s["roles"] if r in stages}
    if s["policy"] == "fixed":
        defaults = dict(researcher="planning",builder="implementation",reviewer="delivery")
        s["stages"] = {r:s["stages"].get(r, defaults[r]) for r in s["roles"]}
    return s


def configure(root: Path, selection, updates=None, *, hosts=None, name=None, summary=None,
              status_file=None, handoffs=None, force=False, migrate=False, dry_run=False, assignment=None):
    check_writer()
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ZeroWorkflowError("请选择项目目录。")
    if state.state_dir(root) == user_global_home():
        raise ZeroWorkflowError("项目目录和个人库重合，请选择独立项目文件夹。")
    before = menu(root)
    old = state.load_config(root) if before["initialized"] else {}
    legacy = before["legacy"]
    if legacy and not (migrate or dry_run):
        raise ZeroWorkflowError("旧版项目须先 migrate --dry-run，再指定能力并 --confirm。")
    ids = select_ids(selection,before["previous"])
    changes = dict(updates or {})
    if hosts is not None:
        if any(h not in SUPPORTED_HOSTS for h in hosts):
            raise ZeroWorkflowError("未知宿主。")
        changes["host"] = hosts[0] if hosts else ""
    s = _settings(old,changes)
    if hosts is None:
        hosts = list(old.get("hosts",[]))
        if legacy:
            hosts = [h for h in SUPPORTED_HOSTS if (state.state_dir(root)/"hosts"/h).is_dir()]
            if (root/".agents/skills/zero-workflow/SKILL.md").exists() and not hosts:
                # Host mirrors are deliberately ignored by Git. The shared legacy bundle
                # still needs its old mandatory instructions replaced on a fresh clone.
                hosts=["claude-code" if (root/".claude/agents/zw-reviewer.md").exists() else "codex"]
            if not s["host"] and hosts:
                s["host"]=hosts[0]
        if s["host"] and s["host"] not in hosts:
            hosts.append(s["host"])
    if any(h not in SUPPORTED_HOSTS for h in hosts):
        raise ZeroWorkflowError("宿主配置不正确。")
    if "host" in changes and not changes["host"]:
        s["host"]=""
        hosts=[]
    if assignment and (6 not in ids or not s["host"] or assignment.get("role") not in s["roles"]):
        raise ZeroWorkflowError("请先选择客户端并启用对应岗位。")
    if 5 in ids and s["review"]!="self" and (6 not in ids or "reviewer" not in s["roles"]):
        if "review" in changes and changes["review"]!="self" and changes["review"]!=before["settings"]["review"]:
            raise ZeroWorkflowError("独立或交叉审查需要启用审查员。")
        s["review"]="self"
    cfg = dict(old)
    mode = handoffs or old.get("handoff_mode","private")
    if mode not in ("private","shared"):
        raise ZeroWorkflowError("交接模式无效。")
    status = status_file or old.get("status_file","PROJECT_STATUS.md")
    if (Path(status).is_absolute() or Path(status).suffix.lower()!=".md" or
            Path(status).name.upper() in ("AGENTS.MD","ARCHITECTURE.MD","MISSION.MD","ACCEPTANCE.MD","PLAN.MD")):
        raise ZeroWorkflowError("请选择独立的项目内 Markdown 文件作为状态文件。")
    status = ensure_within(root,root/status).relative_to(root).as_posix()
    mods = {m["key"]:{"enabled":m["id"] in ids} for m in MODULES}
    mods["hygiene"]["level"]=s["level"]
    mods["review"]["mode"]=s["review"]
    mods["collaboration"].update(policy=s["policy"],roles=s["roles"],stages=s["stages"])
    mods["experience"].update(auto_capture=True,personal_promotion="confirm")
    cfg.update(schema_version=3,revision=uuid.uuid4().hex,tool_version=__version__,modules=mods,host=s["host"],hosts=hosts,
               profile=next((k for k,v in PRESETS.items() if v==ids),"custom"),
               project_id=old.get("project_id") or uuid.uuid4().hex,
               project_name=name or old.get("project_name",root.name),status_file=status,
               status_writable=False,status_adapter="disabled",handoff_mode=mode,
               goals_enabled=2 in ids,summary=summary if summary is not None else old.get("summary",""),
               initialized_at=old.get("initialized_at",utc_now()),updated_at=utc_now())
    if 1 in ids:
        owner=state.detect_foreign_owner(root,status)
        if force and owner:
            if owner["owner"]!="external-markdown-status":
                raise ZeroWorkflowError("已有其他状态管理系统，不能直接接管。")
            owner=None
        cfg.update(status_writable=not owner,status_adapter=owner["owner"] if owner else "zero-workflow")
    files = [".zero-workflow/config.json"]
    if 1 in ids and cfg["status_writable"]:
        files += [status, ".zero-workflow/index.json"]
    if 2 in ids:
        files += ["MISSION.md","PLAN.md","ACCEPTANCE.md",".zero-workflow/goal-state.json"]
    if 3 in ids:
        files += ["ARCHITECTURE.md"]
    ignores = [rule for num,rule in [(1,".zero-workflow/handoffs/private/"),(3,"_scratch/"),(6,".zero-workflow/hosts/")] if num in ids]
    if ignores:
        files += [".gitignore"]
    for f in files:
        target=ensure_within(root,root/f)
        if target.exists() and not target.is_file():
            raise ZeroWorkflowError(f"{f} 已存在且不是文件。")
    if dry_run:
        return dict(config=cfg, files=files, sync_hosts=hosts, migration_backup=legacy,
                    previous=before["enabled"], enabled=ids, dry_run=True)
    return _apply(root,old,cfg,files,ignores,legacy,force,assignment)


def _apply(root,old,cfg,files,ignores,legacy,force,assignment):
    from .goals import init_goals
    from .hosts import sync_project_hosts
    from .paths import rollback_on_error
    ids = enabled(cfg)
    d = state.state_dir(root)
    backup = None
    with file_lock(d/".configure.lock"), file_lock(state.state_lock_path(root)):
        current = state.load_config(root) if state.config_path(root).is_file() else {}
        if current != old:
            raise ZeroWorkflowError("项目配置已变化，请重新读取。")
        if legacy:
            backup=ensure_within(root,d/"migration-backups"/(uuid.uuid4().hex+".json"))
            atomic_write_json(backup,old)
            cfg["migration_backup"]=backup.name
        if 6 in ids:
            from .bindings import project_binding_path
            files = [*files,*(project_binding_path(root,h) for h in cfg["hosts"])]
        with rollback_on_error(*(root/f for f in files)):
            if ignores:
                ensure_gitignore_entries(root,ignores)
            if 3 in ids and not (root/"ARCHITECTURE.md").exists():
                template=source_repo_root()/"core/templates/ARCHITECTURE.template.md"
                atomic_write_text(root/"ARCHITECTURE.md",template.read_text(encoding="utf-8"))
            atomic_write_json(state.config_path(root),cfg)
            if 1 in ids:
                state.ensure_continuity(root,cfg,force)
            if 2 in ids:
                init_goals(root)
            # Keep the role, binding and generated host files in the same rollback scope.
            if assignment:
                from .bindings import bind_role
                bind_role(host=cfg["host"],root=root,**assignment)
            targets=cfg["hosts"]
            if not targets and (legacy or old.get("hosts")):
                from .bundle import detach_project
                synced={"detached":detach_project(root)}
            else:
                synced=sync_project_hosts(root,targets)
            cfg=state.load_config(root)
    result = dict(config=cfg,hosts=synced,enabled=ids,backup=str(backup) if backup else None)
    try:
        remember(root,cfg)
    except (OSError,ZeroWorkflowError) as exc:
        result["warning"]=f"项目已保存，个人推荐未更新。{exc}"
    return result

def restore_config(root, *, dry_run=True):
    """Restore a v2 (legacy) configuration, never roll back project work or model bindings."""
    check_writer()
    current=state.load_config(root)
    name=current.get("migration_backup","")
    if not re.fullmatch(r"[a-f0-9]{32}\.json",name):
        raise ZeroWorkflowError("未找到关联的旧版配置备份。")
    directory=state.state_dir(root)
    path=ensure_within(root,directory/"migration-backups"/name)
    old=read_json(path)
    if old.get("schema_version")!=2:
        raise ZeroWorkflowError("备份格式不匹配。")
    report={"dry_run":dry_run,"restore":str(path),"project_name":old.get("project_name"),
            "note":"只恢复旧版配置，数据与适配器保持原样。要运行旧版，请另行使用旧版程序。"}
    if not dry_run:
        with file_lock(directory/".configure.lock"), file_lock(state.state_lock_path(root)):
            if state.load_config(root)!=current:
                raise ZeroWorkflowError("项目配置已更新。")
            fallback=ensure_within(root,path.with_name("before-restore-"+uuid.uuid4().hex+".json"))
            atomic_write_json(fallback,current)
            atomic_write_json(state.config_path(root),old)
            report["backup"]=str(fallback)
    return report
