"""
PDS-TR — aplicación integrada: PDS1/PDS2 USB-serial -> buffers -> visualización.
PDS1 conserva su flujo original. PDS2 muestra el canal filtrado recibido del ESP32.

Actualización: secuencia de cierre ordenada que mantiene activos los receptores
hasta obtener telemetría final o declarar timeout explícito.
"""
from __future__ import annotations
import json
import logging
import subprocess
import sys
import threading
import time
from typing import Callable, Optional

from config.app_config import AppConfig

from config.settings import (
    SERIAL_BAUDRATE, SERIAL_TIMEOUT, SAMPLE_RATE,
    BLOCK_SAMPLES, RING_BUFFER_SAMPLES, REPORT_PERIOD_S, GUI_UPDATE_HZ,
    SESSION_FINAL_ACK_TIMEOUT_S, SERIAL_DRAIN_TIMEOUT_S,
    PDS2_HANDSHAKE_TIMEOUT_S, PDS2_STARTUP_DELAY_S,
    FFT_WINDOW_SAMPLES, FFT_HOP_SAMPLES, PSD_NPERSEG, PSD_NOVERLAP,
)
from buffer.ring_buffer import RingBuffer
from network.serial_receiver import SerialReceiver
from network.pds2_serial_receiver import PDS2SerialReceiver
from network.serial_session import SerialSession
from processing.preprocess import to_normalized
from processing.filter import ButterworthLowPass
from processing.spectral_analysis import SlidingSpectrumAnalyzer
from processing.filter_comparison import (
    FirmwareFilterComparator,
    format_filter_comparison,
)
from visualisation.realtime_plot import RealtimePlot
from network.udp_log_receiver import UDPLogReceiver
from utils.session_report import (
    build_final_report,
    format_final_report,
    format_pds2_final_report,
    format_period_line,
    supports_color,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("PDS-TR.app")


class PDSRealtimeApp:
    def __init__(self, port: str, baudrate: int = SERIAL_BAUDRATE,
                 protocol: str = "pds1", mode: str = "graves",
                 udp_telemetry: bool = False, compare_filter: bool = False):
        protocol = protocol.lower().strip()
        mode = mode.upper().strip()
        if protocol not in ("pds1", "pds2"):
            raise ValueError("protocol debe ser pds1 o pds2")
        if mode not in ("ORIGINAL", "GRAVES"):
            raise ValueError("mode debe ser ORIGINAL o GRAVES")
        if not isinstance(compare_filter, bool):
            raise TypeError("compare_filter debe ser bool")
        if compare_filter and protocol != "pds2":
            raise ValueError("compare_filter solo está disponible con PDS2")
        self.protocol = protocol
        self.mode = mode
        self.filter_comparison = (
            FirmwareFilterComparator(SAMPLE_RATE) if compare_filter else None
        )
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
                on_frame=self._on_pds2_frame if compare_filter else None,
            )

        self.serial_session = SerialSession(
            receiver=self.receiver,
            protocol=protocol,
            mode=mode,
            startup_delay=PDS2_STARTUP_DELAY_S,
            handshake_timeout=PDS2_HANDSHAKE_TIMEOUT_S,
            final_ack_timeout=SESSION_FINAL_ACK_TIMEOUT_S,
            drain_timeout=SERIAL_DRAIN_TIMEOUT_S,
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
        self.spectral_analyzer = SlidingSpectrumAnalyzer(
            sample_rate=SAMPLE_RATE,
            block_samples=BLOCK_SAMPLES,
            window_samples=FFT_WINDOW_SAMPLES,
            hop_samples=FFT_HOP_SAMPLES,
            psd_nperseg=PSD_NPERSEG,
            psd_noverlap=PSD_NOVERLAP,
        )
        self.stop_event = threading.Event()
        self.consumer_thread = None
        self._last_stats_time = 0.0
        self._final_report_printed = False
        self._stop_requested_at: Optional[float] = None
        self._close_result: Optional[str] = None
        self.udp_receiver = UDPLogReceiver(
            console_reports=False,
            sequence_provider=self._serial_sequence,
        )

    def _on_pds2_frame(self, frame) -> None:
        if self.filter_comparison is None:
            return
        sync_info = self.receiver.statistics().get("sync_ok") or {}
        self.filter_comparison.process_frame(
            frame,
            initial_sequence=sync_info.get("initial_sequence"),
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
    final = 'FINAL' if item.get('final_snapshot_received') else 'periódico'
    print('UDP | paquetes=%s | JSON=%s | diag=%s/%s (%s) | pérdidas_est=%s | decode_err=%s | edad=%s | RSSI=%s dBm | proc_avg=%s us | seq_diff=%s | violaciones=%s | %s' % (
        item.get('packets_received', 0), item.get('valid_json_messages', 0),
        item.get('diag_messages_received', 0), item.get('diag_messages_expected', 0),
        ratio_s, item.get('diag_messages_lost_estimated', 0),
        item.get('decode_errors', 0), age_s, vals.get('wifi_rssi_dbm', 'n/d'),
        vals.get('process_avg_us', 'n/d'), cons.get('last_diff', 'n/d'),
        cons.get('violations', 0), final), flush=True)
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
        try:
            self.serial_session.start()
            if self.protocol == "pds2":
                self.serial_session.initialize_pds2()
                # El firmware publica session_id como dos palabras uint32 en
                # hexadecimal; el header binario conserva cada palabra little-endian.
                raw_session_id = getattr(self.receiver, "session_id", None)
                if isinstance(raw_session_id, (bytes, bytearray)) and len(raw_session_id) == 8:
                    udp_session_id = (
                        bytes(raw_session_id[0:4][::-1]).hex().upper()
                        + bytes(raw_session_id[4:8][::-1]).hex().upper()
                    )
                    self.udp_receiver.set_expected_session_id(udp_session_id)
                    logger.info("Telemetría UDP asociada a sesión PDS2 %s", udp_session_id)
                else:
                    logger.warning(
                        "No se pudo obtener session_id tras SYNC_OK; "
                        "la telemetría UDP no tendrá filtro de sesión."
                    )
            self.udp_receiver.start()
        except OSError as exc:
            logger.exception("No se pudo iniciar el receptor UDP de diagnóstico: %s", exc)
            self.stop()
            raise

        self.consumer_thread = threading.Thread(
            target=self._consume_loop, name="PDS-Consumer", daemon=True
        )
        self._last_stats_time = time.monotonic()
        self.consumer_thread.start()
        logger.info("Aplicación iniciada: %s por %s a %d baudios.",
                    self.protocol.upper(), self.port, self.baudrate)

    def _publish_plot_block(self, input_block, output_block=None, metrics=None):
        """Envía el mismo bloque temporal y su análisis espectral a la GUI."""
        spectral_frame = None
        spectral_analyzer = getattr(self, "spectral_analyzer", None)
        if spectral_analyzer is not None:
            spectral_frame = self.spectral_analyzer.process_block(
                input_block, output_block
            )
        self.plot.push(
            input_block, output_block, metrics=metrics,
            spectral_frame=spectral_frame,
        )

    def request_mode(self, mode: str):
        """Callback del selector de GUI: solicita el modo PDS2 al firmware."""
        if self.protocol != "pds2":
            return
        mode = str(mode).upper().strip()
        if mode not in ("ORIGINAL", "GRAVES") or mode == self.mode:
            return
        try:
            # No mezclar ventanas espectrales de dos modos distintos.
            self.spectral_analyzer.reset()
            # Evitar que muestras acumuladas del modo anterior aparezcan como live.
            self.input_ring.clear()
            self.filtered_ring.clear()
            self.serial_session.send_mode(mode)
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
            "| CRC err={crc} | PDC2 inv={pdc2_invalid} | cabeceras err={headers} | muestras entrada={samples} "
            "| muestras filtradas={filtered}".format(
                mode=stats.get("current_mode") or self.mode,
                frames=stats.get("received_packets", 0),
                seq=stats.get("last_sequence"),
                lost=stats.get("lost_packets", 0),
                crc=parser.get("crc_errors", 0) + stats.get("pdc2_crc_errors", 0),
                pdc2_invalid=stats.get("pdc2_invalid_frames", 0),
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
        final_flag = "FINAL" if stats.get("final_snapshot_received") else "periódico"
        print(
            "UDP | datagramas={packets} | JSON válidos={json_ok} "
            "| diag={received}/{expected} ({ratio}) | pérdidas estimadas={lost} "
            "| errores decode={decode} | edad último={age} "
            "| diferencia seq={diff} | violaciones seq={violations} | {final}".format(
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
                final=final_flag,
            ),
            flush=True,
        )

    def _consumer_has_complete_block(self) -> bool:
        if self.input_ring.available() < BLOCK_SAMPLES:
            return False
        if self.protocol == "pds1":
            return True
        actual_mode = self._mode_code(self.receiver.current_mode)
        if actual_mode != self._mode_code(self.mode):
            return False
        return (
            self.mode != "GRAVES"
            or self.filtered_ring.available() >= BLOCK_SAMPLES
        )

    def _consume_loop(self):
        while not self.stop_event.is_set() or self._consumer_has_complete_block():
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
                        self._publish_plot_block(x, y, metrics={"mode": "PDS1"})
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
                        # so input/filter blocks and spectral history remain aligned.
                        self.spectral_analyzer.reset()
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
                            self._publish_plot_block(x, y, metrics={
                                "mode": "GRAVES",
                                "sequence": stats.get("last_sequence"),
                            })
                        continue
                elif available_in >= BLOCK_SAMPLES:
                    in_samples = self.input_ring.read(BLOCK_SAMPLES)
                    if in_samples.size == BLOCK_SAMPLES:
                        x = to_normalized(in_samples)
                        stats = self.receiver.statistics()
                        self._publish_plot_block(x, None, metrics={
                            "mode": "ORIGINAL",
                            "sequence": stats.get("last_sequence"),
                        })
                    continue

            self.stop_event.wait(0.002)

    def run(self):
        try:
            self.start()
            self.plot.show(interval_ms=max(1, round(1000 / GUI_UPDATE_HZ)))
        finally:
            self.stop()

    def stop(self):
        """Secuencia de cierre ordenada:

        1. Registrar instante de solicitud de cierre.
        2. Solicitar finalización controlada al firmware / receptor serial.
        3. Mantener activos serial y UDP para recibir confirmación final.
        4. Esperar confirmación o timeout.
        5. Detener receptor serial (con drenaje).
        6. Detener receptor UDP.
        7. Señalar fin del consumidor y esperar.
        8. Generar reporte final.
        9. Cerrar visualización y recursos restantes.
        """
        if self.stop_event.is_set() and self._final_report_printed:
            return

        self._stop_requested_at = time.monotonic()
        logger.info("Inicio de secuencia de cierre ordenado")

        # 2-4. Solicitar cierre controlado y esperar telemetría/ACK final.
        try:
            if self.protocol == "pds2":
                self.serial_session.request_controlled_stop()
                # Esperar ACK serial y/o snapshot final UDP en paralelo.
                ack_timeout = SESSION_FINAL_ACK_TIMEOUT_S
                if ack_timeout > 0:
                    # Lanzar espera UDP en hilo para no bloquear demasiado.
                    udp_final = threading.Event()

                    def _wait_udp():
                        if self.udp_receiver.wait_for_final_snapshot(timeout=ack_timeout):
                            udp_final.set()

                    t = threading.Thread(target=_wait_udp, name="WaitUDPFinal", daemon=True)
                    t.start()
                    serial_ack = self.serial_session.wait_final_ack(timeout=ack_timeout)
                    t.join(timeout=0.2)
                    ack_stats = self.receiver.statistics()
                    udp_final_received = udp_final.is_set()
                    if serial_ack:
                        self._close_result = "normal"
                        logger.info("Cierre PDS2 confirmado por END_STREAM y FINAL_ACK")
                    elif ack_stats.get("final_ack_received"):
                        drain_status = (ack_stats.get("final_ack") or {}).get("drain_status")
                        self._close_result = (
                            "drain_failed"
                            if drain_status in (1, 2)
                            else "integrity_failed"
                        )
                        logger.error(
                            "FINAL_ACK recibido con estado de drenaje o secuencia inconsistentes"
                        )
                    elif udp_final_received:
                        self._close_result = "unverified"
                        logger.warning(
                            "Snapshot UDP recibido, pero no se confirmó el cierre serial"
                        )
                    else:
                        self._close_result = "timeout"
                        logger.warning(
                            "Timeout de confirmación final (%.1f s); se procede al cierre",
                            ack_timeout,
                        )
                else:
                    self._close_result = "unverified"
                    logger.warning(
                        "Espera de FINAL_ACK deshabilitada; cierre serial no verificado"
                    )
        except Exception:
            logger.exception("Error durante la fase de espera de confirmación final")
            self._close_result = "forced"

        # 5. Detener receptor serial (drenaje si no fue forzado).
        try:
            forced = self._close_result == "forced"
            self.serial_session.stop(forced=forced)
        except Exception:
            logger.exception("Error deteniendo el receptor serial.")
            self._close_result = "forced"

        # 6. Detener receptor UDP (ya se esperó el final si correspondía).
        try:
            self.udp_receiver.stop(wait_final=False)
        except Exception:
            logger.exception("Error deteniendo el receptor UDP de diagnóstico.")

        # 7. Permitir que el consumidor procese los bloques completos recibidos
        # durante el drenaje antes de indicarle que termine.
        self.stop_event.set()
        if self.consumer_thread and self.consumer_thread.is_alive():
            self.consumer_thread.join(timeout=2.0)

        # Información de buffers pendientes (para el reporte).
        pending_input = 0
        pending_filtered = 0
        try:
            pending_input = self.input_ring.available()
            if self.filtered_ring is not None:
                pending_filtered = self.filtered_ring.available()
        except Exception:
            pass

        # 8. Generar reporte final único.
        if not self._final_report_printed:
            try:
                session_info = {
                    "close_result": self._close_result or getattr(
                        self.serial_session, "close_result", None
                    ),
                    "stop_requested_at": self._stop_requested_at,
                    "pending_input_samples": pending_input,
                    "pending_filtered_samples": pending_filtered,
                }
                if self.protocol == "pds1":
                    serial_stats = self.receiver.statistics()
                    serial_window = self.receiver.window_snapshot()
                    udp_stats = self.udp_receiver.statistics()
                    udp_window = self.udp_receiver.window_snapshot()
                    report = build_final_report(
                        serial_stats, serial_window, udp_stats, udp_window
                    )
                    report["session"] = session_info
                    print(format_final_report(report, color=supports_color()), flush=True)
                else:
                    serial_stats = self.receiver.statistics()
                    udp_stats = self.udp_receiver.statistics()
                    udp_window = self.udp_receiver.window_snapshot()
                    # Inyectar información de cierre en las estadísticas para el reporte.
                    serial_stats = dict(serial_stats)
                    serial_stats["session_close_result"] = session_info.get("close_result")
                    serial_stats["pending_input_samples"] = pending_input
                    serial_stats["pending_filtered_samples"] = pending_filtered
                    print(
                        format_pds2_final_report(
                            serial_stats,
                            udp_stats,
                            udp_window,
                            color=supports_color(),
                        ),
                        flush=True,
                    )
                    if self.filter_comparison is not None:
                        comparison = self.filter_comparison.summary(
                            stream_complete=(
                                serial_stats.get("final_ack_success") is True
                                and serial_stats.get("end_stream_consistent") is True
                            )
                        )
                        print(format_filter_comparison(comparison), flush=True)
            except Exception:
                logger.exception("Error generando el reporte final de sesión")
            self._final_report_printed = True

        if self.udp_telemetry_enabled:
            self._send_udp_console_snapshot()
            self._stop_udp_console()

        # 9. Cerrar visualización.
        try:
            self.plot.close()
        except Exception:
            logger.exception("Error cerrando la visualización")
        logger.info(
            "Aplicación detenida (resultado de cierre=%s).",
            self._close_result or "unknown",
        )


class Application:
    """Coordina configuración, ciclo de vida y ejecución de la sesión."""

    def __init__(
        self,
        config: AppConfig,
        app_factory: Callable[..., PDSRealtimeApp] = PDSRealtimeApp,
    ) -> None:
        self.config = config
        self.app_factory = app_factory
        self._app: PDSRealtimeApp | None = None

    def create_app(self) -> PDSRealtimeApp:
        """Inicializa una única sesión usando la configuración validada."""
        if self._app is None:
            self._app = self.app_factory(
                port=self.config.port,
                baudrate=self.config.baudrate,
                protocol=self.config.protocol,
                mode=self.config.mode,
                udp_telemetry=self.config.udp_telemetry,
                compare_filter=self.config.compare_filter,
            )
        return self._app

    def run(self) -> None:
        """Ejecuta la sesión y conserva explícitos los errores de ejecución."""
        logger.info(
            "Iniciando PDS-TR: protocolo=%s, puerto=%s, baud=%d, modo=%s",
            self.config.protocol.upper(),
            self.config.port,
            self.config.baudrate,
            self.config.mode,
        )
        try:
            self.create_app().run()
        except KeyboardInterrupt:
            logger.info("Interrupción solicitada por el usuario.")
        except Exception:
            logger.exception("La aplicación PDS-TR terminó con un error.")
            raise
