"""Decky Loader backend entrypoint for Port Forwarder.

Decky imports this module, instantiates ``Plugin`` and calls the lifecycle
methods below. All actual rinetd management lives in
``py_modules/rinetd_manager.py``.
"""

from __future__ import annotations

import asyncio
import os

import decky

from rinetd_manager import RinetdManager


class Plugin:
    def __init__(self) -> None:
        self._manager: RinetdManager | None = None
        self._init_lock = asyncio.Lock()

    def _paths(self) -> tuple[str, str, str]:
        plugin_dir = decky.DECKY_PLUGIN_DIR or os.path.dirname(os.path.abspath(__file__))
        decky_home = decky.DECKY_HOME or os.path.join(
            decky.DECKY_USER_HOME or os.path.expanduser("~"), "homebrew"
        )
        plugin_folder = os.path.basename(os.path.normpath(plugin_dir))
        settings_dir = decky.DECKY_PLUGIN_SETTINGS_DIR or os.path.join(
            decky_home, "settings", plugin_folder
        )
        runtime_dir = decky.DECKY_PLUGIN_RUNTIME_DIR or os.path.join(
            decky_home, "data", plugin_folder
        )
        return settings_dir, runtime_dir, plugin_dir

    def _new_manager(self) -> RinetdManager:
        settings_dir, runtime_dir, plugin_dir = self._paths()
        return RinetdManager(
            settings_dir=settings_dir,
            runtime_dir=runtime_dir,
            plugin_dir=plugin_dir,
            logger=decky.logger,
            binary_override=os.environ.get("PORT_FORWARDER_RINETD_BIN") or None,
            require_root=True,
        )

    async def _ensure_manager(self) -> RinetdManager:
        if self._manager is not None:
            return self._manager
        async with self._init_lock:
            if self._manager is None:
                manager = self._new_manager()
                await manager.initialize()
                self._manager = manager
        return self._manager

    # ------------------------------------------------------------------
    # Decky lifecycle hooks
    # ------------------------------------------------------------------
    async def _main(self) -> None:
        await self._ensure_manager()
        decky.logger.info(
            "Port Forwarder loaded (decky=%s, uid=%s)",
            getattr(decky, "DECKY_VERSION", "unknown"),
            getattr(os, "geteuid", lambda: "n/a")(),
        )

    async def _unload(self) -> None:
        async with self._init_lock:
            if self._manager is not None:
                await self._manager.shutdown()
        decky.logger.info("Port Forwarder unloaded")

    async def _uninstall(self) -> None:
        async with self._init_lock:
            manager = self._manager or self._new_manager()
            await manager.cleanup()
            self._manager = None
        decky.logger.info("Port Forwarder uninstalled and cleaned up")

    async def _migration(self) -> None:
        # This plugin has no legacy paths to migrate. Keep the hook so future
        # versions can move settings safely.
        decky.logger.info("Port Forwarder migration check complete")

    # ------------------------------------------------------------------
    # Frontend API (all arguments are positional, API version 1)
    # ------------------------------------------------------------------
    async def get_state(self) -> dict:
        manager = await self._ensure_manager()
        return await manager.get_state()

    async def save_rule(self, rule: dict) -> dict:
        manager = await self._ensure_manager()
        return await manager.save_rule(rule)

    async def delete_rule(self, rule_id: str) -> dict:
        manager = await self._ensure_manager()
        return await manager.delete_rule(rule_id)

    async def set_rule_enabled(self, rule_id: str, enabled: bool) -> dict:
        manager = await self._ensure_manager()
        return await manager.set_rule_enabled(rule_id, enabled)

    async def set_service_enabled(self, enabled: bool) -> dict:
        manager = await self._ensure_manager()
        return await manager.set_service_enabled(enabled)

    async def retry_service(self) -> dict:
        manager = await self._ensure_manager()
        return await manager.retry_service()
