from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from support import BINARY, PROJECT_ROOT, EchoServer, free_port, quiet_logger, tcp_exchange

from rinetd_manager import RinetdManager


def fake_decky_module(root: Path) -> types.ModuleType:
    module = types.ModuleType("decky")
    module.logger = quiet_logger()
    module.DECKY_VERSION = "v4.0.0"
    module.DECKY_USER = "deck"
    module.DECKY_USER_HOME = str(root)
    module.DECKY_HOME = str(root / "homebrew")
    module.DECKY_PLUGIN_DIR = str(root / "plugin")
    module.DECKY_PLUGIN_SETTINGS_DIR = str(root / "homebrew" / "settings" / "port-forward")
    module.DECKY_PLUGIN_RUNTIME_DIR = str(root / "homebrew" / "data" / "port-forward")
    module.DECKY_PLUGIN_LOG_DIR = str(root / "homebrew" / "logs" / "port-forward")
    module.DECKY_PLUGIN_NAME = "Port Forwarder"
    module.DECKY_PLUGIN_VERSION = "0.1.0"
    module.DECKY_PLUGIN_AUTHOR = "lipancs"
    return module


class PluginMainTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.root = Path(self._tempdir.name)
        self.settings_dir = self.root / "homebrew" / "settings" / "port-forward"
        self.runtime_dir = self.root / "homebrew" / "data" / "port-forward"

        self._old_decky = sys.modules.get("decky")
        sys.modules["decky"] = fake_decky_module(self.root)
        self.addCleanup(self._restore_decky)

        env_patch = patch.dict(os.environ, {"PORT_FORWARDER_RINETD_BIN": str(BINARY)})
        env_patch.start()
        self.addCleanup(env_patch.stop)

        euid_patch = patch.object(os, "geteuid", return_value=0)
        euid_patch.start()
        self.addCleanup(euid_patch.stop)

        spec = importlib.util.spec_from_file_location("port_forward_under_test", PROJECT_ROOT / "main.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.module = module
        self.plugin = module.Plugin()
        await self.plugin._main()
        self.addAsyncCleanup(self.plugin._unload)

    def _restore_decky(self) -> None:
        if self._old_decky is None:
            sys.modules.pop("decky", None)
        else:
            sys.modules["decky"] = self._old_decky

    def echo(self) -> EchoServer:
        server = EchoServer()
        self.addCleanup(server.close)
        return server

    async def test_api_shape_and_forwarding_lifecycle(self) -> None:
        echo = self.echo()
        port = free_port()

        initial = await self.plugin.get_state()
        self.assertTrue(initial["is_root"])
        self.assertTrue(initial["binary_available"])
        self.assertEqual(initial["binary_source"], "override")
        self.assertFalse(initial["running"])
        self.assertEqual(initial["rules"], [])

        saved = await self.plugin.save_rule(
            {
                "name": "main test",
                "protocol": "tcp",
                "bind_address": "127.0.0.1",
                "bind_port": port,
                "connect_address": "127.0.0.1",
                "connect_port": echo.port,
                "enabled": True,
                "timeout": 72,
            }
        )
        self.assertTrue(saved["ok"], saved["error"])
        self.assertTrue(saved["state"]["running"], saved["state"]["last_error"])
        self.assertEqual(tcp_exchange(port, b"main"), b"echo:main")
        rule_id = saved["state"]["rules"][0]["id"]

        disabled = await self.plugin.set_rule_enabled(rule_id, False)
        self.assertTrue(disabled["ok"], disabled["error"])
        self.assertFalse(disabled["state"]["running"])
        with self.assertRaises(OSError):
            tcp_exchange(port, b"main", timeout=1)

        enabled = await self.plugin.set_rule_enabled(rule_id, True)
        self.assertTrue(enabled["state"]["running"], enabled["state"]["last_error"])
        self.assertEqual(tcp_exchange(port, b"back"), b"echo:back")

        paused = await self.plugin.set_service_enabled(False)
        self.assertFalse(paused["state"]["running"])
        resumed = await self.plugin.set_service_enabled(True)
        self.assertTrue(resumed["state"]["running"], resumed["state"]["last_error"])

        deleted = await self.plugin.delete_rule(rule_id)
        self.assertTrue(deleted["ok"], deleted["error"])
        self.assertFalse(deleted["state"]["running"])
        self.assertEqual(deleted["state"]["rules"], [])

        retried = await self.plugin.retry_service()
        self.assertFalse(retried["state"]["running"])
        self.assertEqual(retried["state"]["last_error"], "")

    async def test_unload_stops_process_and_uninstall_cleans_files(self) -> None:
        echo = self.echo()
        port = free_port()
        result = await self.plugin.save_rule(
            {
                "name": "cleanup",
                "protocol": "tcp",
                "bind_address": "127.0.0.1",
                "bind_port": port,
                "connect_address": "127.0.0.1",
                "connect_port": echo.port,
                "enabled": True,
            }
        )
        self.assertTrue(result["state"]["running"], result["state"]["last_error"])

        await self.plugin._unload()
        with self.assertRaises(OSError):
            tcp_exchange(port, b"stopped", timeout=1)
        self.assertTrue((self.settings_dir / "settings.json").exists())

        await self.plugin._uninstall()
        self.assertFalse((self.settings_dir / "settings.json").exists())
        self.assertFalse((self.runtime_dir / "rinetd.conf").exists())
        self.assertFalse((self.runtime_dir / "rinetd.pid").exists())

    async def test_invalid_rule_error_is_returned_over_api(self) -> None:
        result = await self.plugin.save_rule(
            {
                "name": "bad",
                "protocol": "tcp",
                "bind_address": "127.0.0.1",
                "bind_port": 0,
                "connect_address": "127.0.0.1",
                "connect_port": 80,
                "enabled": True,
            }
        )
        self.assertFalse(result["ok"])
        self.assertIn("端口", result["error"])
        self.assertEqual(result["state"]["rules"], [])

    async def test_non_root_start_is_rejected_with_clear_error(self) -> None:
        echo = self.echo()
        port = free_port()
        with patch.object(os, "geteuid", return_value=1000):
            manager = RinetdManager(
                settings_dir=str(self.root / "nonroot-settings"),
                runtime_dir=str(self.root / "nonroot-runtime"),
                plugin_dir=str(PROJECT_ROOT),
                logger=quiet_logger(),
                binary_override=str(BINARY),
                require_root=True,
            )
            await manager.initialize()
            self.addAsyncCleanup(manager.shutdown)
            result = await manager.save_rule(
                {
                    "name": "needs root",
                    "protocol": "tcp",
                    "bind_address": "127.0.0.1",
                    "bind_port": port,
                    "connect_address": "127.0.0.1",
                    "connect_port": echo.port,
                    "enabled": True,
                }
            )
            self.assertTrue(result["ok"], result["error"])
            self.assertFalse(result["state"]["is_root"])
            self.assertFalse(result["state"]["running"])
            self.assertIn("root", result["state"]["last_error"])
            self.assertEqual(result["state"]["rules"][0]["name"], "needs root")


if __name__ == "__main__":
    unittest.main()
