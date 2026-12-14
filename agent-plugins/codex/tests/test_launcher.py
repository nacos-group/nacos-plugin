# Copyright 2026 Alibaba Group Holding Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Launcher selection and actual packaged entrypoint behavior without user state."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

SOURCE = Path(__file__).resolve().parents[1] / "scripts/launch.py"
spec = importlib.util.spec_from_file_location("plugin_launcher", SOURCE)
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class LauncherTests(unittest.TestCase):
    def test_old_or_broken_python_is_skipped_and_probes_are_isolated(self):
        with patch.object(launcher.subprocess, "run", side_effect=[
            subprocess.CompletedProcess([], 1, "", "missing tomllib"),
            subprocess.CompletedProcess([], 0, "[3, 11, 9]\n", ""),
        ]) as run:
            self.assertEqual(launcher.select_runtime(["old", "supported"]), ("supported", [3, 11, 9]))
            self.assertEqual(run.call_count, 2)
            self.assertEqual(run.call_args.args[0][:4], ["supported", "-I", "-S", "-c"])
            self.assertEqual(run.call_args.kwargs["timeout"], 5)

    def test_timeout_and_malformed_probe_do_not_claim_a_working_runtime(self):
        with patch.object(launcher.subprocess, "run", side_effect=[
            subprocess.TimeoutExpired("probe", 5), subprocess.CompletedProcess([], 0, "not JSON", ""),
            subprocess.CompletedProcess([], 0, "[3, 9, 6]", ""),
        ]):
            self.assertEqual(launcher.select_runtime(["hung", "broken", "old"]), (None, None))

    def test_missing_compatible_runtime_has_actionable_stderr_and_no_protocol_output(self):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(launcher, "candidates", return_value=[]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(launcher.main(["serve"]), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("Python 3.11+", err.getvalue())
        self.assertIn("--check-runtime", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_macos_missing_path_can_find_common_python_installation(self):
        with patch.object(launcher.sys, "platform", "darwin"), patch.object(launcher.sys, "executable", "/usr/bin/python3"), \
             patch.object(launcher.shutil, "which", return_value=None), \
             patch.object(launcher.os.path, "isfile", side_effect=lambda path: path in ("/usr/bin/python3", "/opt/homebrew/bin/python3")), \
             patch.object(launcher.os, "access", return_value=True):
            self.assertIn("/opt/homebrew/bin/python3", list(launcher.candidates()))

    def test_real_entrypoint_preserves_arguments_and_protocol_stdout(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            shutil.copy(SOURCE, folder / "launch.py")
            with zipfile.ZipFile(folder / launcher.RUNTIME, "w") as archive:
                archive.writestr("__main__.py", 'import json,sys; print(json.dumps({"args":sys.argv[1:]}))')
            result = subprocess.run([sys.executable, "-I", "-S", str(folder / "launch.py"), "--state-dir", str(folder / "state"), "status"],
                                    capture_output=True, text=True, timeout=20, check=True)
            self.assertEqual(json.loads(result.stdout)["args"], ["--state-dir", str(folder / "state"), "status"])
            self.assertEqual(result.stderr, "")
            ready = subprocess.run([sys.executable, "-I", "-S", str(folder / "launch.py"), "--check-runtime"],
                                   capture_output=True, text=True, timeout=20, check=True)
            self.assertEqual(json.loads(ready.stdout)["status"], "ready")

    def test_missing_archive_reports_complete_package_reinstallation(self):
        with tempfile.TemporaryDirectory() as folder:
            shutil.copy(SOURCE, Path(folder) / "launch.py")
            result = subprocess.run([sys.executable, "-I", "-S", str(Path(folder) / "launch.py"), "serve"],
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, "")
            self.assertIn("complete verified plugin package", result.stderr)
