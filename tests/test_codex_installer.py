"""Installer updates preserve running runtimes and the previous plugin payload."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location("codex_installer_fixture", SCRIPTS / "install_codex_plugin.py")
installer = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules), patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    setup_spec = importlib.util.spec_from_file_location("setup", SCRIPTS / "setup.py")
    setup_module = importlib.util.module_from_spec(setup_spec)
    sys.modules["setup"] = setup_module
    setup_spec.loader.exec_module(setup_module)
    spec.loader.exec_module(installer)


class CodexInstallerTests(unittest.TestCase):
    def test_reuse_dependencies_updates_runtime_without_selecting_skip_runtime(self):
        with patch.object(installer, "install_runtime") as setup, patch.object(
            installer, "_codex_command", side_effect=RuntimeError("stop before plugin installation")
        ):
            with self.assertRaisesRegex(RuntimeError, "stop before"):
                installer.install_plugin(reuse_dependencies=True)
        setup.assert_called_once_with(reuse_dependencies=True)

    def test_conflicting_runtime_options_are_rejected_before_installation(self):
        with patch.object(installer, "install_runtime") as setup:
            with self.assertRaisesRegex(ValueError, "cannot be combined"):
                installer.install_plugin(skip_runtime=True, reuse_dependencies=True)
            with patch.object(sys, "argv", ["install_codex_plugin.py", "--skip-runtime", "--reuse-dependencies"]), \
                 contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                installer.main()
        self.assertEqual(2, caught.exception.code)
        setup.assert_not_called()

    def test_replacing_plugin_keeps_previous_and_older_backups(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            target, staged = parent / "plugin", parent / "staged"
            target.mkdir()
            staged.mkdir()
            (target / "old.txt").write_text("old")
            (staged / "new.txt").write_text("new")
            previous = parent / ".plugin.previous"
            previous.mkdir()
            backup = installer._replace_plugin(staged, target, parent)
            self.assertTrue((backup / "old.txt").is_file())
            self.assertTrue((target / "new.txt").is_file())
            self.assertTrue(previous.is_dir())

    def test_skip_runtime_does_not_run_setup_and_keeps_plugin_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            python.parent.mkdir(parents=True)
            python.touch()
            target = root / "codex-marketplace/plugins" / installer.PLUGIN_NAME
            target.mkdir(parents=True)
            (target / "old.txt").write_text("old")
            with patch.object(installer, "runtime_root", return_value=root), patch.object(
                installer, "install_runtime"
            ) as setup, patch.object(installer.subprocess, "run") as probe, patch.object(
                installer, "_codex_command", return_value="codex"
            ), patch.object(installer, "_marketplace_roots", return_value={}), patch.object(
                installer, "_plugin_payload", side_effect=lambda path: (path / "new.txt").write_text("new")
            ), patch.object(installer, "_run_codex", return_value=SimpleNamespace(stdout="{}")), contextlib.redirect_stdout(io.StringIO()):
                result = installer.install_plugin(skip_runtime=True)
            setup.assert_not_called()
            self.assertEqual([str(python), "-c", "import mcp, keyring, pymysql"], probe.call_args.args[0])
            self.assertTrue(result["runtime_reused"])
            self.assertTrue((Path(result["previous_plugin_backup"]) / "old.txt").is_file())

    def test_conflicting_marketplace_is_rejected_before_payload_replacement(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            installer, "runtime_root", return_value=Path(directory)
        ), patch.object(installer, "install_runtime"), patch.object(
            installer, "_codex_command", return_value="codex"
        ), patch.object(installer, "_marketplace_roots", return_value={installer.MARKETPLACE_NAME: Path(directory) / "other"}), patch.object(
            installer, "_replace_plugin"
        ) as replace:
            with self.assertRaisesRegex(RuntimeError, "already points"):
                installer.install_plugin()
            replace.assert_not_called()


class RuntimeDependencyReuseTests(unittest.TestCase):
    @contextlib.contextmanager
    def runtime_fixture(self, *, environment_exists=True, dependency_failure=False):
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            root = Path(directory)
            python = setup_module._venv_python(root)
            if environment_exists:
                python.parent.mkdir(parents=True)
                python.touch()
            stack.enter_context(patch.object(setup_module, "runtime_root", return_value=root))
            stack.enter_context(patch.object(setup_module, "_node_runtime", return_value=("node", "v22.0.0")))
            stack.enter_context(patch.object(setup_module, "_command", return_value="npm"))
            run = stack.enter_context(patch.object(setup_module, "_run"))
            if dependency_failure:
                run.side_effect = subprocess.CalledProcessError(1, [str(python), "-c", "import mcp, keyring, pymysql"])
            cli = stack.enter_context(patch.object(setup_module, "_install_cli", return_value=(root / "cpm-cli/version", "version")))
            look = stack.enter_context(patch.object(setup_module, "_install_look_runtime", return_value=root / "look-runtime/version"))
            shim = stack.enter_context(patch.object(setup_module, "_install_global_cpm", return_value=(root / "cpm.cmd", True)))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            yield SimpleNamespace(root=root, python=python, run=run, cli=cli, look=look, shim=shim)

    def test_existing_dependencies_are_checked_without_changing_the_python_environment(self):
        with self.runtime_fixture() as fixture:
            result = setup_module.install_runtime(reuse_dependencies=True)
            self.assertEqual([str(fixture.python), "-c", "import mcp, keyring, pymysql"], fixture.run.call_args_list[0].args[0])
            self.assertFalse(any("pip" in call.args[0] or "venv" in call.args[0] for call in fixture.run.call_args_list))
            fixture.cli.assert_called_once_with(fixture.root, "npm")
            fixture.look.assert_called_once_with(fixture.root, "version")
            fixture.shim.assert_called_once()
            self.assertTrue(result["dependencies_reused"])

    def test_missing_environment_is_reported_before_installing_runtime_files(self):
        with self.runtime_fixture(environment_exists=False) as fixture:
            with self.assertRaisesRegex(RuntimeError, "requires an existing Look Python environment"):
                setup_module.install_runtime(reuse_dependencies=True)
            fixture.run.assert_not_called()
            fixture.cli.assert_not_called()

    def test_missing_dependencies_are_reported_before_installing_runtime_files(self):
        with self.runtime_fixture(dependency_failure=True) as fixture:
            with self.assertRaisesRegex(RuntimeError, "dependencies are incomplete"):
                setup_module.install_runtime(reuse_dependencies=True)
            fixture.cli.assert_not_called()
            fixture.look.assert_not_called()


if __name__ == "__main__":
    unittest.main()
