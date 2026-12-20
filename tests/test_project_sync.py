"""Local project imports read directory/time metadata only, and always need confirmation."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from zero_workflow import project_sync as sync
from zero_workflow.errors import ZeroWorkflowError


class ProjectSyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.data = self.home / "dex"
        self.project = self.home / "A" / "同名 项目"
        self.other = self.home / "B" / self.project.name
        self.project.mkdir(parents=True)
        self.other.mkdir(parents=True)
        for p in (patch.object(Path, "home", return_value=self.home),
                  patch.dict(os.environ, ZERO_WORKFLOW_HOME=str(self.data),
                             CODEX_HOME=str(self.home / ".codex"),
                             CLAUDE_CONFIG_DIR=str(self.home / ".claude")),
                  patch.object(sync, "_excluded_roots", return_value=[self.home / ".codex"])):
            p.start()
            self.addCleanup(p.stop)
        self.db = self.home / ".codex/state_5.sqlite"
        self.db.parent.mkdir()
        path = str(self.project)
        if os.name == "nt":
            path = "\\\\?\\" + path.upper()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("create table threads(cwd, updated_at_ms, archived)")
            db.executemany("insert into threads values(?,?,?)", [
                (path, 1700000000000, 0), (str(self.project), 1900000000000, 1),
                (str(self.db.parent), 1700000000000, 0), (str(self.other / "missing"), 1800000000000, 0),
            ])
        for folder in ("antigravity", "antigravity-cli"):
            directory = self.home / ".gemini" / folder
            directory.mkdir(parents=True)
            with closing(sqlite3.connect(directory / "conversation_summaries.db")) as db, db:
                db.execute("create table conversation_summaries(workspace_uris,last_user_input_time,last_modified_time)")
                db.execute("insert into conversation_summaries values(?,?,?)",
                           (json.dumps([self.project.as_uri()]),"2025-01-02 12:00:00.0000000+00:00",None))
        index = self.home / ".claude/projects/test/sessions-index.json"
        index.parent.mkdir(parents=True)
        index.write_text(json.dumps(dict(originalPath=str(self.other),entries=[dict(modified="2024-01-01T12:00:00Z")])), encoding="utf-8")

    @staticmethod
    def preview():
        return sync.sync_action({"action":"sync-start"})

    @staticmethod
    def commit(preview, indices):
        return sync.sync_action({"action":"sync-apply","token":preview["token"],"selection":indices})

    def test_only_explicit_sync_and_preserve_primary(self):
        p = self.preview()
        self.assertFalse(self.data.exists())
        self.assertEqual(len(p["items"]), 2)
        self.assertEqual(p["duplicates"], 2)
        self.assertEqual(p["skipped"], 2)
        self.commit(p, [0,1])
        initial = dict(root=str(self.project),name="自定义",host="codex",updated="",task="任务")
        with patch.object(sync, "_sources", side_effect=AssertionError("implicit scan")):
            rows = sync.merge_recent([initial], self.project)
        self.assertEqual([r["last_host"] for r in rows], ["antigravity", "claude-code"])
        self.assertEqual((rows[0]["host"],rows[0]["name"],rows[0]["task"]),("codex","自定义","任务"))
        self.assertEqual({Path(r["root"]) for r in rows},{self.project,self.other})
        self.assertFalse(list(self.project.iterdir()) + list(self.other.iterdir()))

    def test_add_only_and_no_injected_paths(self):
        older = self.preview()
        p = self.preview()
        for invalid in ([5], [True], []):
            with self.assertRaises(ZeroWorkflowError):
                self.commit(p, invalid)
        self.commit(p, [1])
        with self.assertRaises(ZeroWorkflowError):
            self.commit(older, [0])
        pending = self.preview()
        self.assertEqual([r["existing"] for r in pending["items"]],[False,True])
        with self.assertRaises(ZeroWorkflowError):
            self.commit(pending, [1])
        self.assertEqual(self.commit(pending, [0]), {"count":1})
        self.assertTrue(all(r["existing"] for r in self.preview()["items"]))
        self.assertEqual(len(sync.merge_recent([],None)),2)

    def test_remove_only_from_local_list_and_restore(self):
        from zero_workflow.dex import recent_projects
        self.data.mkdir()
        registry = self.data / "projects.json"
        registry.write_text(json.dumps({str(self.project):"原名称"}),encoding="utf-8")
        marker = self.project / "保留文件"
        marker.write_text("未改变",encoding="utf-8")
        before = registry.read_bytes()
        rows = recent_projects(self.project)
        pending = sync.sync_action({"action":"sync-start"}, rows)
        self.assertTrue(next(r for r in pending["items"] if r["root"]==str(self.project))["existing"])
        self.commit(pending,[0])
        rows = recent_projects(self.project)
        data = dict(root=str(self.project), roots=[r["root"] for r in rows],confirm=True)
        self.assertEqual(len(data["roots"]),2)
        for invalid in (dict(roots=[str(self.home)]), dict(confirm=False), dict(root="")):
            with self.assertRaises(ZeroWorkflowError):
                sync.remove_projects(self.project,{**data,**invalid},rows)
        self.assertIsNone(sync.remove_projects(self.project,data,rows))
        self.assertFalse(recent_projects(None))
        self.assertEqual(registry.read_bytes(),before)
        self.assertEqual(marker.read_text(encoding="utf-8"), "未改变")
        self.assertFalse(any(r["existing"] for r in self.preview()["items"]))
        sync.restore_project(self.project)
        self.assertEqual(recent_projects(None)[0]["name"],"原名称")
        p = sync.sync_action({"action":"sync-start"}, recent_projects(None))
        self.commit(p,[0])
        self.assertEqual(len(recent_projects(None)),2)
        self.assertEqual(sync.remove_projects(self.project,dict(data,roots=[str(self.other)]),
                                               recent_projects(None)), self.project)
        self.assertEqual(registry.read_bytes(),before)

    def test_partial_failure_preserves_unavailable_source(self):
        self.commit(self.preview(),[0,1])
        self.db.write_bytes(b"bad schema")
        p = self.preview()
        self.assertIn("codex",p["failures"])
        self.assertEqual(len(p["items"]),2)
        self.assertIsNone(sync._canonical("file://remote.example/share"))
        self.assertIsNone(sync._canonical("relative/project"))
