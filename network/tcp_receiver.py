"""
Servidor TCP para recibir bloques de audio desde el ESP32.

Responsabilidades:
- Aceptar la conexión TCP del ESP32.
- Reconstruir cada paquete a partir del flujo de bytes.
- Validar y reconstruir la trama mediante protocol.packet.
- Detectar pérdidas mediante número de secuencia.
- Escribir las muestras válidas en RingBuffer.
- Medir la periodicidad de llegada y el tiempo de procesamiento
  para diagnóstico del flujo en tiempo real.

El módulo NO realiza:
- calibración ADC -> voltios,
- filtrado,
- FFT,
- visualización,
- consumo del RingBuffer.

Las métricas temporales son exclusivamente de diagnóstico del
receptor y no modifican el flujo de muestras.
"""

from __future__ import annotations

from collections import deque
import logging
import socket
import struct
import threading
import time
from typing import Optional

from config.settings import (
    SERVER_HOST,
    SERVER_PORT,
    HEADER_SIZE,
    BLOCK_SAMPLES,
    SAMPLE_SIZE_BYTES,
    TCP_RECV_SIZE,
)

from protocol.packet import parse_packet
from buffer.ring_buffer import RingBuffer


logger = logging.getLogger(__name__)

UINT32_MASK = 0xFFFFFFFF

# Ventana acotada para estadística temporal. Evita crecimiento
# indefinido de memoria durante ejecuciones largas.
TIMING_WINDOW_SIZE = 4096

# Umbral diagnóstico: una separación superior a este valor
# se registra como posible pausa/anomalía de recepción.
DEFAULT_TIMING_STALL_MS = 60.0


class TCPReceiver:
    """
    Servidor TCP encargado de recibir y reconstruir
    los paquetes enviados por el ESP32.

    Además registra estadísticas temporales de la llegada
    de paquetes para diagnosticar irregularidades del flujo.
    """

    def __init__(
        self,
        ring_buffer: RingBuffer,
        host: str = SERVER_HOST,
        port: int = SERVER_PORT,
        timing_window_size: int = TIMING_WINDOW_SIZE,
        timing_stall_ms: float = DEFAULT_TIMING_STALL_MS,
    ) -> None:

        if timing_window_size <= 0:
            raise ValueError("timing_window_size debe ser > 0.")

        if timing_stall_ms <= 0:
            raise ValueError("timing_stall_ms debe ser > 0.")

        self.host = host
        self.port = port
        self.ring_buffer = ring_buffer

        self.server_socket: Optional[socket.socket] = None
        self.client_socket: Optional[socket.socket] = None

        self.running = False
        self.thread: Optional[threading.Thread] = None

        # ----------------------------------------------------
        # Estadísticas de recepción
        # ----------------------------------------------------

        self.last_sequence: Optional[int] = None

        self.received_packets = 0
        self.lost_packets = 0
        self.invalid_packets = 0
        self.total_samples = 0

        # ----------------------------------------------------
        # Diagnóstico temporal
        # ----------------------------------------------------
        #
        # Las listas se mantienen acotadas mediante deque.
        # Los datos pertenecen al hilo TCP y statistics()
        # puede ser consultado desde el hilo de Qt.
        #

        self._timing_lock = threading.Lock()

        self._last_packet_time: Optional[float] = None

        self._packet_intervals_ms: deque[float] = deque(
            maxlen=timing_window_size
        )

        self._packet_processing_ms: deque[float] = deque(
            maxlen=timing_window_size
        )

        self.timing_stall_ms = float(timing_stall_ms)

        self.timed_packets = 0
        self.timing_stalls = 0

        self._timing_window_size = timing_window_size

        # Para documentar la referencia temporal observada.
        self.last_expected_interval_ms: Optional[float] = None

    # ========================================================
    # TCP
    # ========================================================

    def recv_exact(
        self,
        sock: socket.socket,
        num_bytes: int,
    ) -> bytes:
        """
        Recibe exactamente num_bytes.

        TCP es un flujo de bytes; recv() puede devolver
        menos datos de los solicitados.
        """

        data = bytearray()

        while len(data) < num_bytes:

            chunk = sock.recv(
                min(
                    TCP_RECV_SIZE,
                    num_bytes - len(data),
                )
            )

            if not chunk:
                raise ConnectionError(
                    "El cliente cerró la conexión."
                )

            data.extend(chunk)

        return bytes(data)

    # ========================================================
    # SECUENCIA
    # ========================================================

    def check_sequence(self, sequence: int) -> None:
        """
        Detecta pérdidas de bloques utilizando el número
        de secuencia enviado por el ESP32.
        """

        if self.last_sequence is None:
            self.last_sequence = sequence
            return

        expected = (
            self.last_sequence + 1
        ) & UINT32_MASK

        if sequence != expected:

            # Diferencia modular para manejar rollover uint32.
            lost = (
                sequence - expected
            ) & UINT32_MASK

            self.lost_packets += lost

            logger.warning(
                "Pérdida de paquetes: "
                "esperado=%d recibido=%d "
                "perdidos=%d",
                expected,
                sequence,
                lost,
            )

        self.last_sequence = sequence

    # ========================================================
    # DIAGNÓSTICO TEMPORAL
    # ========================================================

    def _record_packet_timing(
        self,
        received_at: float,
        sample_rate: int,
        num_samples: int,
    ) -> None:
        """
        Registra el intervalo entre paquetes válidos.

        Para el flujo actual:

            num_samples = 128
            sample_rate = 16000 Hz

        se espera aproximadamente:

            T_packet = 128 / 16000 = 8 ms

        Esta medición corresponde al tiempo observado en el
        receptor. No permite por sí sola atribuir una anomalía
        al loop del ESP32, porque también pueden intervenir
        Wi-Fi, TCP y el sistema operativo.
        """

        if sample_rate <= 0 or num_samples <= 0:
            return

        expected_interval_ms = (
            num_samples / sample_rate
        ) * 1000.0

        with self._timing_lock:

            self.last_expected_interval_ms = (
                expected_interval_ms
            )

            if self._last_packet_time is not None:

                interval_ms = (
                    received_at - self._last_packet_time
                ) * 1000.0

                self._packet_intervals_ms.append(
                    interval_ms
                )

                if interval_ms > self.timing_stall_ms:
                    self.timing_stalls += 1

            self._last_packet_time = received_at
            self.timed_packets += 1

    def _record_processing_time(
        self,
        elapsed_ms: float,
    ) -> None:
        """Registra el tiempo empleado procesando un paquete."""

        with self._timing_lock:
            self._packet_processing_ms.append(
                elapsed_ms
            )

    @staticmethod
    def _timing_summary(
        values: tuple[float, ...],
    ) -> dict:
        """
        Calcula estadísticas básicas sin depender de NumPy.

        Percentiles se obtienen mediante interpolación lineal.
        """

        if not values:
            return {
                "count": 0,
                "mean_ms": None,
                "std_ms": None,
                "min_ms": None,
                "max_ms": None,
                "p95_ms": None,
                "p99_ms": None,
            }

        ordered = sorted(values)
        n = len(ordered)

        mean = sum(ordered) / n

        variance = (
            sum(
                (value - mean) ** 2
                for value in ordered
            ) / n
        )

        def percentile(p: float) -> float:
            if n == 1:
                return ordered[0]

            position = (n - 1) * p
            lower = int(position)
            upper = min(lower + 1, n - 1)
            fraction = position - lower

            return (
                ordered[lower]
                + fraction
                * (ordered[upper] - ordered[lower])
            )

        return {
            "count": n,
            "mean_ms": mean,
            "std_ms": variance ** 0.5,
            "min_ms": ordered[0],
            "max_ms": ordered[-1],
            "p95_ms": percentile(0.95),
            "p99_ms": percentile(0.99),
        }

    def timing_statistics(self) -> dict:
        """
        Devuelve las estadísticas temporales del receptor.

        Las estadísticas corresponden a una ventana acotada
        de las últimas muestras temporales y no al historial
        completo de la ejecución.
        """

        with self._timing_lock:

            intervals = tuple(
                self._packet_intervals_ms
            )

            processing = tuple(
                self._packet_processing_ms
            )

            stalls = self.timing_stalls
            timed_packets = self.timed_packets
            expected = self.last_expected_interval_ms

        return {
            "packet_interval_ms": self._timing_summary(
                intervals
            ),
            "packet_processing_ms": self._timing_summary(
                processing
            ),
            "expected_interval_ms": expected,
            "stall_threshold_ms": self.timing_stall_ms,
            "timed_packets": timed_packets,
            "timing_stalls_total": stalls,
            "timing_stalls_window": sum(
                1 for value in intervals
                if value > self.timing_stall_ms
            ),
            "window_size": self._timing_window_size,
        }

    def reset_timing_statistics(self) -> None:
        """
        Reinicia únicamente las estadísticas temporales.

        No modifica las estadísticas de paquetes, secuencia
        ni el RingBuffer.
        """

        with self._timing_lock:

            self._last_packet_time = None
            self._packet_intervals_ms.clear()
            self._packet_processing_ms.clear()

            self.timed_packets = 0
            self.timing_stalls = 0
            self.last_expected_interval_ms = None

    # ========================================================
    # PROCESAMIENTO DE PAQUETE
    # ========================================================

    def process_packet(
        self,
        header: bytes,
        payload: bytes,
        received_at: Optional[float] = None,
    ) -> None:
        """
        Procesa un paquete completo.

        ``received_at`` permite conservar el instante en que
        terminó de recibirse el payload. Si no se proporciona,
        se toma el instante de entrada a este método.

        La interfaz original se mantiene compatible:
            process_packet(header, payload)
        """

        processing_start = time.perf_counter()

        try:

            packet = parse_packet(
                header,
                payload,
            )

            if received_at is None:
                received_at = processing_start

            self._record_packet_timing(
                received_at=received_at,
                sample_rate=packet.sample_rate,
                num_samples=packet.num_samples,
            )

            self.check_sequence(
                packet.sequence
            )

            self.ring_buffer.write(
                packet.samples
            )

            self.received_packets += 1

            self.total_samples += (
                packet.num_samples
            )

            logger.debug(
                "Paquete recibido: "
                "seq=%d muestras=%d Fs=%d",
                packet.sequence,
                packet.num_samples,
                packet.sample_rate,
            )

        except ValueError as exc:

            self.invalid_packets += 1

            logger.error(
                "Paquete inválido: %s",
                exc,
            )

        finally:

            elapsed_ms = (
                time.perf_counter()
                - processing_start
            ) * 1000.0

            self._record_processing_time(
                elapsed_ms
            )

    # ========================================================
    # LOOP DE RECEPCIÓN
    # ========================================================

    def receive_loop(
        self,
        client_socket: socket.socket,
    ) -> None:
        """
        Loop principal de recepción.

        El timestamp temporal se toma inmediatamente después
        de completar header + payload, antes de procesar el
        paquete. Así la métrica representa la cadencia observada
        de llegada de tramas completas al receptor.
        """

        logger.info(
            "Cliente conectado: %s",
            client_socket.getpeername(),
        )

        self.client_socket = client_socket

        try:

            while self.running:

                # --------------------------------------------
                # HEADER
                # --------------------------------------------

                header = self.recv_exact(
                    client_socket,
                    HEADER_SIZE,
                )

                if len(header) != HEADER_SIZE:
                    raise ValueError(
                        "Cabecera incompleta."
                    )

                # Formato:
                # magic, sequence, Fs, num_samples, reserved
                (
                    _magic,
                    _sequence,
                    _sample_rate,
                    num_samples,
                    _reserved,
                ) = struct.unpack(
                    "<IIIHH",
                    header,
                )

                if num_samples <= 0:
                    raise ValueError(
                        "Número de muestras inválido."
                    )

                payload_size = (
                    num_samples
                    * SAMPLE_SIZE_BYTES
                )

                # --------------------------------------------
                # PAYLOAD
                # --------------------------------------------

                payload = self.recv_exact(
                    client_socket,
                    payload_size,
                )

                # Instante en que la trama completa llegó
                # al receptor.
                received_at = time.perf_counter()

                # --------------------------------------------
                # PROCESAR
                # --------------------------------------------

                self.process_packet(
                    header,
                    payload,
                    received_at=received_at,
                )

        except ConnectionError as exc:

            logger.info(
                "Conexión finalizada: %s",
                exc,
            )

        except OSError as exc:

            if self.running:
                logger.error(
                    "Error de socket: %s",
                    exc,
                )

        except Exception as exc:

            logger.exception(
                "Error inesperado: %s",
                exc,
            )

        finally:

            try:
                client_socket.close()
            except OSError:
                pass

            self.client_socket = None

    # ========================================================
    # SERVIDOR
    # ========================================================

    def start(self) -> None:
        """
        Inicia el servidor TCP en un hilo independiente.
        """

        if self.running:
            logger.warning(
                "El receptor ya está ejecutándose."
            )
            return

        self.running = True

        self.server_socket = socket.socket(
            socket.AF_INET,
            socket.SOCK_STREAM,
        )

        self.server_socket.setsockopt(
            socket.SOL_SOCKET,
            socket.SO_REUSEADDR,
            1,
        )

        self.server_socket.bind(
            (
                self.host,
                self.port,
            )
        )

        self.server_socket.listen(1)

        logger.info(
            "Servidor TCP escuchando en %s:%d",
            self.host,
            self.port,
        )

        self.thread = threading.Thread(
            target=self._accept_loop,
            name="TCPReceiver",
            daemon=True,
        )

        self.thread.start()

    def _accept_loop(self) -> None:
        """
        Espera conexiones del ESP32.
        """

        while self.running:

            try:

                client_socket, address = (
                    self.server_socket.accept()
                )

                logger.info(
                    "Conexión entrante desde %s:%d",
                    address[0],
                    address[1],
                )

                self.receive_loop(
                    client_socket
                )

            except OSError as exc:

                if self.running:
                    logger.error(
                        "Error aceptando conexión: %s",
                        exc,
                    )

                break

    # ========================================================
    # STOP
    # ========================================================

    def stop(self) -> None:
        """Detiene el servidor."""

        self.running = False

        if self.client_socket is not None:

            try:
                self.client_socket.shutdown(
                    socket.SHUT_RDWR
                )
            except OSError:
                pass

            try:
                self.client_socket.close()
            except OSError:
                pass

        if self.server_socket is not None:

            try:
                self.server_socket.close()
            except OSError:
                pass

        if (
            self.thread is not None
            and self.thread.is_alive()
        ):
            self.thread.join(
                timeout=1.0
            )

        logger.info(
            "Servidor TCP detenido."
        )

    # ========================================================
    # ESTADÍSTICAS
    # ========================================================

    def statistics(self) -> dict:
        """Devuelve estadísticas de recepción y diagnóstico básico."""

        base_statistics = {
            "received_packets":
                self.received_packets,

            "lost_packets":
                self.lost_packets,

            "invalid_packets":
                self.invalid_packets,

            "total_samples":
                self.total_samples,

            "last_sequence":
                self.last_sequence,
        }

        base_statistics["timing"] = self.timing_statistics()

        return base_statistics
