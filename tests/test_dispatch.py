"""Tests for cross-agent CLI dispatcher and all 5 hard safety locks."""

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
from zero_workflow.dispatch import WORKER_ENV_FLAG, build_cli_command, dispatch_worker
from zero_workflow.errors import SecurityBoundaryError, ZeroWorkflowError
from zero_workflow.state import init_project


class DispatchSafetyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        self.fake_home = Path(self.tmp.name) / "zw_home"
        self.prev_home = os.environ.get("ZERO_WORKFLOW_HOME")
        os.environ["ZERO_WORKFLOW_HOME"] = str(self.fake_home)
        init_project(self.repo, name="CrossAgentRepo")

        self.fake_bin = Path(self.tmp.name) / "fake_cli.cmd"
        self.fake_bin.write_text("@echo off\n", encoding="utf-8")

    def tearDown(self) -> None:
        os.environ.pop(WORKER_ENV_FLAG, None)
        if self.prev_home is None:
            os.environ.pop("ZERO_WORKFLOW_HOME", None)
        else:
            os.environ["ZERO_WORKFLOW_HOME"] = self.prev_home
        self.tmp.cleanup()

    def test_empty_results_and_native_requests_do_not_claim_delivery(self):
        native = dispatch_worker(self.repo, "codex", "reviewer", "audit")
        self.assertFalse(native["ok"])
        self.assertFalse(native["dispatched"])
        bind_role("codex", "builder", "codex-cli", "model", root=self.repo, binary_path=str(self.fake_bin))
        for output in ("", '{"type":"turn.completed"}', '{"type":"error"}'):
            result = dispatch_worker(self.repo, "codex", "builder", "run", runner=lambda *a, **kw:
                                     subprocess.CompletedProcess([], 0, output))
            self.assertFalse(result["ok"])
        with self.assertRaises(SecurityBoundaryError):
            dispatch_worker(self.repo, "codex", "builder", "run", worktree_path=self.repo, dry_run=True)
        with self.assertRaises(ZeroWorkflowError):
            dispatch_worker(self.repo, "codex", "builder", "test", engine_override="agy-cli", dry_run=True)

    def test_lock1_anti_recursion_blocks_nested_dispatch(self) -> None:
        bind_role("antigravity", "reviewer", "claude-cli", "opus", binary_path=str(self.fake_bin), root=self.repo)
        os.environ[WORKER_ENV_FLAG] = "1"
        with self.assertRaises(SecurityBoundaryError):
            dispatch_worker(self.repo, "antigravity", "reviewer", "Audit auth.py", dry_run=True)

    def test_lock3_enforced_readonly_flags_across_all_three_engines(self) -> None:
        c_cmd = build_cli_command("claude-cli", "claude.cmd", "opus", "read-only", self.repo, 300)
        self.assertIn("--allowedTools", c_cmd)
        self.assertIn("Read,Grep,Glob", c_cmd)
        self.assertIn("--disable-slash-commands", c_cmd)
        self.assertIn("--no-session-persistence", c_cmd)

        x_cmd = build_cli_command("codex-cli", "codex.exe", "model-b", "read-only", self.repo, 300, reasoning_effort="low")
        self.assertIn("read-only", x_cmd)
        self.assertIn("--ephemeral", x_cmd)
        self.assertIn("--skip-git-repo-check", x_cmd)
        self.assertLess(x_cmd.index("-a"), x_cmd.index("exec"))
        self.assertIn('model_reasoning_effort="low"', x_cmd)
        self.assertEqual(x_cmd[-1], "-")

        a_cmd = build_cli_command("agy-cli", "agy.exe", "model-a", "read-only", self.repo, 300, reasoning_effort="high", prompt="Check repo")
        self.assertIn("--sandbox", a_cmd)
        self.assertIn("plan", a_cmd)
        self.assertIn("--effort", a_cmd)
        self.assertIn("high", a_cmd)
        self.assertEqual(a_cmd[-1], "-p=Check repo")

        with self.assertRaises(ZeroWorkflowError):
            build_cli_command("codex-cli", "codex.exe", "model-b", "read-only", self.repo, 300, reasoning_effort='high"\nfoo')

    def test_readonly_role_cannot_escalate_to_write(self) -> None:
        bind_role("antigravity", "reviewer", "claude-cli", "opus", binary_path=str(self.fake_bin), root=self.repo)
        with self.assertRaises(SecurityBoundaryError):
            dispatch_worker(
                self.repo,
                "antigravity",
                "reviewer",
                "Try to write",
                mode_override="workspace-write",
                dry_run=True,
            )

    def test_cross_agent_mock_collaboration_and_stdin_utf8_transport(self) -> None:
        bind_role("antigravity", "builder", "codex-cli", "model-b", binary_path=str(self.fake_bin), root=self.repo)
        bind_role("antigravity", "reviewer", "claude-cli", "opus", binary_path=str(self.fake_bin), root=self.repo)

        captured: list[dict] = []

        def fake_runner(cmd, **kwargs):
            captured.append({"cmd": cmd, "env_flag": kwargs["env"].get(WORKER_ENV_FLAG), "stdin": kwargs["input"], "shell": kwargs["shell"]})
            if "exec" in cmd:
                stdout = json.dumps({"type": "item.completed", "item": {"text": "Implemented src/calc.py and tests PASS"}}) + "\n"
            else:
                stdout = json.dumps({"result": "PASS — No blocking findings"})
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

        build_res = dispatch_worker(
            self.repo,
            "antigravity",
            "builder",
            "实现 src/calc.py 并通过单元测试",
            runner=fake_runner,
        )
        review_res = dispatch_worker(
            self.repo,
            "antigravity",
            "reviewer",
            "审查 src/calc.py 是否符合反 Demo 门禁",
            runner=fake_runner,
        )

        self.assertTrue(build_res["ok"])
        self.assertTrue(review_res["ok"])
        self.assertIn("Implemented src/calc.py", build_res["response"]["text"])
        self.assertIn("PASS", review_res["response"]["text"])
        self.assertEqual(len(captured), 2)
        for call in captured:
            self.assertEqual(call["env_flag"], "1")
            self.assertFalse(call["shell"])
            self.assertIn("ZERO_WORKFLOW_WORKER=1", call["stdin"])

        log_file = self.repo / ".zero-workflow" / "hosts" / "antigravity" / "dispatch-log.jsonl"
        self.assertTrue(log_file.is_file())
        self.assertEqual(len(log_file.read_text(encoding="utf-8").splitlines()), 2)

    def test_lock5_auth_failure_and_timeout_recommend_native_fallback(self) -> None:
        bind_role("antigravity", "reviewer", "claude-cli", "opus", binary_path=str(self.fake_bin), root=self.repo)

        def auth_fail_runner(cmd, **kwargs):
            return subprocess.CompletedProcess(
                cmd,
                1,
                stdout="",
                stderr="API Error: Verification required at https://portal.anthropic.com/verify",
            )

        res = dispatch_worker(self.repo, "antigravity", "reviewer", "Audit", runner=auth_fail_runner)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_kind"], "auth_or_verification_required")
        self.assertEqual(res["fallback_recommended"], "native")

        def timeout_runner(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)

        res_to = dispatch_worker(self.repo, "antigravity", "reviewer", "Audit", timeout=5, runner=timeout_runner)
        self.assertFalse(res_to["ok"])
        self.assertEqual(res_to["error_kind"], "timeout")
        self.assertEqual(res_to["fallback_recommended"], "native")

    def test_effort_override_and_cross_engine_effort_isolation(self) -> None:
        bind_role("antigravity", "builder", "codex-cli", "model-b", reasoning_effort="ultra", binary_path=str(self.fake_bin), root=self.repo)
        # Explicit --effort override works for one-off dispatches
        res_same = dispatch_worker(
            self.repo,
            "antigravity",
            "builder",
            "Quick task",
            effort_override="low",
            dry_run=True,
        )
        self.assertEqual(res_same["reasoning_effort"], "low")
        self.assertIn('model_reasoning_effort="low"', res_same["command"])

        # Switching engine without --effort does not leak the old engine's incompatible effort level
        res_other = dispatch_worker(
            self.repo,
            "antigravity",
            "builder",
            "Quick task",
            engine_override="agy-cli",
            model_override="model-a",
            binary_override=str(self.fake_bin),
            dry_run=True,
        )
        self.assertIsNone(res_other["reasoning_effort"])
        self.assertNotIn("--effort", res_other["command"])


if __name__ == "__main__":
    unittest.main()
