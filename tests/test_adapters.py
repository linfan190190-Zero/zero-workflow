"""Tests for Antigravity, Claude Code, and Codex adapters sharing ONE repository."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from zero_workflow.bindings import bind_role
from zero_workflow.hosts import deploy_host_plugin, diagnose_project, sync_project_hosts
from zero_workflow.state import init_project


class AdaptersTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "shared-product"
        self.repo.mkdir()
        self.fake_home = Path(self.tmp.name) / "zw_home"
        self.prev_home = os.environ.get("ZERO_WORKFLOW_HOME")
        os.environ["ZERO_WORKFLOW_HOME"] = str(self.fake_home)

    def tearDown(self) -> None:
        if self.prev_home is None:
            os.environ.pop("ZERO_WORKFLOW_HOME", None)
        else:
            os.environ["ZERO_WORKFLOW_HOME"] = self.prev_home
        self.tmp.cleanup()

    def test_three_hosts_share_one_repo_with_isolated_host_dirs(self) -> None:
        # Pre-existing custom project rule must survive untouched
        agents_md = self.repo / "AGENTS.md"
        agents_md.write_text("# Custom Project Rules\n\nKeep this untouched.\n", encoding="utf-8")

        init_project(self.repo, name="SharedProduct")
        synced = sync_project_hosts(self.repo, ["antigravity", "claude-code", "codex"])
        self.assertEqual(set(synced.keys()), {"antigravity", "claude-code", "codex"})

        # Single shared skill + single PROJECT_STATUS.md + 3 isolated host binding folders
        self.assertTrue((self.repo / ".agents" / "skills" / "zero-workflow" / "SKILL.md").is_file())
        self.assertTrue((self.repo / ".agents" / "skills" / "zero-workflow" / "scripts" / "zero_workflow.py").is_file())
        for host in ("antigravity", "claude-code", "codex"):
            self.assertTrue((self.repo / ".zero-workflow" / "hosts" / host / "bindings.json").is_file())

        # Exterior AGENTS.md bytes preserved
        merged_agents = agents_md.read_text(encoding="utf-8")
        self.assertIn("Keep this untouched.", merged_agents)
        self.assertIn("<!-- zero-workflow:agents:start -->", merged_agents)

        # Claude Code repo-local agents use zw- prefix and reflect bound native model
        bind_role("claude-code", "reviewer", "native", "opus", root=self.repo)
        sync_project_hosts(self.repo, ["claude-code"])
        zw_reviewer = self.repo / ".claude" / "agents" / "zw-reviewer.md"
        self.assertTrue(zw_reviewer.is_file())
        rev_text = zw_reviewer.read_text(encoding="utf-8")
        self.assertIn("model: opus", rev_text)
        self.assertIn("tools: Read, Grep, Glob", rev_text)

        # Bundled self-contained CLI inside target repo works standalone
        bundled_cli = self.repo / ".agents" / "skills" / "zero-workflow" / "scripts" / "zero_workflow.py"
        proc = subprocess.run(
            [sys.executable, str(bundled_cli), "--root", str(self.repo), "capabilities", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        caps = json.loads(proc.stdout)
        self.assertTrue(caps["initialized"])
        self.assertEqual(caps["project_name"], "SharedProduct")

        diag = diagnose_project(self.repo)
        self.assertEqual(diag["counts"]["error"], 0)

    def test_antigravity_plugin_deployment_has_zero_global_rules_and_readonly_auditor(self) -> None:
        plugin_target = Path(self.tmp.name) / "plugins" / "zero-workflow"
        res = deploy_host_plugin("antigravity", target_dir=plugin_target)
        self.assertFalse(res["global_rules_injected"])
        self.assertFalse((plugin_target / "rules").exists())
        self.assertTrue((plugin_target / "plugin.json").is_file())
        self.assertTrue((plugin_target / "skills" / "zero-workflow" / "SKILL.md").is_file())
        self.assertTrue((plugin_target / "skills" / "zero-workflow" / "scripts" / "zero_workflow.py").is_file())

        rev = (plugin_target / "agents" / "zw-reviewer.md").read_text(encoding="utf-8")
        self.assertIn("view_file", rev)
        self.assertNotIn("write_to_file", rev)
        self.assertNotIn("run_command", rev)

        # Verify plugin bundled CLI runs self-contained from plugin dir
        plugin_cli = plugin_target / "skills" / "zero-workflow" / "scripts" / "zero_workflow.py"
        proc = subprocess.run(
            [sys.executable, str(plugin_cli), "discover", "--host", "antigravity", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        disc = json.loads(proc.stdout)
        self.assertEqual(disc["host"], "antigravity")


if __name__ == "__main__":
    unittest.main()
