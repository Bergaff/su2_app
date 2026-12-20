import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import build_exe


class BuildTests(unittest.TestCase):
    def test_check_and_failures_leave_dist_untouched(self):
        for failure in (False, True):
            with self.subTest(failure=failure), patch.object(sys, "argv", ["build_exe.py", "--check", "--with-mesh"]), \
                    patch.object(build_exe, "prepare_environment") as prepare, \
                    patch.object(build_exe, "_prepare_dist") as clean, \
                    patch.object(build_exe.subprocess, "run") as run, contextlib.redirect_stdout(io.StringIO()):
                if failure:
                    sys.argv.remove("--check")
                    prepare.side_effect = SystemExit(1)
                    with self.assertRaises(SystemExit):
                        build_exe.build()
                else:
                    build_exe.build()
                self.assertTrue(prepare.call_args.args[1])
                clean.assert_not_called()
                run.assert_not_called()

    def test_failed_probe_is_logged(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ), \
                patch.object(build_exe.subprocess, "Popen") as popen, contextlib.redirect_stdout(io.StringIO()):
            process = popen.return_value.__enter__.return_value
            process.stdout = ["Ошибка DLL\n"]
            process.wait.side_effect = [0, 1]
            with self.assertRaises(SystemExit):
                build_exe.prepare_environment(root, True)
            install, probe = [call.args[0] for call in popen.call_args_list]
            self.assertEqual(install[:3], [sys.executable, "-m", "pip"])
            self.assertIn("requirements-mesh.txt", install)
            self.assertEqual(probe[0], sys.executable)
            self.assertIn("ui.main_window", probe[-1])
            self.assertIn("Ошибка DLL", Path(root, "build_prepare.log").read_text(encoding="utf-8"))
