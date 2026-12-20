"""Optional authenticated loopback controller. Uses the same commands as agent sessions."""
from __future__ import annotations

import json
import secrets
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .bindings import load_bindings
from .collaboration import assign, recent_runs, test_role
from . import __version__
from .config import MODULES, check_writer, configure, local_data, menu, require
from .dex import desktop, handle_desktop, preferences, recent_projects
from .errors import ZeroWorkflowError
from .goals import inspect_goal_state
from .hosts import change_binding, diagnose_project
from .panel_check import compare_panel_versions
from .paths import atomic_write_json, file_lock, source_repo_root, user_global_home
from .records import lessons, save_lesson, ledger
from .state import resume_project, load_config, load_index, repair_index


def project(path):
    candidate=Path(path.strip().strip('"')).expanduser()
    if not candidate.is_absolute() or not candidate.is_dir() or candidate.anchor==str(candidate):
        raise ZeroWorkflowError("请输入现有项目目录的绝对路径。")
    return candidate.resolve()


def snapshot(root,goal_id=None):
    if root is None:
        return dict(root="", name="", initialized=False, legacy=False, revision=None,
                    version=__version__, enabled=[], settings={}, modules=MODULES,
                    projects=recent_projects(None), experience=[])
    info=menu(root)
    ids=info["enabled"]
    info.update(projects=recent_projects(root),
                memory={},goals={},experience=[],runs=[],bindings={},releases=[],reviews=[],checks=[],can_repair=False)
    if not info["initialized"]:
        return info
    info["checks"]=diagnose_project(root)["checks"]
    cfg=load_config(root)
    info["can_repair"]=bool(1 in ids and cfg.get("status_writable") and not info["legacy"])
    def load(key,fn):
        try:
            info[key]=fn()
        except (ValueError,KeyError,OSError,ZeroWorkflowError) as exc:
            info["checks"].append(dict(level="error",code=key,message=str(exc)))
    if 1 in ids and cfg.get("status_writable"):
        load("memory",lambda:load_index(root))
    if 2 in ids:
        load("goals",lambda:dict(inspect_goal_state(root,workstream_id=goal_id),workstream_id=goal_id))
    if info["legacy"]:
        return info
    if 4 in ids:
        load("experience",lambda:lessons(root,include_archived=True))
    if 5 in ids:
        load("reviews",lambda:ledger(root,"review"))
    host=info["settings"]["host"]
    if 6 in ids and host:
        load("bindings",lambda:load_bindings(host,root))
        load("runs",lambda:recent_runs(root))
    if 7 in ids:
        load("releases",lambda:ledger(root,"release"))
    return info


def pick_directory():
    # Tk owns its main thread in a short-lived process, independent of the HTTP server.
    picker = """
import tkinter as tk
from tkinter.filedialog import askdirectory
window = tk.Tk()
window.withdraw()
window.attributes("-topmost", True)
try:
    print(askdirectory(parent=window, title="选择要管理的项目文件夹", mustexist=True) or "")
finally:
    window.destroy()
"""
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", "-c", picker],
            timeout=300, capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ZeroWorkflowError("暂时无法打开系统选择框，请改用输入路径。") from exc
    return proc.stdout.strip()


def perform(root,data):
    check_writer()
    action=data.get("action")
    if action=="sync-remove":
        from .project_sync import remove_projects
        return snapshot(remove_projects(root, data, recent_projects(root)))
    if action in ("select","browse"):
        path = pick_directory() if action=="browse" else data["root"]
        if not path and action=="browse":
            return dict(snapshot(root), cancelled=True)
        selected = project(path)
        from .project_sync import restore_project
        restore_project(selected)
        result = snapshot(selected)
        preferences(visit=str(selected))
        return result
    if root is None:
        raise ZeroWorkflowError("请先选择项目目录。")
    if data.get("root")!=str(root):
        raise ZeroWorkflowError("当前项目已经切换，请刷新后重试。")
    if "revision" in data and data["revision"]!=menu(root)["revision"]:
        raise ZeroWorkflowError("当前配置已被其他会话更新，请刷新后再保存。")
    confirm=data.get("confirm") is True
    if action=="resume":
        require(root,1)
        result = resume_project(root, data["id"])
        if result["mode"] != "focused":
            raise ZeroWorkflowError("请从项目现有的进度管理工具接续。")
        return dict(snapshot(root), handoff=result["workstream"])
    if action=="configure":
        if not isinstance(data.get("enabled"),list) or not isinstance(data.get("settings",{}),dict):
            raise ZeroWorkflowError("缺少能力选择或设置。")
        configure(root,data["enabled"],data.get("settings"),migrate=confirm)
    elif action in ("archive","restore","promote","experience"):
        if data.get("id") and not data.get("expected"):
            raise ZeroWorkflowError("请刷新后重新核对记录。")
        save_lesson(root,data,action=action)
    elif action in ("review","release"):
        ledger(root,action,data)
    elif action=="assign":
        assign(root,data)
    elif action in ("bind","unbind"):
        host=require(root,6)["host"]
        kw={} if action=="unbind" else dict(engine=data["engine"],model=data["model"],reasoning_effort=data.get("effort"))
        change_binding(root,host,data["role"],remove=action=="unbind",**kw)
    elif action=="repair" and confirm:
        require(root,1)
        repair_index(root)
    elif action=="goals":
        return snapshot(root,data.get("id") or None)
    else:
        raise ZeroWorkflowError("无此操作或缺少确认。")
    return snapshot(root)


STATIC = {"/"+name+".js":"text/javascript" for name in
          ("language","ui","panel","projects","box","book","sync","catalog","team","handoff")}
STATIC.update({"/"+name+".svg":"image/svg+xml" for name in
               ("dex","openai","claude-color","antigravity-color")})
STATIC.update({"/panel.css":"text/css","/dex.css":"text/css","/index.html":"text/html"})


class Panel(ThreadingHTTPServer):
    daemon_threads = False

    def get_request(self):
        client,addr=super().get_request()
        client.settimeout(60)
        return client,addr

    def __init__(self,root):
        self.root=root
        self.token=secrets.token_urlsafe(32)
        self.mutex=threading.Lock()
        self.connected=False
        super().__init__(("127.0.0.1",0),Handler)
        self.origin=f"http://127.0.0.1:{self.server_port}"
        self.url=f"{self.origin}/#token={self.token}"


class Handler(BaseHTTPRequestHandler):
    server: Panel

    def log_message(self,*args):
        pass

    def send(self,code,obj,mime="application/json"):
        body=obj if isinstance(obj,bytes) else json.dumps(obj,ensure_ascii=False).encode()
        self.send_response(code)
        for name,value in (
            ("Content-Type",mime+"; charset=utf-8"),("Content-Length",str(len(body))),
            ("Cache-Control","no-store"),("X-Content-Type-Options","nosniff"),
            ("Referrer-Policy","no-referrer"),
            ("Content-Security-Policy","default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"),
        ):
            self.send_header(name,value)
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self):
        server=self.server
        if "http://"+self.headers.get("Host","")!=server.origin or self.headers.get("Origin",server.origin)!=server.origin:
            return self.send(403,dict(error="仅限本机面板。"))
        path="/index.html" if self.path=="/" else self.path
        if path in STATIC and self.command=="GET":
            return self.send(200,(source_repo_root()/"core/panel"/path[1:]).read_bytes(),STATIC[path])
        if not secrets.compare_digest(self.headers.get("X-Local-Token","").encode(),server.token.encode()):
            return self.send(401,dict(error="会话已失效，请从启动器重新打开。"))
        try:
            if (self.command,path)==("GET","/api/instance"):
                result=dict(version=__version__)
            elif (self.command,path)==("GET","/api/desktop"):
                result=desktop()
            elif (self.command,path)==("GET","/api/personal"):
                result=lessons(None,scope="personal",include_archived=True)
            elif (self.command,path)==("GET","/api/state"):
                with server.mutex:
                    result=snapshot(server.root)
                    if not server.connected and self.headers.get("Sec-Fetch-Site")=="same-origin":
                        server.connected=True
                        print("浏览器已连接。", flush=True)
                        try:
                            if local_data("panel").get("url")==server.url:
                                atomic_write_json(user_global_home()/"panel.json", {"url":server.url,"connected":True})
                        except (OSError,ZeroWorkflowError):
                            pass
            elif self.command=="POST" and path in ("/api/action","/api/desktop","/api/personal","/api/collaboration"):
                size=int(self.headers.get("Content-Length","0"))
                if not 0<size<=128*1024 or self.headers.get_content_type()!="application/json":
                    raise ValueError("请输入 JSON。")
                data=json.loads(self.rfile.read(size))
                if not isinstance(data,dict):
                    raise ValueError("请求格式无效。")
                check_writer()
                # Model listing and tests can take seconds or minutes. Snapshot their
                # target before dispatch, without blocking unrelated pages or changing selection.
                with server.mutex:
                    selected=server.root
                if path=="/api/collaboration":
                    if not selected:
                        raise ZeroWorkflowError("请先选择项目。")
                    return self.send(200,test_role(selected,data))
                if path=="/api/desktop" and data.get("action") in ("probe","profile-activate","profile-verify","profile-check","profile-archives","profile-quota"):
                    return self.send(200,handle_desktop(selected,data))
                with server.mutex:
                    if path=="/api/desktop":
                        result=handle_desktop(server.root,data)
                    elif path=="/api/personal":
                        if data.get("scope")!="personal" or data.get("action") not in ("experience","archive","restore"):
                            raise ZeroWorkflowError("请选择个人经验。")
                        if data.get("id") and not data.get("expected"):
                            raise ZeroWorkflowError("请刷新后重新核对记录。")
                        save_lesson(None,data,action=data["action"])
                        result=lessons(None,scope="personal",include_archived=True)
                    else:
                        result=perform(server.root,data)
                        server.root=Path(result["root"]) if result["root"] else None
            else:
                return self.send(404,dict(error="未知操作。"))
        except (ValueError,KeyError,TypeError,AttributeError,OSError,subprocess.SubprocessError,ZeroWorkflowError) as exc:
            return self.send(400,dict(error=str(exc)))
        self.send(200,result)

    do_GET=do_POST=handle_request


def _existing_panel(root):
    import re
    from http.client import HTTPConnection, HTTPException
    try:
        url = local_data("panel").get("url","")
        match = re.fullmatch(r"http://127\.0\.0\.1:([0-9]{1,5})/#token=([\w-]{32,64})",url)
        if not match:
            return
        port, token = match.groups()
        headers = {"X-Local-Token":token,"Content-Type":"application/json"}
        connection = HTTPConnection("127.0.0.1", int(port), timeout=3)
        try:
            connection.request("GET","/api/instance",headers=headers)
            response = connection.getresponse()
            if response.status!=200:
                return
            info = json.loads(response.read())
            running_ver = info.get("version") if isinstance(info, dict) else None
            if not compare_panel_versions(running_ver, __version__)[2]:
                return
            if root:
                body=json.dumps(dict(action="select",root=str(root)))
                connection.request("POST","/api/action",body,headers=headers)
                if connection.getresponse().status!=200:
                    raise ZeroWorkflowError("请在已打开的面板中重新选择项目。")
            return url
        finally:
            connection.close()
    except (ValueError, OSError, HTTPException, AttributeError):
        return


def serve(root,open_browser=True):
    check_writer()
    marker=user_global_home()/"panel.json"
    server=None
    with file_lock(marker.with_suffix(".lock")):
        url=_existing_panel(root) if open_browser else None
        if not url:
            server=Panel(root)
            url=server.url
            atomic_write_json(marker,{"url":url})
    try:
        print(url,flush=True)
        if open_browser:
            try:
                if not webbrowser.open(url):
                    print("未找到默认浏览器，请手动打开上方网址。", flush=True)
            except (OSError, webbrowser.Error) as exc:
                print(f"打开浏览器失败，请手动打开上方网址。{exc}", flush=True)
        if server:
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if server:
            server.server_close()
            if local_data("panel").get("url")==url:
                marker.unlink(missing_ok=True)
