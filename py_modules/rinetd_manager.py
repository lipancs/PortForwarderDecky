"""rinetd-backed port forwarding manager used by the Decky plugin backend.

This module is intentionally free of ``decky`` imports so it can be unit tested
without the Decky Loader runtime.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_UDP_TIMEOUT = 72
MAX_UDP_TIMEOUT = 86400
MAX_RULE_NAME = 64
STARTUP_GRACE = 0.3
RELOAD_GRACE = 0.2
PROTOCOLS = ("tcp", "udp")
SETTINGS_VERSION = 1


class RuleError(ValueError):
    """Raised when a rule or setting is invalid."""


def _parse_port(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise RuleError(f"{label}必须是 1 到 65535 之间的整数")
    if isinstance(value, int):
        port = value
    elif isinstance(value, str) and value.strip().isdigit():
        port = int(value.strip())
    else:
        raise RuleError(f"{label}必须是 1 到 65535 之间的整数")
    if port < 1 or port > 65535:
        raise RuleError(f"{label}必须是 1 到 65535 之间的整数")
    return port


def _parse_timeout(value: Any) -> int:
    if value is None or value == "":
        return DEFAULT_UDP_TIMEOUT
    if isinstance(value, bool):
        raise RuleError("UDP 超时必须是整数秒")
    if isinstance(value, int):
        seconds = value
    elif isinstance(value, str) and value.strip().isdigit():
        seconds = int(value.strip())
    else:
        raise RuleError("UDP 超时必须是整数秒")
    if seconds < 1 or seconds > MAX_UDP_TIMEOUT:
        raise RuleError(f"UDP 超时必须在 1 到 {MAX_UDP_TIMEOUT} 秒之间")
    return seconds


def _normalize_ip(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuleError(f"{label}不能为空")
    raw = value.strip()
    try:
        address = ipaddress.ip_address(raw)
    except ValueError:
        raise RuleError(f"{label}必须是 IPv4 或 IPv6 地址（暂不支持域名）") from None
    if getattr(address, "scope_id", None):
        raise RuleError(f"{label}不支持带区域的 IPv6 地址")
    return str(address)


def _normalize_name(value: Any) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        value = str(value)
    name = re.sub(r"\s+", " ", value).strip()
    if len(name) > MAX_RULE_NAME:
        raise RuleError(f"规则名称不能超过 {MAX_RULE_NAME} 个字符")
    return name


def normalize_rule(payload: Any, rule_id: Optional[str] = None) -> Dict[str, Any]:
    """Validate an incoming rule and return its canonical representation."""
    if not isinstance(payload, dict):
        raise RuleError("规则数据格式无效")

    protocol = str(payload.get("protocol", "tcp")).strip().lower()
    if protocol not in PROTOCOLS:
        raise RuleError("协议必须是 TCP 或 UDP")

    bind_address = _normalize_ip(payload.get("bind_address", "0.0.0.0"), "监听地址")
    connect_address = _normalize_ip(payload.get("connect_address"), "目标地址")
    bind_port = _parse_port(payload.get("bind_port"), "监听端口")
    connect_port = _parse_port(payload.get("connect_port"), "目标端口")

    enabled = payload.get("enabled", True)
    if not isinstance(enabled, bool):
        raise RuleError("启用状态必须是布尔值")

    timeout = _parse_timeout(payload.get("timeout", DEFAULT_UDP_TIMEOUT)) if protocol == "udp" else DEFAULT_UDP_TIMEOUT
    name = _normalize_name(payload.get("name", ""))
    if not name:
        name = f"{protocol.upper()} {bind_port}"

    if rule_id is None:
        incoming_id = payload.get("id")
        if isinstance(incoming_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{8,64}", incoming_id):
            rule_id = incoming_id
        else:
            rule_id = uuid.uuid4().hex

    return {
        "id": rule_id,
        "name": name,
        "enabled": enabled,
        "protocol": protocol,
        "bind_address": bind_address,
        "bind_port": bind_port,
        "connect_address": connect_address,
        "connect_port": connect_port,
        "timeout": timeout,
    }


def _addresses_overlap(first: str, second: str) -> bool:
    if first == second:
        return True
    try:
        first_address = ipaddress.ip_address(first)
        second_address = ipaddress.ip_address(second)
    except ValueError:
        return False
    if first_address.is_unspecified or second_address.is_unspecified:
        # On Linux the IPv6 wildcard is dual-stack unless bindv6only=1, so
        # treat "::" as covering IPv4 listeners on the same port as well.
        if first_address.version == second_address.version:
            return True
        return (first_address.version == 6 and first_address.is_unspecified) or (
            second_address.version == 6 and second_address.is_unspecified
        )
    return False


def validate_rule_set(rules: List[Dict[str, Any]]) -> None:
    """Reject duplicate listeners that would prevent rinetd from binding."""
    active = [rule for rule in rules if rule.get("enabled")]
    for index, first in enumerate(active):
        for second in active[index + 1 :]:
            if (
                first["protocol"] == second["protocol"]
                and first["bind_port"] == second["bind_port"]
                and _addresses_overlap(first["bind_address"], second["bind_address"])
            ):
                raise RuleError(
                    f"监听端口 {first['bind_port']}/{first['protocol']} 被规则"
                    f"「{first['name']}」和「{second['name']}」同时占用"
                )


def _conf_quoted_path(path: Path) -> str:
    text = str(path)
    if '"' in text or "\n" in text or "\r" in text:
        raise RuleError("运行时目录路径包含 rinetd 无法表示的字符")
    return f'"{text}"'


def render_config(rules: List[Dict[str, Any]], logfile: Path, pidfile: Path) -> str:
    lines = [
        "# Generated by Decky Port Forwarder. Manual edits will be overwritten.",
        f"logfile {_conf_quoted_path(logfile)}",
        f"pidlogfile {_conf_quoted_path(pidfile)}",
        "",
    ]
    for rule in rules:
        if not rule.get("enabled"):
            continue
        comment = "".join(ch if ch.isprintable() else " " for ch in rule["name"]).strip()
        if comment:
            lines.append(f"# {comment}")
        protocol = rule["protocol"]
        bind_port = f"{rule['bind_port']}/{protocol}"
        connect_port = f"{rule['connect_port']}/{protocol}"
        rule_line = (
            f"{rule['bind_address']} {bind_port} "
            f"{rule['connect_address']} {connect_port}"
        )
        if protocol == "udp":
            rule_line += f" [timeout={rule['timeout']}]"
        lines.append(rule_line)
    lines.append("")
    return "\n".join(lines)


class RinetdManager:
    def __init__(
        self,
        settings_dir: str,
        runtime_dir: str,
        plugin_dir: str,
        logger: Optional[logging.Logger] = None,
        binary_override: Optional[str] = None,
        require_root: bool = True,
    ) -> None:
        self.log = logger or logging.getLogger("port-forwarder")
        self.settings_dir = Path(settings_dir).expanduser().resolve()
        self.runtime_dir = Path(runtime_dir).expanduser().resolve()
        self.plugin_dir = Path(plugin_dir).expanduser().resolve()
        self.binary_override = binary_override
        self.require_root = require_root

        self._settings_file = self.settings_dir / "settings.json"
        self._config_file = self.runtime_dir / "rinetd.conf"
        self._pid_file = self.runtime_dir / "rinetd.pid"
        self._log_file = self.runtime_dir / "rinetd.log"
        self._stderr_file = self.runtime_dir / "rinetd.stderr.log"

        self._lock = asyncio.Lock()
        self._rules: List[Dict[str, Any]] = []
        self._service_enabled = True
        self._last_error = ""
        self._settings_warning = ""
        self._seq = 0
        self._instance_id = uuid.uuid4().hex
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._started_at: Optional[str] = None
        self._binary_path: Optional[str] = None
        self._binary_source: Optional[str] = None
        self._rinetd_version = ""
        self._is_root = self._detect_root()
        self._initialized = False

    # ------------------------------------------------------------------
    # Basic helpers
    # ------------------------------------------------------------------
    def _detect_root(self) -> bool:
        geteuid = getattr(os, "geteuid", None)
        return bool(geteuid and geteuid() == 0)

    @property
    def _root_ok(self) -> bool:
        return self._is_root or not self.require_root

    def _enabled_rules(self) -> List[Dict[str, Any]]:
        return [rule for rule in self._rules if rule.get("enabled")]

    def _desired_running(self) -> bool:
        return self._service_enabled and bool(self._enabled_rules())

    def _is_running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _state(self) -> Dict[str, Any]:
        self._sync_process()
        enabled_count = len(self._enabled_rules())
        return {
            "instance_id": self._instance_id,
            "seq": self._next_seq(),
            "service_enabled": self._service_enabled,
            "running": self._is_running(),
            "desired_running": self._service_enabled and enabled_count > 0,
            "enabled_count": enabled_count,
            "rules": [dict(rule) for rule in self._rules],
            "last_error": self._last_error,
            "settings_warning": self._settings_warning,
            "is_root": self._is_root,
            "binary_available": bool(self._binary_path),
            "binary_path": self._binary_path or "",
            "binary_source": self._binary_source or "",
            "rinetd_version": self._rinetd_version,
            "pid": self._proc.pid if self._is_running() and self._proc else None,
            "started_at": self._started_at,
        }

    def _result(self, ok: bool = True, error: str = "") -> Dict[str, Any]:
        return {"ok": ok, "error": error, "state": self._state()}

    def _tail_lines(self, path: Path, max_bytes: int = 8192, max_lines: int = 8) -> List[str]:
        try:
            with open(path, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - max_bytes))
                raw = handle.read().decode("utf-8", errors="replace")
        except OSError:
            return []
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        return lines[-max_lines:]

    def _log_error_message(self, fallback: str) -> str:
        lines = self._tail_lines(self._stderr_file)
        interesting = [
            line
            for line in lines
            if any(token in line.lower() for token in ("error", "failed", "couldn't", "cannot", "resolve"))
        ]
        if interesting:
            message = interesting[-1]
            return re.sub(r"^rinetd(?: error)?:\s*", "", message, flags=re.IGNORECASE)
        return fallback

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def _load_settings(self) -> None:
        self.settings_dir.mkdir(parents=True, exist_ok=True)
        if not self._settings_file.exists():
            return
        try:
            with open(self._settings_file, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, dict):
                raise ValueError("settings root is not an object")
        except Exception as exc:
            backup = self._settings_file.with_name(
                f"{self._settings_file.name}.corrupt-{int(time.time())}"
            )
            try:
                os.replace(self._settings_file, backup)
                self._settings_warning = f"设置文件已损坏，已备份为 {backup.name}"
            except OSError:
                self._settings_warning = "设置文件已损坏，无法读取"
            self.log.warning("Could not read settings: %s", exc)
            return

        enabled = data.get("service_enabled", True)
        self._service_enabled = enabled if isinstance(enabled, bool) else True

        raw_rules = data.get("rules", [])
        if not isinstance(raw_rules, list):
            raw_rules = []
            self._settings_warning = "设置文件中的规则列表无效，已忽略"

        seen_ids = set()
        loaded: List[Dict[str, Any]] = []
        skipped = 0
        for raw in raw_rules:
            try:
                rule = normalize_rule(raw)
            except RuleError:
                skipped += 1
                continue
            if rule["id"] in seen_ids:
                skipped += 1
                continue
            seen_ids.add(rule["id"])
            loaded.append(rule)
        self._rules = loaded
        if skipped:
            self._settings_warning = f"已忽略 {skipped} 条无效规则"

    def _settings_payload(self) -> Dict[str, Any]:
        return {
            "version": SETTINGS_VERSION,
            "service_enabled": self._service_enabled,
            "rules": self._rules,
        }

    def _save_settings(self) -> None:
        self.settings_dir.mkdir(parents=True, exist_ok=True)
        temp = self._settings_file.with_name(f".{self._settings_file.name}.tmp")
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(self._settings_payload(), handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass
        os.replace(temp, self._settings_file)
        self._settings_warning = ""

    # ------------------------------------------------------------------
    # rinetd binary discovery
    # ------------------------------------------------------------------
    async def _probe_version(self, path: str) -> str:
        try:
            proc = await asyncio.create_subprocess_exec(
                path,
                "-v",
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            try:
                output, _ = await asyncio.wait_for(proc.communicate(), timeout=3)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                return ""
        except (OSError, asyncio.SubprocessError):
            return ""
        text = output.decode("utf-8", errors="replace").strip()
        match = re.search(r"rinetd\s+(\S+)", text, re.IGNORECASE)
        return match.group(1) if match else (text.splitlines()[0] if text else "")

    async def _resolve_binary(self) -> None:
        candidates: List[tuple] = []
        if self.binary_override:
            candidates.append((Path(self.binary_override).expanduser(), "override"))
        candidates.append((self.plugin_dir / "bin" / "rinetd", "bundled"))
        if not self.binary_override:
            system_binary = shutil.which("rinetd")
            if system_binary:
                candidates.append((Path(system_binary), "system"))
            candidates.append((Path("/usr/sbin/rinetd"), "system"))

        seen = set()
        for candidate, source in candidates:
            try:
                resolved = candidate.resolve()
            except OSError:
                resolved = candidate
            key = str(resolved)
            if key in seen:
                continue
            seen.add(key)
            if not resolved.is_file():
                continue
            try:
                mode = resolved.stat().st_mode
                if not (mode & 0o111):
                    # Decky extracts plugin ZIPs with Python's zipfile, which
                    # drops Unix permission bits. Restore the executable bit.
                    os.chmod(resolved, 0o755)
                if not os.access(resolved, os.X_OK):
                    continue
            except OSError as exc:
                self.log.warning("Cannot make %s executable: %s", resolved, exc)
                continue
            self._binary_path = str(resolved)
            self._binary_source = source
            self._rinetd_version = await self._probe_version(str(resolved))
            self.log.info("Using rinetd %s from %s", self._rinetd_version or "unknown", resolved)
            return

        self._binary_path = None
        self._binary_source = None
        self._rinetd_version = ""
        self.log.error("No usable rinetd binary found")

    # ------------------------------------------------------------------
    # Process supervision
    # ------------------------------------------------------------------
    def _remove_pid_file(self) -> None:
        try:
            self._pid_file.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass

    def _sync_process(self) -> None:
        proc = self._proc
        if proc is None or proc.returncode is None:
            return
        self._proc = None
        self._started_at = None
        self._remove_pid_file()
        self._last_error = self._log_error_message(f"rinetd 已退出（退出码 {proc.returncode}）")
        self.log.error("rinetd exited unexpectedly: %s", self._last_error)

    async def _cleanup_stale_process(self) -> None:
        try:
            pid = int(self._pid_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            self._remove_pid_file()
            return
        if pid <= 1 or pid == os.getpid():
            self._remove_pid_file()
            return
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode(
                "utf-8", errors="replace"
            )
        except OSError:
            self._remove_pid_file()
            return
        if str(self._config_file) not in cmdline:
            self._remove_pid_file()
            return
        self.log.warning("Stopping stale rinetd process %s", pid)
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            self._remove_pid_file()
            return
        except OSError as exc:
            self.log.warning("Cannot stop stale rinetd process %s: %s", pid, exc)
            self._remove_pid_file()
            return
        for _ in range(20):
            await asyncio.sleep(0.1)
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            except OSError:
                break
        else:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        self._remove_pid_file()

    async def _stop(self) -> None:
        proc = self._proc
        self._proc = None
        self._started_at = None
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=3)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
        self._remove_pid_file()

    def _write_config(self) -> None:
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        content = render_config(self._rules, self._log_file, self._pid_file)
        temp = self._config_file.with_name(f".{self._config_file.name}.tmp")
        with open(temp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass
        os.replace(temp, self._config_file)

    async def _start(self) -> bool:
        if not self._root_ok:
            self._last_error = "端口转发需要 root 权限，请确认插件以 root 身份运行"
            return False
        if not self._binary_path:
            self._last_error = "未找到可用的 rinetd 可执行文件"
            return False
        if not self._enabled_rules():
            return True

        try:
            self._write_config()
            self.runtime_dir.mkdir(parents=True, exist_ok=True)
            stderr_handle = open(self._stderr_file, "wb")
            try:
                proc = await asyncio.create_subprocess_exec(
                    self._binary_path,
                    "-f",
                    "-c",
                    str(self._config_file),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=stderr_handle,
                    cwd=str(self.runtime_dir),
                )
            finally:
                stderr_handle.close()
        except Exception as exc:
            self.log.exception("Failed to start rinetd")
            self._last_error = f"无法启动 rinetd：{exc}"
            return False

        self._proc = proc
        self._started_at = datetime.now().astimezone().isoformat(timespec="seconds")
        self._last_error = ""
        try:
            await asyncio.wait_for(proc.wait(), timeout=STARTUP_GRACE)
        except asyncio.TimeoutError:
            self.log.info("Started rinetd (pid %s)", proc.pid)
            return True

        self._proc = None
        self._started_at = None
        self._remove_pid_file()
        self._last_error = self._log_error_message(f"rinetd 启动失败（退出码 {proc.returncode}）")
        self.log.error("rinetd exited during startup: %s", self._last_error)
        return False

    async def _reload_or_start(self) -> bool:
        if not self._desired_running():
            await self._stop()
            self._last_error = ""
            return True

        if not self._root_ok:
            self._last_error = "端口转发需要 root 权限，请确认插件以 root 身份运行"
            return False
        if not self._binary_path:
            self._last_error = "未找到可用的 rinetd 可执行文件"
            return False

        if not self._is_running():
            return await self._start()

        try:
            self._write_config()
        except Exception as exc:
            self.log.exception("Failed to write rinetd config")
            self._last_error = f"无法写入 rinetd 配置：{exc}"
            return False

        proc = self._proc
        assert proc is not None
        try:
            proc.send_signal(signal.SIGHUP)
        except ProcessLookupError:
            self._proc = None
            self._started_at = None
            return await self._start()

        try:
            await asyncio.wait_for(proc.wait(), timeout=RELOAD_GRACE)
        except asyncio.TimeoutError:
            self._last_error = ""
            self.log.info("Reloaded rinetd config (pid %s)", proc.pid)
            return True

        self._proc = None
        self._started_at = None
        self._remove_pid_file()
        self._last_error = self._log_error_message(f"rinetd 重载配置失败（退出码 {proc.returncode}）")
        self.log.error("rinetd exited while reloading: %s", self._last_error)
        return False

    async def _apply_runtime(self) -> None:
        try:
            await self._reload_or_start()
        except Exception as exc:
            self.log.exception("Unexpected error while applying rinetd state")
            self._last_error = f"rinetd 操作失败：{exc}"

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    async def initialize(self) -> None:
        async with self._lock:
            if self._initialized:
                return
            self._load_settings()
            await self._cleanup_stale_process()
            await self._resolve_binary()
            await self._apply_runtime()
            self._initialized = True
            self.log.info(
                "Port Forwarder ready: rules=%d enabled=%d running=%s root=%s",
                len(self._rules),
                len(self._enabled_rules()),
                self._is_running(),
                self._is_root,
            )

    async def get_state(self) -> Dict[str, Any]:
        async with self._lock:
            return self._state()

    async def save_rule(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        async with self._lock:
            self._sync_process()
            try:
                raw = dict(payload) if isinstance(payload, dict) else payload
                if isinstance(raw, dict) and raw.get("id"):
                    rule_id = str(raw["id"])
                    existing_index = next(
                        (index for index, rule in enumerate(self._rules) if rule["id"] == rule_id),
                        None,
                    )
                    if existing_index is None:
                        raise RuleError("要编辑的规则不存在")
                    rule = normalize_rule(raw, rule_id=rule_id)
                    candidate = list(self._rules)
                    candidate[existing_index] = rule
                else:
                    rule = normalize_rule(raw)
                    candidate = self._rules + [rule]
                validate_rule_set(candidate)
            except RuleError as exc:
                return self._result(False, str(exc))

            previous_rules = self._rules
            self._rules = candidate
            try:
                self._save_settings()
            except OSError as exc:
                self._rules = previous_rules
                self.log.exception("Failed to save settings")
                return self._result(False, f"无法保存设置：{exc}")
            await self._apply_runtime()
            return self._result(True)

    async def delete_rule(self, rule_id: str) -> Dict[str, Any]:
        async with self._lock:
            self._sync_process()
            if not any(rule["id"] == rule_id for rule in self._rules):
                return self._result(False, "要删除的规则不存在")
            previous_rules = self._rules
            self._rules = [rule for rule in self._rules if rule["id"] != rule_id]
            try:
                self._save_settings()
            except OSError as exc:
                self._rules = previous_rules
                self.log.exception("Failed to save settings")
                return self._result(False, f"无法保存设置：{exc}")
            await self._apply_runtime()
            return self._result(True)

    async def set_rule_enabled(self, rule_id: str, enabled: bool) -> Dict[str, Any]:
        async with self._lock:
            self._sync_process()
            if not isinstance(enabled, bool):
                return self._result(False, "启用状态必须是布尔值")
            index = next(
                (position for position, rule in enumerate(self._rules) if rule["id"] == rule_id),
                None,
            )
            if index is None:
                return self._result(False, "规则不存在")
            candidate = [dict(rule) for rule in self._rules]
            candidate[index]["enabled"] = enabled
            try:
                validate_rule_set(candidate)
            except RuleError as exc:
                return self._result(False, str(exc))
            previous_rules = self._rules
            self._rules = candidate
            try:
                self._save_settings()
            except OSError as exc:
                self._rules = previous_rules
                self.log.exception("Failed to save settings")
                return self._result(False, f"无法保存设置：{exc}")
            await self._apply_runtime()
            return self._result(True)

    async def set_service_enabled(self, enabled: bool) -> Dict[str, Any]:
        async with self._lock:
            self._sync_process()
            if not isinstance(enabled, bool):
                return self._result(False, "启用状态必须是布尔值")
            previous = self._service_enabled
            self._service_enabled = enabled
            try:
                self._save_settings()
            except OSError as exc:
                self._service_enabled = previous
                self.log.exception("Failed to save settings")
                return self._result(False, f"无法保存设置：{exc}")
            await self._apply_runtime()
            return self._result(True)

    async def retry_service(self) -> Dict[str, Any]:
        async with self._lock:
            self._sync_process()
            await self._apply_runtime()
            return self._result(True)

    async def shutdown(self) -> None:
        async with self._lock:
            self._sync_process()
            await self._stop()

    async def cleanup(self) -> None:
        await self.shutdown()
        paths = [self._config_file, self._pid_file, self._stderr_file, self._log_file]
        try:
            paths.extend(self.settings_dir.glob("settings.json.corrupt-*"))
            paths.extend(self.runtime_dir.glob(".*.tmp"))
        except OSError:
            pass
        for path in paths:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
        try:
            self._settings_file.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
