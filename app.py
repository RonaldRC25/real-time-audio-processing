"""PDS-TR Unidad I: orquestador del lado consumidor."""
from __future__ import annotations

import signal
from typing import Optional

from pyqtgraph.Qt import QtCore

from config.settings import SERVER_HOST, SERVER_PORT, SAMPLE_RATE, BLOCK_SAMPLES, RING_BUFFER_SAMPLES
from buffer.ring_buffer import RingBuffer
from network.tcp_receiver import TCPReceiver
from signal_processing.calibration import ADCCalibrator
from signal_processing.metrics import SignalMetricsCalculator
from visualisation.realtime_plot import RealtimePlot

CONSUMER_READ_SAMPLES = BLOCK_SAMPLES * 8
GUI_UPDATE_HZ = 30
PLOT_WINDOW_SECONDS = 0.5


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
        self.consumed_samples = 0
        self.consumed_blocks = 0
        self.running = False

    def start(self) -> None:
        print("=" * 64)
        print(" PDS-TR — UNIDAD I — RECEPTOR Y VISUALIZACIÓN")
        print("=" * 64)
        print(f"Servidor TCP          : {SERVER_HOST}:{SERVER_PORT}")
        print(f"Frecuencia efectiva   : {SAMPLE_RATE} Hz")
        print(f"Bloque ESP32          : {BLOCK_SAMPLES} muestras")
        print(f"Duración de bloque    : {BLOCK_SAMPLES / SAMPLE_RATE * 1000:.2f} ms")
        print(f"Lectura consumidor    : {CONSUMER_READ_SAMPLES} muestras/ciclo")
        print(f"Ventana gráfica       : {PLOT_WINDOW_SECONDS:.2f} s")
        print(f"Refresco GUI          : {GUI_UPDATE_HZ} Hz")
        print(f"Ring Buffer           : {RING_BUFFER_SAMPLES} muestras")
        print("=" * 64)

        self.receiver.start()
        self.plot.start()

        self.consumer_timer = QtCore.QTimer()
        self.consumer_timer.timeout.connect(self.consume_buffer)
        self.consumer_timer.start(max(1, round(1000 / GUI_UPDATE_HZ)))

        self.stats_timer = QtCore.QTimer()
        self.stats_timer.timeout.connect(self.print_statistics)
        self.stats_timer.start(2000)

        self.running = True
        print("Servidor TCP iniciado.")
        print(f"Esperando ESP32 en {SERVER_HOST}:{SERVER_PORT}")
        print("Consumidor del Ring Buffer iniciado.")
        print("Visualización temporal iniciada.")
        print("Presiona Ctrl+C para detener.\n")

    def consume_buffer(self) -> None:
        """Lee el Ring Buffer y alimenta calibración, métricas y gráfica."""
        available = self.ring_buffer.available()
        if available <= 0:
            return

        samples_adc = self.ring_buffer.read(
            min(available, CONSUMER_READ_SAMPLES)
        )
        if samples_adc is None or len(samples_adc) == 0:
            return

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

    def print_statistics(self) -> None:
        print("\n----------- ESTADISTICAS -----------")
        print(f"TCP Receiver       : {self.receiver.statistics()}")
        print(f"Ring Buffer        : {self.ring_buffer.statistics()}")
        print(f"Muestras consumidas: {self.consumed_samples}")
        print(f"Bloques consumidos : {self.consumed_blocks}")
        print(f"Muestras disponibles: {self.ring_buffer.available()}")
        print(f"Espacio libre       : {self.ring_buffer.free_space()}")
        print("-----------------------------------")

    def shutdown(self) -> None:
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
        self.start()
        return self.qt_app.exec()


_application: Optional[PDSApplication] = None


def handle_shutdown(signum, frame) -> None:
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
