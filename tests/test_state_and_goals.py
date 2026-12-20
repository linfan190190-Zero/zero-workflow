"""Continuity, goal evidence, recovery and legacy compatibility."""

from __future__ import annotations

import os
import sys
from unittest.mock import patch
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from zero_workflow.paths import atomic_write_json, discover_project_root
from zero_workflow.errors import SecurityBoundaryError, ZeroWorkflowError
from zero_workflow.goals import confirm_goals, finalize_check, init_goals, inspect_goal_state, record_drift_check
from zero_workflow.state import (
    checkpoint_workstream,
    continuity_issues,
    ensure_continuity,
    repair_index,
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

    def fill_goals(self, wid=None):
        directory = self.repo if wid is None else self.repo / ".zero-workflow" / "goals" / wid
        (directory / "MISSION.md").write_text(
            "## Core goal\nRelease a build\n## Final deliverables\n- [D1] Tested build\n"
            "## Non-goals\n- [N1] Packaging\n## Project mode\nfinite\n", encoding="utf-8")
        (directory / "PLAN.md").write_text(
            "## Current phase\nP1\n## Phases\n- [P1] Verify\n", encoding="utf-8")
        (directory / "ACCEPTANCE.md").write_text(
            "## Final acceptance criteria\n- [ ] [A1] Tests pass\n", encoding="utf-8")
        (self.repo / "verification.txt").write_text("5/5 cases passed", encoding="utf-8")

    def test_goal_anchor_confirm_quarantine_and_finalize(self) -> None:
        init_project(self.repo, name="GoalRepo")
        init_goals(self.repo)
        self.assertTrue(inspect_goal_state(self.repo)["quarantined"])
        with self.assertRaises(ZeroWorkflowError):
            confirm_goals(self.repo)
        self.fill_goals()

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
            evidence=["verification.txt"],
        )
        self.assertTrue(finalize_check(self.repo)["ready"])

        # Changing mission wording quarantines the anchor immediately
        mission = self.repo / "MISSION.md"
        mission.write_text(mission.read_text(encoding="utf-8") + "\n- [D2] Sneaky scope creep\n", encoding="utf-8")
        self.assertTrue(inspect_goal_state(self.repo)["quarantined"])
        self.assertFalse(finalize_check(self.repo)["ready"])
        with self.assertRaises(ZeroWorkflowError):
            record_drift_check(self.repo, ["D1"], "P1", ["A1"], "Next", "aligned")

    def test_scoped_acceptance_and_new_revision(self):
        init_project(self.repo)
        checkpoint_workstream(self.repo, "other", "Unrelated", "g", "s", "n")
        init_goals(self.repo, "episode")
        self.fill_goals("episode")
        confirm_goals(self.repo, "episode")
        folder = self.repo / ".zero-workflow/goals/episode"
        acc = folder / "ACCEPTANCE.md"
        acc.write_text(acc.read_text().replace("[ ]", "[x]"))
        def audit(phase="P1", item="A1", deliverable="D1", evidence="verification.txt"):
            record_drift_check(self.repo, [deliverable], phase, [item], "next", "aligned",
                               evidence=[evidence], workstream_id="episode")
        with self.assertRaises(ZeroWorkflowError):
            audit("P999")
        with self.assertRaises(ZeroWorkflowError):
            audit(item="A9")
        with self.assertRaises(ZeroWorkflowError):
            audit(deliverable="D9")
        with self.assertRaises(ZeroWorkflowError):
            audit(evidence="absent.txt")
        audit()
        self.assertTrue(finalize_check(self.repo, "episode")["ready"])
        (self.repo / ".zero-workflow/index.json").unlink()
        self.assertFalse(finalize_check(self.repo, "episode")["ready"])
        repair_index(self.repo)
        self.assertTrue(finalize_check(self.repo, "episode")["ready"])
        (self.repo / "verification.txt").write_text("changed")
        self.assertFalse(finalize_check(self.repo, "episode")["ready"])
        audit()
        mission = folder / "MISSION.md"
        mission.write_text(mission.read_text().replace("build", "image"))
        confirm_goals(self.repo, "episode")
        self.assertFalse(finalize_check(self.repo, "episode")["ready"])

    def test_authority_guards_and_nested_git(self):
        (self.repo / "CODEX_STATE.md").write_text("owned")
        self.assertFalse(init_project(self.repo)["status_writable"])
        self.assertFalse((self.repo / "PROJECT_STATUS.md").exists())
        (self.repo / "nested/.git").mkdir(parents=True)
        with patch.object(Path, "cwd", return_value=self.repo / "nested"):
            self.assertEqual(discover_project_root(), (self.repo / "nested").resolve())

    def test_force_preserves_original_status_and_backup(self):
        original = b"Custom header\r\nNotes\r\n"
        status = self.repo / "PROJECT_STATUS.md"
        status.write_bytes(original)
        self.assertFalse(init_project(self.repo)["status_writable"])
        self.assertTrue(init_project(self.repo, force=True)["status_writable"])
        self.assertTrue(status.read_bytes().startswith(original))
        backups = list((self.repo / ".zero-workflow/migration-backups").glob("*.bak"))
        self.assertEqual([p.read_bytes() for p in backups], [original])

    def test_clear_and_rollback_then_recover_missing_index(self):
        cfg = init_project(self.repo, name="Name", status_file="Progress.md", handoff_mode="shared")
        repeated = init_project(self.repo)
        for key in ("status_file", "handoff_mode", "project_name"):
            self.assertEqual(cfg[key], repeated[key])
        def save(**kw):
            return checkpoint_workstream(self.repo, "same", "Test", "g", "s", "n", **kw)
        with patch.dict(os.environ, ZERO_WORKFLOW_WORKER="1"):
            with self.assertRaises(SecurityBoundaryError):
                save()
        save(blockers=["wait"])
        self.assertEqual(save()["workstream"]["blockers"], ["wait"])
        self.assertEqual(save(blockers=[])["workstream"]["blockers"], [])
        old = finish_workstream(self.repo, "same", "one")
        save()
        new = finish_workstream(self.repo, "same", "two")
        self.assertNotEqual(old["archive"], new["archive"])
        self.assertTrue((self.repo / old["archive"]).exists())
        with patch("zero_workflow.state.render_status_markdown", side_effect=OSError("test")):
            with self.assertRaises(OSError):
                save()
        self.assertFalse(resume_project(self.repo)["active"])
        self.assertFalse(continuity_issues(self.repo))
        save()
        idx = self.repo / ".zero-workflow/index.json"
        idx.unlink()
        self.assertTrue(continuity_issues(self.repo))
        self.assertEqual(repair_index(self.repo, True)["active"], 1)
        self.assertFalse(idx.exists())
        self.assertEqual(repair_index(self.repo)["recent"], 2)
        self.assertFalse(continuity_issues(self.repo))

    def test_goals_without_project_memory(self):
        cfg = {"schema_version": 3, "project_name": "goals", "modules": {"goals": {"enabled": True}}}
        atomic_write_json(self.repo / ".zero-workflow/config.json", cfg)
        with self.assertRaises(ZeroWorkflowError):
            ensure_continuity(self.repo, cfg)
        init_goals(self.repo)
        self.fill_goals()
        confirm_goals(self.repo)
        self.assertFalse((self.repo / ".zero-workflow/index.json").exists())
        self.assertFalse((self.repo / "PROJECT_STATUS.md").exists())

    def test_project_mode_aliases_and_template_comment(self) -> None:
        init_project(self.repo, name="StudioRepo")
        init_goals(self.repo)
        self.fill_goals()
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
