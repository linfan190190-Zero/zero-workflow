"""Exercise the registry and real temporary profile directories, never real logins."""
import json
import os
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from zero_workflow import client_catalog
from zero_workflow.accounts import box_summary, cleanup
from zero_workflow.accounts.profiles import profile_action
from zero_workflow.errors import ZeroWorkflowError


class AccountActions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        env = patch.dict(os.environ, ZERO_BOX_DATA_DIR=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        self.ref = self.call("add", name="Work")["ref"]
        self.folder = next((self.root / "profiles" / "codex").glob("*/cli"))

    def call(self, op, ref="current", **fields):
        return profile_action(
            dict(action="profile-" + op, ref=ref, client=0, confirm=True,
                 revision=box_summary()["revision"], **fields),
            login=None, verify=lambda *_: dict(state="in", email="work@example.org"),
            logout=client_catalog.logout_profile,
        )

    def test_archive_preserves_data_without_activating(self):
        marker = self.folder / "history"
        marker.write_text("fixture")
        self.call("shelve", self.ref)
        for op in ("activate", "reset", "verify"):
            with self.assertRaises(ZeroWorkflowError):
                self.call(op, self.ref)
        self.call("unshelve", self.ref)
        self.assertEqual(marker.read_text(), "fixture")
        active, restored = box_summary()["clients"][0]["accounts"]
        self.assertTrue(active["active"])
        self.assertFalse(restored["active"] or restored["archived"] or restored["verified"])

    def test_missing_or_locked_directory(self):
        with patch.object(cleanup.os, "replace", side_effect=PermissionError):
            with self.assertRaises(ZeroWorkflowError):
                self.call("delete", self.ref)
        self.assertTrue(self.folder.exists())
        self.folder.rmdir()
        self.folder.parent.rmdir()
        self.call("delete", self.ref)
        self.assertEqual(len(box_summary()["clients"][0]["accounts"]), 1)

    def test_cleanup_ticket_survives_reload(self):
        with patch.object(cleanup, "_purge", side_effect=PermissionError):
            ticket = self.call("delete", self.ref)["cleanup_ticket"]
        summary = box_summary()["clients"][0]
        self.assertEqual(summary["cleanup"], [ticket])
        self.assertEqual(len(summary["accounts"]), 1)
        with self.assertRaises(ZeroWorkflowError):
            self.call("cleanup", ticket="../")
        self.call("cleanup", ticket=ticket)
        self.assertFalse(box_summary()["clients"][0]["cleanup"])
        self.assertFalse(list(self.folder.parent.parent.glob(".deleting-*")))

    def test_environment_token_does_not_trigger_logout(self):
        status = json.dumps(dict(loggedIn=True, authMethod="oauth_token"))
        with patch.object(client_catalog.clients, "_locations", return_value=(None, "mock")), \
             patch.object(client_catalog.clients, "local_models", return_value={}), \
             patch.dict(os.environ, ANTHROPIC_AUTH_TOKEN="fixture-credential"), \
             patch.object(client_catalog, "_run", return_value=subprocess.CompletedProcess([],0,status,"")) as run:
            auth = client_catalog._probe(1, {})["auth"]
            self.assertEqual(auth["source"], "environment")
            self.assertNotIn("fixture-credential", str(auth))
            with self.assertRaises(ZeroWorkflowError):
                client_catalog.logout_profile(1, {}, self.root, "")
            for call in run.call_args_list:
                self.assertEqual(call.args[1:], ("auth", "status", "--json"))

    @unittest.skipUnless(os.name == "nt", "Windows sign-in process")
    def test_delete_pending_login_releases_only_owned_process(self):
        from zero_workflow.dex import handle_desktop

        def action(op, ref):
            return handle_desktop(None, dict(action="profile-"+op, ref=ref, client=0, confirm=True,
                                             revision=box_summary()["revision"]))

        other = self.call("add", name="Other")["ref"]
        with patch.object(client_catalog.clients, "_locations", return_value=(None, "mock")), \
             patch.object(subprocess, "Popen") as start:
            first, second = unittest.mock.Mock(), unittest.mock.Mock()
            first.poll.return_value = second.poll.return_value = None
            start.side_effect = [first, second]
            action("login", self.ref)
            action("login", self.ref)
            action("login", other)
            self.assertEqual(start.call_count, 2)
            action("delete", self.ref)
            first.terminate.assert_called_once()
            first.wait.assert_called_once()
            second.terminate.assert_not_called()
            self.assertFalse(self.folder.exists())
            action("delete", other)

    def test_logout_rechecks_identity_and_scopes_cli(self):
        email = "work@example.org"
        self.call("verify", self.ref)
        args = dict(confirm_logout=True, expected_email=email)
        with patch.object(client_catalog.clients, "_locations", return_value=(None,"mock")), \
             patch.object(client_catalog, "_run") as run, \
             patch.object(client_catalog, "_probe") as probe:
            probe.return_value = {"auth": dict(state="in", email="other@example.org")}
            with self.assertRaises(ZeroWorkflowError):
                self.call("logout", self.ref, **args)
            run.assert_not_called()
            probe.side_effect = [{"auth": dict(state="in", email=email)}, {"auth": dict(state="out")}]
            self.assertEqual(self.call("logout", self.ref, **args)["state"], "out")
            run.assert_called_once()
            self.assertEqual(run.call_args.args, ("mock", "logout"))
            self.assertEqual(Path(run.call_args.kwargs["env"]["CODEX_HOME"]), self.folder)
            self.assertFalse(box_summary()["clients"][0]["accounts"][1]["verified"])
