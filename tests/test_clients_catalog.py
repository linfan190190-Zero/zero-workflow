"""Provider boundaries and refresh behavior, with no network or real profile."""

import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from zero_workflow import client_catalog as catalog
from zero_workflow.errors import ZeroWorkflowError


def reply(output, code=0, error=""):
    return subprocess.CompletedProcess([], code, stdout=output, stderr=error)


class CatalogTest(unittest.TestCase):
    def setUp(self):
        clean_env = {k: "" for k in ("ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY")}
        for p in (patch.object(catalog.clients, "_locations", return_value=(None, "trusted-cli")),
                  patch.object(catalog.clients, "local_models", return_value={}),
                  patch.dict(catalog._cache, clear=True),
                  patch.dict("os.environ", clean_env)):
            p.start()
            self.addCleanup(p.stop)

    @patch.object(catalog, "_codex_rpc")
    def test_account_privacy_and_effort_association(self, rpc):
        rpc.return_value = ({"account": {"type": "chatgpt", "email": "team@internal.example", "token": "never-expose"}},
                            [{"model": "foo", "displayName": "Foo", "isDefault": True,
                              "supportedReasoningEfforts": [{"reasoningEffort": "high"}]},
                             {"model": "secret", "hidden": True}])
        data = catalog.probe(0)
        self.assertEqual(data["models"], ["foo"])
        self.assertEqual(data["auth"]["state"], "in")
        self.assertEqual(data["auth"]["label"], "")
        self.assertEqual(data["auth"]["email"], "team@internal.example")
        self.assertNotIn("internal", data["auth"]["label"])
        self.assertNotIn("never-expose", json.dumps(data))
        self.assertEqual(data["efforts_by_model"], {"foo": ["high"]})

    @patch.object(catalog, "_run")
    def test_claude_refresh_and_allowed_models(self, run):
        catalog.clients.local_models.return_value = {"allowed_models": ["sonnet"]}
        run.side_effect = [reply('{"loggedIn":true,"authMethod":"oauth_token","email":"me+work@example.net"}'),
                           reply('{"loggedIn":false}', 1)]
        row = catalog.probe(1)
        self.assertEqual(row["models"], ["sonnet"])
        self.assertEqual(row["auth"]["state"], "in")
        self.assertEqual(row["auth"]["email"], "me+work@example.net")
        row["models"].clear()
        self.assertEqual(catalog.probe(1)["models"], ["sonnet"])
        self.assertEqual(run.call_count, 1)
        signed_out = catalog.probe(1, force=True)["auth"]
        self.assertEqual(signed_out["state"], "out")
        self.assertEqual(signed_out["email"], "")
        self.assertEqual(run.call_count, 2)

    @patch.object(catalog, "_run")
    def test_agy_uses_full_slug_and_separate_account_evidence(self, run):
        args = [reply("id\tname\nneon-xhigh\tNeon (XHigh)\nnon-identifier here"),
                reply("  usage     Show account quota usage")]
        run.side_effect = args + [reply('{"command":{"name":"usage"},"status":"SUCCESS"}')]
        row = catalog.probe(2)
        self.assertEqual(row["auth"]["state"], "in")
        self.assertEqual(row["auth"]["email"], "")
        self.assertEqual(row["labels"], {"neon-xhigh": "Neon (XHigh)"})
        self.assertEqual(row["efforts_by_model"], {})
        run.side_effect = args + [subprocess.TimeoutExpired(["agy"], 18)]
        row = catalog.probe(2, force=True)
        self.assertEqual(row["models"], ["neon-xhigh"])
        self.assertEqual(row["auth"]["state"], "error")
        self.assertTrue(row["warning"])

    @patch.object(catalog, "_run")
    def test_missing_login_and_invalid_caller(self, run):
        run.return_value = reply("", 1, "Not signed in: jane@example.net")
        info = catalog.probe(2)
        self.assertEqual(info["auth"]["state"], "out")
        self.assertNotIn("jane", json.dumps(info))
        for index in ("agy", None, -1, 3, True):
            with self.assertRaises(ZeroWorkflowError):
                catalog.probe(index)
        run.assert_called_once()

    @patch.object(catalog, "_run")
    def test_never_echo_unstructured_identity(self, run):
        run.return_value = reply('{"loggedIn":true,"email":"Bearer x@example.com","token":"abc"}')
        row = catalog.probe(1)
        self.assertEqual(row["auth"]["state"], "in")
        self.assertEqual(row["auth"]["email"], "")
        self.assertNotIn("Bearer", json.dumps(row))
