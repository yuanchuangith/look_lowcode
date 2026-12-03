from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from gxp_core.cpm_config import CpmConfig, cpm_status_path
from gxp_core.cpm_runner import CpmRefreshManager, _FileLock


def completed(args: list[str], payload: dict, code: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args, code, stdout=json.dumps(payload, ensure_ascii=False) + "\n", stderr="")


class CpmRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        # Test snapshots are explicit fixtures, never the developer's active
        # project generation or real platform connection.
        self.addCleanup(patch.stopall)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        patch.dict(os.environ, {"LOCALAPPDATA": temporary.name}).start()
        patch("gxp_core.cpm_runner.bind_cpm_cache", side_effect=lambda config: config).start()

    def _fixture(self, root: Path) -> CpmConfig:
        cli_root = root / "cpm-cli" / "0.3.1"
        cli = cli_root / "dist" / "cli.js"
        cli.parent.mkdir(parents=True)
        cli.write_text("", encoding="utf-8")
        (cli_root / "package.json").write_text('{"version":"0.3.1"}', encoding="utf-8")
        node = root / "node.exe"
        node.write_text("", encoding="utf-8")
        snapshot = root / "snapshot"
        page = snapshot / "pages" / "page-a"
        (snapshot / ".cpm").mkdir(parents=True)
        (snapshot / ".cpm" / "config.json").write_text("{}", encoding="utf-8")
        page.mkdir(parents=True)
        (snapshot / "manifest.json").write_text("{}", encoding="utf-8")
        (page / "page-meta.json").write_text(
            json.dumps({"version": 1, "route": "/a", "id": "id-a", "outId": "out-a", "name": "A", "dir": "pages/page-a", "componentTypes": [], "eventSubscriptions": []}),
            encoding="utf-8",
        )
        (snapshot / "old-marker.txt").write_text("old", encoding="utf-8")
        return CpmConfig(
            platform_url="https://cpm.example",
            account="tester",
            node_path=str(node.resolve()),
            cli_path=str(cli.resolve()),
            snapshot_dir=str(snapshot.resolve()),
            timeout_seconds=3,
        )

    def test_auth_expiry_logs_in_once_and_password_never_enters_arguments_or_status(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._fixture(root)
            calls: list[tuple[list[str], dict[str, str]]] = []
            success = {"ok": True, "mode": "page", "page": {"route": "/a"}, "counts": {}, "changes": {}, "failures": [], "health": {}, "durationMs": 1, "error": None}

            def fake_run(args: list[str], env: dict[str, str], timeout: float):
                calls.append((args, env))
                if "login" in args:
                    return subprocess.CompletedProcess(args, 0, stdout="logged in", stderr="")
                pulls = sum(1 for previous, _ in calls if "pull" in previous)
                if pulls == 1:
                    return completed(args, {"ok": False, "error": {"code": "AUTH_EXPIRED", "message": "expired"}}, 1)
                return completed(args, success)

            with patch.dict(os.environ, {"LOCALAPPDATA": str(root / "local")}, clear=False), patch(
                "gxp_core.cpm_runner.get_cpm_password", return_value="top-secret"
            ), patch.object(CpmRefreshManager, "_run", side_effect=fake_run):
                report = CpmRefreshManager(config).refresh(force=True, page_identifier="/a")
                status_text = cpm_status_path(config).read_text(encoding="utf-8")

            self.assertTrue(report["ok"], report)
            self.assertEqual(["pull", "login", "pull"], ["login" if "login" in args else "pull" for args, _ in calls])
            for args, env in calls:
                self.assertNotIn("top-secret", args)
                self.assertEqual(env["CPM_PASSWORD"], "top-secret")
                self.assertEqual(env["CPM_ACCOUNT"], "tester")
            self.assertNotIn("top-secret", status_text)

    def test_timeout_keeps_old_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._fixture(root)
            with patch.dict(os.environ, {"LOCALAPPDATA": str(root / "local")}, clear=False), patch(
                "gxp_core.cpm_runner.get_cpm_password", return_value="top-secret"
            ), patch.object(
                CpmRefreshManager,
                "_run",
                side_effect=subprocess.TimeoutExpired(cmd="node", timeout=3),
            ):
                report = CpmRefreshManager(config).refresh(force=True, page_identifier="/a")
            self.assertFalse(report["ok"])
            self.assertEqual("REFRESH_TIMEOUT", report["error"]["code"])
            self.assertEqual("old", (Path(config.snapshot_dir) / "old-marker.txt").read_text(encoding="utf-8"))

    def test_access_denied_does_not_relogin_or_replace_the_previous_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = self._fixture(Path(directory))
            denied = {"ok": False, "error": {"code": "PLATFORM_ACCESS_DENIED",
                      "message": "Platform denied access (HTTP 403)", "details": {"http_status": 403}}}
            with patch("gxp_core.cpm_runner.get_cpm_password", return_value="synthetic-password"), \
                 patch.object(CpmRefreshManager, "_run", side_effect=lambda args, env, timeout: completed(args, denied, 1)) as run, \
                 patch.object(CpmRefreshManager, "_login", side_effect=AssertionError("403 must not trigger reauthentication")):
                result = CpmRefreshManager(config).refresh(force=True)
            self.assertFalse(result["ok"])
            self.assertEqual(1, run.call_count)
            self.assertIn("PLATFORM_ACCESS_DENIED", result["error"]["message"])
            self.assertNotIn("AUTH_EXPIRED", result["error"]["message"])
            self.assertNotIn("synthetic-password", json.dumps(result))
            self.assertEqual("old", (Path(config.snapshot_dir) / "old-marker.txt").read_text(encoding="utf-8"))

    def test_snapshot_commit_removes_previous_with_long_nested_paths(self) -> None:
        from gxp_core.cpm_runner import _filesystem_path
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot"
            snapshot.mkdir()
            (snapshot / "old-marker.txt").write_text("old", encoding="utf-8")
            backup = root / ".snapshot.previous"
            nested = backup
            for index in range(6):
                nested /= f"directory-{index}-" + ("x" * 38)
            os.makedirs(_filesystem_path(nested), exist_ok=True)
            long_file = nested / ("page-" + "y" * 50 + ".json")
            with open(_filesystem_path(long_file), "w", encoding="utf-8") as stream:
                stream.write("old")
            work = root / "refresh-work"
            work.mkdir()
            (work / "new-marker.txt").write_text("new", encoding="utf-8")

            CpmRefreshManager._commit_snapshot(snapshot, work)

            self.assertEqual("new", (snapshot / "new-marker.txt").read_text(encoding="utf-8"))
            self.assertFalse(backup.exists())

    def test_single_page_refresh_copies_long_paths_and_preserves_other_resources(self) -> None:
        from gxp_core.cpm_runner import _filesystem_path
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._fixture(root)
            relative = Path("interfaces")
            for index in range(6):
                relative /= f"directory-{index}-" + ("测" * 38)
            relative /= "用户管理API文档.json"
            original = Path(config.snapshot_dir) / relative
            os.makedirs(_filesystem_path(original.parent), exist_ok=True)
            with open(_filesystem_path(original), "w", encoding="utf-8") as stream:
                stream.write('{"preserve": true}')

            def pull(work, mode, page, env, timeout, password):
                self.assertEqual((mode, page), ("page", "/a"))
                with open(_filesystem_path(work / relative), encoding="utf-8") as stream:
                    self.assertEqual(json.load(stream), {"preserve": True})
                return {"ok": True, "mode": "page", "failures": [], "error": None}

            try:
                with patch("gxp_core.cpm_runner.get_cpm_password", return_value="synthetic-password"), \
                     patch.object(CpmRefreshManager, "_pull", side_effect=pull):
                    result = CpmRefreshManager(config).refresh(force=True, page_identifier="/a")
                self.assertTrue(result["ok"], result)
                with open(_filesystem_path(original), encoding="utf-8") as stream:
                    self.assertEqual(json.load(stream), {"preserve": True})
                self.assertFalse(list(root.glob(".cpm-refresh-*")))
            finally:
                import shutil
                shutil.rmtree(_filesystem_path(Path(config.snapshot_dir)))

    def test_explicit_login_url_uses_native_login_and_preserves_cli_binding(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = replace(self._fixture(Path(directory)), login_url="https://cpm.example/custom/auth",
                             app_id="fixture-app", site_out_id="fixture-site")
            root = Path(directory) / "work"
            with patch("gxp_project_context.platform_auth.request_login", return_value="synthetic-token") as login, \
                 patch.object(CpmRefreshManager, "_run", side_effect=AssertionError("Custom login uses native HTTP")):
                CpmRefreshManager(config)._login(root, {}, 3, "synthetic-password")
            login.assert_called_once_with(config.login_url, config.account, "synthetic-password", timeout=3)
            binding = json.loads((root / ".cpm" / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(config.platform_url, binding["url"])
            self.assertEqual("fixture-app", binding["appId"])
            self.assertEqual("fixture-site", binding["siteOutId"])
            self.assertEqual(config.login_url, binding["loginUrl"])
            token = json.loads((root / ".cpm" / "token.json").read_text(encoding="utf-8"))
            self.assertEqual("synthetic-token", token["token"])
            self.assertNotIn("synthetic-password", json.dumps(binding))

    def test_clearing_custom_login_link_requires_fresh_authentication(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = self._fixture(Path(directory))
            native = Path(config.snapshot_dir) / ".cpm" / "config.json"
            native.write_text(json.dumps({"url": config.platform_url, "apiPrefix": config.api_prefix,
                                          "loginUrl": "https://cpm.example/custom/auth"}), encoding="utf-8")
            with patch("gxp_core.cpm_runner.get_cpm_password", return_value="synthetic-password"), \
                 patch.object(CpmRefreshManager, "_login", side_effect=RuntimeError("Stop after observing reauthentication")) as login:
                CpmRefreshManager(config).refresh(force=True)
            login.assert_called_once()

    def test_success_timestamp_drives_ttl_without_using_manifest_pulled_at(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._fixture(root)
            status_path = root / "local" / "GxpLowcodeReadonly" / "cpm-refresh-status.json"
            status_path.parent.mkdir(parents=True)
            status_path.write_text(
                json.dumps({"version": 1, "full": {"last_completed_at": "2999-01-01T00:00:00Z", "report": {"failures": []}}, "pages": {}}),
                encoding="utf-8",
            )
            # manifest time is deliberately unrelated; status success time is the TTL authority.
            (Path(config.snapshot_dir) / "manifest.json").write_text('{"pulledAt":"2000-01-01T00:00:00Z"}', encoding="utf-8")
            with patch.dict(os.environ, {"LOCALAPPDATA": str(root / "local")}, clear=False), patch.object(
                CpmRefreshManager, "refresh", side_effect=AssertionError("fresh snapshot must not refresh")
            ):
                result = CpmRefreshManager(config).ensure_fresh("/a")
            self.assertTrue(result["skipped"])

    def test_missing_page_metadata_selects_full_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._fixture(root)
            (Path(config.snapshot_dir) / "pages" / "page-a" / "page-meta.json").unlink()
            calls: list[list[str]] = []
            success = {"ok": True, "mode": "full", "page": None, "counts": {}, "changes": {}, "failures": [], "health": {}, "durationMs": 1, "error": None}

            def fake_run(args: list[str], env: dict[str, str], timeout: float):
                calls.append(args)
                return completed(args, success)

            with patch.dict(os.environ, {"LOCALAPPDATA": str(root / "local")}, clear=False), patch(
                "gxp_core.cpm_runner.get_cpm_password", return_value="top-secret"
            ), patch.object(CpmRefreshManager, "_run", side_effect=fake_run):
                report = CpmRefreshManager(config).refresh(force=True, page_identifier="/a")
            self.assertTrue(report["ok"])
            pull_args = next(args for args in calls if "pull" in args)
            self.assertNotIn("--page", pull_args)
            self.assertEqual("full", report["refresh_mode"])

    def test_cross_process_lock_has_bounded_wait(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            lock_path = Path(directory) / "refresh.lock"
            with _FileLock(lock_path, 1):
                started = time.monotonic()
                with self.assertRaises(TimeoutError):
                    with _FileLock(lock_path, 0.1):
                        pass
                self.assertLess(time.monotonic() - started, 1)

    def test_duplicate_refresh_reports_active_lock_without_using_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = self._fixture(Path(directory))
            from gxp_core.cpm_config import cpm_lock_path
            with _FileLock(cpm_lock_path(config), 1), patch("gxp_core.cpm_runner.get_cpm_password") as secret:
                result = CpmRefreshManager(config).refresh(force=True)
            self.assertEqual("refresh_in_progress", result["status"])
            self.assertEqual("CPM_REFRESH_IN_PROGRESS", result["error"]["code"])
            secret.assert_not_called()

    def test_online_token_validation_uses_whoami_without_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._fixture(root)
            result = subprocess.CompletedProcess(
                [config.node_path, config.cli_path, "whoami"],
                0,
                stdout="token valid\n",
                stderr="",
            )
            with patch.object(CpmRefreshManager, "_run", return_value=result) as runner:
                report = CpmRefreshManager(config).validate_token()
            self.assertTrue(report["token_valid"])
            args, env, timeout = runner.call_args.args
            self.assertIn("whoami", args)
            self.assertNotIn("CPM_PASSWORD", env)
            self.assertLessEqual(timeout, 30)

    def test_online_token_validation_reports_invalid_exit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._fixture(root)
            result = subprocess.CompletedProcess(
                [config.node_path, config.cli_path, "whoami"],
                1,
                stdout="token expired\n",
                stderr="",
            )
            with patch.object(CpmRefreshManager, "_run", return_value=result):
                report = CpmRefreshManager(config).validate_token()
            self.assertFalse(report["token_valid"])
            self.assertEqual("TOKEN_INVALID", report["error"]["code"])


if __name__ == "__main__":
    unittest.main()
