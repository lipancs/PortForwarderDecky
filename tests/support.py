from __future__ import annotations

import logging
import socket
import sys
import threading
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BINARY = PROJECT_ROOT / "bin" / "rinetd"

if str(PROJECT_ROOT / "py_modules") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "py_modules"))


def quiet_logger() -> logging.Logger:
    logger = logging.getLogger("port-forwarder-tests")
    logger.setLevel(logging.CRITICAL + 1)
    logger.propagate = False
    return logger


def free_port(family: int = socket.AF_INET, host: str = "127.0.0.1", udp: bool = False) -> int:
    sock = socket.socket(family, socket.SOCK_DGRAM if udp else socket.SOCK_STREAM)
    try:
        sock.bind((host, 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


class EchoServer:
    """Small TCP/UDP echo server used as a forwarding destination."""

    def __init__(
        self,
        family: int = socket.AF_INET,
        host: str = "127.0.0.1",
        udp: bool = False,
        prefix: bytes = b"echo:",
    ) -> None:
        self.family = family
        self.host = host
        self.udp = udp
        self.prefix = prefix
        self._stop = threading.Event()
        self.sock = socket.socket(family, socket.SOCK_DGRAM if udp else socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, 0))
        self.port = self.sock.getsockname()[1]
        if not udp:
            self.sock.listen(16)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        if self.udp:
            self._run_udp()
        else:
            self._run_tcp()

    def _run_udp(self) -> None:
        while not self._stop.is_set():
            try:
                self.sock.settimeout(0.2)
                data, address = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            # rinetd deliberately sends one zero-length datagram when a UDP
            # association is created. Do not echo that probe.
            if not data:
                continue
            try:
                self.sock.sendto(self.prefix + data, address)
            except OSError:
                break

    def _run_tcp(self) -> None:
        while not self._stop.is_set():
            try:
                self.sock.settimeout(0.2)
                connection, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_tcp, args=(connection,), daemon=True).start()

    def _handle_tcp(self, connection: socket.socket) -> None:
        with connection:
            connection.settimeout(0.2)
            while not self._stop.is_set():
                try:
                    data = connection.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not data:
                    break
                try:
                    connection.sendall(self.prefix + data)
                except OSError:
                    break

    def close(self) -> None:
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2)


def tcp_exchange(
    port: int,
    payload: bytes,
    host: str = "127.0.0.1",
    family: int = socket.AF_INET,
    timeout: float = 3.0,
) -> bytes:
    with socket.socket(family, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect((host, port))
        client.sendall(payload)
        return client.recv(4096)


def udp_exchange(
    port: int,
    payload: bytes,
    host: str = "127.0.0.1",
    family: int = socket.AF_INET,
    timeout: float = 3.0,
) -> bytes:
    with socket.socket(family, socket.SOCK_DGRAM) as client:
        client.settimeout(timeout)
        client.sendto(payload, (host, port))
        while True:
            data, _ = client.recvfrom(65535)
            if data:
                return data


def ipv6_available() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
            sock.bind(("::1", 0))
        return True
    except OSError:
        return False
