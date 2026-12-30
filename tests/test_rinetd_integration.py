from __future__ import annotations

import json
import os
import shutil
import socket
import stat
import tempfile
import unittest
from pathlib import Path

from support import BINARY, EchoServer, free_port, ipv6_available, quiet_logger, tcp_exchange, udp_exchange

from rinetd_manager import RinetdManager


def rule_payload(
    bind_port: int,
    connect_port: int,
    *,
    name: str = "test rule",
    protocol: str = "tcp",
    bind_address: str = "127.0.0.1",
    connect_address: str = "127.0.0.1",
    timeout: int = 72,
    enabled: bool = True,
) -> dict:
    return {
        "name": name,
        "protocol": protocol,
        "bind_address": bind_address,
        "bind_port": bind_port,
        "connect_address": connect_address,
        "connect_port": connect_port,
        "timeout": timeout,
        "enabled": enabled,
    }


class RinetdManagerIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.root = Path(self._tempdir.name)
        self.settings_dir = self.root / "settings"
        self.runtime_dir = self.root / "runtime"

    def echo(self, **kwargs) -> EchoServer:
        server = EchoServer(**kwargs)
        self.addCleanup(server.close)
        return server

    async def manager(
        self,
        *,
        plugin_dir: Path | None = None,
        binary_override: str | None = str(BINARY),
        settings_dir: Path | None = None,
        runtime_dir: Path | None = None,
    ) -> RinetdManager:
        manager = RinetdManager(
            settings_dir=str(settings_dir or self.settings_dir),
            runtime_dir=str(runtime_dir or self.runtime_dir),
            plugin_dir=str(plugin_dir or self.root / "plugin"),
            logger=quiet_logger(),
            binary_override=binary_override,
            require_root=False,
        )
        await manager.initialize()
        self.addAsyncCleanup(manager.shutdown)
        return manager

    async def test_tcp_forward_start_stop_and_restart(self) -> None:
        echo = self.echo()
        manager = await self.manager()
        listen_port = free_port()

        result = await manager.save_rule(rule_payload(listen_port, echo.port, name="tcp echo"))
        self.assertTrue(result["ok"], result["error"])
        self.assertTrue(result["state"]["running"], result["state"]["last_error"])
        self.assertEqual(tcp_exchange(listen_port, b"hello"), b"echo:hello")

        result = await manager.set_service_enabled(False)
        self.assertTrue(result["ok"])
        self.assertFalse(result["state"]["running"])
        with self.assertRaises(OSError):
            tcp_exchange(listen_port, b"hello", timeout=1)

        result = await manager.set_service_enabled(True)
        self.assertTrue(result["state"]["running"], result["state"]["last_error"])
        self.assertEqual(tcp_exchange(listen_port, b"again"), b"echo:again")

    async def test_udp_forward(self) -> None:
        echo = self.echo(udp=True)
        manager = await self.manager()
        listen_port = free_port(udp=True)

        result = await manager.save_rule(
            rule_payload(
                listen_port,
                echo.port,
                name="udp echo",
                protocol="udp",
                timeout=5,
            )
        )
        self.assertTrue(result["state"]["running"], result["state"]["last_error"])
        self.assertEqual(udp_exchange(listen_port, b"datagram"), b"echo:datagram")

    async def test_ipv6_forward(self) -> None:
        if not ipv6_available():
            self.skipTest("IPv6 loopback is not available")
        echo = self.echo(family=socket.AF_INET6, host="::1")
        manager = await self.manager()
        listen_port = free_port(socket.AF_INET6, "::1")

        result = await manager.save_rule(
            rule_payload(
                listen_port,
                echo.port,
                name="ipv6 echo",
                bind_address="::1",
                connect_address="::1",
            )
        )
        self.assertTrue(result["state"]["running"], result["state"]["last_error"])
        self.assertEqual(
            tcp_exchange(listen_port, b"ipv6", host="::1", family=socket.AF_INET6),
            b"echo:ipv6",
        )

    async def test_reload_preserves_existing_connection(self) -> None:
        first_echo = self.echo()
        second_echo = self.echo()
        manager = await self.manager()
        first_port = free_port()
        second_port = free_port()

        first = await manager.save_rule(
            rule_payload(first_port, first_echo.port, name="first")
        )
        self.assertTrue(first["state"]["running"], first["state"]["last_error"])

        with socket.create_connection(("127.0.0.1", first_port), timeout=3) as client:
            client.settimeout(3)
            client.sendall(b"before")
            self.assertEqual(client.recv(4096), b"echo:before")

            second = await manager.save_rule(
                rule_payload(second_port, second_echo.port, name="second")
            )
            self.assertTrue(second["state"]["running"], second["state"]["last_error"])
            self.assertEqual(second["state"]["last_error"], "")

            client.sendall(b"after")
            self.assertEqual(client.recv(4096), b"echo:after")

        self.assertEqual(tcp_exchange(second_port, b"new rule"), b"echo:new rule")

    async def test_bind_failure_is_reported_and_recovers_after_removal(self) -> None:
        echo = self.echo()
        manager = await self.manager()
        good_port = free_port()
        bad_port = free_port()

        good = await manager.save_rule(rule_payload(good_port, echo.port, name="good"))
        self.assertTrue(good["state"]["running"], good["state"]["last_error"])

        bad = await manager.save_rule(
            rule_payload(
                bad_port,
                echo.port,
                name="bad",
                bind_address="192.0.2.1",
            )
        )
        self.assertTrue(bad["ok"], bad["error"])
        self.assertFalse(bad["state"]["running"])
        self.assertTrue(bad["state"]["last_error"])
        self.assertEqual(len(bad["state"]["rules"]), 2)

        retry = await manager.retry_service()
        self.assertFalse(retry["state"]["running"])
        self.assertTrue(retry["state"]["last_error"])

        bad_rule = next(rule for rule in retry["state"]["rules"] if rule["name"] == "bad")
        removed = await manager.delete_rule(bad_rule["id"])
        self.assertTrue(removed["state"]["running"], removed["state"]["last_error"])
        self.assertEqual(tcp_exchange(good_port, b"restored"), b"echo:restored")

    async def test_conflicting_rule_is_rejected_without_changing_state(self) -> None:
        echo = self.echo()
        manager = await self.manager()
        port = free_port()
        first = await manager.save_rule(rule_payload(port, echo.port, name="first"))
        self.assertTrue(first["state"]["running"])

        conflict = await manager.save_rule(rule_payload(port, echo.port, name="conflict"))
        self.assertFalse(conflict["ok"])
        self.assertIn("占用", conflict["error"])
        self.assertEqual(len(conflict["state"]["rules"]), 1)
        self.assertTrue(conflict["state"]["running"])

    async def test_settings_persist_and_service_restarts(self) -> None:
        echo = self.echo()
        port = free_port()
        manager = await self.manager()
        result = await manager.save_rule(rule_payload(port, echo.port, name="persisted"))
        self.assertTrue(result["state"]["running"])
        await manager.shutdown()

        second = await self.manager()
        state = await second.get_state()
        self.assertEqual(len(state["rules"]), 1)
        self.assertEqual(state["rules"][0]["name"], "persisted")
        self.assertTrue(state["running"], state["last_error"])
        self.assertEqual(tcp_exchange(port, b"persisted"), b"echo:persisted")

    async def test_bundled_binary_gets_executable_bit_after_zip_extract(self) -> None:
        plugin_dir = self.root / "plugin-with-binary"
        (plugin_dir / "bin").mkdir(parents=True)
        copied = plugin_dir / "bin" / "rinetd"
        shutil.copyfile(BINARY, copied)
        os.chmod(copied, 0o644)
        self.assertFalse(copied.stat().st_mode & stat.S_IXUSR)

        manager = await self.manager(plugin_dir=plugin_dir, binary_override=None)
        state = await manager.get_state()
        self.assertTrue(state["binary_available"])
        self.assertEqual(state["binary_source"], "bundled")
        self.assertEqual(state["rinetd_version"], "0.73")
        self.assertTrue(copied.stat().st_mode & stat.S_IXUSR)

    async def test_missing_binary_persists_rule_and_reports_error(self) -> None:
        manager = await self.manager(binary_override=str(self.root / "missing-rinetd"))
        state = await manager.get_state()
        self.assertFalse(state["binary_available"])
        result = await manager.save_rule(
            rule_payload(free_port(), 80, name="no binary")
        )
        self.assertTrue(result["ok"], result["error"])
        self.assertFalse(result["state"]["running"])
        self.assertIn("rinetd", result["state"]["last_error"])
        self.assertEqual(len(result["state"]["rules"]), 1)

    async def test_corrupt_settings_are_backed_up(self) -> None:
        self.settings_dir.mkdir(parents=True)
        (self.settings_dir / "settings.json").write_text("{not json", encoding="utf-8")
        manager = await self.manager()
        state = await manager.get_state()
        self.assertIn("损坏", state["settings_warning"])
        backups = list(self.settings_dir.glob("settings.json.corrupt-*"))
        self.assertEqual(len(backups), 1)

    async def test_cleanup_removes_runtime_and_settings_files(self) -> None:
        echo = self.echo()
        manager = await self.manager()
        port = free_port()
        result = await manager.save_rule(rule_payload(port, echo.port, name="cleanup"))
        self.assertTrue(result["state"]["running"])
        await manager.cleanup()

        self.assertFalse((self.settings_dir / "settings.json").exists())
        for name in ("rinetd.conf", "rinetd.pid", "rinetd.log", "rinetd.stderr.log"):
            self.assertFalse((self.runtime_dir / name).exists(), name)
        with self.assertRaises(OSError):
            tcp_exchange(port, b"gone", timeout=1)

    async def test_invalid_rule_is_rejected(self) -> None:
        manager = await self.manager()
        result = await manager.save_rule(
            rule_payload(free_port(), 80, connect_address="example.com")
        )
        self.assertFalse(result["ok"])
        self.assertIn("地址", result["error"])
        self.assertEqual(result["state"]["rules"], [])

    async def test_settings_file_contains_expected_json(self) -> None:
        echo = self.echo()
        manager = await self.manager()
        port = free_port()
        await manager.save_rule(rule_payload(port, echo.port, name="json"))
        data = json.loads((self.settings_dir / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(data["version"], 1)
        self.assertTrue(data["service_enabled"])
        self.assertEqual(data["rules"][0]["name"], "json")
        self.assertEqual(stat.S_IMODE((self.settings_dir / "settings.json").stat().st_mode), 0o600)
