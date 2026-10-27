"""PDS-TR Unidad I: aplicación PC para USB-serial + logs UDP.

Muestras: ESP32 -> USB serial -> SerialReceiver -> RingBuffer
          -> calibración -> métricas -> visualización Qt.
Diagnósticos: ESP32 -> Wi-Fi/UDP:5001 -> UDPLogReceiver -> logging.

Esta aplicación no ejecuta filtrado digital ni FFT en Python.
"""
from __future__ import annotations

from collections import deque
import logging
import signal
import time
from typing import Optional

from pyqtgraph.Qt import QtCore

from config.settings import (
    SERIAL_PORT, SERIAL_BAUDRATE, SERIAL_TIMEOUT,
    UDP_LOG_HOST, UDP_LOG_PORT,
    SAMPLE_RATE, BLOCK_SAMPLES, RING_BUFFER_SAMPLES,
    GUI_UPDATE_HZ, PLOT_WINDOW_SECONDS, CONSUMER_READ_BLOCKS,
    CONSUMER_STALL_THRESHOLD_MS, CONSUMER_TIMING_WINDOW_SIZE,
    LOG_LEVEL,
)
from buffer.ring_buffer import RingBuffer
from network.serial_receiver import SerialReceiver
from network.udp_log_receiver import UDPLogReceiver
from signal_processing.calibration import ADCCalibrator
from signal_processing.metrics import SignalMetricsCalculator
from visualisation.realtime_plot import RealtimePlot

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("pds_tr.app")

CONSUMER_READ_SAMPLES = BLOCK_SAMPLES * CONSUMER_READ_BLOCKS
CONSUMER_TIMER_INTERVAL_MS = max(1, round(1000 / GUI_UPDATE_HZ))


class PDSApplication:
    """Integra recepción serial y UDP, RingBuffer, métricas y GUI."""

    def __init__(self) -> None:
        self.ring_buffer = RingBuffer(RING_BUFFER_SAMPLES)
        self.receiver = SerialReceiver(
            ring_buffer=self.ring_buffer,
            port=SERIAL_PORT,
            baudrate=SERIAL_BAUDRATE,
            timeout=SERIAL_TIMEOUT,
            expected_sample_rate=SAMPLE_RATE,
            expected_num_samples=BLOCK_SAMPLES,
        )
        self.udp_logs = UDPLogReceiver(
            host=UDP_LOG_HOST,
            port=UDP_LOG_PORT,
        )

        self.calibrator = ADCCalibrator()
        self.metrics = SignalMetricsCalculator()
        self.plot = RealtimePlot(
            sample_rate=SAMPLE_RATE,
            window_seconds=PLOT_WINDOW_SECONDS,
            update_hz=GUI_UPDATE_HZ,
        )
        self.qt_app = self.plot.app

        self.consumer_timer: Optional[QtCore.QTimer] = None
        self.stats_timer: Optional[QtCore.QTimer] = None
        self.consumed_samples = 0
        self.consumed_blocks = 0

        self._last_consumer_tick: Optional[float] = None
        self._consumer_intervals_ms: deque[float] = deque(
            maxlen=CONSUMER_TIMING_WINDOW_SIZE
        )
        self._consumer_processing_ms: deque[float] = deque(
            maxlen=CONSUMER_TIMING_WINDOW_SIZE
        )
        self._consumer_samples_per_call: deque[int] = deque(
            maxlen=CONSUMER_TIMING_WINDOW_SIZE
        )
        self._consumer_stalls_window = 0
        self._consumer_stalls_total = 0
        self.running = False

    def start(self) -> None:
        if self.running:
            return
        self.running = True

        print("=" * 68)
        print(" PDS-TR — USB SERIAL + LOGS UDP + VISUALIZACIÓN")
        print("=" * 68)
        print(f"Puerto serial        : {SERIAL_PORT}")
        print(f"Baudrate             : {SERIAL_BAUDRATE} 8N1")
        print(f"Frecuencia efectiva  : {SAMPLE_RATE} Hz")
        print(f"Bloque ESP32         : {BLOCK_SAMPLES} muestras")
        print(f"Duración de bloque   : {BLOCK_SAMPLES / SAMPLE_RATE * 1000:.2f} ms")
        print(f"Logs UDP             : {UDP_LOG_HOST}:{UDP_LOG_PORT}")
        print(f"RingBuffer           : {RING_BUFFER_SAMPLES} muestras")
        print(f"Lectura/callback     : {CONSUMER_READ_SAMPLES} muestras máx.")
        print(f"Refresco GUI         : {GUI_UPDATE_HZ} Hz")
        print("=" * 68)

        try:
            # Canales independientes: UDP solo logs; serial solo tramas PDS1.
            self.udp_logs.start()
            self.receiver.start()
            self.plot.start()

            self.consumer_timer = QtCore.QTimer()
            self.consumer_timer.timeout.connect(self.consume_buffer)
            self.consumer_timer.start(CONSUMER_TIMER_INTERVAL_MS)

            self.stats_timer = QtCore.QTimer()
            self.stats_timer.timeout.connect(self.print_statistics)
            self.stats_timer.start(2000)

        except Exception:
            self.running = False
            self._stop_receivers()
            try:
                self.plot.stop()
            except Exception:
                logger.exception("Error cerrando la gráfica tras fallo de inicio")
            raise

        print("Receptor USB-serial iniciado.")
        print("Receptor de logs UDP iniciado.")
        print("Consumidor del RingBuffer y visualización iniciados.")
        print("Presiona Ctrl+C para detener.\n")

    def consume_buffer(self) -> None:
        tick_start = time.perf_counter()
        if self._last_consumer_tick is not None:
            interval_ms = (tick_start - self._last_consumer_tick) * 1000.0
            self._consumer_intervals_ms.append(interval_ms)
            if interval_ms > CONSUMER_STALL_THRESHOLD_MS:
                self._consumer_stalls_window += 1
                self._consumer_stalls_total += 1
        self._last_consumer_tick = tick_start

        available = self.ring_buffer.available()
        if available <= 0:
            self._consumer_processing_ms.append(
                (time.perf_counter() - tick_start) * 1000.0
            )
            self._consumer_samples_per_call.append(0)
            return

        samples_adc = self.ring_buffer.read(min(available, CONSUMER_READ_SAMPLES))
        if samples_adc is None or len(samples_adc) == 0:
            self._consumer_processing_ms.append(
                (time.perf_counter() - tick_start) * 1000.0
            )
            self._consumer_samples_per_call.append(0)
            return

        self._consumer_samples_per_call.append(len(samples_adc))
        samples_v = self.calibrator.to_voltage(samples_adc)
        metrics = self.metrics.calculate(samples_v)
        self.plot.append_samples(samples_v)
        self.plot.set_metrics(
            vdc=metrics.vdc, vmin=metrics.vmin,
            vmax=metrics.vmax, vpp=metrics.vpp,
        )
        self.consumed_samples += len(samples_adc)
        self.consumed_blocks += 1
        self._consumer_processing_ms.append(
            (time.perf_counter() - tick_start) * 1000.0
        )

    @staticmethod
    def _summary(values) -> dict:
        if not values:
            return {
                "count": 0, "mean_ms": None, "std_ms": None,
                "min_ms": None, "max_ms": None, "p95_ms": None, "p99_ms": None,
            }
        ordered = sorted(values)
        n = len(ordered)
        mean = sum(ordered) / n
        variance = sum((v - mean) ** 2 for v in ordered) / n

        def percentile(p: float) -> float:
            if n == 1:
                return ordered[0]
            position = (n - 1) * p
            lo = int(position)
            hi = min(lo + 1, n - 1)
            return ordered[lo] + (ordered[hi] - ordered[lo]) * (position - lo)

        return {
            "count": n, "mean_ms": mean, "std_ms": variance ** 0.5,
            "min_ms": ordered[0], "max_ms": ordered[-1],
            "p95_ms": percentile(0.95), "p99_ms": percentile(0.99),
        }

    @staticmethod
    def _integer_summary(values) -> dict:
        if not values:
            return {"count": 0, "mean": None, "min": None, "max": None}
        return {
            "count": len(values), "mean": sum(values) / len(values),
            "min": min(values), "max": max(values),
        }

    def print_statistics(self) -> None:
        serial_stats = self.receiver.statistics()
        udp_stats = self.udp_logs.statistics()
        buffer_stats = self.ring_buffer.statistics()
        interval = self._summary(tuple(self._consumer_intervals_ms))
        processing = self._summary(tuple(self._consumer_processing_ms))
        samples = self._integer_summary(tuple(self._consumer_samples_per_call))

        print("\n--------------- ESTADÍSTICAS PDS-TR ---------------")
        print(f"USB-serial : {serial_stats}")
        print(f"UDP logs   : {udp_stats}")
        print(f"RingBuffer : {buffer_stats}")
        print(f"Muestras consumidas: {self.consumed_samples}")
        print(f"Callbacks con muestras: {self.consumed_blocks}")
        print(f"Disponibles / libres: {self.ring_buffer.available()} / {self.ring_buffer.free_space()}")
        if interval["count"]:
            print(
                "Δt callback [ms]: "
                f"avg={interval['mean_ms']:.2f} std={interval['std_ms']:.2f} "
                f"max={interval['max_ms']:.2f} p95={interval['p95_ms']:.2f}"
            )
        if processing["count"]:
            print(
                "Procesamiento [ms]: "
                f"avg={processing['mean_ms']:.3f} max={processing['max_ms']:.3f}"
            )
        if samples["count"]:
            print(
                "Muestras/callback: "
                f"avg={samples['mean']:.1f} min={samples['min']} max={samples['max']}"
            )
        print(
            f"Pausas > {CONSUMER_STALL_THRESHOLD_MS:.0f} ms: "
            f"ventana={self._consumer_stalls_window} total={self._consumer_stalls_total}"
        )
        print("---------------------------------------------------")

        self._consumer_intervals_ms.clear()
        self._consumer_processing_ms.clear()
        self._consumer_samples_per_call.clear()
        self._consumer_stalls_window = 0

    def _stop_receivers(self) -> None:
        # Un fallo al cerrar un canal no debe impedir cerrar el otro.
        try:
            self.receiver.stop()
        except Exception:
            logger.exception("Error deteniendo SerialReceiver")
        try:
            self.udp_logs.stop()
        except Exception:
            logger.exception("Error deteniendo UDPLogReceiver")

    def shutdown(self) -> None:
        if not self.running:
            return
        self.running = False
        print("\nDeteniendo aplicación...")
        if self.consumer_timer is not None:
            self.consumer_timer.stop()
        if self.stats_timer is not None:
            self.stats_timer.stop()
        self._stop_receivers()
        try:
            self.plot.stop()
        except Exception:
            logger.exception("Error deteniendo gráfica")
        print("Aplicación detenida.")

    def run(self) -> int:
        self.start()
        return self.qt_app.exec()


_application: Optional[PDSApplication] = None


def handle_shutdown(signum, frame) -> None:
    del signum, frame
    if _application is not None:
        _application.shutdown()
        if _application.qt_app is not None:
            _application.qt_app.quit()


def main() -> int:
    global _application
    signal.signal(signal.SIGINT, handle_shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, handle_shutdown)
    _application = PDSApplication()
    try:
        return _application.run()
    except Exception:
        logger.exception("Error fatal en PDS-TR")
        _application.shutdown()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
