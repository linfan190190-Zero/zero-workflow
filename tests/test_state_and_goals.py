"""Tests for Schema 2 continuity state, Goal Anchor locking, and read-only legacy adapters."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from zero_workflow.errors import SecurityBoundaryError, ZeroWorkflowError
from zero_workflow.goals import confirm_goals, finalize_check, init_goals, inspect_goal_state, record_drift_check
from zero_workflow.state import (
    checkpoint_workstream,
    finish_workstream,
    init_project,
    inspect_capabilities,
    resume_project,
)


class StateAndGoalsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_uninitialized_capabilities_is_clean_and_readonly(self) -> None:
        caps = inspect_capabilities(self.repo)
        self.assertFalse(caps["initialized"])
        self.assertEqual(caps["active_ids"], [])
        self.assertFalse(caps["status_writable"])

    def test_full_continuity_lifecycle_and_archive(self) -> None:
        cfg = init_project(self.repo, name="DemoProduct")
        self.assertTrue(cfg["status_writable"])
        self.assertTrue((self.repo / "ARCHITECTURE.md").is_file())
        self.assertTrue((self.repo / "PROJECT_STATUS.md").is_file())

        # Preserve human notes outside managed block
        status_file = self.repo / "PROJECT_STATUS.md"
        status_file.write_text(status_file.read_text(encoding="utf-8") + "\nCustom note must survive.\n", encoding="utf-8")

        cp = checkpoint_workstream(
            self.repo,
            workstream_id="auth-module",
            title="Implement auth module",
            goal="Deliver token auth",
            summary="Scaffolded core token service",
            next_action="Run reviewer audit",
            write_handoff=True,
        )
        self.assertEqual(cp["workstream"]["id"], "auth-module")
        self.assertIsNotNone(cp["handoff"])
        self.assertIn("Custom note must survive.", status_file.read_text(encoding="utf-8"))

        # Neutral inventory vs focused resume
        inv = resume_project(self.repo)
        self.assertEqual(inv["mode"], "inventory")
        self.assertEqual(len(inv["active"]), 1)

        focused = resume_project(self.repo, "auth-module")
        self.assertEqual(focused["mode"], "focused")
        self.assertEqual(focused["workstream"]["goal"], "Deliver token auth")

        # Finish moves workstream out of active into archive
        outcome = finish_workstream(self.repo, "auth-module", "Passed reviewer and unit tests")
        self.assertEqual(outcome["state"], "completed")
        self.assertTrue((self.repo / outcome["archive"]).is_file())
        self.assertEqual(resume_project(self.repo)["active"], [])

    def test_readonly_coexistence_with_manage_development_workflow(self) -> None:
        (self.repo / ".codex").mkdir(parents=True)
        (self.repo / ".codex" / "development-workflow.json").write_text('{"units": []}\n', encoding="utf-8")
        (self.repo / "PROJECT_STATUS.md").write_text("# Legacy Managed Status\n", encoding="utf-8")

        cfg = init_project(self.repo, name="LegacyRepo")
        self.assertEqual(cfg["status_adapter"], "manage-development-workflow")
        self.assertFalse(cfg["status_writable"])
        self.assertEqual((self.repo / "PROJECT_STATUS.md").read_text(encoding="utf-8"), "# Legacy Managed Status\n")

        with self.assertRaises(SecurityBoundaryError):
            checkpoint_workstream(
                self.repo,
                workstream_id="w1",
                title="t",
                goal="g",
                summary="s",
                next_action="n",
            )

    def test_goal_anchor_confirm_quarantine_and_finalize(self) -> None:
        init_project(self.repo, name="GoalRepo")
        init_goals(self.repo)
        self.assertTrue(inspect_goal_state(self.repo)["quarantined"])

        confirm_goals(self.repo)
        anchor = inspect_goal_state(self.repo)
        self.assertFalse(anchor["quarantined"])

        # Checking an acceptance box keeps confirmation valid
        acc_path = self.repo / "ACCEPTANCE.md"
        acc_text = acc_path.read_text(encoding="utf-8").replace("- [ ] [A1]", "- [x] [A1]")
        acc_path.write_text(acc_text, encoding="utf-8")
        self.assertFalse(inspect_goal_state(self.repo)["quarantined"])

        # Finalize fails until aligned drift-check is recorded
        self.assertFalse(finalize_check(self.repo)["ready"])
        record_drift_check(
            self.repo,
            deliverables=["D1"],
            phase="P1",
            acceptance=["A1"],
            priority_next="Release v1",
            verdict="aligned",
        )
        self.assertTrue(finalize_check(self.repo)["ready"])

        # Changing mission wording quarantines the anchor immediately
        mission = self.repo / "MISSION.md"
        mission.write_text(mission.read_text(encoding="utf-8") + "\n- [D2] Sneaky scope creep\n", encoding="utf-8")
        self.assertTrue(inspect_goal_state(self.repo)["quarantined"])
        self.assertFalse(finalize_check(self.repo)["ready"])
        with self.assertRaises(ZeroWorkflowError):
            record_drift_check(self.repo, ["D1"], "P1", ["A1"], "Next", "aligned")

    def test_project_mode_aliases_and_template_comment(self) -> None:
        init_project(self.repo, name="StudioRepo")
        init_goals(self.repo)
        confirm_goals(self.repo)
        self.assertEqual(inspect_goal_state(self.repo)["mode"], "finite")

        mission = self.repo / "MISSION.md"
        for alias in ("ongoing", "continuous", "multi-work", "studio"):
            text = mission.read_text(encoding="utf-8")
            lines = text.splitlines()
            lines[-1] = alias
            mission.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.assertTrue(inspect_goal_state(self.repo)["quarantined"])
            confirm_goals(self.repo)
            state = inspect_goal_state(self.repo)
            self.assertFalse(state["quarantined"])
            self.assertEqual(state["mode"], "ongoing", f"alias={alias}")


if __name__ == "__main__":
    unittest.main()
