"""
PDS-TR — aplicación integrada: PDS1/PDS2 USB-serial -> buffers -> visualización.
PDS1 conserva su flujo original. PDS2 muestra el canal filtrado recibido del ESP32.
"""
from __future__ import annotations
import argparse
import json
import logging
import subprocess
import sys
import threading
import time

from config.settings import (
    SERIAL_PORT, SERIAL_BAUDRATE, SERIAL_TIMEOUT, SAMPLE_RATE,
    BLOCK_SAMPLES, RING_BUFFER_SAMPLES, REPORT_PERIOD_S
)
from buffer.ring_buffer import RingBuffer
from network.serial_receiver import SerialReceiver
from network.pds2_serial_receiver import PDS2SerialReceiver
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
PDS2_BAUDRATE = 1_500_000


class PDSRealtimeApp:
    def __init__(self, port: str, baudrate: int = SERIAL_BAUDRATE,
                 protocol: str = "pds1", mode: str = "graves",
                 udp_telemetry: bool = False):
        protocol = protocol.lower().strip()
        mode = mode.upper().strip()
        if protocol not in ("pds1", "pds2"):
            raise ValueError("protocol debe ser pds1 o pds2")
        if mode not in ("ORIGINAL", "GRAVES"):
            raise ValueError("mode debe ser ORIGINAL o GRAVES")
        self.protocol = protocol
        self.mode = mode
        self.udp_telemetry_enabled = bool(udp_telemetry)
        self._udp_console_process = None
        self._last_receiver_mode = None
        self.port = port
        self.baudrate = int(baudrate)
        self.input_ring = RingBuffer(RING_BUFFER_SAMPLES)
        self.filtered_ring = RingBuffer(RING_BUFFER_SAMPLES) if protocol == "pds2" else None
        self.ring = self.input_ring  # compatibilidad interna con PDS1

        if protocol == "pds1":
            self.receiver = SerialReceiver(
                ring_buffer=self.input_ring,
                port=port,
                baudrate=baudrate,
                timeout=SERIAL_TIMEOUT,
                expected_sample_rate=SAMPLE_RATE,
                expected_num_samples=BLOCK_SAMPLES,
            )
        else:
            self.receiver = PDS2SerialReceiver(
                input_ring=self.input_ring,
                filtered_ring=self.filtered_ring,
                port=port,
                baudrate=baudrate,
                timeout=SERIAL_TIMEOUT,
                expected_sample_rate=SAMPLE_RATE,
                expected_num_samples=BLOCK_SAMPLES,
                accept_pds1=False,
            )

        self.plot = RealtimePlot(
            sample_rate=SAMPLE_RATE,
            block_samples=BLOCK_SAMPLES,
            history_seconds=2.0,
            n_fft=1024,
            mode=("PDS1" if protocol == "pds1" else mode),
            show_mode_selector=(protocol == "pds2"),
            mode_callback=self.request_mode if protocol == "pds2" else None,
        )
        self.filter = ButterworthLowPass(sample_rate=SAMPLE_RATE)
        self.stop_event = threading.Event()
        self.consumer_thread = None
        self._last_stats_time = 0.0
        self._final_report_printed = False
        self.udp_receiver = UDPLogReceiver(
            console_reports=False,
            sequence_provider=self._serial_sequence,
        )

    @staticmethod
    def _mode_code(mode):
        """Normaliza el modo PDS2 a su código de protocolo: ORIGINAL=0, GRAVES=1."""
        if isinstance(mode, str):
            mode = mode.upper().strip()
            if mode == "ORIGINAL":
                return 0
            if mode == "GRAVES":
                return 1
            return None
        try:
            code = int(mode)
        except (TypeError, ValueError):
            return None
        return code if code in (0, 1) else None

    def _serial_sequence(self):
        try:
            stats = self.receiver.statistics()
            return stats.get("last_sequence")
        except Exception:
            return None

    def _start_udp_console(self):
        """Open a separate Windows console to display UDP telemetry snapshots."""
        if not self.udp_telemetry_enabled:
            return
        if sys.platform != "win32":
            logger.warning("--udp-telemetry: ventana separada disponible en Windows; se conserva la salida en esta terminal.")
            return
        child_code = """import sys, json, ctypes
try: ctypes.windll.kernel32.SetConsoleTitleW('PDS-TR | UDP Telemetry')
except Exception: pass
print('=' * 76, flush=True)
print('PDS-TR | TELEMETRÍA UDP ESP32', flush=True)
print('El proceso principal es el único que escucha el puerto UDP 5001.', flush=True)
print('=' * 76, flush=True)
for line in sys.stdin:
    item = json.loads(line)
    if item.get('_shutdown'):
        print('Telemetría finalizada.', flush=True)
        break
    cons = item.get('sequence_consistency', {})
    ratio = item.get('diag_receive_ratio')
    ratio_s = 'n/d' if ratio is None else '%.1f%%' % (ratio * 100.0)
    age = item.get('seconds_since_last_message')
    age_s = 'n/d' if age is None else '%.1fs' % age
    vals = item.get('last_values', {})
    print('UDP | paquetes=%s | JSON=%s | diag=%s/%s (%s) | pérdidas_est=%s | decode_err=%s | edad=%s | RSSI=%s dBm | proc_avg=%s us | seq_diff=%s | violaciones=%s' % (
        item.get('packets_received', 0), item.get('valid_json_messages', 0),
        item.get('diag_messages_received', 0), item.get('diag_messages_expected', 0),
        ratio_s, item.get('diag_messages_lost_estimated', 0),
        item.get('decode_errors', 0), age_s, vals.get('wifi_rssi_dbm', 'n/d'),
        vals.get('process_avg_us', 'n/d'), cons.get('last_diff', 'n/d'),
        cons.get('violations', 0)), flush=True)
if item.get('last_message'): print('  Último mensaje: ' + str(item['last_message']), flush=True)
print('-' * 76, flush=True)
"""
        try:
            self._udp_console_process = subprocess.Popen(
                [sys.executable, "-u", "-c", child_code],
                stdin=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1,
                creationflags=subprocess.CREATE_NEW_CONSOLE,
            )
            logger.info("Ventana independiente de telemetría UDP abierta.")
        except Exception:
            self._udp_console_process = None
            logger.exception("No se pudo abrir la ventana de telemetría UDP.")

    def _send_udp_console_snapshot(self, stats=None):
        process = self._udp_console_process
        if process is None or process.poll() is not None or process.stdin is None:
            return False
        try:
            if stats is None:
                stats = self.udp_receiver.statistics()
            process.stdin.write(json.dumps(stats, ensure_ascii=False, default=str) + "\n")
            process.stdin.flush()
            return True
        except (BrokenPipeError, OSError, ValueError):
            logger.warning("La ventana UDP se cerró; se reanudará el reporte en la terminal principal.")
            self._udp_console_process = None
            return False

    def _stop_udp_console(self):
        process = self._udp_console_process
        self._udp_console_process = None
        if process is None:
            return
        try:
            if process.poll() is None and process.stdin is not None:
                process.stdin.write(json.dumps({"_shutdown": True}) + "\n")
                process.stdin.flush()
                process.stdin.close()
                process.wait(timeout=1.5)
        except Exception:
            try:
                process.terminate()
            except Exception:
                pass

    def start(self):
        # Abrir COM puede reiniciar el ESP32. PDS2 espera a que el firmware
        # vuelva a inicializarse antes de enviar la orden de modo.
        self._start_udp_console()
        self.receiver.start()
        try:
            self.udp_receiver.start()
        except OSError as exc:
            logger.exception("No se pudo iniciar el receptor UDP de diagnóstico: %s", exc)
            self.receiver.stop()
            raise

        if self.protocol == "pds2":
            logger.info("Esperando reinicio del ESP32 por USB-UART (2.5 s)...")
            time.sleep(2.5)
            self.receiver.send_mode(self.mode)
            time.sleep(0.05)
            logger.info("PDS2 modo inicial solicitado: %s", self.mode)

        self.consumer_thread = threading.Thread(
            target=self._consume_loop, name="PDS-Consumer", daemon=True
        )
        self._last_stats_time = time.monotonic()
        self.consumer_thread.start()
        logger.info("Aplicación iniciada: %s por %s a %d baudios.",
                    self.protocol.upper(), self.port, self.baudrate)

    def request_mode(self, mode: str):
        """Callback del selector de GUI: solicita el modo PDS2 al firmware."""
        if self.protocol != "pds2":
            return
        mode = str(mode).upper().strip()
        if mode not in ("ORIGINAL", "GRAVES") or mode == self.mode:
            return
        try:
            # Evitar que muestras acumuladas del modo anterior aparezcan como live.
            self.input_ring.clear()
            self.filtered_ring.clear()
            self.receiver.send_mode(mode)
            self.mode = mode
            self.plot.set_mode(mode)
            logger.info("Orden PDS2 enviada: %s", mode)
        except Exception as exc:
            logger.exception("No se pudo cambiar el modo PDS2: %s", exc)

    def _print_pds2_periodic(self):
        stats = self.receiver.statistics()
        parser = stats.get("parser", {})
        print(
            "PDS2 | modo={mode} | tramas={frames} | seq={seq} | pérdidas={lost} "
            "| CRC err={crc} | cabeceras err={headers} | muestras entrada={samples} "
            "| muestras filtradas={filtered}".format(
                mode=stats.get("current_mode") or self.mode,
                frames=stats.get("received_packets", 0),
                seq=stats.get("last_sequence"),
                lost=stats.get("lost_packets", 0),
                crc=parser.get("crc_errors", 0),
                headers=parser.get("invalid_headers", 0),
                samples=stats.get("total_samples", 0),
                filtered=stats.get("filtered_samples", 0),
            ),
            flush=True,
        )
    def _print_udp_periodic(self):
        """Imprime un resumen compacto de la telemetría UDP en modo PDS2."""
        stats = self.udp_receiver.statistics()
        if self.udp_telemetry_enabled and self._send_udp_console_snapshot(stats):
            return
        consistency = stats.get("sequence_consistency", {})
        ratio = stats.get("diag_receive_ratio")
        ratio_text = "n/d" if ratio is None else f"{ratio * 100:.1f}%"
        age = stats.get("seconds_since_last_message")
        age_text = "n/d" if age is None else f"{age:.1f}s"
        print(
            "UDP | datagramas={packets} | JSON válidos={json_ok} "
            "| diag={received}/{expected} ({ratio}) | pérdidas estimadas={lost} "
            "| errores decode={decode} | edad último={age} "
            "| diferencia seq={diff} | violaciones seq={violations}".format(
                packets=stats.get("packets_received", 0),
                json_ok=stats.get("valid_json_messages", 0),
                received=stats.get("diag_messages_received", 0),
                expected=stats.get("diag_messages_expected", 0),
                ratio=ratio_text,
                lost=stats.get("diag_messages_lost_estimated", 0),
                decode=stats.get("decode_errors", 0),
                age=age_text,
                diff=consistency.get("last_diff"),
                violations=consistency.get("violations", 0),
            ),
            flush=True,
        )

    def _consume_loop(self):
        while not self.stop_event.is_set():
            now = time.monotonic()
            if now - self._last_stats_time >= REPORT_PERIOD_S:
                if self.protocol == "pds1":
                    serial_stats = self.receiver.statistics()
                    serial_window = self.receiver.window_snapshot()
                    udp_stats = self.udp_receiver.statistics()
                    udp_window = self.udp_receiver.window_snapshot()
                    if self.udp_telemetry_enabled and self._udp_console_process is not None:
                        print(
                            "PDS1 | tramas={frames} | seq={seq} | pérdidas={lost} | rechazadas={rejected} | muestras={samples}".format(
                                frames=serial_stats.get("received_packets", 0),
                                seq=serial_stats.get("last_sequence"),
                                lost=serial_stats.get("lost_packets", 0),
                                rejected=serial_stats.get("rejected_packets", 0),
                                samples=serial_stats.get("total_samples", 0),
                            ), flush=True,
                        )
                        self._send_udp_console_snapshot(udp_stats)
                    else:
                        print(format_period_line(
                            serial_stats, serial_window, udp_stats, udp_window,
                            color=supports_color(),
                        ), flush=True)
                else:
                    self._print_pds2_periodic()
                    self._print_udp_periodic()
                self._last_stats_time = now

            if self.protocol == "pds1":
                available = self.input_ring.available()
                if available >= BLOCK_SAMPLES:
                    samples = self.input_ring.read(BLOCK_SAMPLES)
                    if samples.size == BLOCK_SAMPLES:
                        x = to_normalized(samples)
                        y = self.filter.process(x)
                        self.plot.push(x, y, metrics={"mode": "PDS1"})
                    continue
            else:
                # Wait until the receiver has actually observed the requested
                # mode; this prevents displaying frames left in UART buffers
                # from the previous mode after a GUI mode change.
                actual_mode = self.receiver.current_mode
                actual_mode_code = self._mode_code(actual_mode)
                requested_mode_code = self._mode_code(self.mode)
                if (actual_mode_code is not None
                        and actual_mode_code != self._last_receiver_mode):
                    if self._last_receiver_mode is not None:
                        # Drop samples queued across the firmware's mode boundary
                        # so input/filter blocks remain aligned.
                        self.input_ring.clear()
                        self.filtered_ring.clear()
                    self._last_receiver_mode = actual_mode_code
                # current_mode is an integer (0/1), while self.mode is a string.
                # Compare normalized codes; comparing int with str blocks forever.
                if (actual_mode_code is None
                        or actual_mode_code != requested_mode_code):
                    self.stop_event.wait(0.002)
                    continue
                available_in = self.input_ring.available()
                if self.mode == "GRAVES":
                    available_out = self.filtered_ring.available()
                    if available_in >= BLOCK_SAMPLES and available_out >= BLOCK_SAMPLES:
                        in_samples = self.input_ring.read(BLOCK_SAMPLES)
                        out_samples = self.filtered_ring.read(BLOCK_SAMPLES)
                        if in_samples.size == BLOCK_SAMPLES and out_samples.size == BLOCK_SAMPLES:
                            x = to_normalized(in_samples)
                            y = to_normalized(out_samples)
                            stats = self.receiver.statistics()
                            self.plot.push(x, y, metrics={
                                "mode": "GRAVES",
                                "sequence": stats.get("last_sequence"),
                            })
                        continue
                elif available_in >= BLOCK_SAMPLES:
                    in_samples = self.input_ring.read(BLOCK_SAMPLES)
                    if in_samples.size == BLOCK_SAMPLES:
                        x = to_normalized(in_samples)
                        stats = self.receiver.statistics()
                        self.plot.push(x, None, metrics={
                            "mode": "ORIGINAL",
                            "sequence": stats.get("last_sequence"),
                        })
                    continue

            self.stop_event.wait(0.002)

    def run(self):
        self.start()
        try:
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
            if self.protocol == "pds1":
                serial_stats = self.receiver.statistics()
                serial_window = self.receiver.window_snapshot()
                udp_stats = self.udp_receiver.statistics()
                udp_window = self.udp_receiver.window_snapshot()
                report = build_final_report(
                    serial_stats, serial_window, udp_stats, udp_window
                )
                print(format_final_report(report, color=supports_color()), flush=True)
            else:
                print("\n=== RESUMEN FINAL PDS2 ===", flush=True)
                print(self.receiver.statistics(), flush=True)
                print("UDP diagnóstico:", self.udp_receiver.statistics(), flush=True)
            self._final_report_printed = True
        if self.udp_telemetry_enabled:
            self._send_udp_console_snapshot()
            self._stop_udp_console()
        self.plot.close()
        logger.info("Aplicación detenida.")


def main():
    parser = argparse.ArgumentParser(description="PDS-TR monitor serial PDS1/PDS2")
    parser.add_argument("--port", default=SERIAL_PORT,
                        help=f"Puerto COM del ESP32 (predeterminado: {SERIAL_PORT})")
    parser.add_argument("--protocol", choices=("pds1", "pds2"), default="pds1",
                        help="Protocolo de audio: pds1 (legacy) o pds2 (dual-stream)")
    parser.add_argument("--mode", choices=("original", "graves"), default="graves",
                        help="Modo inicial PDS2 (predeterminado: graves)")
    parser.add_argument("--baud", type=int, default=None,
                        help="Baudrate; PDS1 usa configuración, PDS2 usa 1500000")
    parser.add_argument("--udp-telemetry", action="store_true",
                        help="Abre una ventana de consola independiente para los reportes UDP periódicos")
    args = parser.parse_args()
    baud = args.baud if args.baud is not None else (
        PDS2_BAUDRATE if args.protocol == "pds2" else SERIAL_BAUDRATE
    )
    app = PDSRealtimeApp(
        port=args.port, baudrate=baud, protocol=args.protocol, mode=args.mode,
        udp_telemetry=args.udp_telemetry,
    )
    try:
        app.run()
    except Exception as exc:
        logger.error("No se pudo iniciar la aplicación: %s", exc)
        logger.error("Comprueba COM correcto, cable de datos, controlador USB-UART y que Arduino Serial Monitor esté cerrado.")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
