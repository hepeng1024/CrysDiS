"""Desktop bootstrap must not initialize scientific modules in frozen children."""
import ast
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import CrysDiS_startup as startup


ROOT = Path(__file__).resolve().parents[1]


class StartupTests(unittest.TestCase):
    def test_early_dispatch_precedes_scientific_imports(self):
        tree = ast.parse((ROOT / "CrysDiS.py").read_text())
        self.assertEqual(tree.body[0].module, "__future__")
        bootstrap = tree.body[1]
        self.assertIsInstance(bootstrap, ast.If)
        self.assertIn("multiprocessing.freeze_support()", ast.unparse(bootstrap))
        code = compile(ast.Module(body=tree.body[:2], type_ignores=[]), "bootstrap", "exec")
        with patch("multiprocessing.freeze_support", side_effect=SystemExit(0)) as dispatch:
            with self.assertRaises(SystemExit):
                exec(code, {"__name__": "__main__"})
            dispatch.assert_called_once()

    def test_hosted_import_does_not_create_logs(self):
        with tempfile.TemporaryDirectory() as root:
            env = dict(os.environ, XDG_STATE_HOME=root, CRYSDIS_DESKTOP="0")
            subprocess.run([sys.executable, "-c", "import CrysDiS_startup as s; s.initialize(); assert s._log_path is None"],
                           cwd=ROOT, env=env, check=True)
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_desktop_logs_uncaught_exception_without_science(self):
        with tempfile.TemporaryDirectory() as root:
            env = dict(os.environ, XDG_STATE_HOME=root, CRYSDIS_DESKTOP="1")
            result = subprocess.run([sys.executable, "-c", "import sys; import CrysDiS_startup as s; "
                                     "s.initialize(); assert 'numpy' not in sys.modules; "
                                     "assert 'nicegui' not in sys.modules; raise RuntimeError('test failure')"],
                                    cwd=ROOT, env=env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            logs = list(Path(root).rglob("startup-*.log"))
            self.assertEqual(len(logs), 1)
            self.assertIn("test failure", logs[0].read_text())
            self.assertIn("v0.3.0", logs[0].read_text())

    def test_external_library_path_uses_pre_launcher_value(self):
        with patch.object(sys, "frozen", True, create=True), patch.object(sys, "platform", "linux"):
            with patch.dict(os.environ, {"LD_LIBRARY_PATH": "/bundle", "LD_LIBRARY_PATH_ORIG": "/also-bundle",
                                        "CRYSDIS_SYSTEM_LIBRARY_PATH": ""}):
                self.assertNotIn("LD_LIBRARY_PATH", startup.external_environment())
            with patch.dict(os.environ, {"CRYSDIS_SYSTEM_LIBRARY_PATH": "/system"}):
                self.assertEqual(startup.external_environment()["LD_LIBRARY_PATH"], "/system")

    def test_native_success_requires_shown_and_loaded(self):
        from nicegui.native import native_mode
        callbacks = {}
        app = SimpleNamespace(native=SimpleNamespace(on=lambda name, callback: callbacks.update({name: callback})),
                              on_shutdown=Mock())
        with patch.object(native_mode, "_open_window"), patch.object(startup.threading, "Thread") as thread:
            startup.configure_native(app)
            with patch.object(startup, "show_failure") as failure, patch.object(startup, "ready") as ready:
                callbacks["shown"]()
                ready.assert_not_called()
                callbacks["loaded"]()
                ready.assert_called_once()
                thread.call_args.kwargs["target"]()
                failure.assert_not_called()
        if hasattr(native_mode, "_crysdis_original_open_window"):
            del native_mode._crysdis_original_open_window

    def test_browser_opener_has_clean_environment(self):
        with patch("urllib.request.urlopen"), patch.object(startup.shutil, "which", return_value="/usr/bin/xdg-open"), \
                patch.object(startup, "external_environment", return_value={"PATH": "/usr/bin"}), \
                patch.object(startup.subprocess, "run") as run:
            startup.open_linux_browser("http://127.0.0.1:8123")
            run.assert_called_once_with(["/usr/bin/xdg-open", "http://127.0.0.1:8123"],
                                        env={"PATH": "/usr/bin"}, check=False)

    def test_native_worker_exception_is_reported_and_wrapper_restored(self):
        from nicegui.native import native_mode
        import webview
        original = webview.create_window
        with patch.object(native_mode, "_open_window", side_effect=RuntimeError("backend failed")), \
                patch.object(startup, "initialize"), patch.object(startup, "show_failure") as failure, \
                self.assertLogs("crysdis.startup", level="ERROR"):
            with self.assertRaisesRegex(RuntimeError, "backend failed"):
                startup.native_window_worker()
            failure.assert_called_once()
            self.assertIs(webview.create_window, original)

    def test_recovery_prompt_is_offered_only_once_per_run(self):
        with tempfile.TemporaryDirectory() as root, patch.object(startup, "_log_path", Path(root) / "startup.log"), \
                patch.dict(os.environ, {"CRYSDIS_STARTUP_RUN": "123-456"}), \
                patch.object(startup.subprocess, "run") as run, self.assertLogs("crysdis.startup", level="ERROR"):
            self.assertTrue(startup.show_failure("Test failure"))
            self.assertFalse(startup.show_failure("Duplicate failure"))
            run.assert_called_once()

    def test_hosted_main_keeps_server_only_behavior(self):
        import CrysDiS as c
        with patch.dict(os.environ, {"RENDER": "true", "PORT": "8123", "CRYSDIS_DESKTOP": "0"}), \
                patch.object(c.ui, "run") as run, patch.object(startup, "configure_native") as configure:
            c.main()
            self.assertEqual(run.call_args.kwargs["host"], "0.0.0.0")
            self.assertEqual(run.call_args.kwargs["port"], 8123)
            self.assertFalse(run.call_args.kwargs["show"])
            configure.assert_not_called()


if __name__ == "__main__":
    unittest.main()
