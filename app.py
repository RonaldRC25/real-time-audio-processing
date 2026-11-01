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
    BLOCK_SAMPLES, RING_BUFFER_SAMPLES
)
from buffer.ring_buffer import RingBuffer
from network.serial_receiver import SerialReceiver
from processing.preprocess import to_normalized
from processing.filter import ButterworthLowPass
from visualisation.realtime_plot import RealtimePlot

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
        self._last_received = 0

    def start(self):
        # El puerto se abre aquí. Si COM no existe/está ocupado, se informa y no
        # se imprime falsamente "visualización preparada" como si hubiera audio.
        self.receiver.start()
        self.consumer_thread = threading.Thread(
            target=self._consume_loop, name="PDS-Consumer", daemon=True
        )
        self.consumer_thread.start()
        logger.info("Aplicación iniciada; esperando paquetes PDS1 por %s a %d baudios.",
                    self.receiver.port, self.receiver.baudrate)

    def _consume_loop(self):
        while not self.stop_event.is_set():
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

            now = time.monotonic()
            if now - self._last_stats_time >= 2.0:
                stats = self.receiver.statistics()
                received = stats["received_packets"]
                if received == self._last_received:
                    logger.warning(
                        "Sin paquetes nuevos en el último intervalo. "
                        "bytes=%s, paquetes=%s, cabeceras_invalidas=%s, "
                        "tramas_invalidas=%s, errores_serial=%s, resync_bytes=%s",
                        stats["total_bytes"], received, stats["invalid_headers"],
                        stats["invalid_packets"], stats["serial_errors"], stats["resync_bytes"]
                    )
                else:
                    logger.info(
                        "RX: paquetes=%s (+%s), muestras=%s, bytes=%s, perdidos=%s, "
                        "cabeceras_invalidas=%s, resync_bytes=%s, buffer=%s",
                        received, received-self._last_received, stats["total_samples"],
                        stats["total_bytes"], stats["lost_packets"],
                        stats["invalid_headers"], stats["resync_bytes"],
                        stats["ring_buffer"]["available"]
                    )
                self._last_received = received
                self._last_stats_time = now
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
            self.receiver.stop()
        except Exception:
            logger.exception("Error deteniendo el receptor serial.")
        if self.consumer_thread and self.consumer_thread.is_alive():
            self.consumer_thread.join(timeout=2.0)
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
