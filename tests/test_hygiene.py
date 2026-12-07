"""Tests for repository hygiene, ARCHITECTURE shelf alignment, and _scratch boundary."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from zero_workflow.hygiene import check_hygiene
from zero_workflow.state import init_project


class HygieneTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        init_project(self.repo, name="CleanRepo")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_clean_initialized_repo_passes_hygiene(self) -> None:
        (self.repo / "src").mkdir()
        (self.repo / "tests").mkdir()
        (self.repo / "_scratch").mkdir()
        report = check_hygiene(self.repo)
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["counts"]["error"], 0)

    def test_unregistered_top_dir_and_stray_file_fail_hygiene(self) -> None:
        (self.repo / "random_dump").mkdir()
        (self.repo / "debug_output.log").write_text("oops\n", encoding="utf-8")
        report = check_hygiene(self.repo)
        self.assertFalse(report["passed"])
        codes = {item["code"] for item in report["issues"]}
        self.assertIn("unregistered_top_dirs", codes)
        self.assertIn("stray_root_files", codes)

    def test_formal_code_importing_scratch_fails_hygiene(self) -> None:
        src = self.repo / "src"
        src.mkdir()
        (src / "bad.py").write_text("from _scratch.spike import hack\n", encoding="utf-8")
        report = check_hygiene(self.repo)
        self.assertFalse(report["passed"])
        codes = {item["code"] for item in report["issues"]}
        self.assertIn("scratch_import_leak", codes)

    def test_zero_workflow_source_repo_passes_own_hygiene(self) -> None:
        report = check_hygiene(ROOT)
        self.assertTrue(report["passed"], report)

    def test_init_gitignore_includes_python_cache_and_keeps_legacy_compat(self) -> None:
        gi_lines = (self.repo / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("__pycache__/", gi_lines)
        self.assertIn("*.py[cod]", gi_lines)
        self.assertEqual(check_hygiene(self.repo)["counts"]["warn"], 0)

        # Legacy repos initialized before v1.2.1 must still pass with 0 warnings
        (self.repo / ".gitignore").write_text(
            "_scratch/\n.zero-workflow/hosts/\n.zero-workflow/handoffs/private/\n",
            encoding="utf-8",
        )
        legacy_report = check_hygiene(self.repo)
        self.assertTrue(legacy_report["passed"], legacy_report)
        self.assertEqual(legacy_report["counts"]["warn"], 0, legacy_report)


if __name__ == "__main__":
    unittest.main()
