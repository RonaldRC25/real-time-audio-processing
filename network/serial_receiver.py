"""
Receptor USB-serial PDS1 para audio S24LE empaquetado.

Recibe tramas con cabecera de 16 bytes y payload de muestras S24LE.
Decodifica mediante protocol.packet y entrega np.int32 al RingBuffer.

Métricas para el reporte de sesión:
- Secuencia: tramas perdidas (huecos), duplicadas/antiguas y reinicios del emisor.
- Tramas rechazadas por el PC (Fs, num_samples, formato o estructura): avanzan la
  secuencia, de modo que NO se cuentan como perdidas.
- Recepción por trama: tiempo entre la primera observación del inicio de la trama
  y su recepción completa (resolución limitada por la lectura por bloques).
- Intervalo entre tramas contiguas y tasa efectiva (tramas/s, Fs efectiva).
- window_snapshot(): deltas de la ventana desde la llamada anterior.
"""

from __future__ import annotations

from collections import deque
import logging
import struct
import threading
import time
from typing import Any, Optional

import serial
from serial import SerialException

from config.settings import (
    PACKET_MAGIC,
    HEADER_SIZE,
    BLOCK_SAMPLES,
    SAMPLE_SIZE_BYTES,
    SAMPLE_RATE,
    FORMAT_ID_S24LE,
    SEQUENCE_RESTART_FRAMES,
)
from protocol.packet import HEADER_STRUCT, parse_packet, validate_header
from buffer.ring_buffer import RingBuffer

logger = logging.getLogger(__name__)

UINT32_MASK = 0xFFFFFFFF
UINT32_HALF_RANGE = 0x80000000
MAGIC_BYTES = struct.pack("<I", PACKET_MAGIC)
MAX_READ_CHUNK = 4096


class SerialReceiver:
    """Receptor serial ejecutado en un hilo independiente."""

    def __init__(
        self,
        ring_buffer: RingBuffer,
        port: str,
        baudrate: int = 921600,
        timeout: float = 0.05,
        expected_sample_rate: int = SAMPLE_RATE,
        expected_num_samples: int = BLOCK_SAMPLES,
        restart_frames: int = SEQUENCE_RESTART_FRAMES,
    ) -> None:
        if not port or not port.strip():
            raise ValueError(
                "Debe especificarse un puerto serial, por ejemplo COM6 "
                "(Windows), /dev/ttyUSB0 (Linux) o /dev/cu.usbmodemXXXX (macOS)."
            )
        if baudrate <= 0:
            raise ValueError("baudrate debe ser > 0.")
        if timeout <= 0:
            raise ValueError("timeout debe ser > 0.")
        if expected_sample_rate <= 0:
            raise ValueError("expected_sample_rate debe ser > 0.")
        if expected_num_samples <= 0:
            raise ValueError("expected_num_samples debe ser > 0.")
        if restart_frames < 2:
            raise ValueError("restart_frames debe ser >= 2.")

        self.ring_buffer = ring_buffer
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.expected_sample_rate = expected_sample_rate
        self.expected_num_samples = expected_num_samples
        self.restart_frames = restart_frames

        self.serial_port: Optional[serial.Serial] = None
        self.thread: Optional[threading.Thread] = None
        self.running = False
        self._stop_event = threading.Event()

        self._stats_lock = threading.Lock()
        self._last_sequence: Optional[int] = None
        self._first_sequence: Optional[int] = None
        self._sequence_span = 0          # tramas esperadas según la secuencia
        self._old_run_count = 0          # tramas "antiguas" correlativas seguidas
        self._old_run_last = 0
        self._last_frame_time: Optional[float] = None
        self._first_frame_time: Optional[float] = None
        self._span_at_first = 0
        self._started_at: Optional[float] = None
        self._intervals_ms = deque(maxlen=4096)
        self._recv_sum_ms = 0.0
        self._recv_n = 0
        self._recv_max_ms = 0.0

        self.received_packets = 0        # tramas válidas entregadas al RingBuffer
        self.lost_packets = 0            # huecos de secuencia (no llegaron)
        self.rejected_packets = 0        # llegaron, pero el PC las rechazó
        self.out_of_order_packets = 0
        self.stream_restarts = 0
        self.invalid_headers = 0
        self.invalid_packets = 0
        self.resync_bytes = 0
        self.total_samples = 0
        self.total_bytes = 0
        self.serial_errors = 0
        self.sample_rate_mismatches = 0
        self.format_mismatches = 0

        self._window_started: Optional[float] = None
        self._reset_window_locked()

    # ------------------------------------------------------------------ ventana
    def _reset_window_locked(self) -> None:
        self._win_frames = 0
        self._win_lost = 0
        self._win_rejected = 0
        self._win_samples = 0
        self._win_recv_sum = 0.0
        self._win_recv_n = 0
        self._win_recv_max = 0.0
        self._win_int_sum = 0.0
        self._win_int_n = 0
        self._win_int_max = 0.0

    @property
    def last_sequence(self) -> Optional[int]:
        """Última secuencia aceptada (thread-safe). Útil para correlacionar con UDP."""
        with self._stats_lock:
            return self._last_sequence

    def start(self) -> None:
        """Abre el puerto e inicia el hilo receptor."""
        if self.running:
            logger.warning("SerialReceiver ya está ejecutándose.")
            return

        try:
            self.serial_port = serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=self.timeout,
                write_timeout=self.timeout,
            )
        except SerialException:
            self.serial_errors += 1
            logger.exception(
                "No se pudo abrir el puerto %s. Verifica COM, controlador "
                "CH340 y que ningún monitor serial lo esté usando.",
                self.port,
            )
            raise

        # Puede borrar datos que hayan llegado antes de iniciar el hilo.
        self.serial_port.reset_input_buffer()
        self._stop_event.clear()
        now = time.perf_counter()
        with self._stats_lock:
            self._started_at = now
            self._window_started = now
            self._reset_window_locked()
        self.running = True
        self.thread = threading.Thread(
            target=self._receive_loop,
            name="SerialReceiver",
            daemon=True,
        )
        self.thread.start()
        logger.info(
            "Receptor serial iniciado: puerto=%s baudrate=%d 8N1",
            self.port,
            self.baudrate,
        )

    # --------------------------------------------------------------- secuencia
    def _classify_sequence_locked(self, sequence: int) -> str:
        """Actualiza la referencia de secuencia. Requiere _stats_lock tomado.

        Devuelve: 'first' | 'ok' | 'gap' | 'old' | 'restart'.
        - 'gap': hubo tramas perdidas antes de esta (lost_packets += delta).
        - 'old': duplicada/antigua; no mueve la referencia ni se escribe.
        - 'restart': N tramas 'antiguas' correlativas => el emisor reinició.
        """
        if self._last_sequence is None:
            self._last_sequence = sequence
            self._first_sequence = sequence
            self._sequence_span += 1
            self._old_run_count = 0
            return "first"

        expected = (self._last_sequence + 1) & UINT32_MASK
        if sequence == expected:
            self._last_sequence = sequence
            self._sequence_span += 1
            self._old_run_count = 0
            return "ok"

        delta = (sequence - expected) & UINT32_MASK
        if 0 < delta < UINT32_HALF_RANGE:
            self.lost_packets += delta
            self._win_lost += delta
            self._last_sequence = sequence
            self._sequence_span += delta + 1
            self._old_run_count = 0
            logger.warning(
                "Hueco de secuencia: esperado=%u recibido=%u perdidos=%u",
                expected, sequence, delta,
            )
            return "gap"

        # Secuencia antigua o duplicada: ¿reinicio del emisor?
        if self._old_run_count and sequence == ((self._old_run_last + 1) & UINT32_MASK):
            self._old_run_count += 1
        else:
            self._old_run_count = 1
        self._old_run_last = sequence

        if self._old_run_count >= self.restart_frames:
            self.stream_restarts += 1
            logger.error(
                "Reinicio del emisor detectado: secuencia anterior=%u nueva=%u",
                self._last_sequence, sequence,
            )
            self._last_sequence = sequence
            self._sequence_span += 1
            self._old_run_count = 0
            return "restart"

        self.out_of_order_packets += 1
        logger.warning(
            "Paquete duplicado/fuera de orden: anterior=%u actual=%u",
            self._last_sequence, sequence,
        )
        return "old"

    def _update_sequence(self, sequence: int) -> None:
        """Detecta huecos con aritmética modular uint32 (API previa, se conserva)."""
        with self._stats_lock:
            self._classify_sequence_locked(sequence)

    def _register_arrival_locked(self, now: float, contiguous: bool) -> None:
        """Registra la llegada de una trama que avanzó la secuencia."""
        if self._first_frame_time is None:
            self._first_frame_time = now
            self._span_at_first = self._sequence_span
        if contiguous and self._last_frame_time is not None:
            interval = (now - self._last_frame_time) * 1000.0
            self._intervals_ms.append(interval)
            self._win_int_sum += interval
            self._win_int_n += 1
            if interval > self._win_int_max:
                self._win_int_max = interval
        self._last_frame_time = now

    # ------------------------------------------------------------------- trama
    def _bump(self, name: str, amount: int = 1) -> None:
        with self._stats_lock:
            setattr(self, name, getattr(self, name) + amount)

    def _process_frame(
        self, header: bytes, payload: bytes, recv_ms: Optional[float] = None
    ) -> None:
        now = time.perf_counter()
        try:
            header_fields = HEADER_STRUCT.unpack(header)
            sequence: Optional[int] = header_fields[1]
        except struct.error:
            header_fields = None
            sequence = None

        reject_reason: Optional[str] = None
        packet = None
        try:
            packet = parse_packet(header, payload)
        except (ValueError, struct.error) as exc:
            if (
                header_fields is not None
                and header_fields[0] == PACKET_MAGIC
                and header_fields[4] != FORMAT_ID_S24LE
            ):
                self._bump("format_mismatches")
                reject_reason = "formato"
                logger.error("Formato de audio inesperado; paquete descartado.")
            else:
                self._bump("invalid_packets")
                reject_reason = f"estructura inválida: {exc}"
                logger.warning("Trama serial inválida: %s", exc)

        if packet is not None:
            if packet.sample_rate != self.expected_sample_rate:
                self._bump("sample_rate_mismatches")
                reject_reason = "Fs"
                logger.error(
                    "Fs recibida=%d Hz; esperada=%d Hz. Paquete descartado.",
                    packet.sample_rate, self.expected_sample_rate,
                )
            elif packet.num_samples != self.expected_num_samples:
                self._bump("invalid_packets")
                reject_reason = "num_samples"
                logger.error(
                    "Muestras recibidas=%d; esperadas=%d. Paquete descartado.",
                    packet.num_samples, self.expected_num_samples,
                )
            elif packet.format_id != FORMAT_ID_S24LE:
                self._bump("format_mismatches")
                reject_reason = "formato"
                logger.error("Formato de audio inesperado; paquete descartado.")

        if sequence is None:
            # Sin secuencia no se puede ubicar la trama en el flujo.
            return

        with self._stats_lock:
            kind = self._classify_sequence_locked(sequence)
            if kind == "old":
                # Duplicada/antigua: no se escribe ni cuenta como rechazada.
                return
            self._register_arrival_locked(now, contiguous=(kind == "ok"))
            if reject_reason is not None:
                self.rejected_packets += 1
                self._win_rejected += 1
                return

        # Trama válida: se entrega al RingBuffer fuera del lock.
        self.ring_buffer.write(packet.samples)

        with self._stats_lock:
            self.received_packets += 1
            self.total_samples += packet.num_samples
            self._win_frames += 1
            self._win_samples += packet.num_samples
            if recv_ms is not None:
                self._recv_sum_ms += recv_ms
                self._recv_n += 1
                if recv_ms > self._recv_max_ms:
                    self._recv_max_ms = recv_ms
                self._win_recv_sum += recv_ms
                self._win_recv_n += 1
                if recv_ms > self._win_recv_max:
                    self._win_recv_max = recv_ms

    def _receive_loop(self) -> None:
        assert self.serial_port is not None
        buffer = bytearray()
        fixed_payload_size = self.expected_num_samples * SAMPLE_SIZE_BYTES
        frame_start_t: Optional[float] = None

        try:
            while self.running and not self._stop_event.is_set():
                waiting = self.serial_port.in_waiting
                read_size = min(max(waiting, 1), MAX_READ_CHUNK)
                chunk = self.serial_port.read(read_size)
                if not chunk:
                    continue
                t_chunk = time.perf_counter()

                with self._stats_lock:
                    self.total_bytes += len(chunk)
                buffer.extend(chunk)

                while self.running and not self._stop_event.is_set():
                    pos = buffer.find(MAGIC_BYTES)
                    if pos < 0:
                        keep = min(len(buffer), len(MAGIC_BYTES) - 1)
                        discard = len(buffer) - keep
                        if discard:
                            del buffer[:discard]
                            with self._stats_lock:
                                self.resync_bytes += discard
                        frame_start_t = None
                        break

                    if pos:
                        del buffer[:pos]
                        with self._stats_lock:
                            self.resync_bytes += pos
                        frame_start_t = None

                    # Primera vez que el inicio de la trama está en el buffer.
                    if frame_start_t is None:
                        frame_start_t = t_chunk

                    if len(buffer) < HEADER_SIZE:
                        break

                    header = bytes(buffer[:HEADER_SIZE])
                    try:
                        magic, sequence, sample_rate, num_samples, format_id = HEADER_STRUCT.unpack(header)
                        validate_header(magic, sequence, sample_rate, num_samples, format_id)
                    except (ValueError, struct.error) as exc:
                        del buffer[0]
                        with self._stats_lock:
                            self.invalid_headers += 1
                            self.resync_bytes += 1
                        frame_start_t = None
                        logger.debug("Cabecera rechazada: %s", exc)
                        continue

                    payload_size = num_samples * SAMPLE_SIZE_BYTES
                    if payload_size != fixed_payload_size:
                        del buffer[0]
                        with self._stats_lock:
                            self.invalid_headers += 1
                            self.resync_bytes += 1
                        frame_start_t = None
                        continue

                    frame_size = HEADER_SIZE + payload_size
                    if len(buffer) < frame_size:
                        break

                    payload = bytes(buffer[HEADER_SIZE:frame_size])
                    del buffer[:frame_size]
                    recv_ms = (t_chunk - frame_start_t) * 1000.0
                    frame_start_t = None
                    self._process_frame(header, payload, recv_ms)

        except (SerialException, OSError):
            if self.running:
                with self._stats_lock:
                    self.serial_errors += 1
                logger.exception("Error de recepción serial.")
        except Exception:
            if self.running:
                with self._stats_lock:
                    self.serial_errors += 1
                logger.exception("Error inesperado en SerialReceiver.")
        finally:
            self.running = False
            if self.serial_port is not None:
                try:
                    self.serial_port.close()
                except (SerialException, OSError):
                    pass
                self.serial_port = None
            logger.info("Hilo SerialReceiver finalizado.")

    def stop(self) -> None:
        """Detiene el hilo y libera el puerto."""
        self.running = False
        self._stop_event.set()

        if self.serial_port is not None:
            try:
                self.serial_port.cancel_read()
            except (AttributeError, SerialException, OSError):
                pass
            try:
                self.serial_port.close()
            except (SerialException, OSError):
                pass

        if self.thread is not None and self.thread.is_alive():
            self.thread.join(timeout=2.0)

        self.serial_port = None
        logger.info("SerialReceiver detenido.")

    # ---------------------------------------------------------------- reportes
    @staticmethod
    def _summary(values) -> dict:
        if not values:
            return {"count": 0, "mean_ms": None, "min_ms": None,
                    "max_ms": None, "p95_ms": None}
        ordered = sorted(values)

        def percentile(p: float) -> float:
            if len(ordered) == 1:
                return ordered[0]
            index = (len(ordered) - 1) * p
            lo = int(index)
            hi = min(lo + 1, len(ordered) - 1)
            return ordered[lo] + (ordered[hi] - ordered[lo]) * (index - lo)

        return {
            "count": len(ordered),
            "mean_ms": sum(ordered) / len(ordered),
            "min_ms": ordered[0],
            "max_ms": ordered[-1],
            "p95_ms": percentile(0.95),
        }

    def _frame_rate_locked(self) -> Optional[float]:
        """Tramas/s según la secuencia (incluye perdidas): ritmo de producción."""
        if self._first_frame_time is None or self._last_frame_time is None:
            return None
        elapsed = self._last_frame_time - self._first_frame_time
        frames = self._sequence_span - self._span_at_first
        if elapsed <= 0 or frames <= 0:
            return None
        return frames / elapsed

    def statistics(self) -> dict:
        """Devuelve una instantánea thread-safe de las estadísticas."""
        now = time.perf_counter()
        with self._stats_lock:
            frame_rate = self._frame_rate_locked()
            result = {
                "transport": "USB-serial",
                "port": self.port,
                "baudrate": self.baudrate,
                "received_packets": self.received_packets,
                "lost_packets": self.lost_packets,
                "rejected_packets": self.rejected_packets,
                "out_of_order_packets": self.out_of_order_packets,
                "stream_restarts": self.stream_restarts,
                "invalid_headers": self.invalid_headers,
                "invalid_packets": self.invalid_packets,
                "resync_bytes": self.resync_bytes,
                "total_samples": self.total_samples,
                "total_bytes": self.total_bytes,
                "serial_errors": self.serial_errors,
                "sample_rate_mismatches": self.sample_rate_mismatches,
                "format_mismatches": self.format_mismatches,
                "first_sequence": self._first_sequence,
                "last_sequence": self._last_sequence,
                # válidas + perdidas + rechazadas debe igualar a expected_packets.
                "expected_packets": self._sequence_span,
                "elapsed_s": (now - self._started_at) if self._started_at is not None else None,
                "frame_rate_hz": frame_rate,
                "effective_fs_hz": (
                    frame_rate * self.expected_num_samples if frame_rate is not None else None
                ),
                "frame_recv_ms": {
                    "count": self._recv_n,
                    "mean_ms": (self._recv_sum_ms / self._recv_n) if self._recv_n else None,
                    "max_ms": self._recv_max_ms if self._recv_n else None,
                },
                "frame_interval_ms": self._summary(list(self._intervals_ms)),
            }
        result["ring_buffer"] = self.ring_buffer.statistics()
        return result

    def window_snapshot(self) -> dict[str, Any]:
        """Deltas desde la llamada anterior (o desde start()) y reinicio de la ventana."""
        now = time.perf_counter()
        with self._stats_lock:
            started = self._window_started if self._window_started is not None else now
            snapshot = {
                "window_s": now - started,
                "frames_ok": self._win_frames,
                "frames_lost": self._win_lost,
                "frames_rejected": self._win_rejected,
                "samples": self._win_samples,
                "recv_mean_ms": (self._win_recv_sum / self._win_recv_n) if self._win_recv_n else None,
                "recv_max_ms": self._win_recv_max if self._win_recv_n else None,
                "interval_mean_ms": (self._win_int_sum / self._win_int_n) if self._win_int_n else None,
                "interval_max_ms": self._win_int_max if self._win_int_n else None,
                "lost_total": self.lost_packets,
                "rejected_total": self.rejected_packets,
                "out_of_order_total": self.out_of_order_packets,
                "stream_restarts": self.stream_restarts,
                "resync_bytes_total": self.resync_bytes,
                "last_sequence": self._last_sequence,
            }
            self._window_started = now
            self._reset_window_locked()
        return snapshot
