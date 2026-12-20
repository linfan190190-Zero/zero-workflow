"""Behavioral tests for Zero Dex 2.3.0: CLI status states, client default model, and packaging."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(1, str(ROOT / "cli"))

from zero_workflow import __version__, client_catalog, collaboration
from zero_workflow.bindings import bind_role
from zero_workflow.config import configure, menu
from zero_workflow.dispatch import build_cli_command
from zero_workflow.errors import ZeroWorkflowError


class ZeroDex230Test(unittest.TestCase):
    def test_cli_status_distinction_and_claude_unverified_aliases_without_spending_tokens(self):
        with patch("zero_workflow.client_catalog.clients._locations", return_value=(None, None)), \
             patch("zero_workflow.client_catalog.clients.local_models", return_value={}):
            missing = client_catalog._probe(0, {})
            self.assertEqual(missing["auth"]["state"], "missing")

        calls = []

        def fake_run(tool, *args, env, timeout=10):
            calls.append(args)
            if args == ("auth", "status", "--json"):
                return subprocess.CompletedProcess([], 0, json.dumps({"loggedIn": True, "authMethod": "claude.ai", "email": "dev@example.org"}), "")
            raise AssertionError(f"Unexpected CLI invocation: {args}")

        with patch("zero_workflow.client_catalog.clients._locations", return_value=(None, Path("claude.exe"))), \
             patch("zero_workflow.client_catalog.clients.local_models", return_value={}), \
             patch("zero_workflow.client_catalog._run", side_effect=fake_run):
            res = client_catalog._probe(1, {})
            self.assertEqual(res["auth"]["state"], "in")
            self.assertEqual(res["auth"]["email"], "dev@example.org")
            self.assertEqual(res["auth"]["label"], "")
            self.assertEqual(calls, [("auth", "status", "--json")])
            for alias in ("opus", "sonnet", "haiku"):
                self.assertIn(alias, res["models"])
                self.assertIn(alias, res["labels"])

        # Distinguish out, expired, error on Claude auth status
        for rc, out, err, expected in (
            (0, json.dumps({"loggedIn": False}), "", "out"),
            (1, "", "Session token expired", "expired"),
            (1, "", "unexpected cli crash", "error"),
        ):
            with patch("zero_workflow.client_catalog.clients._locations", return_value=(None, Path("claude.exe"))), \
                 patch("zero_workflow.client_catalog.clients.local_models", return_value={}), \
                 patch("zero_workflow.client_catalog._run", return_value=subprocess.CompletedProcess([], rc, out, err)):
                self.assertEqual(client_catalog._probe(1, {})["auth"]["state"], expected)

        with patch("zero_workflow.client_catalog.clients._locations", return_value=(None, Path("claude.exe"))), \
             patch("zero_workflow.client_catalog.clients.local_models", return_value={}), \
             patch("zero_workflow.client_catalog._run", side_effect=subprocess.TimeoutExpired("claude", 10)):
            self.assertEqual(client_catalog._probe(1, {})["auth"]["state"], "error")

    def test_client_default_model_in_bindings_dispatch_and_collaboration(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        repo = base / "repo"
        repo.mkdir()
        env = patch.dict(os.environ, ZERO_WORKFLOW_HOME=str(base / "home"), ZERO_BOX_DATA_DIR=str(base / "zerobox"))
        env.start()
        self.addCleanup(env.stop)

        configure(repo, [6], {"host": "codex"})
        bind_role("codex", "reviewer", "claude-cli", "default", root=repo)

        claude_cmd = build_cli_command("claude-cli", "claude.exe", "default", "read-only", repo, 120)
        self.assertNotIn("--model", claude_cmd)
        codex_cmd = build_cli_command("codex-cli", "codex.exe", "default", "read-only", repo, 120)
        self.assertNotIn("-m", codex_cmd)
        agy_cmd = build_cli_command("agy-cli", "agy.exe", "default", "read-only", repo, 120, prompt="check")
        self.assertNotIn("--model", agy_cmd)

        with self.assertRaises(ZeroWorkflowError):
            build_cli_command("claude-cli", "claude.exe", "inherit", "read-only", repo, 120)

        collaboration.assign(repo, dict(role="reviewer", engine="claude-cli", model="default", effort=""))
        req = dict(role="reviewer", root=str(repo), revision=menu(repo)["revision"],
                   engine="claude-cli", model="default", effort="")
        with patch("zero_workflow.clients._locations", return_value=(None, Path(sys.executable))), \
             patch("zero_workflow.dispatch._run_subprocess_tree") as run:
            check = collaboration.test_role(repo, req)
            self.assertTrue(check["ok"])
            run.assert_not_called()

            def fake(cmd, **kw):
                self.assertNotIn("--model", cmd)
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"result": "DEX-OK 1 行"}), "")

            run.side_effect = fake
            live = collaboration.test_role(repo, dict(req, confirm=True))
            self.assertTrue(live["ok"])

    def test_version_and_package_allowlist(self):
        plugin = json.loads((ROOT / "adapters/antigravity/plugin.template.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin["version"], __version__)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"# Zero Dex {__version__}", readme)
        start_cmd = (ROOT / "start-panel.cmd").read_text(encoding="utf-8")
        self.assertIn("Zero Dex", start_cmd)
        self.assertNotIn("Zero Workflow 压缩包", start_cmd)

        import package_dex
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "Zero Dex.zip"
            package_dex.build(dest)
            with ZipFile(dest) as zf:
                names = set(zf.namelist())
            self.assertIn("Zero Dex/src/zero_workflow/panel_check.py", names)
            self.assertIn("Zero Dex/src/zero_workflow/distribution.py", names)
            self.assertIn("Zero Dex/core/skills/zero-workflow/references/desktop-panel.md", names)
            self.assertIn("Zero Dex/core/skills/zero-workflow/references/onboarding.md", names)
            self.assertIn("Zero Dex/src/zero_workflow/accounts/archives.py", names)
            self.assertIn("Zero Dex/src/zero_workflow/accounts/profiles.py", names)
            self.assertIn("Zero Dex/src/zero_workflow/accounts/cleanup.py", names)
            self.assertIn("Zero Dex/src/zero_workflow/accounts/quota.py", names)
            self.assertIn("Zero Dex/src/zero_workflow/accounts/env_switch.py", names)
            self.assertIn("Zero Dex/core/panel/language.js", names)
            for excluded in (
                "Zero Dex/src/zero_workflow/shortcuts.py",
                "Zero Dex/src/zero_workflow/accounts/controller.py",
                "Zero Dex/src/zero_workflow/accounts/core/switcher.py",
                "Zero Dex/src/zero_workflow/accounts/core/archive.py",
            ):
                self.assertNotIn(excluded, names)
            self.assertTrue(any("/accounts/providers/" in n for n in names))


if __name__ == "__main__":
    unittest.main()
