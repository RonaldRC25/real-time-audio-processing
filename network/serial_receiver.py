"""
Receptor USB-serial para el proyecto PDS-TR.

Recibe tramas binarias PDS1 desde el ESP32, resincroniza el flujo,
valida la cabecera y el payload, contabiliza discontinuidades de secuencia
y escribe las muestras ADC en un RingBuffer.

Dependencia:
    pip install pyserial

No realiza calibración, filtrado, FFT ni visualización.
"""

from __future__ import annotations

from collections import Counter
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
)
from protocol.packet import (
    HEADER_STRUCT,
    parse_packet,
    validate_header,
)
from buffer.ring_buffer import RingBuffer


logger = logging.getLogger(__name__)

UINT32_MASK = 0xFFFFFFFF
UINT32_HALF_RANGE = 0x80000000
MAGIC_BYTES = struct.pack("<I", PACKET_MAGIC)
MAX_READ_CHUNK = 4096


class SerialReceiver:
    """Receptor serial en un hilo independiente."""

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
            raise ValueError("Debe especificarse un puerto serial, por ejemplo COM5.")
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

        self._stats_lock = threading.Lock()
        self._last_sequence: Optional[int] = None
        self._last_frame_time: Optional[float] = None
        self._intervals_ms: list[float] = []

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
        self.overrun_events = 0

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
                "No se pudo abrir el puerto serial %s. Comprueba el puerto COM, "
                "el controlador y que ningún monitor serial lo esté usando.",
                self.port,
            )
            raise

        # Algunos ESP32 se reinician al abrir el puerto USB-UART.
        # El parser tolera los bytes de arranque y busca MAGIC_BYTES.
        self.serial_port.reset_input_buffer()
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
        with self._stats_lock:
            if self._last_sequence is not None:
                expected = (self._last_sequence + 1) & UINT32_MASK
                if sequence != expected:
                    delta = (sequence - expected) & UINT32_MASK
                    if delta < UINT32_HALF_RANGE:
                        self.lost_packets += delta
                        logger.warning(
                            "Hueco de secuencia serial: esperado=%u recibido=%u "
                            "bloques_perdidos=%u",
                            expected, sequence, delta,
                        )
                    else:
                        self.out_of_order_packets += 1
                        logger.warning(
                            "Paquete fuera de orden/duplicado: anterior=%u actual=%u",
                            self._last_sequence, sequence,
                        )
            self._last_sequence = sequence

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
            logger.warning(
                "Fs recibida=%d Hz; Fs esperada=%d Hz",
                packet.sample_rate, self.expected_sample_rate,
            )

        self._update_sequence(packet.sequence)
        self.ring_buffer.write(packet.samples)

        now = time.perf_counter()
        with self._stats_lock:
            if self._last_frame_time is not None:
                self._intervals_ms.append((now - self._last_frame_time) * 1000.0)
                # Limitar memoria en ejecuciones prolongadas.
                if len(self._intervals_ms) > 4096:
                    del self._intervals_ms[:2048]
            self._last_frame_time = now
            self.received_packets += 1
            self.total_samples += packet.num_samples

    def _receive_loop(self) -> None:
        assert self.serial_port is not None
        buffer = bytearray()
        fixed_payload_size = self.expected_num_samples * SAMPLE_SIZE_BYTES

        try:
            while self.running:
                waiting = self.serial_port.in_waiting
                read_size = min(max(waiting, 1), MAX_READ_CHUNK)
                chunk = self.serial_port.read(read_size)
                if not chunk:
                    continue

                with self._stats_lock:
                    self.total_bytes += len(chunk)
                buffer.extend(chunk)

                while self.running:
                    # Buscar el inicio de trama en el flujo de bytes.
                    pos = buffer.find(MAGIC_BYTES)
                    if pos < 0:
                        # Conservar los últimos 3 bytes por si MAGIC queda partido.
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
                        magic, sequence, sample_rate, num_samples, reserved = (
                            HEADER_STRUCT.unpack(header)
                        )
                        validate_header(
                            magic, sequence, sample_rate, num_samples, reserved
                        )
                    except (ValueError, struct.error) as exc:
                        # Avanzar un byte y buscar de nuevo para recuperarse
                        # de bytes iniciales, ruido o pérdida de alineación.
                        del buffer[0]
                        with self._stats_lock:
                            self.invalid_headers += 1
                            self.resync_bytes += 1
                        logger.debug("Cabecera serial rechazada: %s", exc)
                        continue

                    payload_size = num_samples * SAMPLE_SIZE_BYTES
                    # Defensa adicional para no acumular una trama arbitraria.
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

        except (SerialException, OSError) as exc:
            if self.running:
                with self._stats_lock:
                    self.serial_errors += 1
                logger.exception("Error de recepción serial: %s", exc)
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
        """Solicita el cierre del hilo y libera el puerto."""
        self.running = False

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
    def _summary(values: list[float]) -> dict:
        if not values:
            return {
                "count": 0, "mean_ms": None, "min_ms": None,
                "max_ms": None, "p95_ms": None,
            }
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
        """Devuelve una instantánea de los contadores del receptor."""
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
                "last_sequence": self._last_sequence,
                "frame_interval_ms": self._summary(self._intervals_ms),
            }
        result["ring_buffer"] = self.ring_buffer.statistics()
        return result
