"""Exercise the project role transaction and real dispatch path with a local fake runner."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from zero_workflow import collaboration
from zero_workflow.bindings import load_bindings
from zero_workflow.config import configure, menu
from zero_workflow.dex import preferences
from zero_workflow.errors import ZeroWorkflowError
from zero_workflow.dispatch import dispatch_worker


class CollaborationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "项目"
        self.root.mkdir()
        env = patch.dict(os.environ, ZERO_WORKFLOW_HOME=str(base/"home"))
        env.start()
        self.addCleanup(env.stop)
        configure(self.root,[6],{"host":"codex"})
        self.slot = dict(role="reviewer", engine="agy-cli",model="test-model",effort="high")

    def test_binding_failure_rolls_back_activation(self):
        revision=menu(self.root)["revision"]
        with self.assertRaises(ZeroWorkflowError):
            collaboration.assign(self.root,{**self.slot,"model":"-invalid"})
        self.assertEqual(menu(self.root)["revision"],revision)
        self.assertEqual(menu(self.root)["settings"]["roles"],[])
        self.assertFalse(load_bindings("codex",self.root)["slots"]["reviewer"]["model"])
        self.assertFalse((self.root/".agents/skills/zero-workflow/scripts/src/zero_workflow/accounts").exists())

    def test_explicit_test_ignores_old_preferences_and_uses_empty_directory(self):
        preferences(models={"2":"stale"})
        collaboration.assign(self.root,dict(self.slot,effort=""))
        request=dict(self.slot,root=str(self.root),revision=menu(self.root)["revision"],effort="")
        with patch("zero_workflow.clients._locations",return_value=(None,Path(sys.executable))), \
             patch("zero_workflow.dispatch._run_subprocess_tree") as run:
            collaboration.test_role(self.root,request)
            run.assert_not_called()
            self.assertEqual(collaboration.recent_runs(self.root),[])
            def fake(cmd,**kw):
                self.assertNotIn("--effort",cmd)
                self.assertIn("--sandbox",cmd)
                self.assertFalse(list(Path(kw["cwd"]).iterdir()))
                return subprocess.CompletedProcess(cmd,0,json.dumps(dict(response="DEX-OK 1 行")),"")
            run.side_effect=fake
            result=collaboration.test_role(self.root,dict(request,confirm=True))
            self.assertTrue(result["ok"])
            self.assertIn("DEX-OK",result["runs"][0]["summary"])
            request["model"]="different"
            with self.assertRaises(ZeroWorkflowError):
                collaboration.test_role(self.root,dict(request,confirm=True))
            run.assert_called_once()

    def test_result_history_does_not_capture_prompt_or_secrets(self):
        collaboration.assign(self.root,self.slot)
        configure(self.root,[6],dict(policy="fixed",stages=dict(reviewer="verification")))
        self.assertEqual(menu(self.root)["settings"]["stages"],{"reviewer":"verification"})
        def fake(cmd,**kw):
            return subprocess.CompletedProcess(cmd,0,json.dumps(dict(response="password=PRIVATE_VALUE")),"")
        dispatch_worker(self.root,"codex","reviewer","PRIVATE_PROMPT",runner=fake,
                        binary_override=sys.executable,task_title="检查样例")
        rows=collaboration.recent_runs(self.root)
        self.assertEqual(rows[0]["title"],"检查样例")
        self.assertNotIn("PRIVATE",json.dumps(rows))
