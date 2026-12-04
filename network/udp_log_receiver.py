"""Receptor UDP de diagnóstico para PDS-TR.

Canal independiente del flujo binario PDS1/PDS2 por USB-serial.
La configuración de host, puerto y límites se obtiene de config.settings.
- No recibe muestras de audio ni modifica el RingBuffer.
- Consolida la salida en reportes cada 4 s.
- Presenta un resumen acumulado al detener el receptor.
- Estima mensajes esperados/perdidos a partir de blocks_processed.
- Distingue telemetría periódica de telemetría final (event_type / final_snapshot).
- Detecta telemetría obsoleta y ausencia de snapshot final confirmado.
- console_reports=False silencia el reporte propio (lo imprime la aplicación).
"""
from __future__ import annotations

import json
import logging
import math
import socket
import threading
import time
from collections import Counter
from datetime import datetime
from typing import Any, Callable, Optional

from config.settings import (
    UDP_LOG_HOST, UDP_LOG_PORT, UDP_LOG_MAX_MESSAGE_BYTES,
    UDP_LOG_REPORT_INTERVAL_S, UDP_LOG_SOCKET_TIMEOUT_S, UDP_LOG_RECV_BUFFER_BYTES,
    DIAG_REPORT_MS, DIAG_PERIOD_BLOCKS, UDP_STALE_FACTOR, CONSISTENCY_TOLERANCE_FRAMES,
)

logger = logging.getLogger(__name__)

# Semántica de los campos de diagnóstico PDS-TR.
CUMULATIVE_COUNTER_FIELDS = {
    "blocks_processed",
    "limiter_activations_total",
    "i2s_read_errors_total",
    "i2s_write_errors_total",
    "dropped_frames_total",
    "serial_errors_total",
    "pds2_frames_enqueued_total",
    "pds2_frames_written_total",
    "diag_messages_sent",
}
CUMULATIVE_TIME_FIELDS = {"uptime_ms"}
CUMULATIVE_MAX_FIELDS = {"process_max_us"}
RUNNING_AVERAGE_FIELDS = {"process_avg_us"}
INSTANT_MEASUREMENT_FIELDS = {"input_peak_dbfs", "wifi_rssi_dbm"}
CONFIGURATION_FIELDS = {"block_period_ms", "block_samples", "fs_hz"}

REPORT_INTERVAL_S = UDP_LOG_REPORT_INTERVAL_S


class _Console:
    """Salida ANSI con degradación automática si la terminal no admite color."""

    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    CYAN = "\033[36m"
    BLUE = "\033[34m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    RED = "\033[31m"
    MAGENTA = "\033[35m"

    def __init__(self, enabled: Optional[bool] = None) -> None:
        import os
        import sys

        if enabled is None:
            enabled = bool(
                sys.stdout.isatty()
                and os.getenv("NO_COLOR") is None
                and os.getenv("TERM", "") != "dumb"
            )
        self.enabled = enabled

    def paint(self, value: str, color: str) -> str:
        if not self.enabled:
            return value
        return f"{color}{value}{self.RESET}"

    def heading(self, value: str) -> None:
        print("\n" + self.paint("=" * 76, self.CYAN))
        print(self.paint(value, self.BOLD + self.CYAN))
        print(self.paint("=" * 76, self.CYAN))

    def line(self, label: str, value: Any, color: Optional[str] = None) -> None:
        text = f"  {label:<27}: {value}"
        print(self.paint(text, color) if color else text)


class UDPLogReceiver:
    """Receptor UDP con reportes periódicos, detección de snapshot final y
    clasificación de errores de recepción."""

    def __init__(
        self,
        host: str = UDP_LOG_HOST,
        port: int = UDP_LOG_PORT,
        recv_buffer_bytes: int = UDP_LOG_RECV_BUFFER_BYTES,
        socket_timeout: float = UDP_LOG_SOCKET_TIMEOUT_S,
        max_message_bytes: int = UDP_LOG_MAX_MESSAGE_BYTES,
        report_interval_s: float = REPORT_INTERVAL_S,
        color: Optional[bool] = None,
        show_payload: bool = True,
        console_reports: bool = True,
        diag_period_blocks: int = DIAG_PERIOD_BLOCKS,
        diag_period_s: float = DIAG_REPORT_MS / 1000.0,
        stale_factor: float = UDP_STALE_FACTOR,
        sequence_provider: Optional[Callable[[], Optional[int]]] = None,
        consistency_tolerance_frames: int = CONSISTENCY_TOLERANCE_FRAMES,
        expected_session_id: Optional[str] = None,
    ) -> None:
        if not 0 <= port <= 65535:
            raise ValueError("port debe estar entre 0 y 65535")
        if recv_buffer_bytes <= 0 or socket_timeout <= 0:
            raise ValueError("buffer y timeout deben ser positivos")
        if max_message_bytes <= 0:
            raise ValueError("max_message_bytes debe ser positivo")
        if report_interval_s <= 0:
            raise ValueError("report_interval_s debe ser positivo")
        if diag_period_blocks <= 0 or diag_period_s <= 0 or stale_factor <= 0:
            raise ValueError("diag_period_blocks, diag_period_s y stale_factor deben ser positivos")
        if consistency_tolerance_frames < 0:
            raise ValueError("consistency_tolerance_frames no puede ser negativo")

        self.host = host
        self.port = port
        self.recv_buffer_bytes = recv_buffer_bytes
        self.socket_timeout = socket_timeout
        self.max_message_bytes = max_message_bytes
        self.report_interval_s = float(report_interval_s)
        self.show_payload = show_payload
        self.console_reports = console_reports
        self.diag_period_blocks = int(diag_period_blocks)
        self.diag_period_s = float(diag_period_s)
        self.stale_factor = float(stale_factor)
        self.sequence_provider = sequence_provider
        self.consistency_tolerance_frames = int(consistency_tolerance_frames)
        self.expected_session_id = expected_session_id
        self.console = _Console(color)

        self._socket: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._report_lock = threading.Lock()

        self._started_at: Optional[float] = None
        self._diag_window_started_at: Optional[float] = None
        self._last_message_at: Optional[float] = None
        self._last_sender: Optional[str] = None
        self._last_message: Optional[str] = None
        self._last_payload: Any = None
        self._last_report_at: Optional[float] = None

        # Contadores de error clasificados
        self._packets_received = 0
        self._bytes_received = 0
        self._decode_errors = 0          # JSON / UTF-8
        self._structure_errors = 0       # no es objeto / campos requeridos
        self._numeric_errors = 0         # valor numérico inválido
        self._oversize_messages = 0
        self._socket_errors = 0
        self._valid_json_messages = 0
        self._message_types: Counter[str] = Counter()
        self._last_values: dict[str, Any] = {}
        self._measurement_max: dict[str, float] = {}
        self._measurement_sum: dict[str, float] = {}
        self._measurement_count: Counter[str] = Counter()
        self._measurement_min: dict[str, float] = {}
        self._counter_previous: dict[str, float] = {}
        self._counter_deltas: dict[str, float] = {}
        self._counter_window_deltas: dict[str, float] = {}
        self._counter_resets: Counter[str] = Counter()
        self._field_min: dict[str, float] = {}
        self._field_max: dict[str, float] = {}
        self._field_count: Counter[str] = Counter()

        # Snapshot final
        self._final_snapshot_received = False
        self._final_snapshot_at: Optional[float] = None
        self._final_snapshot_payload: Optional[dict] = None
        self._final_snapshot_session_id: Optional[str] = None
        self._rejected_final_other_session = 0
        self._rejected_session_mismatch = 0
        self._rejected_missing_session = 0

        self._reset_diag_locked()

    @staticmethod
    def _normalize_session_id(session_id: Any) -> Optional[str]:
        if session_id is None:
            return None
        value = str(session_id).strip().upper()
        value = value.replace("0X", "").replace("-", "").replace(":", "").replace(" ", "")
        return value or None

    def set_expected_session_id(self, session_id: Optional[str]) -> None:
        """Asocia el receptor UDP con la sesión PDS2 activa."""
        normalized = self._normalize_session_id(session_id)
        with self._lock:
            if normalized != self.expected_session_id:
                self.expected_session_id = normalized
                # No mezclar secuencias ni deltas si el identificador cambia en ejecución.
                self._reset_diag_locked()
                self._counter_previous.clear()
                self._counter_deltas.clear()
                self._counter_window_deltas.clear()
                self._last_blocks = None
                self._last_diag_at = None
                self._final_snapshot_received = False
                self._final_snapshot_at = None
                self._final_snapshot_payload = None
                self._final_snapshot_session_id = None

    def _reset_diag_locked(self) -> None:
        """Estado de la telemetría de diagnóstico (mensajes esperados y consistencia)."""
        self._diag_received = 0
        self._diag_expected = 0
        self._diag_lost_estimated = 0
        self._diag_counter_resets = 0
        self._last_blocks: Optional[int] = None
        self._last_diag_at: Optional[float] = None
        self._seq_checked = 0
        self._seq_last_diff: Optional[int] = None
        self._seq_max_abs_diff = 0
        self._seq_violations = 0
        self._reset_diag_window_locked()

    def _reset_diag_window_locked(self) -> None:
        self._counter_window_deltas.clear()
        self._win_diag_received = 0
        self._win_diag_expected = 0
        self._win_diag_lost = 0
        self._win_seq_violations = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, self.recv_buffer_bytes)
            sock.settimeout(self.socket_timeout)
            sock.bind((self.host, self.port))
        except Exception:
            sock.close()
            raise

        self._socket = sock
        self._stop_event.clear()
        now = time.monotonic()
        with self._lock:
            self._started_at = now
            self._diag_window_started_at = now
            self._last_report_at = now
            self._last_message_at = None
            self._last_sender = None
            self._last_message = None
            self._last_payload = None
            self._packets_received = 0
            self._bytes_received = 0
            self._decode_errors = 0
            self._structure_errors = 0
            self._numeric_errors = 0
            self._oversize_messages = 0
            self._socket_errors = 0
            self._valid_json_messages = 0
            self._message_types.clear()
            self._last_values.clear()
            self._measurement_max.clear()
            self._measurement_sum.clear()
            self._measurement_count.clear()
            self._measurement_min.clear()
            self._counter_previous.clear()
            self._counter_deltas.clear()
            self._counter_window_deltas.clear()
            self._counter_resets.clear()
            self._field_min.clear()
            self._field_max.clear()
            self._field_count.clear()
            self._final_snapshot_received = False
            self._final_snapshot_at = None
            self._final_snapshot_payload = None
            self._final_snapshot_session_id = None
            self._rejected_final_other_session = 0
            self._rejected_session_mismatch = 0
            self._rejected_missing_session = 0
            self._reset_diag_locked()

        self._thread = threading.Thread(
            target=self._run, name="UDPLogReceiver", daemon=True
        )
        self._thread.start()

        if self.console_reports:
            self.console.heading("PDS-TR | RECEPTOR DE DIAGNÓSTICO UDP")
            self.console.line("Estado", self.console.paint("ESCUCHANDO", self.console.GREEN))
            self.console.line("Dirección de escucha", f"{self.host}:{self.port}")
            self.console.line("Frecuencia de reporte", f"cada {self.report_interval_s:g} s")
            self.console.line("Canal de audio", "USB-serial independiente")
            self.console.line("Inicio de sesión", datetime.now().astimezone().isoformat(timespec="seconds"))
        logger.info("Receptor UDP escuchando en %s:%d", self.host, self.port)

    def _run(self) -> None:
        sock = self._socket
        if sock is None:
            return

        while not self._stop_event.is_set():
            try:
                data, addr = sock.recvfrom(self.max_message_bytes + 1)
            except socket.timeout:
                self._maybe_report()
                continue
            except OSError:
                if not self._stop_event.is_set():
                    with self._lock:
                        self._socket_errors += 1
                    logger.exception("Error de socket UDP")
                break

            self._handle_datagram(data, addr)

    def _handle_datagram(
        self, data: bytes, addr: tuple, now: Optional[float] = None
    ) -> None:
        """Procesa un datagrama ya recibido (separado de _run para poder probarlo)."""
        if now is None:
            now = time.monotonic()
        sender = f"{addr[0]}:{addr[1]}"
        with self._lock:
            self._packets_received += 1
            self._bytes_received += len(data)
            self._last_message_at = now
            self._last_sender = sender

        if len(data) > self.max_message_bytes:
            with self._lock:
                self._oversize_messages += 1
            logger.warning("Datagrama demasiado largo descartado: %d bytes", len(data))
            self._maybe_report()
            return

        try:
            message = data.decode("utf-8", errors="strict").rstrip("\r\n\x00")
        except UnicodeDecodeError:
            with self._lock:
                self._decode_errors += 1
            logger.warning("Datagrama UDP no UTF-8 descartado")
            self._maybe_report()
            return

        payload: Any = None
        try:
            payload = json.loads(message)
        except (json.JSONDecodeError, TypeError):
            with self._lock:
                self._decode_errors += 1
            self._maybe_report()
            return

        if not isinstance(payload, dict):
            with self._lock:
                self._structure_errors += 1
            self._maybe_report()
            return

        # Detectar telemetría final antes de tomar el lock de secuencia.
        is_final = self._is_final_message(payload)
        session_id = payload.get("session_id")
        incoming_session_id = self._normalize_session_id(session_id)
        rejected_session = False
        with self._lock:
            expected_session_id = self.expected_session_id
            if expected_session_id is not None:
                if incoming_session_id is None:
                    self._rejected_missing_session += 1
                    self._message_types["rejected_missing_session"] += 1
                    rejected_session = True
                elif incoming_session_id != expected_session_id:
                    self._rejected_session_mismatch += 1
                    if is_final:
                        self._rejected_final_other_session += 1
                    self._message_types["rejected_other_session"] += 1
                    rejected_session = True
        if rejected_session:
            logger.warning(
                "Telemetría UDP de sesión no válida descartada: recibido=%s esperado=%s",
                incoming_session_id or "N/D", expected_session_id,
            )
            self._maybe_report()
            return

        serial_sequence: Optional[int] = None
        if (
            not is_final
            and self.sequence_provider is not None
            and self._blocks_value(payload) is not None
        ):
            try:
                serial_sequence = self.sequence_provider()
            except Exception:
                logger.exception("sequence_provider falló")

        with self._lock:
            self._last_message = message
            self._last_payload = payload
            self._valid_json_messages += 1

            if is_final:
                self._handle_final_snapshot_locked(payload, session_id, now)
            else:
                msg_type = str(
                    payload.get("event_type")
                    or payload.get("type")
                    or payload.get("event")
                    or "periodic"
                )
                self._message_types[msg_type] += 1
                self._collect_numeric(payload)
                self._track_diag_locked(payload, now, serial_sequence)

        self._maybe_report()

    def _is_final_message(self, payload: dict[str, Any]) -> bool:
        """Reconoce mensajes de cierre final del firmware."""
        event_type = str(payload.get("event_type", "")).lower()
        if event_type in ("final", "session_end", "shutdown"):
            return True
        if payload.get("final_snapshot") is True:
            return True
        if payload.get("is_final") is True:
            return True
        return False

    def _handle_final_snapshot_locked(
        self, payload: dict[str, Any], session_id: Any, now: float
    ) -> None:
        """Registra un snapshot final si pertenece a la sesión activa."""
        sid = self._normalize_session_id(session_id)
        self._final_snapshot_received = True
        self._final_snapshot_at = now
        self._final_snapshot_payload = dict(payload)
        self._final_snapshot_session_id = sid
        self._message_types["final"] += 1
        self._collect_numeric(payload)
        # El snapshot final es un evento de cierre; no es un informe periódico
        # y no debe inflar el ratio de recepción de diagnósticos.
        logger.info("Snapshot final de telemetría UDP confirmado (session_id=%s)", sid)

    @staticmethod
    def _blocks_value(payload: dict[str, Any]) -> Optional[int]:
        value = payload.get("blocks_processed")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if not math.isfinite(float(value)):
            return None
        return int(value)

    def _track_diag_locked(
        self, payload: dict[str, Any], now: float, serial_sequence: Optional[int]
    ) -> None:
        """Mensajes esperados/perdidos y consistencia con la secuencia serial."""
        blocks = self._blocks_value(payload)
        if blocks is None:
            return
        self._diag_received += 1
        self._win_diag_received += 1

        if self._last_blocks is None:
            expected, lost = 1, 0
        elif blocks >= self._last_blocks:
            elapsed_msgs = max(1, round((blocks - self._last_blocks) / self.diag_period_blocks))
            expected, lost = elapsed_msgs, elapsed_msgs - 1
        else:
            # Contador retrocede: posible reinicio del ESP32.
            self._diag_counter_resets += 1
            expected, lost = 1, 0

        self._diag_expected += expected
        self._win_diag_expected += expected
        self._diag_lost_estimated += lost
        self._win_diag_lost += lost
        self._last_blocks = blocks
        self._last_diag_at = now

        if serial_sequence is not None:
            diff = blocks - (int(serial_sequence) + 1)
            self._seq_checked += 1
            self._seq_last_diff = diff
            self._seq_max_abs_diff = max(self._seq_max_abs_diff, abs(diff))
            if abs(diff) > self.consistency_tolerance_frames:
                self._seq_violations += 1
                self._win_seq_violations += 1
                logger.warning(
                    "Consistencia ESP32↔PC fuera de tolerancia: blocks_processed=%d "
                    "serial_seq+1=%d diff=%d (tol=%d)",
                    blocks, int(serial_sequence) + 1, diff, self.consistency_tolerance_frames,
                )

    def _collect_numeric(self, obj: dict[str, Any], prefix: str = "") -> None:
        """Clasifica campos según su semántica y acumula solo estadísticas válidas."""
        for key, value in obj.items():
            full_key = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(value, dict):
                self._collect_numeric(value, full_key)
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            if not math.isfinite(float(value)):
                # El llamador procesa el payload bajo self._lock. Re-adquirir
                # Lock aquí produciría un deadlock con NaN/Infinity.
                self._numeric_errors += 1
                continue

            number = float(value)
            self._last_values[full_key] = value
            self._field_count[full_key] += 1
            self._field_min[full_key] = min(self._field_min.get(full_key, number), number)
            self._field_max[full_key] = max(self._field_max.get(full_key, number), number)

            if full_key in CUMULATIVE_COUNTER_FIELDS:
                previous = self._counter_previous.get(full_key)
                if previous is not None:
                    if number >= previous:
                        delta = number - previous
                    else:
                        delta = number
                        self._counter_resets[full_key] += 1
                    self._counter_deltas[full_key] = self._counter_deltas.get(full_key, 0.0) + delta
                    self._counter_window_deltas[full_key] = self._counter_window_deltas.get(full_key, 0.0) + delta
                else:
                    self._counter_deltas.setdefault(full_key, 0.0)
                    self._counter_window_deltas.setdefault(full_key, 0.0)
                self._counter_previous[full_key] = number
                continue

            if full_key in INSTANT_MEASUREMENT_FIELDS:
                self._measurement_sum[full_key] = self._measurement_sum.get(full_key, 0.0) + number
                self._measurement_count[full_key] += 1
                self._measurement_min[full_key] = min(
                    self._measurement_min.get(full_key, number), number
                )
                self._measurement_max[full_key] = max(
                    self._measurement_max.get(full_key, number), number
                )

    def _maybe_report(self, force: bool = False) -> None:
        if not self.console_reports and not force:
            return
        now = time.monotonic()
        with self._lock:
            if self._started_at is None:
                return
            previous = self._last_report_at or self._started_at
            if not force and now - previous < self.report_interval_s:
                return
            self._last_report_at = now
            stats = self._statistics_locked(now)
            latest = self._last_message
            sender = self._last_sender

        with self._report_lock:
            self.console.heading(
                f"PDS-TR | REPORTE PERIÓDICO | t={self._format_duration(stats['elapsed_s'])}"
            )
            self.console.line("Datagramas recibidos", stats["packets_received"])
            self.console.line("Bytes recibidos", stats["bytes_received"])
            self.console.line("Mensajes JSON válidos", stats["valid_json_messages"])
            self.console.line("Errores de decodificación", stats["decode_errors"],
                              self.console.RED if stats["decode_errors"] else self.console.GREEN)
            self.console.line("Errores de estructura", stats.get("structure_errors", 0),
                              self.console.YELLOW if stats.get("structure_errors") else self.console.GREEN)
            self.console.line("Mensajes sobredimensionados", stats["oversize_messages"],
                              self.console.YELLOW if stats["oversize_messages"] else self.console.GREEN)
            self.console.line("Errores de socket", stats["socket_errors"],
                              self.console.RED if stats["socket_errors"] else self.console.GREEN)
            self.console.line("Último emisor", sender or "sin mensajes", self.console.DIM)
            age = stats["seconds_since_last_message"]
            self.console.line("Tiempo desde último mensaje", f"{age:.1f} s" if age is not None else "N/D")
            final_status = "CONFIRMADO" if stats["final_snapshot_received"] else "pendiente"
            self.console.line("Snapshot final", final_status,
                              self.console.GREEN if stats["final_snapshot_received"] else self.console.YELLOW)
            if stats["message_types"]:
                self.console.line("Tipos de mensaje", ", ".join(
                    f"{key}={value}" for key, value in sorted(stats["message_types"].items())
                ))
            if self.show_payload and latest:
                compact = latest.replace("\n", " ").strip()
                if len(compact) > 240:
                    compact = compact[:237] + "..."
                self.console.line("Último mensaje", compact, self.console.BLUE)
            print(self.console.paint("-" * 76, self.console.DIM))

    @staticmethod
    def _format_duration(seconds: float) -> str:
        total = max(0, int(seconds))
        hours, remainder = divmod(total, 3600)
        minutes, secs = divmod(remainder, 60)
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"

    def _statistics_locked(self, now: Optional[float] = None) -> dict[str, Any]:
        if now is None:
            now = time.monotonic()
        elapsed = now - self._started_at if self._started_at is not None else 0.0
        measurement_avg = {
            key: self._measurement_sum[key] / count
            for key, count in self._measurement_count.items() if count
        }
        silence = (
            round(now - self._last_message_at, 3)
            if self._last_message_at is not None else None
        )
        return {
            "host": self.host,
            "port": self.port,
            "running": bool(self._thread and self._thread.is_alive() and not self._stop_event.is_set()),
            "elapsed_s": round(elapsed, 3),
            "packets_received": self._packets_received,
            "bytes_received": self._bytes_received,
            "decode_errors": self._decode_errors,
            "structure_errors": self._structure_errors,
            "numeric_errors": self._numeric_errors,
            "oversize_messages": self._oversize_messages,
            "socket_errors": self._socket_errors,
            "valid_json_messages": self._valid_json_messages,
            "message_types": dict(self._message_types),
            "last_sender": self._last_sender,
            "last_message": self._last_message,
            "last_values": dict(self._last_values),
            "numeric_last_values": dict(self._last_values),
            "numeric_avg": measurement_avg,
            "measurement_avg": measurement_avg,
            "measurement_min": dict(self._measurement_min),
            "measurement_max": dict(self._measurement_max),
            "measurement_count": dict(self._measurement_count),
            "counter_deltas": dict(self._counter_deltas),
            "counter_resets": dict(self._counter_resets),
            "field_min": dict(self._field_min),
            "field_max": dict(self._field_max),
            "field_count": dict(self._field_count),
            "seconds_since_last_message": silence,
            "diag_messages_received": self._diag_received,
            "diag_messages_expected": self._diag_expected,
            "diag_messages_lost_estimated": self._diag_lost_estimated,
            "diag_receive_ratio": (
                self._diag_received / self._diag_expected if self._diag_expected else None
            ),
            "diag_counter_resets": self._diag_counter_resets,
            "last_blocks_processed": self._last_blocks,
            "sequence_consistency": {
                "checked": self._seq_checked,
                "last_diff": self._seq_last_diff,
                "max_abs_diff": self._seq_max_abs_diff,
                "violations": self._seq_violations,
                "tolerance_frames": self.consistency_tolerance_frames,
            },
            # Nuevos campos de cierre
            "final_snapshot_received": self._final_snapshot_received,
            "final_snapshot_at": self._final_snapshot_at,
            "final_snapshot_session_id": self._final_snapshot_session_id,
            "final_snapshot_payload": (
                dict(self._final_snapshot_payload)
                if self._final_snapshot_payload is not None else None
            ),
            "rejected_final_other_session": self._rejected_final_other_session,
            "rejected_session_mismatch": self._rejected_session_mismatch,
            "rejected_missing_session": self._rejected_missing_session,
            "expected_session_id": self.expected_session_id,
            "telemetry_stale": bool(
                silence is not None and silence > self.stale_factor * self.diag_period_s
            ),
        }

    def statistics(self) -> dict[str, Any]:
        with self._lock:
            return self._statistics_locked()

    def window_snapshot(self, now: Optional[float] = None) -> dict[str, Any]:
        """Resumen de la ventana desde la llamada anterior; reinicia la ventana.

        'stale' indica que no llegó ningún JSON de diagnóstico durante más de
        stale_factor × diag_period_s (o desde el inicio, si nunca llegó).
        """
        if now is None:
            now = time.monotonic()
        with self._lock:
            window_started = (
                self._diag_window_started_at
                if self._diag_window_started_at is not None
                else now
            )
            window_s = max(0.0, now - window_started)
            elapsed_expected = max(0, round(window_s / self.diag_period_s))
            messages_expected = max(self._win_diag_expected, elapsed_expected)
            if self._last_diag_at is not None:
                silence: Optional[float] = now - self._last_diag_at
            elif self._started_at is not None:
                silence = now - self._started_at
            else:
                silence = None
            snapshot = {
                "window_s": window_s,
                "messages_received": self._win_diag_received,
                "messages_expected": messages_expected,
                "messages_lost_estimated": self._win_diag_lost,
                "sequence_violations": self._win_seq_violations,
                "seconds_since_last_diag": (
                    round(silence, 3) if silence is not None else None
                ),
                "stale": bool(
                    silence is not None and silence > self.stale_factor * self.diag_period_s
                ),
                "rssi_dbm": self._last_values.get("wifi_rssi_dbm"),
                "last_values": dict(self._last_values),
                "counter_window_deltas": dict(self._counter_window_deltas),
                "total_received": self._diag_received,
                "total_expected": self._diag_expected,
                "total_lost_estimated": self._diag_lost_estimated,
                "socket_errors": self._socket_errors,
                "final_snapshot_received": self._final_snapshot_received,
            }
            self._reset_diag_window_locked()
            self._diag_window_started_at = now
        return snapshot

    def wait_for_final_snapshot(self, timeout: float = 6.0) -> bool:
        """Espera hasta timeout segundos la llegada de un snapshot final.

        Returns True si se recibió, False si expiró el timeout.
        """
        if timeout <= 0:
            return self._final_snapshot_received
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if self._final_snapshot_received:
                    return True
            time.sleep(0.05)
        with self._lock:
            return self._final_snapshot_received

    def print_final_summary(self) -> dict[str, Any]:
        stats = self.statistics()
        self.console.heading("PDS-TR | RESUMEN FINAL DE SESIÓN UDP")
        self.console.line("Tiempo total activo", self._format_duration(stats["elapsed_s"]))
        self.console.line("Dirección de escucha", f"{stats['host']}:{stats['port']}")
        self.console.line("Datagramas recibidos", stats["packets_received"])
        self.console.line("Volumen recibido", f"{stats['bytes_received']} bytes")
        self.console.line("Mensajes JSON válidos", stats["valid_json_messages"])
        self.console.line("Errores de decodificación", stats["decode_errors"],
                          self.console.RED if stats["decode_errors"] else self.console.GREEN)
        self.console.line("Errores de estructura", stats.get("structure_errors", 0),
                          self.console.YELLOW if stats.get("structure_errors") else self.console.GREEN)
        self.console.line("Mensajes sobredimensionados", stats["oversize_messages"],
                          self.console.YELLOW if stats["oversize_messages"] else self.console.GREEN)
        self.console.line("Errores de socket", stats["socket_errors"],
                          self.console.RED if stats["socket_errors"] else self.console.GREEN)
        final_ok = stats.get("final_snapshot_received", False)
        self.console.line(
            "Snapshot final",
            "CONFIRMADO" if final_ok else "NO RECIBIDO",
            self.console.GREEN if final_ok else self.console.YELLOW,
        )
        if stats.get("rejected_final_other_session"):
            self.console.line(
                "Finales de otra sesión",
                stats["rejected_final_other_session"],
                self.console.YELLOW,
            )
        self.console.line("Último emisor", stats["last_sender"] or "sin mensajes")
        self.console.line("Último mensaje recibido", stats["last_message"] or "ninguno", self.console.BLUE)
        self.console.heading("FIN DE LA SESIÓN PDS-TR UDP")
        return stats

    def stop(self, wait_final: bool = False, final_timeout: float = 0.0) -> None:
        """Detiene el receptor.

        Si wait_final=True y final_timeout>0, espera primero un snapshot final
        antes de cerrar el socket (útil en el cierre ordenado de la aplicación).
        """
        if wait_final and final_timeout > 0 and not self._final_snapshot_received:
            logger.info(
                "Esperando snapshot final UDP hasta %.1f s antes de detener el receptor",
                final_timeout,
            )
            self.wait_for_final_snapshot(timeout=final_timeout)

        self._stop_event.set()
        sock = self._socket
        self._socket = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        if self.console_reports:
            self.print_final_summary()
        logger.info("Receptor UDP detenido.")
