"""
PDS-TR — aplicación integrada: USB-serial -> PDS1/S24LE -> buffer -> visualización.
Configura COM mediante --port COMx o modifica config/settings.py.
"""
from __future__ import annotations
import argparse
import logging
import threading
import time

from config.settings import (
    SERIAL_PORT, SERIAL_BAUDRATE, SERIAL_TIMEOUT, SAMPLE_RATE,
    BLOCK_SAMPLES, RING_BUFFER_SAMPLES, REPORT_PERIOD_S
)
from buffer.ring_buffer import RingBuffer
from network.serial_receiver import SerialReceiver
from processing.preprocess import to_normalized
from processing.filter import ButterworthLowPass
from visualisation.realtime_plot import RealtimePlot
from network.udp_log_receiver import UDPLogReceiver
from utils.session_report import (
    build_final_report,
    format_final_report,
    format_period_line,
    supports_color,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("PDS-TR.app")


class PDSRealtimeApp:
    def __init__(self, port: str, baudrate: int = SERIAL_BAUDRATE):
        self.ring = RingBuffer(RING_BUFFER_SAMPLES)
        self.receiver = SerialReceiver(
            ring_buffer=self.ring,
            port=port,
            baudrate=baudrate,
            timeout=SERIAL_TIMEOUT,
            expected_sample_rate=SAMPLE_RATE,
            expected_num_samples=BLOCK_SAMPLES,
        )
        self.plot = RealtimePlot(
            sample_rate=SAMPLE_RATE,
            block_samples=BLOCK_SAMPLES,
            history_seconds=2.0,
            n_fft=1024,
        )
        self.filter = ButterworthLowPass(sample_rate=SAMPLE_RATE)
        self.stop_event = threading.Event()
        self.consumer_thread = None
        self._last_stats_time = 0.0
        self._final_report_printed = False
        self.udp_receiver = UDPLogReceiver(
            console_reports=False,
            sequence_provider=lambda: self.receiver.last_sequence,
        )

    def start(self):
        # El puerto se abre aquí. Si COM no existe/está ocupado, se informa y no
        # se imprime falsamente "visualización preparada" como si hubiera audio.
        self.receiver.start()
        try:
            self.udp_receiver.start()
        except OSError as exc:
            logger.exception("No se pudo iniciar el receptor UDP de diagnóstico: %s", exc)
            self.receiver.stop()
            raise
        self.consumer_thread = threading.Thread(
            target=self._consume_loop, name="PDS-Consumer", daemon=True
        )
        self._last_stats_time = time.monotonic()
        self.consumer_thread.start()
        logger.info("Aplicación iniciada; esperando paquetes PDS1 por %s a %d baudios.",
                    self.receiver.port, self.receiver.baudrate)

    def _consume_loop(self):
        while not self.stop_event.is_set():
            now = time.monotonic()
            if now - self._last_stats_time >= REPORT_PERIOD_S:
                serial_stats = self.receiver.statistics()
                serial_window = self.receiver.window_snapshot()
                udp_stats = self.udp_receiver.statistics()
                udp_window = self.udp_receiver.window_snapshot()
                print(
                    format_period_line(
                        serial_stats,
                        serial_window,
                        udp_stats,
                        udp_window,
                        color=supports_color(),
                    ),
                    flush=True,
                )
                self._last_stats_time = now

            available = self.ring.available()
            # Consumir bloques completos, evitando alimentar el filtro con
            # bloques de tamaño irregular.
            if available >= BLOCK_SAMPLES:
                samples = self.ring.read(BLOCK_SAMPLES)
                if samples.size == BLOCK_SAMPLES:
                    x = to_normalized(samples)
                    y = self.filter.process(x)
                    # En esta configuración la salida naranja es el filtro
                    # aplicado en Python a la entrada azul.
                    self.plot.push(x, y)
                continue

            self.stop_event.wait(0.002)

    def run(self):
        self.start()
        try:
            # Matplotlib debe ejecutarse en el hilo principal.
            self.plot.show(interval_ms=100)
        finally:
            self.stop()

    def stop(self):
        self.stop_event.set()
        try:
            self.udp_receiver.stop()
        except Exception:
            logger.exception("Error deteniendo el receptor UDP de diagnóstico.")
        try:
            self.receiver.stop()
        except Exception:
            logger.exception("Error deteniendo el receptor serial.")
        if self.consumer_thread and self.consumer_thread.is_alive():
            self.consumer_thread.join(timeout=2.0)
        if not self._final_report_printed:
            serial_stats = self.receiver.statistics()
            serial_window = self.receiver.window_snapshot()
            udp_stats = self.udp_receiver.statistics()
            udp_window = self.udp_receiver.window_snapshot()
            report = build_final_report(
                serial_stats, serial_window, udp_stats, udp_window
            )
            print(format_final_report(report, color=supports_color()), flush=True)
            self._final_report_printed = True
        self.plot.close()
        logger.info("Aplicación detenida.")


def main():
    parser = argparse.ArgumentParser(description="PDS-TR monitor serial S24LE")
    parser.add_argument("--port", default=SERIAL_PORT,
                        help=f"Puerto COM del ESP32 (predeterminado: {SERIAL_PORT})")
    parser.add_argument("--baud", type=int, default=SERIAL_BAUDRATE,
                        help=f"Baudrate (predeterminado: {SERIAL_BAUDRATE})")
    args = parser.parse_args()
    app = PDSRealtimeApp(port=args.port, baudrate=args.baud)
    try:
        app.run()
    except Exception as exc:
        logger.error("No se pudo iniciar la aplicación: %s", exc)
        logger.error("Comprueba COM correcto, cable de datos, controlador CH340 y que Arduino Serial Monitor esté cerrado.")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
