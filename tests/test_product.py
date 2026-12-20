"""Behavioral checks against public commands, with isolated project and user data."""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from zero_workflow.cli import main
from zero_workflow.panel import Panel
from zero_workflow.state import init_project


class ProductTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "项目"
        self.root.mkdir()
        env = patch.dict(os.environ, ZERO_WORKFLOW_HOME=str(self.base / "home"))
        env.start()
        self.addCleanup(env.stop)

    def cli(self, *args, code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            status=main(["--root",str(self.root),*args])
        self.assertEqual(status,code,(args,out.getvalue()))
        return json.loads(out.getvalue()) if not code else out.getvalue()

    def test_first_selection_and_reuse(self):
        self.assertEqual(len(self.cli("init")["modules"]),7)
        self.assertFalse(list(self.root.iterdir()))
        self.cli("init","--modules","A","--dry-run")
        self.cli("init","--modules","B","--hosts","bad",code=2)
        self.assertFalse(list(self.root.iterdir()))
        self.cli("init","--modules","A","--name","Alpha","--handoffs","shared")
        self.assertEqual(set(p.name for p in self.root.iterdir()),{".zero-workflow","PROJECT_STATUS.md",".gitignore"})
        self.assertFalse((self.root/".zero-workflow/hosts").exists())
        self.cli("init-goals",code=2)
        self.cli("bind","--role","builder","--host","codex","--engine","native","--model","inherit",code=2)
        self.assertEqual(self.cli("doctor")["counts"]["warn"],0)
        self.cli("enable","5")
        self.cli("review","record","--summary","OK","--verdict","pass","--evidence","output")
        self.assertEqual(self.cli("review","list")[0]["reviewer"],"self")
        self.assertEqual(self.cli("configure")["config"]["handoff_mode"],"shared")
        other=self.root
        self.root=self.base/"another"
        self.root.mkdir()
        self.assertEqual(self.cli("modules")["previous"],[1,5])
        self.assertFalse(list(self.root.iterdir()))
        self.assertEqual(self.cli("init","--modules","reuse")["enabled"],[1,5])
        self.cli("profile","C")
        self.root=other
        self.assertEqual(self.cli("modules")["enabled"],[1,5])

    def test_independent_goals_and_hygiene(self):
        self.cli("init","--modules","2")
        self.assertFalse((self.root/"PROJECT_STATUS.md").exists())
        self.assertTrue((self.root/"PLAN.md").is_file())
        self.cli("confirm-goals",code=2)
        self.cli("enable","3")
        (self.root/"templates.md").touch()
        self.assertTrue(self.cli("hygiene-check")["passed"])
        (self.root/"scripts").mkdir()
        (self.root/"scripts/task.ts").write_text('import {t} from "../_scratch/test";')
        self.cli("hygiene-check",code=2)
        self.cli("configure","--level","loose")
        self.assertEqual(self.cli("hygiene-check")["counts"]["warn"],1)
        self.cli("disable","3")
        self.cli("hygiene-check",code=2)

    def test_legacy_explicit_backup_and_role_opt_in(self):
        old=init_project(self.root,name="legacy")
        self.assertTrue(self.cli("migrate")["dry_run"])
        target=self.root/".zero-workflow/config.json"
        self.assertEqual(json.loads(target.read_text()),old)
        self.cli("configure","--modules","B",code=2)
        result=self.cli("migrate","--modules","1+6","--confirm","--host","claude-code","--roles","reviewer")
        self.assertEqual(json.loads(Path(result["backup"]).read_text()),old)
        self.assertEqual([i.name for i in (self.root/".claude/agents").iterdir()],["zw-reviewer.md"])
        opts=["--host","claude-code","--role","reviewer"]
        self.cli("bind",*opts,"--engine","native","--model","inherit")
        self.cli("unbind",*opts)
        self.assertFalse(self.cli("dispatch",*opts,"--prompt","review","--dry-run")["dispatched"])
        self.cli("init","--modules","A","--hosts","codex")
        self.assertFalse(list((self.root/".claude/agents").glob("*.md")))
        self.cli("dispatch",*opts,"--prompt","review","--dry-run",code=2)
        self.cli("uninstall","--confirm")
        self.assertFalse((self.root/".agents/skills/zero-workflow/SKILL.md").exists())
        self.assertTrue((self.root/"PROJECT_STATUS.md").exists())

    def test_restore_configuration_preserves_records(self):
        old=init_project(self.root,name="legacy")
        self.cli("migrate","--modules","1","--confirm")
        self.cli("checkpoint","--id","x","--title","X","--goal","ship","--summary","done","--next","test")
        self.assertTrue(self.cli("restore-config")["dry_run"])
        self.cli("restore-config","--confirm")
        self.assertEqual(json.loads((self.root/".zero-workflow/config.json").read_text()),old)
        self.assertEqual(self.cli("resume","--id","x")["workstream"]["title"],"X")

    def test_experience_and_release(self):
        self.cli("init","--modules","4+7")
        save=["experience","save","--title","同步","--body","分开源和目标","--status","verified"]
        self.cli(*save,code=2)
        self.cli(*save,"--evidence","password=oops",code=2)
        row=self.cli(*save,"--evidence","isolated test")
        self.cli(*save,"--evidence","isolated test")
        self.assertEqual(len(self.cli("experience","list")),1)
        promote=["experience","promote","--id",row["id"]]
        self.cli(*promote,code=2)
        from zero_workflow.panel import perform
        from zero_workflow.errors import ZeroWorkflowError
        self.cli(*save,"--id",row["id"],"--evidence","updated")
        with self.assertRaises(ZeroWorkflowError):
            perform(self.root,dict(action="promote",root=str(self.root),confirm=True,id=row["id"],expected=row["revision"]))
        self.cli(*promote,"--confirm")
        self.cli("release","record","--artifact","v2","--summary","local","--rollback","v1","--evidence","passed")
        self.cli("disable","4")
        self.cli("experience","list",code=2)
        self.cli("enable","4")
        self.assertEqual(len(self.cli("experience","list","--query","同步")),2)
        self.root=self.base/"another"
        self.root.mkdir()
        self.cli("init","--modules","4")
        self.assertEqual([r["scope"] for r in self.cli("experience","list")],["personal"])
        self.assertFalse((self.root/".gitignore").exists())

    def test_dex_local_preferences_and_recent_folder(self):
        from zero_workflow.panel import perform, snapshot
        from zero_workflow.dex import handle_desktop
        from zero_workflow.config import local_data
        perform(None,dict(action="select",root=str(self.root)))
        self.assertEqual(snapshot(None)["projects"][0]["root"],str(self.root))
        handle_desktop(None, dict(action="appearance",dark=True))
        self.assertTrue(local_data("dex")["dark"])
        self.assertEqual(local_data("preferences"),{})
        self.assertFalse(list(self.root.iterdir()))

    def test_standalone_personal_library(self):
        from zero_workflow.records import save_lesson, lessons
        from zero_workflow.errors import ZeroWorkflowError
        fields=dict(title="例",body="多行",scope="personal",context="A\\nB",confirm=True)
        with self.assertRaises(ZeroWorkflowError):
            save_lesson(None,dict(fields,confirm=False))
        entry=save_lesson(None,fields)
        ref=dict(scope="personal",id=entry["id"],expected=entry["revision"],confirm=True)
        archived=save_lesson(None,ref,action="archive")
        self.assertEqual(lessons(None,scope="personal"),[])
        with self.assertRaises(ZeroWorkflowError):
            save_lesson(None,ref,action="restore")
        save_lesson(None,dict(ref,expected=archived["revision"]),action="restore")
        self.assertEqual(lessons(None,scope="personal")[0]["context"],fields["context"])

    def test_shared_panel_and_cli(self):
        with Panel(None) as server:
            threading.Thread(target=server.serve_forever,daemon=True).start()
            try:
                def request(path="/api/state",data=None,token=server.token):
                    req=Request(server.origin+path,headers={"X-Local-Token":token,"Content-Type":"application/json"},
                                data=json.dumps(data).encode() if data else None)
                    with urlopen(req,timeout=5) as r:
                        return json.load(r)
                with self.assertRaises(HTTPError) as rejected:
                    request(token="invalid")
                rejected.exception.close()
                self.assertEqual(request()["root"], "")
                with patch("zero_workflow.panel.pick_directory",return_value=""):
                    self.assertEqual(request("/api/action",dict(action="browse"))["root"], "")
                self.assertIsNone(server.root)
                with patch("zero_workflow.panel.pick_directory",return_value=str(self.root)):
                    self.assertEqual(request("/api/action",dict(action="browse"))["root"],str(self.root))
                self.assertFalse(request()["initialized"])
                self.assertFalse(list(self.root.iterdir()))
                request("/api/action",dict(action="configure",root=str(self.root),enabled=[1,2,3,4]))
                self.assertEqual(self.cli("modules")["enabled"],[1,2,3,4])
                revision=request()["revision"]
                self.cli("disable","2")
                with self.assertRaises(HTTPError) as stale:
                    request("/api/action",dict(action="configure",root=str(self.root),revision=revision,enabled=[7]))
                stale.exception.close()
                self.assertEqual(request()["enabled"],[1,3,4])
            finally:
                server.shutdown()
