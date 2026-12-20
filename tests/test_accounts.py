"""Exercise account management on private fixtures only. No host service, network or CLI."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from zero_workflow.accounts import box_summary, inventory
from zero_workflow.accounts.controller import box_action
from zero_workflow.accounts.core.paths import EnvironmentPaths
from zero_workflow.accounts.core.network import NetworkGuard
from zero_workflow.accounts.core.os_adapter import ProcessGuard, CredentialInspector
from zero_workflow.accounts.locking import exclusive_store
from zero_workflow.errors import ZeroWorkflowError


class AccountTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        user = base / "home"
        self.env = EnvironmentPaths(base/"app", base/"accounts", user, user/"Roaming", user/"Local", "win32")
        self.live = user / ".codex"
        self.live.mkdir(parents=True)
        for ctx in (
            patch("zero_workflow.accounts.controller.environment",return_value=self.env),
            patch.object(inventory, "environment", return_value=self.env),
            patch.object(ProcessGuard,"list_matching_processes",return_value=[]),
            patch.object(CredentialInspector,"list_matching_targets",return_value=[]),
            patch.object(NetworkGuard,"detect_default_proxy",return_value=""),
            patch.object(NetworkGuard,"evaluate_ip_fence",return_value={"allowed":True,"verdict":"OK"}),
        ):
            ctx.start()
            self.addCleanup(ctx.stop)

    def send(self,operation,**data):
        req = dict(action="box-"+operation,client=0,confirm=True,revision=box_summary()["revision"])
        return box_action({**req,**data})

    def test_passive_and_unconfirmed_requests_leave_no_files(self):
        for op in ("archives","shared"):
            self.assertEqual(self.send(op,confirm=False)["items"],[])
        for op in ("create","switch","backup","restore","extract","apply","open"):
            with self.assertRaises(ZeroWorkflowError):
                self.send(op,confirm=False)
        self.assertFalse(self.env.data_root.exists())

    def test_legacy_registry_never_discloses_identity_or_metadata(self):
        self.env.data_root.mkdir()
        entry = dict(id="hidden-ID",name="me@example.org",proxy_url="private",notes="private")
        platform = dict(accounts=[entry],active_account_id=entry["id"])
        self.env.state_file.write_text(json.dumps(dict(schema_version=2,platforms=dict(codex=platform))),encoding="utf8")
        before = self.env.state_file.read_bytes()
        summary = box_summary()
        self.assertEqual(summary["clients"][0]["current"],"me@example.org")
        self.assertTrue(summary["clients"][0]["accounts"][0]["legacy"])
        self.assertFalse(summary["clients"][0]["accounts"][0]["switchable"])
        self.assertFalse(any(term in json.dumps(summary) for term in ("private","hidden-ID")))
        self.assertEqual(self.env.state_file.read_bytes(),before)

    def test_register_and_stale_or_locked_edit(self):
        self.send("create", name="本机工作",current=True)
        st = box_summary()
        self.assertEqual(st["clients"][0]["current"],"本机工作")
        ref = st["clients"][0]["accounts"][0]["ref"]
        with exclusive_store(self.env.data_root), self.assertRaises(ZeroWorkflowError):
            self.send("rename", ref=ref,name="禁止")
        self.send("rename",ref=ref,name="工作")
        with self.assertRaises(ZeroWorkflowError):
            self.send("rename",ref=ref,name="过期",revision=st["revision"])
        self.assertEqual(box_summary()["clients"][0]["current"],"工作")

    def test_cli_database_companions_retained(self):
        folder = self.env.user_home / ".gemini/antigravity-cli"
        folder.mkdir(parents=True)
        paths = [folder / ("conversation_summaries.db"+suffix) for suffix in ("","-wal","-shm")]
        for i,path in enumerate(paths):
            path.write_text(str(i))
        self.send("backup",client=2)
        backup = self.send("archives",client=2)["items"][0]
        for path in paths:
            path.write_text("changed")
        self.send("restore",client=2,ref=backup["ref"])
        self.assertEqual([path.read_text() for path in paths],["0","1","2"])

    def test_backup_integrity_and_restore(self):
        item = self.live / "history.jsonl"
        item.write_text("first")
        self.send("backup")
        backup = self.send("archives")["items"][0]
        item.write_text("second")
        self.send("restore",ref=backup["ref"])
        self.assertEqual(item.read_text(),"first")
        for p in self.env.archives_dir.rglob("codex_home__history.jsonl"):
            p.write_text("corrupt")
        item.write_text("third")
        with self.assertRaises(ZeroWorkflowError):
            self.send("restore",ref=backup["ref"])
        self.assertEqual(item.read_text(),"third")

    def test_broken_snapshot_does_not_clear_current_environment(self):
        self.send("create",name="A",current=True)
        self.send("create",name="B")
        first,second = box_summary()["clients"][0]["accounts"]
        history = self.live/"history.jsonl"
        history.write_text("A")
        self.send("switch",ref=second["ref"])
        self.live.mkdir(exist_ok=True)
        history.write_text("B")
        next(self.env.profiles_dir.rglob("slot_meta.json")).write_text("{")
        with self.assertRaises(ZeroWorkflowError):
            self.send("switch",ref=first["ref"])
        self.assertEqual(history.read_text(),"B")
        self.assertEqual(box_summary()["clients"][0]["current"],"B")

    def test_shared_tools_and_environment_switch(self):
        tool = self.live / "skills" / "test" / "SKILL.md"
        tool.parent.mkdir(parents=True)
        tool.write_text("A")
        self.send("extract")
        self.assertTrue(self.send("shared")["items"])
        tool.write_text("B")
        self.send("apply")
        self.assertEqual(tool.read_text(),"A")
        self.send("create",name="first",current=True)
        self.send("create",name="second")
        first,second = box_summary()["clients"][0]["accounts"]
        history = self.live / "history.jsonl"
        history.write_text("work")
        with patch.object(ProcessGuard,"list_matching_processes",return_value=[{"pid":1}]):
            with self.assertRaises(ZeroWorkflowError):
                self.send("switch",ref=second["ref"])
        self.assertEqual(history.read_text(),"work")
        self.send("switch",ref=second["ref"])
        self.assertFalse(history.exists())
        self.send("switch",ref=first["ref"])
        self.assertEqual(history.read_text(),"work")
        self.assertEqual(tool.read_text(),"A")
