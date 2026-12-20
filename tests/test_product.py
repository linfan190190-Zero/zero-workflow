"""Behavioral checks against public commands, with isolated project and user data."""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import ProxyHandler, Request, build_opener
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from zero_workflow.cli import main
from zero_workflow.panel import Panel
from zero_workflow.state import init_project


class ProductTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "项目"
        self.root.mkdir()
        env = patch.dict(os.environ, ZERO_WORKFLOW_HOME=str(self.base / "home"))
        env.start()
        self.addCleanup(env.stop)
        if "ZERO_WORKFLOW_WORKER" in os.environ:
            prev_worker = os.environ.pop("ZERO_WORKFLOW_WORKER")
            self.addCleanup(os.environ.__setitem__, "ZERO_WORKFLOW_WORKER", prev_worker)

    def cli(self, *args, code=0, with_root=True):
        out = io.StringIO()
        argv = (["--root", str(self.root)] if with_root else []) + list(args)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            status=main(argv)
        self.assertEqual(status,code,(args,out.getvalue()))
        return json.loads(out.getvalue()) if not code else out.getvalue()

    def test_project_operations_never_touch_desktop_or_launch_panel(self):
        from zero_workflow.panel import perform
        home = self.base / "home"
        desktop = home / "Desktop"
        desktop.mkdir(parents=True)
        existing = desktop / "Existing.txt"
        existing.write_bytes(b"keep-me")

        self.cli("init", "--modules", "B", "--dry-run")
        init_res = self.cli("init", "--modules", "1+2+3+4+5+7", "--host", "codex")
        self.assertNotIn("desktop", init_res)
        self.cli("configure", "--modules", "B")
        self.cli("upgrade", "--confirm")

        legacy_root = self.base / "legacy-project"
        legacy_root.mkdir()
        init_project(legacy_root, name="LegacyNoDesktop")
        prev_root = self.root
        self.root = legacy_root
        try:
            mig_res = self.cli("migrate", "--modules", "1+2", "--confirm")
            self.assertNotIn("desktop", mig_res)
        finally:
            self.root = prev_root

        snap = perform(self.root, dict(action="configure", root=str(self.root), enabled=[1, 2], settings={}))
        self.assertNotIn("desktop_entry", snap)

        self.assertEqual([p.name for p in desktop.iterdir()], ["Existing.txt"])
        self.assertEqual(existing.read_bytes(), b"keep-me")
        self.assertFalse((home / "desktop-app").exists())
        self.assertFalse((home / "panel.json").exists())

    def test_panel_check_readonly_and_source_repo_not_permanent_entry(self):
        from zero_workflow import __version__
        home = self.base / "home"
        self.assertFalse(home.exists())

        with patch.dict(os.environ, ZERO_WORKFLOW_WORKER="1"):
            res = self.cli("panel-check", with_root=False)

        self.assertFalse(home.exists())
        self.assertEqual(res["version"], __version__)
        self.assertTrue(res["python"]["compatible"])
        self.assertEqual(res["platform"]["system"], sys.platform)
        self.assertEqual(res["invocation"]["kind"], "source_repo")
        self.assertTrue(res["invocation"]["is_source_repo"])
        self.assertTrue(res["invocation"]["complete"])
        self.assertIsNone(res["installation"]["permanent_install"])
        self.assertTrue(res["installation"]["source_repo_detected"])
        self.assertTrue(res["panel_module"]["available"])
        self.assertTrue(res["accounts_module"]["available"])
        self.assertEqual(res["running"]["status"], "stopped")
        self.assertFalse(res["running"]["running"])
        self.assertEqual(res["launcher"]["status"], "missing")
        self.assertFalse(res["guidance"]["has_verified_panel"])
        self.assertTrue(res["guidance"]["should_ask_onboarding"])
        self.assertEqual(res["guidance"]["reason"], "ask_first_time")
        self.assertNotIn("#token=", json.dumps(res))

    def test_panel_preference_preserves_settings_and_controls_guidance(self):
        from zero_workflow.dex import handle_desktop
        from zero_workflow.config import local_data

        handle_desktop(None, dict(action="language", language="en-US"))
        handle_desktop(None, dict(action="appearance", dark=True))
        self.assertFalse(list(self.root.iterdir()))

        # B (temporary) must reject permanent install_dir / launcher_path.
        self.cli("panel-preference", "--choice", "temporary", "--install-dir", str(self.base / "app"), code=2, with_root=False)

        pref = self.cli("panel-preference", "--choice", "temporary", with_root=False)
        self.assertTrue(pref["set"])
        self.assertEqual(pref["choice"], "temporary")
        self.assertIsNone(pref["install_dir"])
        self.assertFalse(list(self.root.iterdir()))

        dex_data = local_data("dex")
        self.assertEqual(dex_data["language"], "en-US")
        self.assertTrue(dex_data["dark"])

        check_temp = self.cli("panel-check", with_root=False)
        self.assertFalse(check_temp["guidance"]["should_ask_onboarding"])
        self.assertEqual(check_temp["guidance"]["reason"], "remembered_temporary")

        # Project init / remember must not overwrite dex.json desktop_panel or preferences extras.
        (self.base / "home" / "preferences.json").write_text(json.dumps({"previous": [1], "custom_note": "keep"}), encoding="utf-8")
        self.cli("init", "--modules", "A")
        self.assertEqual(local_data("preferences")["custom_note"], "keep")
        self.assertEqual(local_data("dex")["desktop_panel"]["choice"], "temporary")

        self.cli("panel-preference", "--choice", "declined", with_root=False)
        check_declined = self.cli("panel-check", with_root=False)
        self.assertFalse(check_declined["guidance"]["should_ask_onboarding"])
        self.assertEqual(check_declined["guidance"]["reason"], "remembered_declined")

        with patch.dict(os.environ, ZERO_WORKFLOW_WORKER="1"):
            readonly_pref = self.cli("panel-preference", with_root=False)
            self.assertEqual(readonly_pref["choice"], "declined")
            self.cli("panel-preference", "--choice", "clear", code=2, with_root=False)

        cleared = self.cli("panel-preference", "--choice", "clear", with_root=False)
        self.assertFalse(cleared["set"])
        self.assertTrue(self.cli("panel-check", with_root=False)["guidance"]["should_ask_onboarding"])
        self.assertEqual(local_data("dex")["language"], "en-US")
        self.assertTrue(local_data("dex")["dark"])

    def test_panel_check_installations_launchers_and_embedded_skill(self):
        import subprocess
        from zipfile import ZipFile
        sys.path.insert(1, str(Path(__file__).resolve().parents[1] / "cli"))
        import package_dex
        from zero_workflow.hosts import deploy_host_plugin

        home = self.base / "home"
        desktop = home / "Desktop"
        desktop.mkdir(parents=True)

        # Build a real release archive and extract to both a stable dir and a Downloads dir.
        archive = self.base / "ZeroDex.zip"
        package_dex.build(archive)
        stable_extract = self.base / "stable_extract"
        dl_extract = self.base / "Downloads"
        with ZipFile(archive) as zf:
            zf.extractall(stable_extract)
            zf.extractall(dl_extract)
        stable_app = home / "app"
        (stable_extract / "Zero Dex").rename(stable_app)
        temp_app = dl_extract / "Zero Dex"

        res_stable = self.cli("panel-check", "--install-dir", str(stable_app), with_root=False)
        self.assertEqual(res_stable["installation"]["checked_dir"]["kind"], "complete_install")
        self.assertTrue(res_stable["installation"]["checked_dir"]["complete"])
        self.assertEqual(res_stable["installation"]["checked_dir"]["verification"], "static_files_only")
        self.assertFalse(res_stable["installation"]["checked_dir"]["is_source_repo"])
        self.assertFalse(res_stable["installation"]["checked_dir"]["in_temp_dir"])
        self.assertIsNotNone(res_stable["installation"]["permanent_install"])
        self.assertEqual(res_stable["installation"]["permanent_install"]["path"], str(stable_app.resolve()))
        self.assertTrue(res_stable["guidance"]["has_permanent_install"])
        self.assertTrue(res_stable["guidance"]["has_usable_panel"])
        self.assertFalse(res_stable["guidance"]["has_desktop_shortcut"])
        self.assertFalse(res_stable["guidance"]["should_ask_onboarding"])
        self.assertEqual(res_stable["guidance"]["reason"], "permanent_install_no_shortcut")
        self.assertTrue(res_stable["icons"]["ico"])
        self.assertTrue(res_stable["icons"]["svg"])

        res_temp = self.cli("panel-check", "--install-dir", str(temp_app), with_root=False)
        self.assertTrue(res_temp["installation"]["checked_dir"]["in_temp_dir"])

        # Without -B, running panel-check from a fresh unpacked release must create zero .pyc files.
        clean_home = self.base / "clean_home"
        clean_env = dict(os.environ, ZERO_WORKFLOW_HOME=str(clean_home))
        clean_env.pop("PYTHONDONTWRITEBYTECODE", None)
        proc_nob = subprocess.run(
            [sys.executable, str(temp_app / "cli" / "zero_workflow.py"), "panel-check"],
            cwd=str(self.base),
            env=clean_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        temp_report = json.loads(proc_nob.stdout)
        self.assertEqual(list(temp_app.rglob("*.pyc")), [])
        self.assertEqual(list(temp_app.rglob("__pycache__")), [])
        self.assertFalse(clean_home.exists())
        self.assertFalse(temp_report["guidance"]["has_permanent_install"])
        self.assertTrue(temp_report["guidance"]["should_ask_onboarding"])

        # Missing desktop environment must report missing honestly.
        with patch.dict(os.environ, ZERO_WORKFLOW_DESKTOP=""):
            no_desk = self.cli("panel-check", with_root=False)
            self.assertEqual(no_desk["desktop"]["status"], "missing")
            self.assertEqual(no_desk["launcher"]["status"], "missing")

        # Same-name non-Zero-Dex file on desktop -> conflict, never overwritten.
        conflict_name = {"win32": "Zero Dex.lnk", "darwin": "Zero Dex.command"}.get(sys.platform, "Zero Dex.desktop")
        conflict_file = desktop / conflict_name
        conflict_file.write_bytes(b"private file")
        res_conflict = self.cli("panel-check", with_root=False)
        self.assertEqual(res_conflict["launcher"]["status"], "conflict")
        self.assertFalse(res_conflict["launcher"]["verified"])
        self.assertEqual(conflict_file.read_bytes(), b"private file")
        conflict_file.unlink()

        # Broken launcher pointing to missing script -> broken.
        if sys.platform == "win32":
            launcher_file = desktop / "Zero Dex.cmd"
            launcher_file.write_text(f'@echo off\r\n"{self.base / "missing" / "start-panel.cmd"}"\r\n', encoding="utf-8")
        elif sys.platform == "darwin":
            launcher_file = desktop / "Zero Dex.command"
            launcher_file.write_text(f'#!/bin/bash\nexec /bin/bash "{self.base / "missing" / "start-panel.sh"}"\n', encoding="utf-8")
            launcher_file.chmod(0o755)
        else:
            launcher_file = desktop / "Zero Dex.desktop"
            launcher_file.write_text(
                f'[Desktop Entry]\nType=Application\nName=Zero Dex\nExec=/bin/bash "{self.base / "missing" / "start-panel.sh"}"\n',
                encoding="utf-8",
            )
            launcher_file.chmod(0o755)
        res_broken = self.cli("panel-check", with_root=False)
        self.assertEqual(res_broken["launcher"]["status"], "broken")
        self.assertFalse(res_broken["launcher"]["verified"])

        # Valid launcher pointing to the verified permanent install -> verified.
        if sys.platform == "win32":
            launcher_file.write_text(f'@echo off\r\n"{stable_app / "start-panel.cmd"}"\r\n', encoding="utf-8")
        elif sys.platform == "darwin":
            launcher_file.write_text(f'#!/bin/bash\nexec /bin/bash "{stable_app / "start-panel.sh"}"\n', encoding="utf-8")
            launcher_file.chmod(0o755)
        else:
            launcher_file.write_text(
                f'[Desktop Entry]\nType=Application\nName=Zero Dex\nExec=/bin/bash "{stable_app / "start-panel.sh"}"\nIcon={stable_app / "core/panel/dex.svg"}\n',
                encoding="utf-8",
            )
            launcher_file.chmod(0o755)
        res_verified = self.cli("panel-check", with_root=False)
        self.assertEqual(res_verified["launcher"]["status"], "verified")
        self.assertTrue(res_verified["launcher"]["verified"])
        self.assertTrue(res_verified["launcher"]["on_desktop"])
        self.assertTrue(res_verified["guidance"]["has_desktop_shortcut"])
        self.assertTrue(res_verified["guidance"]["has_verified_panel"])
        self.assertFalse(res_verified["guidance"]["should_ask_onboarding"])

        # Embedded project skill CLI can run panel-check and honestly reports incomplete/no accounts.
        self.cli("init", "--modules", "A", "--host", "codex")
        skill_cli = self.root / ".agents" / "skills" / "zero-workflow" / "scripts" / "zero_workflow.py"
        proc_skill = subprocess.run(
            [sys.executable, "-B", str(skill_cli), "panel-check"],
            cwd=str(self.base),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        skill_report = json.loads(proc_skill.stdout)
        self.assertEqual(skill_report["invocation"]["kind"], "project_skill")
        self.assertFalse(skill_report["invocation"]["complete"])
        self.assertFalse(skill_report["accounts_module"]["available"])
        self.assertFalse(skill_report["panel_module"]["launchers_present"])

        # Antigravity plugin CLI can run panel-check and reports missing panel launchers.
        plugin_dir = self.base / "ag-plugin"
        deploy_host_plugin("antigravity", target_dir=plugin_dir)
        plugin_cli = plugin_dir / "skills" / "zero-workflow" / "scripts" / "zero_workflow.py"
        proc_plugin = subprocess.run(
            [sys.executable, "-B", str(plugin_cli), "panel-check"],
            cwd=str(self.base),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        plugin_report = json.loads(proc_plugin.stdout)
        self.assertEqual(plugin_report["invocation"]["kind"], "antigravity_plugin")
        self.assertFalse(plugin_report["invocation"]["complete"])
        self.assertFalse(plugin_report["panel_module"]["launchers_present"])

        if sys.platform == "win32":
            # Verify .lnk inspection branches without creating real shortcuts or touching the real desktop.
            launcher_file.unlink()
            lnk_stub = desktop / "Zero Dex.lnk"
            lnk_stub.write_bytes(b"\x4c\x00\x00\x00" + b"\x00" * 32)
            with patch("zero_workflow.panel_check._read_windows_lnk", return_value={
                "target_path": str(stable_app / "start-panel.cmd"),
                "working_dir": str(stable_app),
                "icon_location": f"{stable_app / 'core' / 'panel' / 'dex.ico'},0",
            }):
                lnk_ok = self.cli("panel-check", with_root=False)
                self.assertEqual(lnk_ok["launcher"]["status"], "verified")
                self.assertTrue(lnk_ok["icons"]["launcher_icon"])
            with patch("zero_workflow.panel_check._read_windows_lnk", return_value={
                "target_path": str(temp_app / "start-panel.cmd"),
                "working_dir": str(temp_app),
                "icon_location": "",
            }):
                lnk_tmp = self.cli("panel-check", with_root=False)
                self.assertEqual(lnk_tmp["launcher"]["status"], "broken")
                self.assertEqual(lnk_tmp["launcher"]["reason"], "target_in_temp_dir")
            with patch("zero_workflow.panel_check._read_windows_lnk", return_value={
                "target_path": r"C:\Windows\notepad.exe",
                "working_dir": r"C:\Windows",
                "icon_location": "",
            }):
                lnk_conf = self.cli("panel-check", with_root=False)
                self.assertEqual(lnk_conf["launcher"]["status"], "conflict")
            with patch("zero_workflow.panel_check._read_windows_lnk", return_value=None):
                lnk_unc = self.cli("panel-check", with_root=False)
                self.assertEqual(lnk_unc["launcher"]["status"], "uncertain")
                self.assertIsNone(lnk_unc["launcher"]["verified"])

    def test_panel_check_static_completeness_and_legacy_docs(self):
        from zipfile import ZipFile
        sys.path.insert(1, str(Path(__file__).resolve().parents[1] / "cli"))
        import package_dex

        archive = self.base / "ZeroDexStatic.zip"
        package_dex.build(archive)
        unpacked_parent = self.base / "candidate_pkg"
        with ZipFile(archive) as zf:
            zf.extractall(unpacked_parent)
        candidate = unpacked_parent / "Zero Dex"

        # Passing an external candidate via --install-dir verifies it without marking permanent_install.
        ok_res = self.cli("panel-check", "--install-dir", str(candidate), with_root=False)
        self.assertTrue(ok_res["installation"]["checked_dir"]["complete"])
        self.assertTrue(ok_res["installation"]["checked_dir"]["accounts_module"]["available"])
        self.assertTrue(ok_res["installation"]["checked_dir"]["panel_module"]["available"])
        self.assertTrue(ok_res["installation"]["checked_dir"]["guidance_docs"]["available"])
        self.assertIsNone(ok_res["installation"]["permanent_install"])
        self.assertTrue(ok_res["guidance"]["should_ask_onboarding"])

        # Missing any required account, core (including 2.6.3+ panel_check/distribution), or panel asset must fail.
        for rel, section, flag in (
            ("src/zero_workflow/accounts/inventory.py", "accounts_module", "available"),
            ("src/zero_workflow/paths.py", "panel_module", "core_present"),
            ("src/zero_workflow/panel_check.py", "panel_module", "core_present"),
            ("src/zero_workflow/distribution.py", "panel_module", "core_present"),
            ("core/panel/projects.js", "panel_module", "assets_present"),
        ):
            target = candidate / rel
            saved = target.read_bytes()
            try:
                target.unlink()
                broken = self.cli("panel-check", "--install-dir", str(candidate), with_root=False)["installation"]["checked_dir"]
                self.assertFalse(broken["complete"], rel)
                self.assertFalse(broken[section]["available"], rel)
                self.assertFalse(broken[section][flag], rel)
                self.assertIn(rel, broken[section]["missing"])
                # Empty (0-byte) required file must also fail static verification.
                target.write_bytes(b"")
                empty_res = self.cli("panel-check", "--install-dir", str(candidate), with_root=False)["installation"]["checked_dir"]
                self.assertFalse(empty_res["complete"], rel)
                self.assertIn(rel, empty_res[section]["empty"])
            finally:
                target.write_bytes(saved)

        # Missing only MD guidance docs must NOT mark 2.6.3 broken.
        doc = candidate / "core/skills/zero-workflow/references/desktop-panel.md"
        doc_bytes = doc.read_bytes()
        try:
            doc.unlink()
            no_doc = self.cli("panel-check", "--install-dir", str(candidate), with_root=False)["installation"]["checked_dir"]
            self.assertTrue(no_doc["complete"])
            self.assertTrue(no_doc["panel_module"]["available"])
            self.assertTrue(no_doc["accounts_module"]["available"])
            self.assertFalse(no_doc["guidance_docs"]["available"])
            self.assertIn("core/skills/zero-workflow/references/desktop-panel.md", no_doc["guidance_docs"]["missing"])
        finally:
            doc.write_bytes(doc_bytes)

        # Legacy 2.6.2 installation without panel_check.py, distribution.py, and desktop-panel.md remains complete.
        init_file = candidate / "src/zero_workflow/__init__.py"
        chk = candidate / "src/zero_workflow/panel_check.py"
        dist = candidate / "src/zero_workflow/distribution.py"
        init_bytes, chk_bytes, dist_bytes = init_file.read_bytes(), chk.read_bytes(), dist.read_bytes()
        try:
            init_file.write_text('__version__ = "2.6.2"\n', encoding="utf-8")
            doc.unlink()
            chk.unlink()
            dist.unlink()
            legacy_ok = self.cli("panel-check", "--install-dir", str(candidate), with_root=False)["installation"]["checked_dir"]
            self.assertTrue(legacy_ok["complete"])
            self.assertTrue(legacy_ok["panel_module"]["available"])
            self.assertTrue(legacy_ok["accounts_module"]["available"])
            self.assertFalse(legacy_ok["guidance_docs"]["available"])
        finally:
            init_file.write_bytes(init_bytes)
            doc.write_bytes(doc_bytes)
            chk.write_bytes(chk_bytes)
            dist.write_bytes(dist_bytes)

    def test_panel_check_running_state_and_token_redaction(self):
        from zero_workflow import __version__
        home = self.base / "home"
        home.mkdir(parents=True, exist_ok=True)
        marker = home / "panel.json"

        # Prepare minimal version-only stubs to verify directional version comparison against --install-dir.
        older_stub = self.base / "older_stub"
        (older_stub / "src" / "zero_workflow").mkdir(parents=True)
        (older_stub / "src" / "zero_workflow" / "__init__.py").write_text('__version__ = "2.6.0"\n', encoding="utf-8")
        newer_stub = self.base / "newer_stub"
        (newer_stub / "src" / "zero_workflow").mkdir(parents=True)
        (newer_stub / "src" / "zero_workflow" / "__init__.py").write_text('__version__ = "9.9.0"\n', encoding="utf-8")

        with Panel(None) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                marker.write_text(json.dumps({"url": server.url, "connected": True}), encoding="utf-8")
                live = self.cli("panel-check", with_root=False)
                self.assertEqual(live["running"]["status"], "running")
                self.assertTrue(live["running"]["running"])
                self.assertEqual(live["running"]["port"], server.server_port)
                self.assertEqual(live["running"]["origin"], server.origin)
                self.assertEqual(live["running"]["version"], __version__)
                self.assertEqual(live["running"]["version_relation"], "equal")
                self.assertTrue(live["running"]["version_matches"])
                self.assertTrue(live["running"]["compatible_with_target"])
                self.assertTrue(live["running"]["connected"])
                self.assertFalse(live["running"]["stale_record"])
                # Running service with no shortcut/preference must not re-ask first-time setup or claim shortcut.
                self.assertTrue(live["guidance"]["panel_running"])
                self.assertTrue(live["guidance"]["has_usable_panel"])
                self.assertFalse(live["guidance"]["has_desktop_shortcut"])
                self.assertFalse(live["guidance"]["should_ask_onboarding"])
                self.assertEqual(live["guidance"]["reason"], "already_running_no_shortcut")
                self.assertNotIn(server.token, json.dumps(live))

                # Older target checking against a newer running panel -> compatible (never ask to stop newer).
                vs_older = self.cli("panel-check", "--install-dir", str(older_stub), with_root=False)
                self.assertEqual(vs_older["running"]["compared_against"], "2.6.0")
                self.assertEqual(vs_older["running"]["version_relation"], "running_newer")
                self.assertTrue(vs_older["running"]["compatible_with_target"])

                # Cross-major newer target checking against running panel -> running_older_major.
                vs_newer = self.cli("panel-check", "--install-dir", str(newer_stub), with_root=False)
                self.assertEqual(vs_newer["running"]["compared_against"], "9.9.0")
                self.assertEqual(vs_newer["running"]["version_relation"], "running_older_major")
                self.assertFalse(vs_newer["running"]["compatible_with_target"])
            finally:
                server.shutdown()
            thread.join(timeout=5)

        # Stale panel.json after server exits: report stopped + stale_record without deleting file.
        stale = self.cli("panel-check", with_root=False)
        self.assertEqual(stale["running"]["status"], "stopped")
        self.assertFalse(stale["running"]["running"])
        self.assertTrue(stale["running"]["stale_record"])
        self.assertTrue(marker.is_file())
        self.assertNotIn(server.token, json.dumps(stale))

        # Corrupted panel.json: report uncertain honestly without modifying file.
        marker.write_text("{corrupt", encoding="utf-8")
        bad = self.cli("panel-check", with_root=False)
        self.assertEqual(bad["running"]["status"], "uncertain")
        self.assertIsNone(bad["running"]["running"])
        self.assertTrue(bad["running"]["stale_record"])
        self.assertEqual(marker.read_text(encoding="utf-8"), "{corrupt")

    def test_existing_panel_reuses_same_major_newer_and_rejects_incompatible_versions(self):
        import secrets
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from zero_workflow.panel import _existing_panel

        home = self.base / "home"
        home.mkdir(parents=True, exist_ok=True)
        marker = home / "panel.json"
        token = secrets.token_urlsafe(32)
        state = {"version": "2.6.4", "selected": []}

        class FakePanelHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code, payload):
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.headers.get("X-Local-Token") != token:
                    return self._send(401, {"error": "unauthorized"})
                if self.path == "/api/instance":
                    return self._send(200, {"version": state["version"]})
                return self._send(404, {})

            def do_POST(self):
                if self.headers.get("X-Local-Token") != token:
                    return self._send(401, {"error": "unauthorized"})
                size = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(size).decode("utf-8"))
                if self.path == "/api/action" and body.get("action") == "select":
                    state["selected"].append(body.get("root"))
                    return self._send(200, {"root": body.get("root")})
                return self._send(400, {})

        server = ThreadingHTTPServer(("127.0.0.1", 0), FakePanelHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/#token={token}"
            marker.write_text(json.dumps({"url": url, "connected": True}), encoding="utf-8")

            # Same-major newer (2.6.4 vs 2.6.3): panel-check and _existing_panel agree and reuse with project select.
            res_newer = self.cli("panel-check", with_root=False)
            self.assertEqual(res_newer["running"]["version_relation"], "running_newer")
            self.assertTrue(res_newer["running"]["compatible_with_target"])
            self.assertEqual(_existing_panel(self.root), url)
            self.assertEqual(state["selected"], [str(self.root)])

            # Exact match (2.6.3): reuses cleanly.
            state["version"] = "2.6.3"
            state["selected"].clear()
            self.assertEqual(_existing_panel(None), url)
            self.assertEqual(state["selected"], [])

            # Same-major older (2.6.2), cross-major (3.0.0, 1.9.0), and unknown version must NOT reuse.
            for ver, expected_rel in (
                ("2.6.2", "running_older"),
                ("3.0.0", "running_newer_major"),
                ("1.9.0", "running_older_major"),
                ("dev-unknown", "unknown"),
            ):
                state["version"] = ver
                state["selected"].clear()
                chk = self.cli("panel-check", with_root=False)
                self.assertEqual(chk["running"]["version_relation"], expected_rel, ver)
                self.assertFalse(chk["running"]["compatible_with_target"], ver)
                self.assertIsNone(_existing_panel(self.root), ver)
                self.assertEqual(state["selected"], [], ver)

            # Strict loopback host and token checks remain enforced.
            state["version"] = "2.6.4"
            marker.write_text(json.dumps({"url": f"http://127.0.0.1:{server.server_port}/#token={'x'*43}"}), encoding="utf-8")
            self.assertIsNone(_existing_panel(self.root))
            marker.write_text(json.dumps({"url": f"http://example.com:{server.server_port}/#token={token}"}), encoding="utf-8")
            self.assertIsNone(_existing_panel(self.root))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_first_selection_and_reuse(self):
        self.assertEqual(len(self.cli("init")["modules"]),7)
        self.assertFalse(list(self.root.iterdir()))
        self.cli("init","--modules","A","--dry-run")
        self.cli("init","--modules","B","--hosts","bad",code=2)
        self.assertFalse(list(self.root.iterdir()))
        self.cli("init","--modules","A","--name","Alpha","--handoffs","shared")
        self.assertEqual(set(p.name for p in self.root.iterdir()),{".zero-workflow","PROJECT_STATUS.md",".gitignore"})
        self.assertFalse((self.root/".zero-workflow/hosts").exists())
        self.cli("init-goals",code=2)
        self.cli("bind","--role","builder","--host","codex","--engine","native","--model","inherit",code=2)
        self.assertEqual(self.cli("doctor")["counts"]["warn"],0)
        self.cli("enable","5")
        self.cli("review","record","--summary","OK","--verdict","pass","--evidence","output")
        self.assertEqual(self.cli("review","list")[0]["reviewer"],"self")
        self.assertEqual(self.cli("configure")["config"]["handoff_mode"],"shared")
        other=self.root
        self.root=self.base/"another"
        self.root.mkdir()
        self.assertEqual(self.cli("modules")["previous"],[1,5])
        self.assertFalse(list(self.root.iterdir()))
        self.assertEqual(self.cli("init","--modules","reuse")["enabled"],[1,5])
        self.cli("profile","C")
        self.root=other
        self.assertEqual(self.cli("modules")["enabled"],[1,5])

    def test_independent_goals_and_hygiene(self):
        self.cli("init","--modules","2")
        self.assertFalse((self.root/"PROJECT_STATUS.md").exists())
        self.assertTrue((self.root/"PLAN.md").is_file())
        self.cli("confirm-goals",code=2)
        self.cli("enable","3")
        (self.root/"templates.md").touch()
        self.assertTrue(self.cli("hygiene-check")["passed"])
        (self.root/"scripts").mkdir()
        (self.root/"scripts/task.ts").write_text('import {t} from "../_scratch/test";')
        self.cli("hygiene-check",code=2)
        self.cli("configure","--level","loose")
        self.assertEqual(self.cli("hygiene-check")["counts"]["warn"],1)
        self.cli("disable","3")
        self.cli("hygiene-check",code=2)

    def test_legacy_explicit_backup_and_role_opt_in(self):
        old=init_project(self.root,name="legacy")
        self.assertTrue(self.cli("migrate")["dry_run"])
        target=self.root/".zero-workflow/config.json"
        self.assertEqual(json.loads(target.read_text()),old)
        self.cli("configure","--modules","B",code=2)
        result=self.cli("migrate","--modules","1+6","--confirm","--host","claude-code","--roles","reviewer")
        self.assertEqual(json.loads(Path(result["backup"]).read_text()),old)
        self.assertEqual([i.name for i in (self.root/".claude/agents").iterdir()],["zw-reviewer.md"])
        opts=["--host","claude-code","--role","reviewer"]
        self.cli("bind",*opts,"--engine","native","--model","inherit")
        self.cli("unbind",*opts)
        self.assertFalse(self.cli("dispatch",*opts,"--prompt","review","--dry-run")["dispatched"])
        self.cli("init","--modules","A","--hosts","codex")
        self.assertFalse(list((self.root/".claude/agents").glob("*.md")))
        self.cli("dispatch",*opts,"--prompt","review","--dry-run",code=2)
        self.cli("uninstall","--confirm")
        self.assertFalse((self.root/".agents/skills/zero-workflow/SKILL.md").exists())
        self.assertTrue((self.root/"PROJECT_STATUS.md").exists())

    def test_restore_configuration_preserves_records(self):
        old=init_project(self.root,name="legacy")
        self.cli("migrate","--modules","1","--confirm")
        self.cli("checkpoint","--id","x","--title","X","--goal","ship","--summary","done","--next","test")
        self.assertTrue(self.cli("restore-config")["dry_run"])
        self.cli("restore-config","--confirm")
        self.assertEqual(json.loads((self.root/".zero-workflow/config.json").read_text()),old)
        self.assertEqual(self.cli("resume","--id","x")["workstream"]["title"],"X")

    def test_experience_and_release(self):
        self.cli("init","--modules","4+7")
        save=["experience","save","--title","同步","--body","分开源和目标","--status","verified"]
        self.cli(*save,code=2)
        self.cli(*save,"--evidence","password=oops",code=2)
        row=self.cli(*save,"--evidence","isolated test")
        self.cli(*save,"--evidence","isolated test")
        self.assertEqual(len(self.cli("experience","list")),1)
        promote=["experience","promote","--id",row["id"]]
        self.cli(*promote,code=2)
        from zero_workflow.panel import perform
        from zero_workflow.errors import ZeroWorkflowError
        self.cli(*save,"--id",row["id"],"--evidence","updated")
        with self.assertRaises(ZeroWorkflowError):
            perform(self.root,dict(action="promote",root=str(self.root),confirm=True,id=row["id"],expected=row["revision"]))
        self.cli(*promote,"--confirm")
        self.cli("release","record","--artifact","v2","--summary","local","--rollback","v1","--evidence","passed")
        self.cli("disable","4")
        self.cli("experience","list",code=2)
        self.cli("enable","4")
        self.assertEqual(len(self.cli("experience","list","--query","同步")),2)
        self.root=self.base/"another"
        self.root.mkdir()
        self.cli("init","--modules","4")
        self.assertEqual([r["scope"] for r in self.cli("experience","list")],["personal"])
        self.assertFalse((self.root/".gitignore").exists())

    def test_dex_local_preferences_and_recent_folder(self):
        from zero_workflow.panel import perform, snapshot
        from zero_workflow.dex import handle_desktop
        from zero_workflow.config import local_data
        perform(None,dict(action="select",root=str(self.root)))
        self.assertEqual(snapshot(None)["projects"][0]["root"],str(self.root))
        handle_desktop(None, dict(action="appearance",dark=True))
        self.assertTrue(local_data("dex")["dark"])
        self.assertEqual(local_data("preferences"),{})
        self.assertFalse(list(self.root.iterdir()))

    def test_standalone_personal_library(self):
        from zero_workflow.records import save_lesson, lessons
        from zero_workflow.errors import ZeroWorkflowError
        fields=dict(title="例",body="多行",scope="personal",context="A\\nB",confirm=True)
        with self.assertRaises(ZeroWorkflowError):
            save_lesson(None,dict(fields,confirm=False))
        entry=save_lesson(None,fields)
        ref=dict(scope="personal",id=entry["id"],expected=entry["revision"],confirm=True)
        archived=save_lesson(None,ref,action="archive")
        self.assertEqual(lessons(None,scope="personal"),[])
        with self.assertRaises(ZeroWorkflowError):
            save_lesson(None,ref,action="restore")
        save_lesson(None,dict(ref,expected=archived["revision"]),action="restore")
        self.assertEqual(lessons(None,scope="personal")[0]["context"],fields["context"])

    def test_shared_panel_and_cli(self):
        opener = build_opener(ProxyHandler({}))
        with Panel(None) as server:
            threading.Thread(target=server.serve_forever,daemon=True).start()
            try:
                def request(path="/api/state",data=None,token=server.token):
                    req=Request(server.origin+path,headers={"X-Local-Token":token,"Content-Type":"application/json"},
                                data=json.dumps(data).encode() if data else None)
                    with opener.open(req,timeout=5) as r:
                        return json.load(r)
                with self.assertRaises(HTTPError) as rejected:
                    request(token="invalid")
                rejected.exception.close()
                self.assertEqual(request()["root"], "")
                with patch("zero_workflow.panel.pick_directory",return_value=""):
                    self.assertEqual(request("/api/action",dict(action="browse"))["root"], "")
                self.assertIsNone(server.root)
                with patch("zero_workflow.panel.pick_directory",return_value=str(self.root)):
                    self.assertEqual(request("/api/action",dict(action="browse"))["root"],str(self.root))
                self.assertFalse(request()["initialized"])
                self.assertFalse(list(self.root.iterdir()))
                request("/api/action",dict(action="configure",root=str(self.root),enabled=[1,2,3,4]))
                self.assertEqual(self.cli("modules")["enabled"],[1,2,3,4])
                revision=request()["revision"]
                self.cli("disable","2")
                with self.assertRaises(HTTPError) as stale:
                    request("/api/action",dict(action="configure",root=str(self.root),revision=revision,enabled=[7]))
                stale.exception.close()
                self.assertEqual(request()["enabled"],[1,3,4])
            finally:
                server.shutdown()
