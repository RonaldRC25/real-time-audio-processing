
"""Receptor independiente de logs UDP para PDS-TR.

Recibe mensajes de diagnóstico del ESP32 por Wi-Fi.
No recibe muestras ADC ni modifica el RingBuffer.
"""
from __future__ import annotations

import logging
import socket
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)


class UDPLogReceiver:
    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = 5001,
        recv_buffer_bytes: int = 65535,
        socket_timeout: float = 0.5,
        max_message_bytes: int = 2048,
    ) -> None:
        if not 0 <= port <= 65535:
            raise ValueError("port debe estar entre 0 y 65535")
        if recv_buffer_bytes <= 0 or socket_timeout <= 0:
            raise ValueError("buffer y timeout deben ser positivos")
        if max_message_bytes <= 0:
            raise ValueError("max_message_bytes debe ser positivo")

        self.host = host
        self.port = port
        self.recv_buffer_bytes = recv_buffer_bytes
        self.socket_timeout = socket_timeout
        self.max_message_bytes = max_message_bytes

        self._socket: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()

        self._started_at = None
        self._last_message_at = None
        self._last_sender = None
        self._last_message = None

        self._packets_received = 0
        self._bytes_received = 0
        self._decode_errors = 0
        self._oversize_messages = 0
        self._socket_errors = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

        try:
            sock.setsockopt(
                socket.SOL_SOCKET,
                socket.SO_RCVBUF,
                self.recv_buffer_bytes,
            )
            sock.settimeout(self.socket_timeout)
            sock.bind((self.host, self.port))
        except Exception:
            sock.close()
            raise

        self._socket = sock
        self._stop_event.clear()
        self._started_at = time.monotonic()

        self._thread = threading.Thread(
            target=self._run,
            name="UDPLogReceiver",
            daemon=True,
        )
        self._thread.start()

        logger.info(
            "Receptor UDP escuchando en %s:%d",
            self.host,
            self.port,
        )

    def _run(self) -> None:
        sock = self._socket
        if sock is None:
            return

        while not self._stop_event.is_set():
            try:
                data, addr = sock.recvfrom(self.max_message_bytes + 1)

            except socket.timeout:
                continue

            except OSError:
                if not self._stop_event.is_set():
                    with self._lock:
                        self._socket_errors += 1
                    logger.exception("Error de socket UDP")
                break

            now = time.monotonic()

            with self._lock:
                self._packets_received += 1
                self._bytes_received += len(data)
                self._last_message_at = now
                self._last_sender = f"{addr[0]}:{addr[1]}"

            if len(data) > self.max_message_bytes:
                with self._lock:
                    self._oversize_messages += 1
                logger.warning(
                    "Datagrama demasiado largo descartado: %d bytes",
                    len(data),
                )
                continue

            try:
                message = data.decode("utf-8", errors="strict")
                message = message.rstrip("\r\n\x00")

            except UnicodeDecodeError:
                with self._lock:
                    self._decode_errors += 1
                logger.warning("Datagrama UDP no UTF-8 descartado")
                continue

            with self._lock:
                self._last_message = message

            logger.info("[ESP32 %s] %s", addr[0], message)

    def statistics(self) -> dict:
        with self._lock:
            elapsed = (
                time.monotonic() - self._started_at
                if self._started_at is not None
                else 0.0
            )

            return {
                "host": self.host,
                "port": self.port,
                "running": bool(
                    self._thread and self._thread.is_alive()
                ),
                "elapsed_s": round(elapsed, 3),
                "packets_received": self._packets_received,
                "bytes_received": self._bytes_received,
                "decode_errors": self._decode_errors,
                "oversize_messages": self._oversize_messages,
                "socket_errors": self._socket_errors,
                "last_sender": self._last_sender,
                "last_message": self._last_message,
                "seconds_since_last_message": (
                    round(time.monotonic() - self._last_message_at, 3)
                    if self._last_message_at is not None
                    else None
                ),
            }

    def stop(self) -> None:
        self._stop_event.set()

        sock = self._socket
        self._socket = None

        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

        if self._thread is not None:
            self._thread.join(timeout=2.0)

        logger.info(
            "Receptor UDP detenido. Estadísticas: %s",
            self.statistics(),
        )
