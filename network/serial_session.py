"""
PDS-TR — gestión de una sesión USB-serial.

Responsabilidades:
- Coordinar el ciclo de vida del receptor serial.
- Gestionar la inicialización de PDS2 tras el reinicio del ESP32.
- Enviar comandos de cambio de modo PDS2.
- Evitar iniciar o detener repetidamente el receptor.
- Centralizar el control de la sesión serial.
- Ejecutar el handshake START/READY/SYNC_ACK/SYNC_OK obligatorio de PDS2.
- Coordinar el cierre controlado (normal vs forzado) y la espera de
  confirmación final cuando el firmware la soporta.

Este módulo no:
- Abre directamente el puerto serial.
- Lee o interpreta tramas binarias.
- Modifica los buffers.
- Realiza procesamiento digital de señales.

El puerto serial sigue siendo gestionado por:
    SerialReceiver       -> PDS1
    PDS2SerialReceiver  -> PDS2
"""

from __future__ import annotations

import logging
import threading
import time
from enum import Enum, auto
from typing import Optional, Any

logger = logging.getLogger(__name__)


class SessionState(Enum):
    IDLE = auto()
    OPENING = auto()
    WAIT_READY = auto()
    RUNNING = auto()
    STOP_REQUESTED = auto()
    WAIT_FINAL_ACK = auto()
    DRAINING = auto()
    FORCED_STOP = auto()
    CLOSED = auto()


class SerialSession:
    """Coordina la sesión serial utilizando un receptor existente."""

    VALID_PROTOCOLS = {"pds1", "pds2"}
    VALID_MODES = {"ORIGINAL", "GRAVES"}

    def __init__(
        self,
        receiver: Any,
        protocol: str,
        mode: str = "GRAVES",
        startup_delay: float = 2.5,
        handshake_timeout: float = 5.0,
        final_ack_timeout: float = 6.0,
        drain_timeout: float = 1.5,
    ) -> None:
        protocol = str(protocol).strip().lower()
        mode = str(mode).strip().upper()

        if protocol not in self.VALID_PROTOCOLS:
            raise ValueError("protocol debe ser 'pds1' o 'pds2'")

        if mode not in self.VALID_MODES:
            raise ValueError("mode debe ser 'ORIGINAL' o 'GRAVES'")

        if startup_delay < 0:
            raise ValueError("startup_delay no puede ser negativo")
        if handshake_timeout <= 0:
            raise ValueError("handshake_timeout debe ser positivo")
        if final_ack_timeout < 0:
            raise ValueError("final_ack_timeout no puede ser negativo")
        if drain_timeout < 0:
            raise ValueError("drain_timeout no puede ser negativo")
        if protocol == "pds2" and not callable(getattr(receiver, "synchronize", None)):
            raise TypeError("El receptor PDS2 debe implementar synchronize(timeout)")

        if protocol == "pds2" and not callable(
            getattr(receiver, "send_mode", None)
        ):
            raise TypeError(
                "El receptor PDS2 debe implementar send_mode(mode)"
            )

        self.receiver = receiver
        self.protocol = protocol
        self.mode = mode
        self.startup_delay = float(startup_delay)
        self.handshake_timeout = float(handshake_timeout)
        self.final_ack_timeout = float(final_ack_timeout)
        self.drain_timeout = float(drain_timeout)

        self._started = False
        self._initialized = False
        self._lock = threading.RLock()
        self._state = SessionState.IDLE
        self._close_result: Optional[str] = None
        self._stop_requested_at: Optional[float] = None

    @property
    def started(self) -> bool:
        """Indica si la sesión fue iniciada mediante esta clase."""
        with self._lock:
            return self._started

    @property
    def initialized(self) -> bool:
        """Indica si se completó la inicialización inicial de PDS2."""
        with self._lock:
            return self._initialized

    @property
    def state(self) -> SessionState:
        with self._lock:
            return self._state

    @property
    def close_result(self) -> Optional[str]:
        with self._lock:
            return self._close_result

    def start(self) -> None:
        """Inicia el receptor serial una sola vez."""
        with self._lock:
            if self._started:
                logger.warning("La sesión serial ya está iniciada.")
                return

            self._state = SessionState.OPENING
            self._close_result = None
            self._stop_requested_at = None
            configure_sync = getattr(self.receiver, "configure_sync", None)
            if callable(configure_sync):
                configure_sync(self.protocol == "pds2")

            self.receiver.start()
            self._started = True
            self._initialized = self.protocol == "pds1"
            self._state = SessionState.RUNNING if self.protocol == "pds1" else SessionState.OPENING

            logger.info(
                "Sesión serial iniciada: protocolo=%s, puerto=%s, baudrate=%s",
                self.protocol.upper(),
                getattr(self.receiver, "port", "N/D"),
                getattr(self.receiver, "baudrate", "N/D"),
            )

    def initialize_pds2(self) -> None:
        """
        Espera el reinicio USB-UART y solicita el modo inicial PDS2.

        Debe ejecutarse después de start() y una sola vez por sesión.
        """
        with self._lock:
            if not self._started:
                raise RuntimeError(
                    "Primero debe iniciarse la sesión mediante start()"
                )

            if self.protocol != "pds2":
                logger.debug(
                    "initialize_pds2() no aplica al protocolo PDS1."
                )
                return

            if self._initialized:
                logger.warning("PDS2 ya fue inicializado.")
                return

            if not getattr(self.receiver, "running", False):
                raise RuntimeError(
                    "El receptor PDS2 no está ejecutándose."
                )

            logger.info(
                "Esperando reinicio del ESP32 por USB-UART (%.1f s)...",
                self.startup_delay,
            )

            time.sleep(self.startup_delay)

            # El firmware v0.4.0 no transmite PDS2 hasta completar el handshake.
            self._state = SessionState.WAIT_READY
            logger.info(
                "Handshake obligatorio PDS2 START/READY/SYNC_ACK/SYNC_OK (timeout %.1f s por fase)...",
                self.handshake_timeout,
            )
            self.receiver.synchronize(timeout=self.handshake_timeout)
            sync_info = getattr(self.receiver, "statistics", lambda: {})().get("sync_ok")
            logger.info("Parámetros PDS2 confirmados por SYNC_OK: %s", sync_info)

            self.receiver.send_mode(self.mode)

            # Mantiene el breve margen usado por la aplicación original.
            time.sleep(0.05)

            self._initialized = True
            self._state = SessionState.RUNNING

            logger.info(
                "PDS2 inicializado. Modo solicitado: %s",
                self.mode,
            )

    def send_mode(self, mode: str) -> None:
        """Solicita al firmware PDS2 cambiar entre ORIGINAL y GRAVES."""
        mode = str(mode).strip().upper()

        if mode not in self.VALID_MODES:
            raise ValueError(
                "mode debe ser 'ORIGINAL' o 'GRAVES'"
            )

        with self._lock:
            if not self._started:
                raise RuntimeError(
                    "No se puede cambiar el modo: sesión no iniciada."
                )

            if self.protocol != "pds2":
                raise RuntimeError(
                    "El cambio de modo solo está disponible para PDS2."
                )

            if not getattr(self.receiver, "running", False):
                raise RuntimeError(
                    "No se puede cambiar el modo: receptor detenido."
                )

            if self._state not in (SessionState.RUNNING,):
                logger.warning(
                    "Cambio de modo solicitado fuera del estado RUNNING (estado=%s)",
                    self._state.name,
                )

            self.receiver.send_mode(mode)
            self.mode = mode

            logger.info("Comando de modo PDS2 enviado: %s", mode)

    def request_controlled_stop(self) -> None:
        """Solicita el inicio de la secuencia de cierre controlado.

        1. Envía comando de parada al firmware (si el receptor lo soporta).
        2. Marca el receptor para drenaje.
        3. Transiciona a STOP_REQUESTED / WAIT_FINAL_ACK.
        """
        with self._lock:
            if not self._started or self._state in (
                SessionState.STOP_REQUESTED,
                SessionState.WAIT_FINAL_ACK,
                SessionState.DRAINING,
                SessionState.FORCED_STOP,
                SessionState.CLOSED,
            ):
                return

            self._stop_requested_at = time.monotonic()
            self._state = SessionState.STOP_REQUESTED
            logger.info("Cierre controlado solicitado (estado → STOP_REQUESTED)")

            # Intentar señalizar al firmware.
            send_stop = getattr(self.receiver, "send_stop_command", None)
            if callable(send_stop):
                try:
                    send_stop()
                except Exception:
                    logger.exception("Error enviando comando de parada al firmware")

            # Solicitar drenaje al receptor (sin cerrar el puerto todavía).
            request_stop = getattr(self.receiver, "request_stop", None)
            if callable(request_stop):
                try:
                    request_stop()
                except Exception:
                    logger.exception("Error solicitando drenaje al receptor")

            if self.final_ack_timeout > 0:
                self._state = SessionState.WAIT_FINAL_ACK

    def wait_final_ack(self, timeout: Optional[float] = None) -> bool:
        """Espera la confirmación final del firmware (serial y/o UDP).

        Returns True si se recibió confirmación, False si expiró el timeout.
        """
        timeout = self.final_ack_timeout if timeout is None else float(timeout)
        if timeout <= 0:
            return False

        with self._lock:
            if self._state not in (
                SessionState.STOP_REQUESTED,
                SessionState.WAIT_FINAL_ACK,
            ):
                return bool(getattr(self.receiver, "statistics", lambda: {})().get("final_ack_success"))

            self._state = SessionState.WAIT_FINAL_ACK

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            stats = {}
            try:
                stats = self.receiver.statistics()
            except Exception:
                pass
            if stats.get("final_ack_received"):
                with self._lock:
                    self._state = SessionState.DRAINING
                    if stats.get("final_ack_success"):
                        self._close_result = "normal"
                    elif (stats.get("final_ack") or {}).get("drain_status") in (1, 2):
                        self._close_result = "drain_failed"
                    else:
                        self._close_result = "integrity_failed"
                if stats.get("final_ack_success"):
                    logger.info("Cierre PDS2 confirmado: END_STREAM y FINAL_ACK válidos")
                    return True
                logger.error("FINAL_ACK recibido, pero el drenaje o END_STREAM no es válido")
                return False
            time.sleep(0.05)

        logger.warning(
            "Timeout (%.1f s) esperando confirmación final del firmware",
            timeout,
        )
        with self._lock:
            if self._close_result is None:
                self._close_result = "timeout"
            self._state = SessionState.DRAINING
        return False

    def stop(self, forced: bool = False) -> None:
        """Detiene el receptor y finaliza la sesión serial.

        En PDS2, el cierre normal solicita STOP y espera FINAL_ACK antes de
        detener el lector; forced=True omite el handshake de cierre.
        """
        if (not forced and self.started and self.protocol == "pds2"
                and self.initialized
                and self.state == SessionState.RUNNING):
            self.request_controlled_stop()
            self.wait_final_ack(self.final_ack_timeout)

        with self._lock:
            if not self._started:
                logger.debug("La sesión serial ya está detenida.")
                self._state = SessionState.CLOSED
                return

            if forced:
                self._state = SessionState.FORCED_STOP
                if self._close_result is None:
                    self._close_result = "forced"
            elif self._state not in (
                SessionState.STOP_REQUESTED,
                SessionState.WAIT_FINAL_ACK,
                SessionState.DRAINING,
                SessionState.FORCED_STOP,
            ):
                # Cierre directo sin secuencia controlada previa.
                self._state = SessionState.DRAINING
                if self._close_result is None:
                    self._close_result = "normal"

            try:
                # Preferir la API extendida del receptor actualizado.
                stop_kwargs = {}
                import inspect
                sig = None
                try:
                    sig = inspect.signature(self.receiver.stop)
                except (TypeError, ValueError):
                    pass
                if sig is not None:
                    if "forced" in sig.parameters:
                        stop_kwargs["forced"] = forced or self._close_result == "forced"
                    if "drain_timeout" in sig.parameters:
                        stop_kwargs["drain_timeout"] = 0.0 if forced else self.drain_timeout
                    if "join_timeout" in sig.parameters:
                        stop_kwargs["join_timeout"] = 2.0

                if stop_kwargs:
                    self.receiver.stop(**stop_kwargs)
                else:
                    self.receiver.stop()
            finally:
                self._started = False
                self._initialized = False
                self._state = SessionState.CLOSED

            logger.info(
                "Sesión serial detenida (resultado=%s, estado=%s)",
                self._close_result or "unknown",
                self._state.name,
            )

    def session_summary(self) -> dict:
        """Resumen del ciclo de vida de la sesión para el reporte final."""
        with self._lock:
            return {
                "protocol": self.protocol,
                "mode": self.mode,
                "state": self._state.name,
                "close_result": self._close_result,
                "stop_requested_at": self._stop_requested_at,
                "started": self._started,
                "initialized": self._initialized,
                "session_id": getattr(self.receiver, "statistics", lambda: {})().get("session_id"),
                "sync_info": getattr(self.receiver, "statistics", lambda: {})().get("sync_ok"),
            }
