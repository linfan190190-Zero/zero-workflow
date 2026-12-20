"""Use throwaway profile directories. Neither login nor external IP lookups are performed."""
import json
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from zero_workflow.accounts import box_summary
from zero_workflow.accounts import archives as profile_archives
from zero_workflow.accounts.core.network import NetworkGuard
from zero_workflow.accounts.core.store import AppStore
from zero_workflow.accounts.profiles import profile_action
from zero_workflow.client_runtime import cli_environment
from zero_workflow.errors import ZeroWorkflowError


class ProfileTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.data_dir = self.root / "data"
        env = patch.dict(os.environ, ZERO_BOX_DATA_DIR=str(self.data_dir))
        env.start()
        self.addCleanup(env.stop)
        self.auth = dict(state="in", email="work@example.org")

    def send(self, op, ref="current", **fields):
        req = dict(client=0, action="profile-" + op, ref=ref, confirm=True, revision=box_summary()["revision"])
        return profile_action({**req, **fields}, verify=lambda *_: self.auth, login=lambda *_: self.fail("implicit login"))

    def _slot_dir(self, pid, ref):
        state = json.loads((self.data_dir / "state.json").read_text(encoding="utf-8"))
        for row in state["platforms"][pid]["accounts"]:
            from zero_workflow.accounts.inventory import reference
            if reference(row["id"]) == ref:
                return self.data_dir / "profiles" / pid / row["id"]
        self.fail("slot not found")

    def test_verified_switch_preserves_original_and_project_data(self):
        original = cli_environment("codex")
        ref = self.send("add", name="work", proxy="http://localhost:8888")["ref"]
        default = box_summary()["clients"][0]["accounts"][0]["ref"]
        self.auth["state"] = "out"
        with self.assertRaises(ZeroWorkflowError):
            self.send("activate", ref)
        self.assertEqual(original, cli_environment("codex"))
        self.auth["state"] = "in"
        self.send("activate", ref)
        env = cli_environment("codex")
        self.assertTrue(Path(env["CODEX_HOME"]).is_relative_to(self.root))
        self.assertEqual(env["HTTPS_PROXY"], "http://localhost:8888")
        self.assertEqual(cli_environment("claude"), original)
        self.assertEqual(box_summary()["clients"][0]["accounts"][1]["email"], "work@example.org")
        self.auth["email"] = "original@example.org"
        self.send("activate", default)
        self.assertEqual(cli_environment("codex"), original)
        with self.assertRaises(ZeroWorkflowError):
            self.send("activate", ref)
        self.send("edit", ref, name="new", notes="个人")
        self.send("delete", ref)
        self.assertEqual(len(box_summary()["clients"][0]["accounts"]), 1)

    def test_no_email_requires_confirmation_and_stale_edits_fail(self):
        ref = self.send("add", client=2)["ref"]
        self.auth["email"] = ""
        self.assertTrue(self.send("activate", ref, client=2)["needs_confirmation"])
        rev = box_summary()["revision"]
        self.send("activate", ref, client=2, acknowledge=True)
        with self.assertRaises(ZeroWorkflowError):
            self.send("network", ref, client=2, revision=rev, proxy="")
        with self.assertRaises(ZeroWorkflowError):
            self.send("delete", ref, client=2)

    @patch.object(NetworkGuard, "check_exit_ip")
    def test_explicit_probe_and_validation(self, probe):
        proxy = "socks5://127.0.0.1:1080"
        probe.return_value = dict(ok=True, ip="192.0.2.20", country="JP", endpoint_host="example.test")
        with self.assertRaises(ZeroWorkflowError):
            self.send("check", proxy="http://a:password@127.0.0.1:8080")
        self.send("network", proxy=proxy)
        probe.assert_not_called()
        result = self.send("check")
        self.assertEqual(probe.call_args.args[0], proxy)
        self.assertEqual(result["last_verified_ip"], "192.0.2.20")
        self.assertEqual(box_summary()["clients"][0]["accounts"][0]["ip"], "192.0.2.20")
        self.send("network", proxy="")
        self.assertNotEqual(cli_environment("codex").get("HTTPS_PROXY"), proxy)

    def test_verify_target_only_without_silent_activation_and_identity_guards(self):
        ref = self.send("add", name="pending-work")["ref"]
        default_ref = box_summary()["clients"][0]["accounts"][0]["ref"]

        for state in ("out", "expired", "missing", "error"):
            self.auth = dict(state=state, email="")
            res = self.send("verify", ref)
            self.assertFalse(res["verified"])
            self.assertEqual(res["state"], state)
            self.assertTrue(box_summary()["clients"][0]["accounts"][0]["active"])

        # Logged in without email must NOT mark verified (avoid false success)
        self.auth = dict(state="in", email="")
        res = self.send("verify", ref)
        self.assertFalse(res["verified"])
        self.assertTrue(res["needs_identity"])
        row = box_summary()["clients"][0]["accounts"][1]
        self.assertFalse(row["verified"])
        self.assertFalse(row["active"])

        # Logged in with verified email records identity WITHOUT silently switching active account
        self.auth = dict(state="in", email="pending@example.org")
        res = self.send("verify", ref)
        self.assertTrue(res["verified"])
        self.assertEqual(res["email"], "pending@example.org")
        summary = box_summary()["clients"][0]["accounts"]
        self.assertTrue(summary[0]["active"])
        self.assertEqual(summary[0]["ref"], default_ref)
        self.assertFalse(summary[1]["active"])
        self.assertTrue(summary[1]["verified"])
        self.assertEqual(summary[1]["email"], "pending@example.org")

        # Duplicate email on another profile is rejected
        ref2 = self.send("add", name="dup-work")["ref"]
        dup = self.send("verify", ref2)
        self.assertFalse(dup["verified"])
        self.assertEqual(dup["state"], "duplicate")

        # Missing email on a previously bound account blocks activation
        self.auth = dict(state="in", email="")
        with self.assertRaises(ZeroWorkflowError):
            self.send("activate", ref, acknowledge=True)

    def test_legacy_records_unmasked_and_not_conflated(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        legacy_entry = dict(id="legacy-001", name="legacy@example.org", status="active",
                            proxy_url="http://127.0.0.1:9999", notes="legacy-secret")
        (self.data_dir / "state.json").write_text(
            json.dumps(dict(schema_version=2, platforms=dict(codex=dict(
                initialized=True, active_account_id="legacy-001", accounts=[legacy_entry]
            )))), encoding="utf-8",
        )
        summary = box_summary()["clients"][0]["accounts"]
        self.assertEqual(summary[0]["name"], "legacy@example.org")
        self.assertTrue(summary[0]["legacy"])
        self.assertFalse(summary[0]["switchable"])
        self.assertNotIn("legacy-secret", json.dumps(summary))

        legacy_ref = summary[0]["ref"]
        for op in ("activate", "verify", "archive", "reset", "delete"):
            with self.assertRaises(ZeroWorkflowError):
                self.send(op, legacy_ref)

        # Adding a real profile creates real default + private without mutating legacy row
        new_ref = self.send("add", name="real-work")["ref"]
        rows = box_summary()["clients"][0]["accounts"]
        self.assertEqual(len([r for r in rows if r["legacy"]]), 1)
        self.assertEqual(len([r for r in rows if not r["legacy"]]), 2)
        self.assertTrue(any(r["ref"] == new_ref and r["mode"] == "private" for r in rows))

    def test_benign_archive_restore_isolation_and_legacy_compatibility(self):
        ref1 = self.send("add", name="work1")["ref"]
        ref2 = self.send("add", name="work2")["ref"]
        cli1 = self._slot_dir("codex", ref1) / "cli"
        cli2 = self._slot_dir("codex", ref2) / "cli"

        # Seed work1 with benign config, non-eligible instructions, and sensitive auth/history
        (cli1 / "config.toml").write_text('model = "gpt-5"\n', encoding="utf-8")
        (cli1 / "instructions.md").write_text('OPENAI_API_KEY = "sk-123456789012345678901234"\n', encoding="utf-8")
        (cli1 / "auth.json").write_text('{"token":"work1-secret"}', encoding="utf-8")
        (cli1 / "history.jsonl").write_text('{"prompt":"private chat"}\n', encoding="utf-8")

        archived = self.send("archive", ref1)
        self.assertEqual(archived["file_count"], 1)

        listed = profile_action(dict(client=0, action="profile-archives"), verify=lambda *_: self.auth, login=lambda *_: None)["items"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["files"], ["config.toml"])
        self.assertNotIn("instructions.md", listed[0]["files"])
        self.assertTrue(listed[0]["restorable"])
        self.assertFalse(listed[0]["legacy"])

        # Verify archive payload contains zero secrets/auth/history and excludes instructions.md
        archive_dir = self.data_dir / "archives" / "codex" / archived["archive_id"]
        self.assertFalse((archive_dir / "payload" / "instructions.md").exists())
        self.assertEqual(sorted(p.name for p in (archive_dir / "payload").iterdir()), ["config.toml"])

        # Seed work2 with its own isolated login token + different config
        (cli2 / "config.toml").write_text('model = "old-model"\n', encoding="utf-8")
        (cli2 / "auth.json").write_text('{"token":"work2-own-token"}', encoding="utf-8")

        restored = self.send("archive-restore", ref2, archive_ref=archived["ref"])
        self.assertEqual(restored["restored_files"], ["config.toml"])
        self.assertTrue(restored["pre_backup_ref"])
        self.assertEqual((cli2 / "config.toml").read_text(encoding="utf-8"), 'model = "gpt-5"\n')
        # Existing isolated login preserved, never overwritten or copied
        self.assertEqual((cli2 / "auth.json").read_text(encoding="utf-8"), '{"token":"work2-own-token"}')

        # Activate work2 -> current profile is protected from restore, reset, and delete
        self.auth = dict(state="in", email="work2@example.org")
        self.send("activate", ref2)
        for op, extra in (("archive-restore", {"archive_ref": archived["ref"]}), ("reset", {}), ("delete", {})):
            with self.assertRaises(ZeroWorkflowError):
                self.send(op, ref2, **extra)

        # Tampered archive payload fails verification without touching standby work1
        (archive_dir / "payload" / "config.toml").write_text("tampered\n", encoding="utf-8")
        with self.assertRaises(ZeroWorkflowError):
            self.send("archive-restore", ref1, archive_ref=archived["ref"])

        # Legacy live_snapshot archive is read-only: listed as non-restorable, blocked from restore and delete
        legacy_dir = self.data_dir / "archives" / "codex" / "20250101_000000_manual_old"
        (legacy_dir / "payload").mkdir(parents=True)
        manifest_path = legacy_dir / "manifest.json"
        manifest_text = json.dumps({
            "archive_id": legacy_dir.name, "platform": "codex", "archive_kind": "live_snapshot",
            "account_name": "old@example.org", "created_at": "2025-01-01T00:00:00+00:00",
            "file_count": 1, "failed_count": 0, "total_bytes": 12, "files": [],
        })
        manifest_path.write_text(manifest_text, encoding="utf-8")
        items = profile_action(dict(client=0, action="profile-archives"), verify=lambda *_: self.auth, login=lambda *_: None)["items"]
        legacy_item = next(i for i in items if i["archive_id"] == legacy_dir.name)
        self.assertTrue(legacy_item["legacy"])
        self.assertFalse(legacy_item["restorable"])
        self.assertEqual(legacy_item["name"], "old@example.org")
        with self.assertRaises(ZeroWorkflowError):
            self.send("archive-restore", ref1, archive_ref=legacy_item["ref"])
        with self.assertRaises(ZeroWorkflowError):
            self.send("archive-delete", archive_ref=legacy_item["ref"])
        self.assertTrue(legacy_dir.is_dir())
        self.assertTrue((legacy_dir / "payload").is_dir())
        self.assertEqual(manifest_path.read_text(encoding="utf-8"), manifest_text)

    def test_reset_and_delete_pre_backup_cleanup_and_rollback(self):
        ref = self.send("add", name="standby-one")["ref"]
        slot = self._slot_dir("codex", ref)
        cli = slot / "cli"
        (cli / "config.toml").write_text('model = "gpt-5"\n', encoding="utf-8")
        (cli / "auth.json").write_text('{"token":"session-secret"}', encoding="utf-8")

        # Verify rollback when state commit fails during reset
        with patch.object(AppStore, "_write_atomic", side_effect=OSError("disk full")):
            with self.assertRaises(ZeroWorkflowError):
                self.send("reset", ref)
        self.assertTrue((cli / "auth.json").is_file())
        self.assertEqual((cli / "config.toml").read_text(encoding="utf-8"), 'model = "gpt-5"\n')

        # Normal reset creates pre-backup, empties cli dir, and resets pending state
        self.auth = dict(state="in", email="standby@example.org")
        self.send("verify", ref)
        res = self.send("reset", ref)
        self.assertTrue(res["pre_backup_ref"])
        self.assertTrue(cli.is_dir())
        self.assertEqual(list(cli.iterdir()), [])
        row = next(r for r in box_summary()["clients"][0]["accounts"] if r["ref"] == ref)
        self.assertEqual(row["email"], "")
        self.assertFalse(row["verified"])

        # Seed benign config again and verify rollback when state commit fails during delete
        (cli / "config.toml").write_text('model = "gpt-5"\n', encoding="utf-8")
        with patch.object(AppStore, "_write_atomic", side_effect=OSError("disk full")):
            with self.assertRaises(ZeroWorkflowError):
                self.send("delete", ref)
        self.assertTrue((cli / "config.toml").is_file())

        # Normal delete creates pre-backup and safely removes private profile directory
        deleted = self.send("delete", ref)
        self.assertTrue(deleted["pre_backup_ref"])
        self.assertFalse(slot.exists())

        # Default and Antigravity manual profiles cannot be archived or reset
        default_ref = box_summary()["clients"][0]["accounts"][0]["ref"]
        with self.assertRaises(ZeroWorkflowError):
            self.send("archive", default_ref)
        with self.assertRaises(ZeroWorkflowError):
            self.send("reset", default_ref)
        agy_ref = self.send("add", client=2, name="agy-manual")["ref"]
        with self.assertRaises(ZeroWorkflowError):
            self.send("archive", agy_ref, client=2)
        with self.assertRaises(ZeroWorkflowError):
            self.send("reset", agy_ref, client=2)

    def test_symlink_and_stale_revision_protection(self):
        ref = self.send("add", name="guarded")["ref"]
        cli = self._slot_dir("codex", ref) / "cli"
        (cli / "config.toml").write_text('model = "gpt-5"\n', encoding="utf-8")

        stale_rev = box_summary()["revision"]
        self.send("edit", ref, name="guarded-renamed")
        for op in ("archive", "reset", "delete"):
            with self.assertRaises(ZeroWorkflowError):
                self.send(op, ref, revision=stale_rev)

        # Reparse/symlink detection blocks archive, reset, and delete without touching outside files
        with patch.object(profile_archives, "_is_link_or_junction", side_effect=lambda p: Path(p).name == "config.toml"):
            for op in ("archive", "reset", "delete"):
                with self.assertRaises(ZeroWorkflowError):
                    self.send(op, ref)
        self.assertTrue((cli / "config.toml").is_file())

    def test_reset_rejects_unsafe_codex_config_and_preserves_original(self):
        ref = self.send("add", name="unsafe-codex")["ref"]
        cli = self._slot_dir("codex", ref) / "cli"
        unsafe_config = 'model = "gpt-5"\npassword = "supersecretpassword12345"\n'
        (cli / "config.toml").write_text(unsafe_config, encoding="utf-8")
        (cli / "auth.json").write_text('{"token":"keep-me"}', encoding="utf-8")

        self.auth = dict(state="in", email="unsafe@example.org")
        self.send("verify", ref)

        with self.assertRaises(ZeroWorkflowError):
            self.send("reset", ref)

        self.assertTrue((cli / "config.toml").is_file())
        self.assertEqual((cli / "config.toml").read_text(encoding="utf-8"), unsafe_config)
        self.assertEqual((cli / "auth.json").read_text(encoding="utf-8"), '{"token":"keep-me"}')
        row = next(r for r in box_summary()["clients"][0]["accounts"] if r["ref"] == ref)
        self.assertTrue(row["verified"])
        self.assertEqual(row["email"], "unsafe@example.org")
        archives = profile_action(dict(client=0, action="profile-archives"), verify=lambda *_: self.auth, login=lambda *_: None)["items"]
        self.assertEqual(archives, [])
