"""Tests for blank model slots, two-dimensional discovery, and per-host isolated bindings."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from zero_workflow.bindings import (
    bind_role,
    unbind_role,
    list_unbound_required_roles,
    load_bindings,
    project_binding_path,
)
from zero_workflow.discovery import discover_environment
from zero_workflow.errors import SecurityBoundaryError, ZeroWorkflowError
from zero_workflow.state import init_project


class BindingsAndDiscoveryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        self.fake_home = Path(self.tmp.name) / "zw_home"
        self.prev_env = os.environ.get("ZERO_WORKFLOW_HOME")
        os.environ["ZERO_WORKFLOW_HOME"] = str(self.fake_home)
        init_project(self.root, name="SharedProduct")

    def tearDown(self) -> None:
        if self.prev_env is None:
            os.environ.pop("ZERO_WORKFLOW_HOME", None)
        else:
            os.environ["ZERO_WORKFLOW_HOME"] = self.prev_env
        self.tmp.cleanup()

    def test_slots_start_completely_blank(self) -> None:
        b = load_bindings("antigravity", root=self.root)
        self.assertFalse(list_unbound_required_roles(b))
        for slot in b["slots"].values():
            self.assertIsNone(slot["engine"])
            self.assertIsNone(slot["model"])

    def test_per_host_isolation_on_same_shared_repo(self) -> None:
        bind_role("antigravity", "brain", "native", "model-a", root=self.root)
        bind_role("antigravity", "builder", "codex-cli", "model-b", root=self.root)
        bind_role("codex", "brain", "native", "model-c", root=self.root)
        bind_role("claude-code", "brain", "native", "opus", root=self.root)

        agy = load_bindings("antigravity", root=self.root)
        cdx = load_bindings("codex", root=self.root)
        cld = load_bindings("claude-code", root=self.root)

        self.assertEqual(agy["slots"]["brain"]["model"], "model-a")
        self.assertEqual(agy["slots"]["builder"]["engine"], "codex-cli")
        self.assertEqual(cdx["slots"]["brain"]["model"], "model-c")
        self.assertIsNone(cdx["slots"]["builder"]["engine"])
        self.assertEqual(cld["slots"]["brain"]["model"], "opus")

        self.assertTrue(project_binding_path(self.root, "antigravity").is_file())
        self.assertTrue(project_binding_path(self.root, "codex").is_file())
        self.assertTrue(project_binding_path(self.root, "claude-code").is_file())

    def test_bind_rejects_readonly_escalation_and_invalid_effort(self) -> None:
        for role in ("researcher", "reviewer"):
            with self.assertRaises(SecurityBoundaryError):
                bind_role("antigravity", role, "native", "inherit", mode="workspace-write", root=self.root)
        with self.assertRaises(ZeroWorkflowError):
            bind_role("antigravity", "builder", "codex-cli", "model-b", reasoning_effort='high" bad', root=self.root)

    def test_rebind_scope_preservation_and_reset(self):
        bind_role("codex", "builder", "native", "global", scope="global")
        bind_role("codex", "builder", "codex-cli", "local", binary_path="my-binary", reasoning_effort="high", root=self.root)
        bind_role("codex", "reviewer", "native", "inherit", root=self.root, scope="both")
        self.assertEqual(load_bindings("codex")["slots"]["builder"]["model"], "global")
        slot = bind_role("codex", "builder", "agy-cli", "new", root=self.root)["slot"]
        self.assertFalse(slot.get("reasoning_effort"))
        self.assertFalse(slot.get("binary_path"))
        unbind_role("codex", "builder", root=self.root)
        self.assertFalse(load_bindings("codex", self.root)["slots"]["builder"]["model"])
        with self.assertRaises(ZeroWorkflowError):
            bind_role("codex", "builder", "native", "inherit", root=self.root.parent)

    @patch("zero_workflow.discovery._safe_read_text", return_value=(None, False))
    @patch("zero_workflow.discovery._find_binary", return_value=None)
    def test_discovery_returns_honest_structure_for_all_hosts(self, *_):
        for host in ("antigravity", "claude-code", "codex"):
            report = discover_environment(host)
            self.assertEqual(report["host"], host)
            self.assertFalse(report["engines"]["native"]["models"])
            self.assertEqual(report["recommended_matrix"]["builder"]["model"], "inherit")
            self.assertTrue(report["engines"]["native"]["available"])
            for role in ("brain", "researcher", "builder", "reviewer"):
                self.assertIn(role, report["recommended_matrix"])


if __name__ == "__main__":
    unittest.main()
