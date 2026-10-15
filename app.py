"""PDS-TR Unidad I: orquestador del lado consumidor.

Integra la recepción TCP, RingBuffer, calibración, métricas y
visualización. Además instrumenta temporalmente el consumidor
(QTimer/Qt) para diagnosticar la fluidez del flujo en tiempo real.

El diagnóstico del consumidor es independiente del diagnóstico de
llegada de paquetes implementado en network.tcp_receiver.TCPReceiver.
"""
from __future__ import annotations

from collections import deque
import signal
import time
from typing import Optional

from pyqtgraph.Qt import QtCore

from config.settings import (
    SERVER_HOST,
    SERVER_PORT,
    SAMPLE_RATE,
    BLOCK_SAMPLES,
    RING_BUFFER_SAMPLES,
)
from buffer.ring_buffer import RingBuffer
from network.tcp_receiver import TCPReceiver
from signal_processing.calibration import ADCCalibrator
from signal_processing.metrics import SignalMetricsCalculator
from visualisation.realtime_plot import RealtimePlot


CONSUMER_READ_SAMPLES = BLOCK_SAMPLES * 8
GUI_UPDATE_HZ = 30
PLOT_WINDOW_SECONDS = 0.5

# Intervalo real configurado en QTimer. Se conserva como referencia
# para comparar el periodo solicitado con el periodo observado.
CONSUMER_TIMER_INTERVAL_MS = max(
    1,
    round(1000 / GUI_UPDATE_HZ),
)

# Umbral de diagnóstico. No representa pérdida de muestras;
# únicamente identifica una pausa larga del callback de Qt.
CONSUMER_STALL_THRESHOLD_MS = 60.0

# Ventana acotada para no acumular indefinidamente estadísticas
# durante ejecuciones prolongadas.
CONSUMER_TIMING_WINDOW_SIZE = 256


class PDSApplication:
    """Integra recepción TCP, buffer, calibración, métricas y gráfica."""

    def __init__(self) -> None:
        self.ring_buffer = RingBuffer(RING_BUFFER_SAMPLES)
        self.receiver = TCPReceiver(
            ring_buffer=self.ring_buffer,
            host=SERVER_HOST,
            port=SERVER_PORT,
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

        # Contadores de procesamiento de señal.
        self.consumed_samples = 0
        self.consumed_blocks = 0

        # --------------------------------------------------------
        # Diagnóstico temporal del consumidor de Qt
        # --------------------------------------------------------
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

    # ========================================================
    # CICLO DE VIDA
    # ========================================================

    def start(self) -> None:
        """Inicia receptor TCP, GUI y temporizadores del consumidor."""
        if self.running:
            return

        self.running = True

        print("=" * 64)
        print(" PDS-TR — UNIDAD I — RECEPTOR Y VISUALIZACIÓN")
        print("=" * 64)
        print(f"Servidor TCP          : {SERVER_HOST}:{SERVER_PORT}")
        print(f"Frecuencia efectiva   : {SAMPLE_RATE} Hz")
        print(f"Bloque ESP32          : {BLOCK_SAMPLES} muestras")
        print(
            "Duración de bloque    : "
            f"{BLOCK_SAMPLES / SAMPLE_RATE * 1000:.2f} ms"
        )
        print(
            f"Lectura consumidor    : {CONSUMER_READ_SAMPLES} "
            "muestras/ciclo"
        )
        print(f"Ventana gráfica       : {PLOT_WINDOW_SECONDS:.2f} s")
        print(f"Refresco GUI          : {GUI_UPDATE_HZ} Hz")
        print(
            "Periodo QTimer        : "
            f"{CONSUMER_TIMER_INTERVAL_MS} ms"
        )
        print(f"Ring Buffer           : {RING_BUFFER_SAMPLES} muestras")
        print(
            "Umbral pausa consumidor: "
            f"> {CONSUMER_STALL_THRESHOLD_MS:.1f} ms"
        )
        print("=" * 64)

        try:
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
            try:
                self.receiver.stop()
            except Exception:
                pass
            try:
                self.plot.stop()
            except Exception:
                pass
            raise

        print("Servidor TCP iniciado.")
        print(f"Esperando ESP32 en {SERVER_HOST}:{SERVER_PORT}")
        print("Consumidor del Ring Buffer iniciado.")
        print("Diagnóstico temporal del consumidor iniciado.")
        print("Visualización temporal iniciada.")
        print("Presiona Ctrl+C para detener.\n")

    # ========================================================
    # CONSUMIDOR
    # ========================================================

    def consume_buffer(self) -> None:
        """Lee el Ring Buffer y alimenta calibración, métricas y gráfica.

        La medición de periodo se realiza en cada callback, incluso
        cuando no hay muestras disponibles. Esto permite diagnosticar
        pausas del event loop de Qt sin confundirlas con pausas del
        flujo de audio.
        """
        tick_start = time.perf_counter()

        # --------------------------------------------------------
        # 1. Periodicidad real del QTimer
        # --------------------------------------------------------
        if self._last_consumer_tick is not None:
            interval_ms = (
                tick_start - self._last_consumer_tick
            ) * 1000.0
            self._consumer_intervals_ms.append(interval_ms)

            if interval_ms > CONSUMER_STALL_THRESHOLD_MS:
                self._consumer_stalls_window += 1
                self._consumer_stalls_total += 1

        self._last_consumer_tick = tick_start

        # --------------------------------------------------------
        # 2. Lectura del RingBuffer
        # --------------------------------------------------------
        available = self.ring_buffer.available()
        if available <= 0:
            elapsed_ms = (
                time.perf_counter() - tick_start
            ) * 1000.0
            self._consumer_processing_ms.append(elapsed_ms)
            self._consumer_samples_per_call.append(0)
            return

        samples_adc = self.ring_buffer.read(
            min(available, CONSUMER_READ_SAMPLES)
        )

        if samples_adc is None or len(samples_adc) == 0:
            elapsed_ms = (
                time.perf_counter() - tick_start
            ) * 1000.0
            self._consumer_processing_ms.append(elapsed_ms)
            self._consumer_samples_per_call.append(0)
            return

        self._consumer_samples_per_call.append(len(samples_adc))

        # --------------------------------------------------------
        # 3. Procesamiento de Unidad I
        # --------------------------------------------------------
        samples_v = self.calibrator.to_voltage(samples_adc)
        metrics = self.metrics.calculate(samples_v)

        self.plot.append_samples(samples_v)
        self.plot.set_metrics(
            vdc=metrics.vdc,
            vmin=metrics.vmin,
            vmax=metrics.vmax,
            vpp=metrics.vpp,
        )

        self.consumed_samples += len(samples_adc)
        self.consumed_blocks += 1

        # Tiempo empleado por el callback completo: lectura +
        # calibración + métricas + actualización de la visualización.
        elapsed_ms = (
            time.perf_counter() - tick_start
        ) * 1000.0
        self._consumer_processing_ms.append(elapsed_ms)

    # ========================================================
    # ESTADÍSTICAS
    # ========================================================

    @staticmethod
    def _summary(values) -> dict:
        """Calcula estadísticas básicas sobre una secuencia acotada."""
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
        variance = sum(
            (value - mean) ** 2
            for value in ordered
        ) / n

        def percentile(p: float) -> float:
            if n == 1:
                return ordered[0]
            position = (n - 1) * p
            lower = int(position)
            upper = min(lower + 1, n - 1)
            fraction = position - lower
            return (
                ordered[lower]
                + fraction * (ordered[upper] - ordered[lower])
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

    @staticmethod
    def _integer_summary(values) -> dict:
        """Resume muestras consumidas por llamada al consumidor."""
        if not values:
            return {
                "count": 0,
                "mean": None,
                "min": None,
                "max": None,
            }

        return {
            "count": len(values),
            "mean": sum(values) / len(values),
            "min": min(values),
            "max": max(values),
        }

    def _consumer_timing_statistics(self) -> dict:
        """Obtiene estadísticas del QTimer y del callback consumidor."""
        interval_values = tuple(self._consumer_intervals_ms)
        processing_values = tuple(self._consumer_processing_ms)
        samples_values = tuple(self._consumer_samples_per_call)

        return {
            "target_interval_ms": 1000.0 / GUI_UPDATE_HZ,
            "configured_timer_ms": CONSUMER_TIMER_INTERVAL_MS,
            "callback_interval_ms": self._summary(interval_values),
            "callback_processing_ms": self._summary(processing_values),
            "samples_per_call": self._integer_summary(samples_values),
            "stall_threshold_ms": CONSUMER_STALL_THRESHOLD_MS,
            "stalls_window": self._consumer_stalls_window,
            "stalls_total": self._consumer_stalls_total,
            "window_size": CONSUMER_TIMING_WINDOW_SIZE,
        }

    def print_statistics(self) -> None:
        """Imprime estadísticas TCP, buffer y diagnóstico temporal."""
        tcp_stats = self.receiver.statistics()
        buffer_stats = self.ring_buffer.statistics()
        consumer_stats = self._consumer_timing_statistics()

        print("\n----------- ESTADISTICAS -----------")
        print(f"TCP Receiver       : {tcp_stats}")
        print(f"Ring Buffer        : {buffer_stats}")
        print(f"Muestras consumidas: {self.consumed_samples}")
        print(
            "Lecturas consumidor: "
            f"{self.consumed_blocks}"
        )
        print(f"Muestras disponibles: {self.ring_buffer.available()}")
        print(f"Espacio libre       : {self.ring_buffer.free_space()}")
        print("-----------------------------------")

        print("---- DIAGNOSTICO CONSUMIDOR Qt ----")
        print(
            "Periodo objetivo    : "
            f"{consumer_stats['target_interval_ms']:.2f} ms"
        )
        print(
            "Periodo QTimer       : "
            f"{consumer_stats['configured_timer_ms']} ms"
        )

        interval = consumer_stats["callback_interval_ms"]
        if interval["count"]:
            print(
                "Δt callback [ms]    : "
                f"avg={interval['mean_ms']:.2f}  "
                f"std={interval['std_ms']:.2f}  "
                f"min={interval['min_ms']:.2f}  "
                f"max={interval['max_ms']:.2f}  "
                f"p95={interval['p95_ms']:.2f}  "
                f"p99={interval['p99_ms']:.2f}"
            )
        else:
            print("Δt callback [ms]    : sin datos")

        processing = consumer_stats["callback_processing_ms"]
        if processing["count"]:
            print(
                "Procesamiento [ms]  : "
                f"avg={processing['mean_ms']:.3f}  "
                f"std={processing['std_ms']:.3f}  "
                f"max={processing['max_ms']:.3f}"
            )
        else:
            print("Procesamiento [ms]  : sin datos")

        samples = consumer_stats["samples_per_call"]
        if samples["count"]:
            print(
                "Muestras/callback   : "
                f"avg={samples['mean']:.1f}  "
                f"min={samples['min']}  "
                f"max={samples['max']}"
            )
        else:
            print("Muestras/callback   : sin datos")

        print(
            "Pausas > 60 ms      : "
            f"ventana={consumer_stats['stalls_window']}  "
            f"total={consumer_stats['stalls_total']}"
        )
        print("-----------------------------------")

        # La ventana de diagnóstico se renueva cada periodo de
        # estadísticas. Los contadores globales de muestras y TCP
        # permanecen acumulativos.
        self._consumer_intervals_ms.clear()
        self._consumer_processing_ms.clear()
        self._consumer_samples_per_call.clear()
        self._consumer_stalls_window = 0

    # ========================================================
    # APAGADO
    # ========================================================

    def shutdown(self) -> None:
        """Detiene todos los componentes de la aplicación."""
        if not self.running:
            return

        self.running = False
        print("\nDeteniendo aplicación...")

        if self.consumer_timer is not None:
            self.consumer_timer.stop()
        if self.stats_timer is not None:
            self.stats_timer.stop()

        try:
            self.receiver.stop()
        except Exception as exc:
            print(f"Advertencia al detener TCPReceiver: {exc}")

        try:
            self.plot.stop()
        except Exception as exc:
            print(f"Advertencia al detener gráfica: {exc}")

        print("Aplicación detenida correctamente.")

    def run(self) -> int:
        """Inicia la aplicación y entra en el event loop de Qt."""
        self.start()
        return self.qt_app.exec()


_application: Optional[PDSApplication] = None


def handle_shutdown(signum, frame) -> None:
    """Manejador de SIGINT/SIGTERM para cierre ordenado."""
    del signum, frame

    if _application is not None:
        _application.shutdown()
        if _application.qt_app is not None:
            _application.qt_app.quit()


def main() -> int:
    global _application

    signal.signal(signal.SIGINT, handle_shutdown)
    _application = PDSApplication()

    try:
        return _application.run()
    except Exception as exc:
        print(f"\nERROR FATAL: {exc}")
        _application.shutdown()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
