"""USB-serial receiver for PDS2, with PDS1 read compatibility.

Writes the ESP32's actual input and filtered channels to separate int32
RingBuffers. No host-side filter is applied here.

Actualización: cierre normal vs forzado, drenaje de bytes pendientes,
estadísticas de cierre y soporte para confirmación final de sesión.
"""
from __future__ import annotations

from collections import deque
import logging
import threading
import time
import struct
from typing import Optional, Callable

from protocol.control import (
    PDC2CRCError,
    PDC2HeaderError,
    PDC2Frame,
    PDC2_MAGIC,
    PDC2StreamParser,
    PDC2Type,
)
from protocol.pds2 import (
    PDS2StreamParser,
    AudioFrame,
    UINT32_MASK,
    UINT32_HALF_RANGE,
    MODE_ORIGINAL,
    MODE_GRAVES,
    PDS2_MAGIC,
    PDS2_HEADER,
    PDS2_CRC_BYTES,
    HEADER_BYTES as PDS2_HEADER_BYTES,
)

logger = logging.getLogger(__name__)
MAX_READ_CHUNK = 8192


class PDS2SerialReceiver:
    def __init__(self, input_ring, filtered_ring=None, port: str = "COM6",
                 baudrate: int = 1_500_000, timeout: float = 0.02,
                 expected_sample_rate: int = 16_000,
                 expected_num_samples: int = 160,
                 accept_pds1: bool = True,
                 on_frame: Optional[Callable[[AudioFrame], None]] = None,
                 synchronized: bool = False):
        if not port or not port.strip():
            raise ValueError(
                "Specify a serial port such as COM6 (Windows), "
                "/dev/ttyUSB0 (Linux), or /dev/cu.usbmodemXXXX (macOS)"
            )
        if baudrate <= 0 or timeout <= 0:
            raise ValueError("baudrate and timeout must be positive")
        self.input_ring = input_ring
        self.filtered_ring = filtered_ring
        self.port = port
        self.baudrate = int(baudrate)
        self.timeout = float(timeout)
        self.parser = PDS2StreamParser(expected_sample_rate,
                                      expected_num_samples, accept_pds1)
        self.on_frame = on_frame
        self.serial_port = None
        self.thread = None
        self._stop_event = threading.Event()
        self._lifecycle_lock = threading.RLock()
        self._stats_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._sync_lock = threading.Lock()
        self._sync_enabled = bool(synchronized)
        self._stream_ready = threading.Event()
        self._sync_complete = threading.Event()
        self._sync_error = None
        self._control_buffer = bytearray()
        if not self._sync_enabled:
            self._stream_ready.set()
        self.pdc2_parser = PDC2StreamParser()
        self._last_sequence = None
        self._last_frame_time = None
        self._intervals = deque(maxlen=512)
        self._current_mode = None
        self._binary_buffer = bytearray()
        self._ready_event = threading.Event()
        self._sync_ok_event = threading.Event()
        self._final_ack_event = threading.Event()
        self._session_id = None
        self._sync_ok_info = None

        # Estado de cierre
        self._closing = False
        self._close_mode = None          # "normal" | "forced"
        self._close_started_at: Optional[float] = None
        self._close_finished_at: Optional[float] = None
        self._bytes_pending_at_stop = 0
        self._frames_during_close = 0
        self._incomplete_frames_at_end = 0
        self._final_ack_received = False
        self._final_ack_at: Optional[float] = None
        self._final_ack_info = None
        self._final_ack_success = False
        self._end_stream_info = None
        self._end_stream_consistent: Optional[bool] = None
        self._end_stream_errors: list[str] = []

        self._stats = {
            "received_packets": 0, "lost_packets": 0,
            "duplicate_packets": 0, "out_of_order_packets": 0,
            "total_samples": 0, "total_bytes": 0,
            "serial_errors": 0, "mode_original_frames": 0,
            "mode_graves_frames": 0, "filtered_samples": 0,
            "mode_changes": 0, "pdc2_frames": 0,
            "pdc2_crc_errors": 0, "pdc2_invalid_frames": 0,
            "session_id_mismatches": 0,
        }

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive() and not self._stop_event.is_set()

    @property
    def current_mode(self):
        with self._stats_lock:
            return self._current_mode

    @property
    def close_mode(self) -> Optional[str]:
        with self._stats_lock:
            return self._close_mode

    def configure_sync(self, enabled: bool) -> None:
        """Configure START/READY before start(); safe for legacy unsynchronized runs."""
        with self._lifecycle_lock:
            if self.thread is not None and self.thread.is_alive():
                raise RuntimeError("Sync mode must be configured before receiver.start()")
            self._sync_enabled = bool(enabled)
            self._sync_error = None
            self._control_buffer.clear()
            self._sync_complete.clear()
            self._ready_event.clear()
            self._sync_ok_event.clear()
            self._session_id = None
            self._sync_ok_info = None
            self._final_ack_event.clear()
            self._final_ack_received = False
            self._final_ack_info = None
            self._final_ack_success = False
            self._end_stream_info = None
            self._end_stream_consistent = None
            self._end_stream_errors = []
            self._binary_buffer.clear()
            if self._sync_enabled:
                self._stream_ready.clear()
            else:
                self._stream_ready.set()

    def synchronize(self, timeout: float = 5.0) -> None:
        """Ejecuta START -> READY -> SYNC_ACK -> PDC2 SYNC_OK del firmware v0.4.0."""
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if not self.running:
            raise RuntimeError("Serial receiver must be running before synchronize()")
        port = self.serial_port
        if port is None or not port.is_open:
            raise RuntimeError("Serial port is not open")
        with self._sync_lock:
            self._sync_enabled = True
            self._stream_ready.clear()
            self._ready_event.clear()
            self._sync_complete.clear()
            self._sync_ok_event.clear()
            self._sync_error = None
            self._control_buffer.clear()
            self._binary_buffer.clear()
            self.parser.reset()
            self._session_id = None
            self._sync_ok_info = None
            self._last_sequence = None
            self._final_ack_event.clear()
            self._final_ack_received = False
            self._final_ack_info = None
            self._final_ack_success = False
            self._end_stream_info = None
            self._end_stream_consistent = None
            self._end_stream_errors = []
            try:
                with self._write_lock:
                    port.write(b"START\n")
                    port.flush()
            except Exception as exc:
                self._sync_error = exc
                raise RuntimeError("Could not send PDS2 START command") from exc
            if not self._ready_event.wait(timeout):
                raise TimeoutError(f"Timeout esperando READY del ESP32 ({timeout:.1f} s)")
            with self._write_lock:
                port.write(b"SYNC_ACK\n")
                port.flush()
            if not self._sync_ok_event.wait(timeout):
                raise TimeoutError(f"Timeout esperando PDC2 SYNC_OK ({timeout:.1f} s)")
            if self._sync_error is not None:
                raise RuntimeError("PDS2/PDC2 handshake failed") from self._sync_error
            self._sync_complete.set()
            logger.info("PDS2/PDC2 handshake completado; session_id=%s",
                        self._session_id.hex().upper() if self._session_id else "N/D")

    def start_stream(self, timeout: float = 5.0) -> None:
        """Inicia la sesión requerida por el firmware v0.4.0."""
        self.synchronize(timeout=timeout)

    @property
    def session_id(self):
        return self._session_id


    def _consume_control_until_ready(self, chunk: bytes) -> bytes:
        """Consume startup/control text and return binary bytes after READY, if any."""
        self._control_buffer.extend(chunk)
        while True:
            newline = self._control_buffer.find(b"\n")
            if newline < 0:
                if len(self._control_buffer) > 256:
                    logger.warning("Discarding oversized serial control line before READY")
                    self._control_buffer.clear()
                return b""
            line = bytes(self._control_buffer[:newline + 1])
            del self._control_buffer[:newline + 1]
            stripped = line.rstrip(b"\r\n")
            if stripped == b"READY":
                remainder = bytes(self._control_buffer)
                self._control_buffer.clear()
                self._stream_ready.set()
                self._ready_event.set()
                self._sync_complete.set()
                return remainder
            # Posible confirmación de cierre final del firmware.
            if stripped in (b"FINAL_ACK", b"SESSION_END", b"STOP_ACK"):
                with self._stats_lock:
                    self._final_ack_received = True
                    self._final_ack_at = time.monotonic()
                logger.info("Confirmación final serial recibida: %s", stripped.decode(errors="replace"))
            # Ignore boot messages and any non-READY lines before the handshake.

    def start(self) -> None:
        with self._lifecycle_lock:
            if self.running:
                logger.warning("PDS2SerialReceiver already running")
                return
            if self.thread is not None and self.thread.is_alive():
                raise RuntimeError(
                    "The previous PDS2 receive thread has not stopped yet"
                )
            try:
                import serial
            except ImportError as exc:
                raise RuntimeError(
                    "Install pyserial: python -m pip install pyserial"
                ) from exc

            port = serial.Serial(
                port=self.port, baudrate=self.baudrate,
                bytesize=serial.EIGHTBITS, parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE, timeout=self.timeout,
                write_timeout=0.5,
            )
            # The ESP32 may reset when the USB-UART port is opened.
            try:
                port.reset_input_buffer()
            except (AttributeError, OSError):
                logger.debug("Could not reset the PDS2 serial input buffer")

            self.serial_port = port
            self._stop_event.clear()
            self._closing = False
            self._close_mode = None
            self._close_started_at = None
            self._close_finished_at = None
            self._bytes_pending_at_stop = 0
            self._frames_during_close = 0
            self._incomplete_frames_at_end = 0
            self._final_ack_received = False
            self._final_ack_at = None
            self._final_ack_info = None
            self._final_ack_success = False
            self._end_stream_info = None
            self._end_stream_consistent = None
            self._end_stream_errors = []
            self._sync_complete.clear()
            self._ready_event.clear()
            self._sync_ok_event.clear()
            self._final_ack_event.clear()
            self._session_id = None
            self._sync_ok_info = None
            self._binary_buffer.clear()
            self._sync_error = None
            self._control_buffer.clear()
            if self._sync_enabled:
                self._stream_ready.clear()
            else:
                self._stream_ready.set()
            self.thread = threading.Thread(
                target=self._receive_loop,
                name="PDS2SerialReceiver",
                daemon=True,
            )
            try:
                self.thread.start()
            except Exception:
                self._stop_event.set()
                self.thread = None
                self.serial_port = None
                port.close()
                raise
            logger.info(
                "PDS2 serial opened: %s @ %d baud", self.port, self.baudrate
            )

    def request_stop(self) -> None:
        """Solicita cierre normal: deja de aceptar nuevas tramas de audio
        pero permite drenar los bytes ya recibidos."""
        with self._lifecycle_lock:
            if not self.running and not self._closing:
                return
            self._closing = True
            with self._stats_lock:
                if self._close_mode is None:
                    self._close_mode = "normal"
                    self._close_started_at = time.monotonic()
            # No se activa _stop_event todavía; el hilo sigue leyendo.
            logger.info("Cierre normal solicitado: drenando bytes pendientes")

    def stop(self, join_timeout: float = 2.0, forced: bool = False,
             drain_timeout: float = 1.5) -> None:
        """Detiene el receptor.

        - forced=False (cierre normal): intenta drenar bytes pendientes hasta
          drain_timeout antes de cancelar la lectura y cerrar el puerto.
        - forced=True: cancela inmediatamente la lectura bloqueada.
        """
        if join_timeout < 0:
            raise ValueError("join_timeout must not be negative")
        with self._lifecycle_lock:
            now = time.monotonic()
            with self._stats_lock:
                if self._close_mode is None:
                    self._close_mode = "forced" if forced else "normal"
                    self._close_started_at = now
                elif forced:
                    self._close_mode = "forced"

            port = self.serial_port
            # Registrar bytes pendientes en el momento de la solicitud.
            if port is not None:
                try:
                    pending = int(getattr(port, "in_waiting", 0) or 0)
                    with self._stats_lock:
                        self._bytes_pending_at_stop = pending
                except Exception:
                    pass

            if not forced and drain_timeout > 0 and self.running:
                # Fase de drenaje: dejar que el hilo procese lo que ya está en tránsito.
                logger.info(
                    "Drenando receptor serial (timeout %.1f s, bytes pendientes≈%d)",
                    drain_timeout, self._bytes_pending_at_stop,
                )
                deadline = time.monotonic() + drain_timeout
                while time.monotonic() < deadline and self.running:
                    time.sleep(0.02)
                    if port is not None:
                        try:
                            if int(getattr(port, "in_waiting", 0) or 0) == 0:
                                # Pequeña espera adicional para el último chunk.
                                time.sleep(0.05)
                                if int(getattr(port, "in_waiting", 0) or 0) == 0:
                                    break
                        except Exception:
                            break

            # Activar parada definitiva.
            self._stop_event.set()
            self._sync_error = RuntimeError("Receiver stopped before READY")
            self._sync_complete.set()

            thread = self.thread
            close_error = None
            if port is not None:
                cancel_read = getattr(port, "cancel_read", None)
                if callable(cancel_read):
                    try:
                        cancel_read()
                    except Exception:
                        logger.warning(
                            "Could not cancel the pending PDS2 serial read",
                            exc_info=True,
                        )
                try:
                    port.close()
                except Exception as exc:
                    close_error = exc
                    logger.exception("Could not close the PDS2 serial port")

            if (
                thread is not None
                and thread.is_alive()
                and thread is not threading.current_thread()
            ):
                thread.join(join_timeout)
            if thread is not None and thread.is_alive():
                logger.error(
                    "PDS2 receive thread did not stop within %.1f seconds",
                    join_timeout,
                )
                # No lanzamos excepción para no abortar el cierre de la aplicación;
                # se registra en estadísticas.
            with self._stats_lock:
                self._close_finished_at = time.monotonic()
                # Intentar estimar tramas incompletas del parser.
                parser_stats = getattr(self.parser, "stats", {}) or {}
                self._incomplete_frames_at_end = int(
                    parser_stats.get("incomplete_frames", 0)
                    or parser_stats.get("partial_frames", 0)
                    or 0
                )

            if self.thread is thread:
                self.thread = None
            if self.serial_port is port:
                self.serial_port = None
            if close_error is not None:
                raise RuntimeError("Could not close the PDS2 serial port") from close_error

            logger.info(
                "PDS2 serial detenido (modo=%s, duración_cierre=%.3f s)",
                self._close_mode,
                (self._close_finished_at - self._close_started_at)
                if self._close_started_at and self._close_finished_at else 0.0,
            )

    def send_mode(self, mode) -> None:
        """Send firmware command 'o' (ORIGINAL) or 'g' (GRAVES)."""
        if isinstance(mode, str):
            value = mode.strip().upper()
            if value == "ORIGINAL":
                command = b"o"
            elif value == "GRAVES":
                command = b"g"
            else:
                raise ValueError("mode must be ORIGINAL or GRAVES")
        elif mode == MODE_ORIGINAL:
            command = b"o"
        elif mode == MODE_GRAVES:
            command = b"g"
        else:
            raise ValueError("mode must be ORIGINAL/0 or GRAVES/1")
        if self.serial_port is None or not self.serial_port.is_open:
            raise RuntimeError("Serial port is not open")
        with self._write_lock:
            self.serial_port.write(command)
            self.serial_port.flush()

    def send_stop_command(self) -> None:
        """Envía comando de finalización controlada al firmware (si lo soporta).

        El firmware puede implementar 'x' o 'STOP\\n' como señal de cierre.
        Si no está implementado, simplemente no habrá efecto.
        """
        if self.serial_port is None or not self.serial_port.is_open:
            return
        try:
            with self._write_lock:
                self.serial_port.write(b"x")
                self.serial_port.flush()
            logger.info("Comando de parada controlada enviado al firmware")
        except Exception:
            logger.exception("No se pudo enviar el comando de parada al firmware")

    def _receive_loop(self) -> None:
        port = self.serial_port
        try:
            while not self._stop_event.is_set() and port is not None:
                waiting = int(getattr(port, "in_waiting", 0))
                read_size = min(max(waiting, 1), MAX_READ_CHUNK)
                chunk = port.read(read_size)
                if not chunk:
                    continue
                with self._stats_lock:
                    self._stats["total_bytes"] += len(chunk)
                if not self._stream_ready.is_set():
                    chunk = self._consume_control_until_ready(chunk)
                    if not chunk:
                        continue
                self._feed_mixed_stream(chunk)
        except Exception as exc:
            if not self._stop_event.is_set():
                with self._stats_lock:
                    self._stats["serial_errors"] += 1
                logger.exception("PDS2 serial receiver failed: %s", exc)
        finally:
            logger.info("PDS2 serial receive thread stopped")

    def _feed_mixed_stream(self, data: bytes) -> None:
        """Demultiplexa el flujo serial mixto PDS2/PDC2 sin perder fragmentos."""
        if data:
            self._binary_buffer.extend(data)
        while True:
            pds_pos = self._binary_buffer.find(PDS2_MAGIC)
            pdc_pos = self._binary_buffer.find(PDC2_MAGIC)
            candidates = [(pds_pos, "pds2"), (pdc_pos, "pdc2")]
            candidates = [(pos, kind) for pos, kind in candidates if pos >= 0]
            if not candidates:
                keep = min(len(self._binary_buffer), 3)
                discard = len(self._binary_buffer) - keep
                if discard:
                    del self._binary_buffer[:discard]
                return
            pos, kind = min(candidates, key=lambda item: item[0])
            if pos:
                del self._binary_buffer[:pos]
            if kind == "pdc2":
                try:
                    frame_len = self.pdc2_parser.candidate_size(self._binary_buffer)
                except PDC2HeaderError:
                    with self._stats_lock:
                        self._stats["pdc2_invalid_frames"] += 1
                    del self._binary_buffer[0]
                    continue
                if frame_len is None:
                    return
                if len(self._binary_buffer) < frame_len:
                    return
                try:
                    frame = self.pdc2_parser.parse_candidate(
                        bytes(self._binary_buffer[:frame_len])
                    )
                except PDC2CRCError:
                    with self._stats_lock:
                        self._stats["pdc2_crc_errors"] += 1
                    del self._binary_buffer[0]
                    continue
                del self._binary_buffer[:frame_len]
                self._accept_pdc2(frame)
            else:
                if len(self._binary_buffer) < PDS2_HEADER_BYTES:
                    return
                try:
                    fields = PDS2_HEADER.unpack_from(self._binary_buffer)
                    payload_len = int(fields[9])
                except (struct.error, IndexError, TypeError):
                    del self._binary_buffer[0]
                    continue
                max_payload = 2 * self.parser.expected_num_samples * 3
                if payload_len < 0 or payload_len > max_payload:
                    del self._binary_buffer[0]
                    continue
                frame_len = PDS2_HEADER_BYTES + payload_len + PDS2_CRC_BYTES
                if len(self._binary_buffer) < frame_len:
                    return
                raw_frame = bytes(self._binary_buffer[:frame_len])
                del self._binary_buffer[:frame_len]
                for frame in self.parser.feed(raw_frame):
                    if self._closing:
                        with self._stats_lock:
                            self._frames_during_close += 1
                    self._accept_frame(frame)

    def _accept_pdc2(self, frame: PDC2Frame) -> None:
        message_type = frame.message_type
        with self._stats_lock:
            self._stats["pdc2_frames"] += 1
            if (message_type != PDC2Type.SYNC_OK and self._session_id is not None
                    and frame.session_id != self._session_id):
                self._stats["session_id_mismatches"] += 1
                return
        if message_type == PDC2Type.SYNC_OK:
            try:
                sync_info = frame.decode_sync_ok()
            except ValueError:
                with self._stats_lock:
                    self._stats["pdc2_invalid_frames"] += 1
                return
            if (sync_info["sample_rate"] != self.parser.expected_sample_rate
                    or sync_info["block_samples"] != self.parser.expected_num_samples):
                with self._stats_lock:
                    self._stats["pdc2_invalid_frames"] += 1
                self._sync_error = ValueError("SYNC_OK parameters do not match PDS2 configuration")
                self._sync_ok_event.set()
                return
            self._session_id = frame.session_id
            self._sync_ok_info = sync_info
            self._last_sequence = (sync_info["initial_sequence"] - 1) & UINT32_MASK
            self._sync_ok_event.set()
        elif message_type == PDC2Type.END_STREAM:
            try:
                end_info = frame.decode_end_stream()
            except ValueError:
                with self._stats_lock:
                    self._stats["pdc2_invalid_frames"] += 1
                return
            with self._stats_lock:
                self._end_stream_info = end_info
                self._end_stream_errors = []
                expected_frames = self._stats["received_packets"]
                if end_info["frames"] != expected_frames:
                    self._end_stream_errors.append(
                        f"frames firmware={end_info['frames']} "
                        f"PC_received={expected_frames}"
                    )
                if end_info["frames"] and end_info["last_sequence"] != self._last_sequence:
                    self._end_stream_errors.append(
                        f"last_sequence firmware={end_info['last_sequence']} "
                        f"PC={self._last_sequence}"
                    )
                self._end_stream_consistent = not self._end_stream_errors
        elif message_type == PDC2Type.FINAL_ACK:
            try:
                ack_info = frame.decode_final_ack()
            except ValueError:
                with self._stats_lock:
                    self._stats["pdc2_invalid_frames"] += 1
                return
            with self._stats_lock:
                self._final_ack_received = True
                self._final_ack_at = time.monotonic()
                self._final_ack_info = ack_info
                self._final_ack_success = (
                    ack_info["drain_status"] == 0
                    and self._end_stream_consistent is True
                    and self._end_stream_info is not None
                    and ack_info["frames"] == self._end_stream_info["frames"]
                    and ack_info["samples"] == self._end_stream_info["samples"]
                )
            self._final_ack_event.set()

    def _accept_frame(self, frame: AudioFrame) -> None:
        now = time.perf_counter()
        with self._stats_lock:
            if self._last_sequence is not None:
                delta = (frame.sequence - self._last_sequence) & UINT32_MASK
                if delta == 0:
                    self._stats["duplicate_packets"] += 1
                    return
                if delta < UINT32_HALF_RANGE:
                    if delta > 1:
                        self._stats["lost_packets"] += delta - 1
                    self._last_sequence = frame.sequence
                else:
                    self._stats["out_of_order_packets"] += 1
                    return
            else:
                self._last_sequence = frame.sequence
            if self._last_frame_time is not None:
                self._intervals.append((now - self._last_frame_time) * 1000.0)
            self._last_frame_time = now
            mode_changed = self._current_mode is not None and self._current_mode != frame.mode
            if mode_changed:
                self._stats["mode_changes"] += 1
            self._current_mode = frame.mode
            self._stats["received_packets"] += 1
            self._stats["total_samples"] += frame.num_samples
            if frame.mode == MODE_GRAVES:
                self._stats["mode_graves_frames"] += 1
            else:
                self._stats["mode_original_frames"] += 1
            if frame.filtered_samples is not None:
                self._stats["filtered_samples"] += int(frame.filtered_samples.size)

        if mode_changed:
            self.input_ring.clear()
            if self.filtered_ring is not None:
                self.filtered_ring.clear()
        self.input_ring.write(frame.input_samples)
        if frame.filtered_samples is not None and self.filtered_ring is not None:
            self.filtered_ring.write(frame.filtered_samples)
        if self.on_frame is not None:
            try:
                self.on_frame(frame)
            except Exception:
                logger.exception("PDS2 on_frame callback failed")

    def statistics(self) -> dict:
        with self._stats_lock:
            result = dict(self._stats)
            result["last_sequence"] = self._last_sequence
            result["session_id"] = self._session_id.hex().upper() if self._session_id else None
            result["sync_ok"] = dict(self._sync_ok_info) if self._sync_ok_info else None
            result["end_stream_received"] = self._end_stream_info is not None
            result["end_stream"] = dict(self._end_stream_info) if self._end_stream_info else None
            result["end_stream_consistent"] = self._end_stream_consistent
            result["end_stream_errors"] = list(self._end_stream_errors)
            result["current_mode"] = (None if self._current_mode is None else
                                      "GRAVES" if self._current_mode == MODE_GRAVES else "ORIGINAL")
            intervals = list(self._intervals)
            result["frame_interval_ms_avg"] = (sum(intervals) / len(intervals) if intervals else None)
            result["frame_rate_hz_est"] = (1000.0 / result["frame_interval_ms_avg"]
                                           if result["frame_interval_ms_avg"] else None)
            # Estadísticas de cierre
            result["close_mode"] = self._close_mode
            result["close_duration_s"] = (
                round(self._close_finished_at - self._close_started_at, 3)
                if self._close_started_at and self._close_finished_at else None
            )
            result["bytes_pending_at_stop"] = self._bytes_pending_at_stop
            result["frames_during_close"] = self._frames_during_close
            result["incomplete_frames_at_end"] = self._incomplete_frames_at_end
            result["final_ack_received"] = self._final_ack_received
            result["final_ack_at"] = self._final_ack_at
            result["final_ack"] = dict(self._final_ack_info) if self._final_ack_info else None
            result["final_ack_success"] = self._final_ack_success
        result["parser"] = dict(self.parser.stats)
        result["input_ring"] = self.input_ring.statistics() if hasattr(self.input_ring, "statistics") else None
        result["filtered_ring"] = (self.filtered_ring.statistics()
                                   if self.filtered_ring is not None and hasattr(self.filtered_ring, "statistics")
                                   else None)
        return result
