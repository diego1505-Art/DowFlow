import _bootstrap  # noqa: F401  (puts the project root on sys.path)

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ELECTRON_ROOT = PROJECT_ROOT / "desktop" / "liner" / "electron"


class ElectronDesktopTokenTests(unittest.TestCase):
    def setUp(self):
        # This suite covers the standalone Music backend, not central mode.
        # create_local_server() sets DOWFLOW_CENTRAL_MODE process-wide in the
        # tests that run before this one, and in central mode the read-only
        # /api/status page is deliberately reachable without a desktop token.
        self.central_mode = os.environ.pop("DOWFLOW_CENTRAL_MODE", None)
        self.token_patch = patch.dict(
            os.environ,
            {"DOWFLOW_DESKTOP_TOKEN": "test-electron-token"},
        )
        self.token_patch.start()
        self.client = app.test_client()

    def tearDown(self):
        self.token_patch.stop()
        if self.central_mode is not None:
            os.environ["DOWFLOW_CENTRAL_MODE"] = self.central_mode

    def test_health_check_rejects_missing_token(self):
        response = self.client.get("/api/status")
        self.assertEqual(response.status_code, 403)

    def test_health_check_rejects_incorrect_token(self):
        response = self.client.get(
            "/api/status",
            headers={"X-DowFlow-Desktop": "not-the-token"},
        )
        self.assertEqual(response.status_code, 403)

    def test_health_check_accepts_the_current_launch_token(self):
        response = self.client.get(
            "/api/status",
            headers={"X-DowFlow-Desktop": "test-electron-token"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["ready"])


class ElectronShellSecurityTests(unittest.TestCase):
    """Regression checks for the hardened desktop shell.

    These are source-level checks: the Electron runtime is exercised separately
    by the Liner test suite and build. They prevent a future change from
    silently dropping the isolation flags or exposing the new window control
    through an unguarded IPC channel.
    """

    @classmethod
    def setUpClass(cls):
        cls.main_source = (ELECTRON_ROOT / "main.ts").read_text(encoding="utf-8")
        cls.preload_source = (ELECTRON_ROOT / "preload.ts").read_text(
            encoding="utf-8"
        )

    def test_main_window_keeps_isolation_and_web_security(self):
        self.assertIn("nodeIntegration: false", self.main_source)
        self.assertIn("contextIsolation: true", self.main_source)
        self.assertIn("webSecurity: true", self.main_source)

    def test_always_on_top_uses_a_guarded_channel_and_is_exposed(self):
        self.assertIn(
            'handleTrusted("window:get-always-on-top"', self.main_source
        )
        self.assertIn('"window:set-always-on-top"', self.main_source)
        self.assertIn(
            'ipcRenderer.invoke("window:get-always-on-top")',
            self.preload_source,
        )
        self.assertIn(
            'ipcRenderer.invoke("window:set-always-on-top", enabled)',
            self.preload_source,
        )

    def test_preload_does_not_execute_untrusted_code(self):
        for forbidden in ("eval(", "new Function(", "innerHTML"):
            self.assertNotIn(forbidden, self.preload_source)


if __name__ == "__main__":
    unittest.main()
