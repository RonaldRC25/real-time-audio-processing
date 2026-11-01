"""
Receptor USB-serial PDS1 para audio S24LE empaquetado.

Recibe tramas con cabecera de 16 bytes y payload de muestras S24LE.
Decodifica mediante protocol.packet y entrega np.int32 al RingBuffer.
"""

from __future__ import annotations

from collections import deque
import logging
import struct
import threading
import time
from typing import Optional

import serial
from serial import SerialException

from config.settings import (
    PACKET_MAGIC,
    HEADER_SIZE,
    BLOCK_SAMPLES,
    SAMPLE_SIZE_BYTES,
    SAMPLE_RATE,
    FORMAT_ID_S24LE,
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
    ) -> None:
        if not port or not port.strip():
            raise ValueError("Debe especificarse un puerto serial, por ejemplo COM6.")
        if baudrate <= 0:
            raise ValueError("baudrate debe ser > 0.")
        if timeout <= 0:
            raise ValueError("timeout debe ser > 0.")
        if expected_sample_rate <= 0:
            raise ValueError("expected_sample_rate debe ser > 0.")
        if expected_num_samples <= 0:
            raise ValueError("expected_num_samples debe ser > 0.")

        self.ring_buffer = ring_buffer
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.expected_sample_rate = expected_sample_rate
        self.expected_num_samples = expected_num_samples

        self.serial_port: Optional[serial.Serial] = None
        self.thread: Optional[threading.Thread] = None
        self.running = False
        self._stop_event = threading.Event()

        self._stats_lock = threading.Lock()
        self._last_sequence: Optional[int] = None
        self._last_frame_time: Optional[float] = None
        self._intervals_ms = deque(maxlen=4096)

        self.received_packets = 0
        self.lost_packets = 0
        self.out_of_order_packets = 0
        self.invalid_headers = 0
        self.invalid_packets = 0
        self.resync_bytes = 0
        self.total_samples = 0
        self.total_bytes = 0
        self.serial_errors = 0
        self.sample_rate_mismatches = 0
        self.format_mismatches = 0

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

    def _update_sequence(self, sequence: int) -> None:
        """Detecta huecos con aritmética modular uint32."""
        with self._stats_lock:
            if self._last_sequence is None:
                self._last_sequence = sequence
                return

            expected = (self._last_sequence + 1) & UINT32_MASK
            if sequence == expected:
                self._last_sequence = sequence
                return

            delta = (sequence - expected) & UINT32_MASK
            if 0 < delta < UINT32_HALF_RANGE:
                self.lost_packets += delta
                self._last_sequence = sequence
                logger.warning(
                    "Hueco de secuencia: esperado=%u recibido=%u perdidos=%u",
                    expected, sequence, delta,
                )
            else:
                self.out_of_order_packets += 1
                logger.warning(
                    "Paquete duplicado/fuera de orden: anterior=%u actual=%u",
                    self._last_sequence, sequence,
                )
                # No mover la referencia ante un duplicado o paquete antiguo.

    def _process_frame(self, header: bytes, payload: bytes) -> None:
        try:
            packet = parse_packet(header, payload)
        except (ValueError, struct.error) as exc:
            with self._stats_lock:
                self.invalid_packets += 1
            logger.warning("Trama serial inválida: %s", exc)
            return

        if packet.sample_rate != self.expected_sample_rate:
            with self._stats_lock:
                self.sample_rate_mismatches += 1
            logger.error(
                "Fs recibida=%d Hz; esperada=%d Hz. Paquete descartado.",
                packet.sample_rate, self.expected_sample_rate,
            )
            return

        if packet.num_samples != self.expected_num_samples:
            with self._stats_lock:
                self.invalid_packets += 1
            logger.error(
                "Muestras recibidas=%d; esperadas=%d. Paquete descartado.",
                packet.num_samples, self.expected_num_samples,
            )
            return

        if packet.format_id != FORMAT_ID_S24LE:
            with self._stats_lock:
                self.format_mismatches += 1
            logger.error("Formato de audio inesperado; paquete descartado.")
            return

        # Evita escribir paquetes duplicados o antiguos al ring buffer.
        with self._stats_lock:
            previous = self._last_sequence

        if previous is not None:
            expected = (previous + 1) & UINT32_MASK
            if packet.sequence != expected:
                delta = (packet.sequence - expected) & UINT32_MASK
                if not (0 < delta < UINT32_HALF_RANGE):
                    with self._stats_lock:
                        self.out_of_order_packets += 1
                    logger.warning("Paquete duplicado/antiguo descartado: %u", packet.sequence)
                    return

        self._update_sequence(packet.sequence)
        self.ring_buffer.write(packet.samples)

        now = time.perf_counter()
        with self._stats_lock:
            if self._last_frame_time is not None:
                self._intervals_ms.append((now - self._last_frame_time) * 1000.0)
            self._last_frame_time = now
            self.received_packets += 1
            self.total_samples += packet.num_samples

    def _receive_loop(self) -> None:
        assert self.serial_port is not None
        buffer = bytearray()
        fixed_payload_size = self.expected_num_samples * SAMPLE_SIZE_BYTES

        try:
            while self.running and not self._stop_event.is_set():
                waiting = self.serial_port.in_waiting
                read_size = min(max(waiting, 1), MAX_READ_CHUNK)
                chunk = self.serial_port.read(read_size)
                if not chunk:
                    continue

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
                        break

                    if pos:
                        del buffer[:pos]
                        with self._stats_lock:
                            self.resync_bytes += pos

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
                        logger.debug("Cabecera rechazada: %s", exc)
                        continue

                    payload_size = num_samples * SAMPLE_SIZE_BYTES
                    if payload_size != fixed_payload_size:
                        del buffer[0]
                        with self._stats_lock:
                            self.invalid_headers += 1
                            self.resync_bytes += 1
                        continue

                    frame_size = HEADER_SIZE + payload_size
                    if len(buffer) < frame_size:
                        break

                    payload = bytes(buffer[HEADER_SIZE:frame_size])
                    del buffer[:frame_size]
                    self._process_frame(header, payload)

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

    def statistics(self) -> dict:
        """Devuelve una instantánea thread-safe de las estadísticas."""
        with self._stats_lock:
            result = {
                "transport": "USB-serial",
                "port": self.port,
                "baudrate": self.baudrate,
                "received_packets": self.received_packets,
                "lost_packets": self.lost_packets,
                "out_of_order_packets": self.out_of_order_packets,
                "invalid_headers": self.invalid_headers,
                "invalid_packets": self.invalid_packets,
                "resync_bytes": self.resync_bytes,
                "total_samples": self.total_samples,
                "total_bytes": self.total_bytes,
                "serial_errors": self.serial_errors,
                "sample_rate_mismatches": self.sample_rate_mismatches,
                "format_mismatches": self.format_mismatches,
                "last_sequence": self._last_sequence,
                "frame_interval_ms": self._summary(list(self._intervals_ms)),
            }
        result["ring_buffer"] = self.ring_buffer.statistics()
        return result
