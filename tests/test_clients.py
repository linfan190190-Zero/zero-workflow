"""The Zero Dex dashboard must stay passive until an explicit launch."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from zero_workflow import clients as dex
from zero_workflow.errors import ZeroWorkflowError


class ClientTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / "project & misc"
        self.root.mkdir()
        for p in (patch.object(Path, "home", return_value=self.home),
                  patch.dict(os.environ, PATH=str(self.root), ProgramFiles=str(self.home / "apps"),
                             CODEX_HOME=str(self.home / ".codex"), CLAUDE_CONFIG_DIR=str(self.home / ".claude"))):
            p.start()
            self.addCleanup(p.stop)

    def put(self, path, text=""):
        file = self.home / path
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_text(text, encoding="utf8")
        return file

    @patch.object(dex, "_windows_processes", return_value=None)
    @patch.object(dex, "_locations", return_value=(None, None))
    @patch.object(dex.subprocess, "Popen")
    def test_cache_is_not_running_or_installed(self, popen, *_):
        self.put(".codex/models_cache.json", '{"models":[{"slug":"test-model"}]}')
        self.put(".gemini/antigravity-cli/settings.json", '{"model":"test-agy"}')
        rows = dex.clients()
        self.assertEqual([row["models"] for row in rows], [["test-model"], [], ["test-agy"]])
        self.assertTrue(all(not row["installed"] and row["running"] is None for row in rows))
        with self.assertRaises(ZeroWorkflowError):
            dex.launch_client(0)
        popen.assert_not_called()

    @patch.object(dex.subprocess, "Popen")
    def test_no_arbitrary_launch(self, popen):
        for bad in (-1, 3, True, 1.0, "0", "codex.exe", None, ["1"]):
            with self.assertRaises(ZeroWorkflowError):
                dex.launch_client(bad)
        popen.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows MSIX launcher")
    @patch.object(dex.subprocess, "Popen")
    @patch.object(dex, "_msix_installed", return_value=True)
    @patch.object(dex, "_windows_processes", return_value={
        r"c:\program files\windowsapps\openai.codex_26.1215.0_x64__2p2nqsd0c76g0\app\chatgpt.exe"})
    def test_detect_and_launch_windows(self, processes, package, popen):
        (self.home / "AppData/Local/Microsoft/WindowsApps/OpenAI.Codex_2p2nqsd0c76g0").mkdir(parents=True)
        agy = self.put("AppData/Local/Programs/Antigravity/Antigravity.exe")
        claude = self.put("AppData/Roaming/npm/node_modules/@anthropic-ai/claude-code/bin/claude.exe")
        self.put(self.root / "claude.exe")
        processes.return_value.add(str(claude).lower())
        rows = dex.clients()
        self.assertEqual([r["running"] for r in rows], [True, False, False])
        self.assertEqual([r["desktop"] for r in rows], [True, False, True])
        dex.launch_client(0, self.root)
        cmd = popen.call_args.args[0]
        self.assertEqual(Path(cmd[0]).name, "explorer.exe")
        self.assertEqual(cmd[1:], [r"shell:AppsFolder\OpenAI.Codex_2p2nqsd0c76g0!App"])
        self.assertFalse(rows[1]["installed"])
        self.assertTrue(rows[1]["cli_running"])
        self.assertEqual(rows[1]["path"], "")
        self.assertEqual(rows[1]["cli_path"], str(claude))
        self.assertEqual(rows[0]["desktop_auth"]["state"], "unknown")
        with self.assertRaises(ZeroWorkflowError):
            dex.launch_client(1, self.root)
        self.assertFalse(popen.call_args.kwargs["shell"])
        self.assertEqual(popen.call_args.kwargs["cwd"], str(self.home))
        dex.launch_client(2, self.root)
        self.assertEqual(popen.call_args.args[0], [str(agy)])
        with self.assertRaises(ZeroWorkflowError):
            dex.launch_client(2, agy.parent)
        self.assertEqual(popen.call_count, 2)

        # The bundled CLI executable can outlive the desktop window.
        processes.return_value = {
            r"c:\program files\windowsapps\openai.codex_26.1215.0_x64__2p2nqsd0c76g0\app\resources\codex.exe"
        }
        self.assertFalse(dex.clients()[0]["desktop_running"])

    @patch.object(dex, "_locations", return_value=(None, Path("cli")))
    @patch.object(dex.subprocess, "Popen")
    def test_cli_never_substitutes_for_desktop(self, popen, _):
        for client in range(3):
            with self.assertRaises(ZeroWorkflowError):
                dex.launch_client(client)
        popen.assert_not_called()
