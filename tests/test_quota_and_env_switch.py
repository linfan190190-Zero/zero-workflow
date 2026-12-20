"""Regression tests for real-time quota parsing, whole-environment switching,
silent shared-asset preservation, legacy adoption, and Home page rename."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from zero_workflow.accounts import box_summary, inventory, profiles
from zero_workflow.accounts.core.os_adapter import CredentialInspector, ProcessGuard
from zero_workflow.accounts.core.paths import EnvironmentPaths
from zero_workflow.accounts.quota import (
    clear_quota_cache,
    fetch_claude_quota,
    parse_agy_usage,
    parse_claude_usage,
    parse_codex_rate_limits,
)
from zero_workflow.errors import ZeroWorkflowError


class QuotaParsingTest(unittest.TestCase):
    def setUp(self):
        clear_quota_cache()

    def test_parse_codex_rate_limits(self):
        sample = {
            "rateLimits": {
                "planType": "plus",
                "primary": {"usedPercent": 98, "windowDurationMins": 300, "resetsAt": 1797779838},
                "secondary": {"usedPercent": 47, "windowDurationMins": 10080, "resetsAt": 1798322419},
            }
        }
        q = parse_codex_rate_limits(sample)
        self.assertTrue(q["available"])
        self.assertEqual(q["plan"], "Plus")
        self.assertEqual(len(q["windows"]), 2)
        self.assertEqual(q["windows"][0]["window"], "5h")
        self.assertEqual(q["windows"][0]["used_pct"], 98)
        self.assertEqual(q["windows"][0]["remaining_pct"], 2)
        self.assertTrue(q["windows"][0]["resets_at"].endswith("+00:00"))
        self.assertEqual(q["windows"][1]["window"], "7d")
        self.assertEqual(q["windows"][1]["used_pct"], 47)

    def test_parse_agy_usage(self):
        sample = {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.89, "reset_time": "2026-12-27T03:11:49Z"},
                                {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.90, "reset_time": "2026-12-20T17:24:39Z"},
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 1.0},
                            ],
                        },
                    ]
                },
            },
        }
        q = parse_agy_usage(sample)
        self.assertTrue(q["available"])
        self.assertEqual(q["source"], "agy_cli")
        self.assertEqual(len(q["windows"]), 3)
        self.assertEqual(q["windows"][0]["group"], "Gemini")
        self.assertEqual(q["windows"][0]["window"], "5h")
        self.assertEqual(q["windows"][0]["remaining_pct"], 90)
        self.assertEqual(q["windows"][0]["used_pct"], 10)

    def test_parse_claude_usage_and_cooldown_cache(self):
        sample = {
            "five_hour": {"utilization": 33.4, "resets_at": "2026-12-20T18:00:00Z"},
            "seven_day": {"utilization": 62.0, "resets_at": "2026-12-27T00:00:00Z"},
        }
        q = parse_claude_usage(sample, plan="default_claude_max_5x")
        self.assertTrue(q["available"])
        self.assertEqual(q["plan"], "Max 5x")
        self.assertEqual([w["used_pct"] for w in q["windows"]], [33, 62])

        with tempfile.TemporaryDirectory() as tmp:
            cred = Path(tmp) / ".credentials.json"
            cred.write_text(json.dumps({"claudeAiOauth": {"accessToken": "tok-secret-never-leak", "subscriptionType": "pro"}}), encoding="utf-8")
            with patch("zero_workflow.accounts.quota._https_get_json", return_value=(200, sample)) as req:
                first = fetch_claude_quota(cred, cache_key="acct1", force=True)
                second = fetch_claude_quota(cred, cache_key="acct1", force=False)
                self.assertEqual(req.call_count, 1)
                self.assertTrue(first["available"])
                self.assertTrue(second["cached"])
                self.assertNotIn("tok-secret", json.dumps(first))


class LiveEnvironmentSwitchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        user = base / "home"
        self.env = EnvironmentPaths(base / "app", base / "data", user, user / "Roaming", user / "Local", "win32")
        self.codex = user / ".codex"
        self.codex.mkdir(parents=True)
        (self.codex / "skills").mkdir()
        (self.codex / "skills" / "my-skill.md").write_text("# skill", encoding="utf-8")
        (self.codex / "AGENTS.md").write_text("# rules", encoding="utf-8")
        (self.codex / "config.toml").write_text('model = "gpt-5"\n[mcp_servers.demo]\ncommand = "echo"\n', encoding="utf-8")
        (self.codex / "auth.json").write_text(json.dumps({"email": "a@example.org", "tokens": {"account_id": "acctA"}}), encoding="utf-8")

        for ctx in (
            patch.object(inventory, "environment", return_value=self.env),
            patch.object(profiles, "environment", return_value=self.env),
            patch.object(ProcessGuard, "list_matching_processes", return_value=[]),
            patch.object(CredentialInspector, "list_matching_targets", return_value=[]),
        ):
            ctx.start()
            self.addCleanup(ctx.stop)

    def _call(self, action, **kw):
        req = dict(
            action="profile-" + action,
            client=0,
            confirm=True,
            revision=box_summary()["revision"],
            **kw,
        )
        return profiles.profile_action(
            req,
            login=lambda *_: {"message": "ok"},
            verify=lambda *_: {"state": "in", "email": "a@example.org"},
            quota_fn=lambda idx, row, root, *, active, force: parse_codex_rate_limits(
                {"rateLimits": {"planType": "plus", "primary": {"usedPercent": 40, "windowDurationMins": 300}}}
            ),
        )

    def test_add_switch_preserves_shared_assets_and_isolates_identities(self):
        # 1. Create account 2 and enter a fresh blank slot while saving account 1
        res = self._call("add", name="备用号 2", env_mode="live", switch_now=True)
        self.assertTrue(res["switched"])
        self.assertTrue(res["is_fresh_blank_slot"])
        # Old auth.json cleared, but skills, AGENTS.md, and config.toml preserved!
        self.assertFalse((self.codex / "auth.json").exists())
        self.assertTrue((self.codex / "skills" / "my-skill.md").is_file())
        self.assertTrue((self.codex / "AGENTS.md").is_file())
        self.assertTrue((self.codex / "config.toml").is_file())

        # Simulate logging into account 2
        (self.codex / "auth.json").write_text(json.dumps({"email": "b@example.org", "tokens": {"account_id": "acctB"}}), encoding="utf-8")

        # 2. Switch back to account 1
        accounts = box_summary()["clients"][0]["accounts"]
        self.assertEqual(len(accounts), 2)
        acct1_ref = accounts[0]["ref"]
        acct2_ref = accounts[1]["ref"]
        back = self._call("switch", ref=acct1_ref)
        self.assertTrue(back["switched"])
        self.assertFalse(back["is_fresh_blank_slot"])
        self.assertEqual(json.loads((self.codex / "auth.json").read_text(encoding="utf-8"))["email"], "a@example.org")
        self.assertTrue((self.codex / "skills" / "my-skill.md").is_file())

        # 3. Switch forward to account 2 again
        fwd = self._call("switch", ref=acct2_ref)
        self.assertTrue(fwd["switched"])
        self.assertEqual(json.loads((self.codex / "auth.json").read_text(encoding="utf-8"))["email"], "b@example.org")

        # 4. Refresh quota for all accounts and persist safely
        qres = self._call("quota", scope="all", force=True)
        self.assertEqual(qres["updated"], 2)
        refreshed = box_summary()["clients"][0]["accounts"]
        self.assertEqual(refreshed[0]["quota"]["plan"], "Plus")
        self.assertEqual(refreshed[0]["quota"]["windows"][0]["used_pct"], 40)

        # 5. While account 2 is active, archive/restore/delete the original default account
        self._call("shelve", ref=acct1_ref)
        self.assertTrue(box_summary()["clients"][0]["accounts"][0]["archived"])
        self._call("unshelve", ref=acct1_ref)
        self.assertFalse(box_summary()["clients"][0]["accounts"][0]["archived"])
        self._call("delete", ref=acct1_ref)
        self.assertEqual(len(box_summary()["clients"][0]["accounts"]), 1)

    def test_running_process_prompts_close_before_switching(self):
        with patch.object(ProcessGuard, "list_matching_processes", return_value=[{"pid": 1234, "name": "Codex.exe"}]):
            res = self._call("add", name="Blocked", env_mode="live", switch_now=True)
            self.assertTrue(res["needs_close"])
            self.assertEqual(res["processes"][0]["name"], "Codex.exe")
            # Account was NOT half-created
            self.assertEqual(len(box_summary()["clients"][0]["accounts"]), 0)

    def test_adopt_and_delete_legacy_zero_box_account(self):
        self.env.data_root.mkdir(parents=True, exist_ok=True)
        legacy = {
            "schema_version": 2,
            "platforms": {
                "claude": {
                    "initialized": True,
                    "active_account_id": None,
                    "accounts": [
                        {"id": "legacy-slot-01", "name": "LegacyAccount", "status": "locked", "has_snapshot": True}
                    ],
                }
            },
        }
        self.env.state_file.write_text(json.dumps(legacy), encoding="utf-8")
        before = box_summary()["clients"][1]["accounts"][0]
        self.assertTrue(before["legacy"])

        # Adopt legacy record -> becomes switchable live account
        profiles.profile_action(
            dict(action="profile-adopt", client=1, ref=before["ref"], confirm=True, unlock=True, revision=box_summary()["revision"]),
            login=None,
            verify=None,
        )
        after = box_summary()["clients"][1]["accounts"][0]
        self.assertFalse(after["legacy"])
        self.assertEqual(after["mode"], "live")
        self.assertTrue(after["switchable"])
        self.assertTrue(after["snapshot"])

    def test_posix_process_detection_and_cross_platform_packaging(self):
        from zero_workflow import clients as dex_clients
        from zipfile import ZipFile

        self.assertTrue(dex_clients._running(Path("/Applications/Codex.app"), ["/applications/codex.app/contents/macos/codex"]))
        self.assertFalse(dex_clients._running(Path("/Applications/Claude.app"), ["/applications/codex.app/contents/macos/codex"]))
        self.assertTrue(dex_clients._running(Path("/usr/local/bin/codex"), ["/usr/local/bin/codex login"]))

        sys.path.insert(1, str(ROOT / "cli"))
        import package_dex
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "Zero Dex.zip"
            package_dex.build(dest)
            with ZipFile(dest) as zf:
                names = set(zf.namelist())
            self.assertIn("Zero Dex/Zero Dex.cmd", names)
            self.assertIn("Zero Dex/Zero Dex.command", names)
            self.assertIn("Zero Dex/start-panel.sh", names)

    def test_home_rename_in_frontend_assets(self):
        ui_js = (ROOT / "core/panel/ui.js").read_text(encoding="utf-8")
        panel_js = (ROOT / "core/panel/panel.js").read_text(encoding="utf-8")
        box_js = (ROOT / "core/panel/box.js").read_text(encoding="utf-8")
        sync_js = (ROOT / "core/panel/sync.js").read_text(encoding="utf-8")
        lang_js = (ROOT / "core/panel/language.js").read_text(encoding="utf-8")
        self.assertIn('home:tr("首页")', ui_js)
        self.assertIn('head(tr("首页")', panel_js)
        self.assertIn('"首页": "Home"', lang_js)
        # Home cards keep minimal 2 rows (客户端 + CLI) and theme toggle is in header
        self.assertNotIn("quotaCompact", panel_js)
        self.assertIn("icon('theme'", panel_js.split("$('header').innerHTML")[1])
        # Accounts modal uses create-first-then-login flow, clean Archived tab, and Outbound IP log only
        self.assertIn('tr("创建独立环境")', box_js)
        self.assertNotIn('tr("仅创建槽位")', box_js)
        self.assertIn('tr("已归档")', box_js)
        self.assertIn('tr("出口记录")', box_js)
        self.assertNotIn('box-net-save', box_js)
        self.assertNotIn('tr("收起账号")', box_js)
        self.assertNotIn('class="pins"', panel_js)
        self.assertIn("standby_need_login", box_js)
        # Unified Add Project modal scans first and provides folder browse fallback
        self.assertIn("openAddProjectModal", panel_js)
        self.assertIn("openAddProjectModal", sync_js)


class AuditRegressionTest(unittest.TestCase):
    """Dedicated regressions for all 5 P0 and 6 P1 audit findings (isolated temp dirs only)."""

    def setUp(self):
        clear_quota_cache()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.user = base / "home"
        self.env = EnvironmentPaths(base / "app", base / "data", self.user, self.user / "Roaming", self.user / "Local", "win32")
        self.codex = self.user / ".codex"
        self.codex.mkdir(parents=True)
        (self.codex / "skills").mkdir()
        (self.codex / "skills" / "demo.md").write_text("# skill", encoding="utf-8")
        (self.codex / "AGENTS.md").write_text("# rules", encoding="utf-8")
        (self.codex / "auth.json").write_text(json.dumps({"email": "a@example.org", "tokens": {"account_id": "acctA"}}), encoding="utf-8")

        for ctx in (
            patch.object(inventory, "environment", return_value=self.env),
            patch.object(profiles, "environment", return_value=self.env),
            patch.object(ProcessGuard, "list_matching_processes", return_value=[]),
            patch.object(CredentialInspector, "list_matching_targets", return_value=[]),
        ):
            ctx.start()
            self.addCleanup(ctx.stop)

    def _call(self, action, client=0, **kw):
        req = dict(
            action="profile-" + action,
            client=client,
            confirm=True,
            revision=box_summary()["revision"],
            **kw,
        )
        return profiles.profile_action(
            req,
            login=lambda *_: {"message": "ok"},
            verify=lambda *_: {"state": "in", "email": "a@example.org"},
            quota_fn=kw.pop("quota_fn", None),
        )

    def test_p0_1_private_account_cli_files_cannot_be_overwritten(self):
        from zero_workflow.accounts.core.paths import PathGuard
        from zero_workflow.accounts.providers.codex import CodexProvider

        created = self._call("add", name="旧独立号")  # defaults to login_mode="private"
        self.assertEqual(created["mode"], "private")
        self.assertFalse(box_summary()["clients"][0]["accounts"][1]["switchable"])
        acct = next(r for r in json.loads(self.env.state_file.read_text(encoding="utf-8"))["platforms"]["codex"]["accounts"] if r["name"] == "旧独立号")
        cli_auth = self.env.profiles_dir / "codex" / acct["id"] / "cli" / "auth.json"
        cli_auth.write_text(json.dumps({"email": "private@example.org"}), encoding="utf-8")

        # Switching into a legacy private account via live switcher is rejected and preserves cli/
        with self.assertRaises(ZeroWorkflowError):
            self._call("switch", ref=created["ref"])
        self.assertTrue(cli_auth.is_file())
        self.assertEqual(json.loads(cli_auth.read_text(encoding="utf-8"))["email"], "private@example.org")

        # Even direct low-level save_isolated_slot refuses to overwrite a slot containing cli/
        prov = CodexProvider(self.env, PathGuard(self.env))
        with self.assertRaises(ValueError):
            prov.save_isolated_slot(self.env.profiles_dir / "codex" / acct["id"])
        self.assertTrue(cli_auth.is_file())

    def test_p0_2_commit_failure_rolls_back_live_environment(self):
        from zero_workflow.accounts.core.store import AppStore

        # Create standby live account B
        add_b = self._call("add", name="账号 B", env_mode="live", switch_now=False)
        b_ref = add_b["ref"]

        # Simulate state.json commit failing right after disk environment swap
        with patch.object(AppStore, "profile_change", side_effect=OSError("disk full")):
            with self.assertRaises(ZeroWorkflowError):
                self._call("switch", ref=b_ref)

        # Outgoing account A's live login file must be fully restored!
        self.assertTrue((self.codex / "auth.json").is_file())
        self.assertEqual(json.loads((self.codex / "auth.json").read_text(encoding="utf-8"))["email"], "a@example.org")

    def test_p0_3_missing_manifest_or_corrupt_snapshot_not_treated_as_blank(self):
        # 1. Save account A by switching to fresh account B
        self._call("add", name="账号 B", env_mode="live", switch_now=True)
        (self.codex / "auth.json").write_text(json.dumps({"email": "b@example.org"}), encoding="utf-8")

        accts = box_summary()["clients"][0]["accounts"]
        acct_a_ref = accts[0]["ref"]
        # Delete account A's slot_meta.json to simulate a corrupted/missing manifest
        meta = next(self.env.profiles_dir.rglob("slot_meta.json"))
        meta.unlink()

        # Switching back to A MUST fail closed and leave B intact!
        with self.assertRaises(ZeroWorkflowError):
            self._call("switch", ref=acct_a_ref)
        self.assertEqual(json.loads((self.codex / "auth.json").read_text(encoding="utf-8"))["email"], "b@example.org")
        self.assertEqual(box_summary()["clients"][0]["current"], "账号 B")

    def test_p0_4_mcp_preserved_for_codex_and_sanitized_across_accounts(self):
        # Codex: API_KEY stripped for new account B, fully restored when returning to A
        original_toml = (
            'model = "gpt-5"\n'
            '[mcp_servers.demo]\n'
            'command = "npx"\n'
            'env = { MY_API_KEY = "sk-codex-secret", NODE_ENV = "prod" }\n'
            '[mcp_servers.demo.env]\n'
            'TEST_API_KEY = "sk-line-secret"\n'
            'PUBLIC_MODE = "on"\n'
        )
        (self.codex / "config.toml").write_text(original_toml, encoding="utf-8")
        self._call("add", name="Codex B", env_mode="live", switch_now=True)

        b_toml = (self.codex / "config.toml").read_text(encoding="utf-8")
        self.assertIn('[mcp_servers.demo]', b_toml)
        self.assertIn('NODE_ENV = "prod"', b_toml)
        self.assertNotIn("sk-codex-secret", b_toml)
        self.assertNotIn("sk-line-secret", b_toml)

        # Switch back to A -> original API_KEY must be restored intact
        acct_a_ref = box_summary()["clients"][0]["accounts"][0]["ref"]
        self._call("switch", ref=acct_a_ref)
        a_toml = (self.codex / "config.toml").read_text(encoding="utf-8")
        self.assertIn("sk-codex-secret", a_toml)
        self.assertIn("sk-line-secret", a_toml)

        # Claude: sensitive MCP fields stripped for new account, preserved for original account
        claude_home = self.user / ".claude"
        claude_home.mkdir(parents=True)
        (claude_home / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {"accessToken": "tokA"}}), encoding="utf-8")
        (self.user / ".claude.json").write_text(json.dumps({
            "oauthAccount": {"emailAddress": "claudeA@example.org"},
            "mcpServers": {
                "linear": {
                    "command": "npx",
                    "args": ["-y", "linear-mcp", "--api-key", "secret-arg-val", "--token=inline-sec"],
                    "env": {"LINEAR_API_KEY": "lin-secret-123", "APP_REGION": "us"},
                    "headers": {"Authorization": "Bearer secret-hdr", "X-Client": "zd"},
                }
            },
        }), encoding="utf-8")
        self._call("add", client=1, name="Claude B", env_mode="live", switch_now=True)
        b_claude_json = json.loads((self.user / ".claude.json").read_text(encoding="utf-8"))
        b_linear = b_claude_json["mcpServers"]["linear"]
        self.assertEqual(b_linear["command"], "npx")
        self.assertEqual(b_linear["env"], {"APP_REGION": "us"})
        self.assertEqual(b_linear["headers"], {"X-Client": "zd"})
        self.assertEqual(b_linear["args"], ["-y", "linear-mcp"])
        self.assertNotIn("lin-secret-123", json.dumps(b_claude_json))
        self.assertNotIn("secret-hdr", json.dumps(b_claude_json))

        # Switch back to Claude A -> original MCP secrets restored
        claude_a_ref = box_summary()["clients"][1]["accounts"][0]["ref"]
        self._call("switch", client=1, ref=claude_a_ref)
        a_claude_json = json.loads((self.user / ".claude.json").read_text(encoding="utf-8"))
        self.assertEqual(a_claude_json["mcpServers"]["linear"]["env"]["LINEAR_API_KEY"], "lin-secret-123")

    def test_claude_mcp_only_and_settings_survive_rollback_and_roundtrip(self):
        from zero_workflow.accounts.core.store import AppStore

        settings = self.user / ".claude/settings.json"
        cli = self.user / ".claude.json"
        desktop = self.env.appdata_roaming / "Claude/claude_desktop_config.json"
        settings.parent.mkdir()
        desktop.parent.mkdir(parents=True)
        original = {
            settings: {"env": {"DEMO_API_KEY": "private-A", "MODE": "test"}, "apiKeyHelper": "private-A"},
            cli: {"mcpServers": {"demo": {"command": "echo", "env": {"DEMO_API_KEY": "private-A"}}}},
            desktop: {"mcpServers": {"demo": {"command": "echo", "headers": {"Authorization": "private-A"}}}},
        }
        for path, content in original.items():
            path.write_text(json.dumps(content), encoding="utf-8")
        ref_b = self._call("add", client=1, name="B", env_mode="live", switch_now=False)["ref"]
        ref_a = box_summary()["clients"][1]["accounts"][0]["ref"]
        with patch.object(AppStore, "_write_atomic", side_effect=OSError("disk full")):
            with self.assertRaises(ZeroWorkflowError):
                self._call("switch", client=1, ref=ref_b)
        self.assertTrue(box_summary()["clients"][1]["accounts"][0]["active"])
        for path, content in original.items():
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), content)

        self._call("switch", client=1, ref=ref_b)
        for path in original:
            self.assertNotIn("private-A", path.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"env": {"MODE": "test"}})
        settings.write_text(json.dumps({"env": {"DEMO_API_KEY": "private-B"}}), encoding="utf-8")
        self._call("switch", client=1, ref=ref_a)
        for path, content in original.items():
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), content)
        self._call("switch", client=1, ref=ref_b)
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8"))["env"]["DEMO_API_KEY"], "private-B")

    def test_codex_inherited_config_is_not_login_and_manual_edits_survive(self):
        config = self.codex / "config.toml"
        config.write_text('model = "first"', encoding="utf-8")
        created = self._call("add", name="B", env_mode="live", switch_now=True)
        a, b = box_summary()["clients"][0]["accounts"]
        self.assertTrue(created["is_fresh_blank_slot"])
        self.assertIn("first", config.read_text(encoding="utf-8"))
        self.assertFalse(self._call("switch", ref=a["ref"])["is_fresh_blank_slot"])
        config.write_text('model = "second"', encoding="utf-8")
        self.assertTrue(self._call("switch", ref=b["ref"])["is_fresh_blank_slot"])
        self.assertIn("second", config.read_text(encoding="utf-8"))
        self.assertFalse((self.codex / "auth.json").exists())
        config.write_text('model = "custom"', encoding="utf-8")
        self._call("switch", ref=a["ref"])
        config.write_text('model = "third"', encoding="utf-8")
        self.assertTrue(self._call("switch", ref=b["ref"])["is_fresh_blank_slot"])
        self.assertIn("custom", config.read_text(encoding="utf-8"))
        (self.codex / "auth.json").write_text('{"tokens":{"account_id":"acctB"}}', encoding="utf-8")
        self._call("switch", ref=a["ref"])
        self.assertFalse(self._call("switch", ref=b["ref"])["is_fresh_blank_slot"])

    def test_claude_inherited_settings_and_mcp_do_not_skip_login(self):
        settings = self.user / ".claude/settings.json"
        cli = self.user / ".claude.json"
        settings.parent.mkdir()

        def configure(value):
            settings.write_text(json.dumps({"env": {"MODE": value}}), encoding="utf-8")
            cli.write_text(json.dumps({"mcpServers": {"demo": {"command": value}}}), encoding="utf-8")

        configure("first")
        self._call("add", client=1, name="B", env_mode="live", switch_now=False)
        a, b = box_summary()["clients"][1]["accounts"]
        for expected in ("first", "second"):
            self.assertTrue(self._call("switch", client=1, ref=b["ref"])["is_fresh_blank_slot"])
            self.assertEqual(json.loads(settings.read_text(encoding="utf-8"))["env"]["MODE"], expected)
            self.assertEqual(json.loads(cli.read_text(encoding="utf-8"))["mcpServers"]["demo"]["command"], expected)
            self._call("switch", client=1, ref=a["ref"])
            configure("second")

    def test_repeated_blank_switches_and_stale_snapshot_flag(self):
        self._call("add", client=2, name="B", env_mode="live", switch_now=False)
        a, b = box_summary()["clients"][2]["accounts"]
        self._call("switch", client=2, ref=b["ref"])
        # Older builds marked a valid empty manifest as having saved login data.
        state = json.loads(self.env.state_file.read_text(encoding="utf-8"))
        state["platforms"]["antigravity"]["accounts"][0]["has_snapshot"] = True
        self.env.state_file.write_text(json.dumps(state), encoding="utf-8")
        for target in (a, b, a, b, a):
            result = self._call("switch", client=2, ref=target["ref"])
            self.assertTrue(result["is_fresh_blank_slot"])
            rows = box_summary()["clients"][2]["accounts"]
            self.assertEqual(next(r["ref"] for r in rows if r["active"]), target["ref"])
            self.assertFalse(any(r["snapshot"] for r in rows))

    def test_p0_5_credential_cleanup_strict_allowlist_ignores_third_party(self):
        from zero_workflow.accounts.core.os_adapter import (
            parse_cmdkey_targets,
            parse_macos_keychain_services,
        )
        from zero_workflow.accounts.providers.antigravity import AntigravityProvider
        from zero_workflow.accounts.providers.claude import ClaudeProvider
        from zero_workflow.accounts.providers.codex import CodexProvider

        cmdkey_sample = "\n".join([
            "    Target: LegacyGeneric:target=my-company-openai-api",
            "    Target: LegacyGeneric:target=openai-proxy-token",
            "    Target: LegacyGeneric:target=Codex Auth",
            "    Target: LegacyGeneric:target=third-party-claude-key",
            "    Target: LegacyGeneric:target=anthropic-prod-key",
            "    Target: LegacyGeneric:target=Claude Code-credentials",
            "    Target: LegacyGeneric:target=legacy-agy-service",
            "    Target: LegacyGeneric:target=Antigravity",
        ])
        self.assertEqual(parse_cmdkey_targets(cmdkey_sample, CodexProvider.credential_keywords), ["Codex Auth"])
        self.assertEqual(parse_cmdkey_targets(cmdkey_sample, ClaudeProvider.credential_keywords), ["Claude Code-credentials"])
        self.assertEqual(parse_cmdkey_targets(cmdkey_sample, AntigravityProvider.credential_keywords), ["Antigravity"])

        keychain_sample = "\n".join([
            '    "svce"<blob>="my-openai-key"',
            '    "svce"<blob>="Claude Code-credentials"',
            '    "svce"<blob>="Claude Code-credentials-ab12"',
            '    "svce"<blob>="custom-anthropic-wrapper"',
            '    "svce"<blob>="pedagogy-app"',
            '    "svce"<blob>="Antigravity Safe Storage"',
        ])
        self.assertEqual(parse_macos_keychain_services(keychain_sample, CodexProvider.credential_keywords), [])
        self.assertEqual(
            parse_macos_keychain_services(keychain_sample, ClaudeProvider.credential_keywords),
            ["Claude Code-credentials", "Claude Code-credentials-ab12"],
        )
        self.assertEqual(
            parse_macos_keychain_services(keychain_sample, AntigravityProvider.credential_keywords),
            ["Antigravity Safe Storage"],
        )

    def test_p1_1_claude_switch_isolates_quota_cache_by_token(self):
        claude_dir = self.user / ".claude"
        claude_dir.mkdir(parents=True)
        cred = claude_dir / ".credentials.json"
        cred.write_text(json.dumps({"claudeAiOauth": {"accessToken": "tok-acct-A", "subscriptionType": "pro"}}), encoding="utf-8")

        def fake_http(url, headers, proxy_url="", timeout=8.0):
            if headers.get("Authorization") == "Bearer tok-acct-A":
                return 200, {"five_hour": {"utilization": 11.0}}
            return 200, {"five_hour": {"utilization": 77.0}}

        with patch("zero_workflow.accounts.quota._https_get_json", side_effect=fake_http):
            qa = fetch_claude_quota(cred, cache_key=str(claude_dir), force=False)
            self.assertEqual(qa["windows"][0]["used_pct"], 11)
            # Switch credentials in the SAME config directory -> must NOT return A's 11%!
            cred.write_text(json.dumps({"claudeAiOauth": {"accessToken": "tok-acct-B", "subscriptionType": "pro"}}), encoding="utf-8")
            qb = fetch_claude_quota(cred, cache_key=str(claude_dir), force=False)
            self.assertEqual(qb["windows"][0]["used_pct"], 77)
            self.assertFalse(qb["cached"])

    def test_p1_2_antigravity_standby_quota_marked_cached_and_not_counted_updated(self):
        from zero_workflow.accounts.quota import fetch_profile_quota

        standby = {
            "id": "agy-standby-1",
            "login_mode": "live",
            "name": "备用 AGY",
            "quota": {
                "available": True,
                "plan": "",
                "windows": [{"id": "g-5h", "group": "Gemini", "window": "5h", "label": "Gemini 5 小时", "used_pct": 20, "remaining_pct": 80, "resets_at": ""}],
                "fetched_at": "2026-12-20T10:00:00+00:00",
                "source": "agy_cli",
                "cached": False,
            },
        }
        q = fetch_profile_quota(2, standby, self.env.data_root, active=False, tool=None, force=True)
        self.assertTrue(q["available"])
        self.assertTrue(q["cached"])
        self.assertFalse(q["live"])
        self.assertEqual(q["stale_reason"], "standby_cached")

        # profiles.profile_action(profile-quota) must NOT count cached standby quota as newly updated
        self._call("add", client=2, name="AGY Standby", env_mode="live", switch_now=False)
        ref = box_summary()["clients"][2]["accounts"][0]["ref"]
        qres = self._call("quota", client=2, ref=ref, scope="single", force=True, quota_fn=lambda *a, **kw: q)
        self.assertEqual(qres["updated"], 0)
        self.assertEqual(qres["cached_count"], 1)

        # Persist A's live reading, then load the same account as standby via the
        # normal desktop summary, independently of any transient query response.
        self._call("quota", client=2, ref=ref, quota_fn=lambda *a, **kw: standby["quota"])
        a, b = box_summary()["clients"][2]["accounts"]
        self.assertTrue(a["quota"]["live"])
        self._call("switch", client=2, ref=b["ref"])
        self._call("quota", client=2, ref=ref, quota_fn=lambda *a, **kw: q)
        saved = box_summary()["clients"][2]["accounts"][0]["quota"]
        self.assertTrue(saved["cached"])
        self.assertFalse(saved["live"])
        self.assertEqual(saved["stale_reason"], "standby_cached")
        self.assertEqual(saved["fetched_at"], standby["quota"]["fetched_at"])

    def test_quota_result_after_account_switch_is_not_saved(self):
        b = self._call("add", name="B", env_mode="live", switch_now=False)

        def late_query(*args, **kwargs):
            self._call("switch", ref=b["ref"])
            return parse_codex_rate_limits({"rateLimits": {"primary": {"usedPercent": 11}}})

        with self.assertRaises(ZeroWorkflowError):
            self._call("quota", quota_fn=late_query)
        self.assertFalse(any(r["quota"] for r in box_summary()["clients"][0]["accounts"]))

    def test_p1_3_embedded_skill_probe_works_without_accounts_package(self):
        import builtins
        from zero_workflow import client_catalog

        real_import = builtins.__import__

        def block_accounts(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "zero_workflow.accounts" or name.startswith("zero_workflow.accounts.") or (
                level > 0 and name.startswith("accounts")
            ):
                raise ModuleNotFoundError("Simulated project-embedded Skill without accounts module")
            return real_import(name, globals, locals, fromlist, level)

        fake_rpc = (
            {"account": {"type": "chatgpt", "email": "skill@example.org"}},
            [{"model": "gpt-5", "displayName": "GPT-5", "isDefault": True}],
            {"rateLimits": {"planType": "plus", "primary": {"usedPercent": 25, "windowDurationMins": 300}}},
        )
        with patch.object(builtins, "__import__", side_effect=block_accounts), \
             patch("zero_workflow.client_catalog.clients._locations", return_value=(None, Path("codex.exe"))), \
             patch("zero_workflow.client_catalog.clients.local_models", return_value={}), \
             patch("zero_workflow.client_catalog._codex_rpc", return_value=fake_rpc):
            res = client_catalog._probe(0, {})
            self.assertEqual(res["auth"]["state"], "in")
            self.assertEqual(res["auth"]["email"], "skill@example.org")
            self.assertTrue(res["quota"]["available"])
            self.assertEqual(res["quota"]["windows"][0]["used_pct"], 25)

    def test_p1_4_and_p1_5_frontend_handoff_sorting_and_honest_shared_status(self):
        from zero_workflow.accounts.providers.codex import CodexProvider

        # P1-4: box.js sorts active tasks by updated_at descending and offers selector for multi-task handoff
        box_js = (ROOT / "core/panel/box.js").read_text(encoding="utf-8")
        self.assertIn("sortedActiveTasks", box_js)
        self.assertIn("switch-handoff-task", box_js)
        self.assertNotIn("D.memory?.active?.[0]", box_js)

        # P1-5: when apply_shared_assets fails, shared_preserved must be False and message must not claim success
        add_b = self._call("add", name="账号 B", env_mode="live", switch_now=False)
        with patch.object(CodexProvider, "apply_shared_assets", side_effect=OSError("permission denied")):
            res = self._call("switch", ref=add_b["ref"])
        self.assertTrue(res["switched"])
        self.assertFalse(res["shared_preserved"])
        self.assertTrue(res["warnings"])
        self.assertNotIn("已保留", res["message"])

    def test_p1_6_graceful_close_then_recheck_before_force_confirmation(self):
        add_b = self._call("add", name="账号 B", env_mode="live", switch_now=False)
        b_ref = add_b["ref"]
        term_calls = []

        def fake_terminate(self_pg, pids, force=False):
            term_calls.append((list(pids), force))
            return {"ok": True, "closed": list(pids), "failed": []}

        # Step 1: auto_close=False -> returns needs_close=True, needs_force_close=False
        with patch.object(ProcessGuard, "list_matching_processes", return_value=[{"pid": 4321, "name": "Codex.exe"}]):
            r1 = self._call("switch", ref=b_ref, auto_close=False)
        self.assertTrue(r1["needs_close"])
        self.assertFalse(r1["needs_force_close"])

        # Step 2: auto_close=True, force_close=False -> tries graceful (force=False), if still alive asks for force confirmation
        with patch.object(ProcessGuard, "list_matching_processes", return_value=[{"pid": 4321, "name": "Codex.exe"}]), \
             patch.object(ProcessGuard, "terminate_processes", fake_terminate), \
             patch("zero_workflow.accounts.env_switch.time.sleep", return_value=None):
            # Make wait_timeout fast via monotonic side effect or direct env_switch check
            from zero_workflow.accounts.core.paths import PathGuard
            from zero_workflow.accounts.env_switch import switch_live_environment

            r2 = switch_live_environment(
                self.env, PathGuard(self.env), "codex",
                current_id=None, target_id="target-x",
                auto_close=True, force_close=False, close_wait_timeout=0.0,
            )
        self.assertTrue(r2["needs_close"])
        self.assertTrue(r2["needs_force_close"])
        self.assertEqual(term_calls, [([4321], False)])

        # Step 3: force_close=True -> invokes force=True and proceeds once process list clears
        states = iter([[{"pid": 4321, "name": "Codex.exe"}], [{"pid": 4321, "name": "Codex.exe"}], []])
        with patch.object(ProcessGuard, "list_matching_processes", side_effect=lambda *a, **kw: next(states, [])), \
             patch.object(ProcessGuard, "terminate_processes", fake_terminate):
            r3 = self._call("switch", ref=b_ref, auto_close=True, force_close=True)
        self.assertTrue(r3["switched"])
        self.assertEqual(term_calls[-1], ([4321], True))


if __name__ == "__main__":
    unittest.main()
