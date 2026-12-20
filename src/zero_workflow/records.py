"""Project evidence and portable lessons. Promotion copies reviewed text only."""
from __future__ import annotations

import re
import uuid
from pathlib import Path

from .config import check_writer, require
from .errors import ZeroWorkflowError
from .paths import (atomic_write_json, ensure_within, file_lock, read_json, safe_id,
                    user_global_home, utc_now)
from .state import state_dir

SECRET = re.compile(r"(?i)(?:password|passwd|api[_-]?key|access[_-]?token|secret|密码|密钥)\s*[:=：]\s*\S+|bearer\s+\S+|-----BEGIN .*PRIVATE KEY|(?:sk-|ghp_)[A-Za-z0-9_-]{16,}")


def text(data,key,required=True):
    value = data.get(key)
    if value is None:
        value = ""
    if not isinstance(value,str) or len(value)>8000 or SECRET.search(value):
        raise ZeroWorkflowError(f"{key} 内容无效、过长或含疑似凭证，请先脱敏。")
    if required and not value.strip():
        raise ZeroWorkflowError(f"缺少 {key}。")
    return value.strip()


def _records(base,folder):
    target=ensure_within(base,base/folder)
    rows=[read_json(ensure_within(target,p)) for p in target.glob("*.json")]
    return sorted(rows,key=lambda row:row["updated_at"],reverse=True)


def _base(root,scope):
    if scope not in ("project","personal"):
        raise ZeroWorkflowError("经验范围无效。")
    if root is not None and state_dir(root)==user_global_home():
        raise ZeroWorkflowError("项目目录和个人库重合，请选择独立项目文件夹。")
    return state_dir(root) if scope=="project" else user_global_home()


def lessons(root,query="",scope="all",include_history=False,include_archived=False):
    if root is not None or scope!="personal":
        require(root,4)
    result=[]
    for area in (("project","personal") if scope=="all" else [scope]):
        for row in _records(_base(root,area),"experience/records"):
            if row.get("archived") and not include_archived:
                continue
            if not include_history:
                row.pop("history",None)
            haystack=" ".join(row.get(k,"") for k in ("title","body","context","kind")).casefold()
            if all(term in haystack for term in query.casefold().split()):
                result.append(dict(row,scope=area))
    return result


def save_lesson(root,data,*,action="experience"):
    check_writer()
    scope=data.get("scope","project")
    if root is not None or scope!="personal":
        require(root,4)
    base=_base(root,scope)
    identifier=text(data,"id",False)
    if action=="promote":
        if scope!="project" or data.get("confirm") is not True:
            raise ZeroWorkflowError("提升到个人通用经验前须确认脱敏内容。")
        row=_find(base,identifier)
        if "expected" in data and row.get("revision")!=data["expected"]:
            raise ZeroWorkflowError("经验已更新，请刷新并重新核对要共享的内容。")
        if row["status"]!="verified" or row.get("archived"):
            raise ZeroWorkflowError("只允许提升已验证的有效经验。")
        fields={k:row[k] for k in ("title","body","context","evidence","kind","status")}
        return save_lesson(root,dict(fields,scope="personal",confirm=True))
    if scope=="personal" and data.get("confirm") is not True:
        raise ZeroWorkflowError("修改个人经验需要确认。")
    with file_lock(ensure_within(base,base/"experience/.lock")):
        old=_find(base,identifier) if identifier else {}
        if old and "expected" in data and old.get("revision")!=data["expected"]:
            raise ZeroWorkflowError("经验已被其他会话更新，请刷新后重试。")
        if action in ("archive","restore"):
            if not old or data.get("confirm") is not True:
                raise ZeroWorkflowError("请选择要归档的经验并确认。")
            fields=dict(old,archived=action=="archive")
        elif action=="experience":
            status=text(data,"status",False) or "pending"
            if status not in ("pending","verified","stale"):
                raise ZeroWorkflowError("经验状态无效。")
            fields=dict(title=text(data,"title"),body=text(data,"body"),status=status,
                        context=text(data,"context",False),kind=text(data,"kind",False) or "解决办法",
                        evidence=text(data,"evidence",status=="verified"))
            if not old:
                for item in _records(base,"experience/records"):
                    if not item.get("archived") and all(item.get(k)==v for k,v in fields.items()):
                        return item
        else:
            raise ZeroWorkflowError("未知经验操作。")
        now=utc_now()
        history=list(old.get("history",[]))
        if old:
            history.append({k:v for k,v in old.items() if k!="history"})
        row=dict(fields,revision=uuid.uuid4().hex,id=identifier or uuid.uuid4().hex,scope=scope,
                 created_at=old.get("created_at",now),updated_at=now,history=history)
        atomic_write_json(_path(base,row["id"]),row)
        return row


def _path(base,identifier):
    if not identifier or safe_id(identifier)!=identifier:
        raise ZeroWorkflowError("经验编号无效。")
    return ensure_within(base,base/"experience/records"/f"{identifier}.json")


def _find(base,identifier):
    return read_json(_path(base,identifier))


def ledger(root,kind,data=None):
    if kind not in ("review","release"):
        raise ZeroWorkflowError("未知记录。")
    cfg=require(root,5 if kind=="review" else 7)
    base=state_dir(root)
    if data is None:
        return _records(base,kind+"s")
    check_writer()
    row=dict(id=uuid.uuid4().hex,updated_at=utc_now(),summary=text(data,"summary"),evidence=text(data,"evidence"))
    if kind=="review":
        verdict=text(data,"verdict")
        if verdict not in ("pass","blocked"):
            raise ZeroWorkflowError("审查结果应为 pass 或 blocked。")
        mode=cfg["modules"]["review"]["mode"]
        row.update(verdict=verdict,mode=mode,reviewer=text(data,"reviewer",mode!="self") or "self")
    else:
        row.update(artifact=text(data,"artifact"),rollback=text(data,"rollback"))
    atomic_write_json(ensure_within(base,base/(kind+"s")/(row["id"]+".json")),row)
    return row
