from copy import deepcopy

from config.settings import DIAG_REPORT_MS
from network.udp_log_receiver import UDPLogReceiver
from utils.session_report import (
    build_final_report,
    format_final_report,
    format_period_line,
)


def report_inputs():
    serial_stats = {
        "received_packets": 100,
        "lost_packets": 0,
        "rejected_packets": 0,
        "expected_packets": 100,
        "frame_rate_hz": 100.0,
        "serial_errors": 0,
        "invalid_headers": 0,
        "invalid_packets": 0,
        "elapsed_s": 8.0,
    }
    serial_window = {
        "window_s": 4.0,
        "frames_ok": 400,
        "frames_lost": 0,
        "frames_rejected": 0,
        "lost_total": 0,
        "rejected_total": 0,
        "samples": 64000,
        "recv_mean_ms": 5.6,
        "recv_max_ms": 16.4,
        "interval_mean_ms": 10.0,
        "stream_restarts": 0,
    }
    udp_stats = {
        "diag_messages_received": 10,
        "diag_messages_expected": 10,
        "diag_receive_ratio": 1.0,
        "last_values": {"process_avg_us": 276.9, "process_max_us": 717},
        "sequence_consistency": {
            "violations": 0,
            "max_abs_diff": 0,
            "tolerance_frames": 50,
        },
        "socket_errors": 0,
        "decode_errors": 0,
        "oversize_messages": 0,
    }
    udp_window = {
        "messages_received": 1,
        "messages_expected": 1,
        "sequence_violations": 0,
        "seconds_since_last_diag": 1.0,
        "rssi_dbm": -53,
        "stale": False,
    }
    return serial_stats, serial_window, udp_stats, udp_window


def test_final_report_evaluates_healthy_session_as_ok():
    report = build_final_report(*report_inputs())

    assert report["status"] == "OK"
    assert all(check["status"] in {"OK", "N/A"} for check in report["checks"])
    text = format_final_report(report)
    assert "PDS-TR | RESUMEN DE RENDIMIENTO" in text
    assert "1. Configuración del flujo" in text
    assert "5. Estado del diagnóstico UDP" in text
    assert "Evaluación                      : OK" in text


def test_final_report_formats_udp_loss_ratio_as_warning():
    inputs = report_inputs()
    inputs[0]["elapsed_s"] = 427.0
    inputs[0]["received_packets"] = 42397
    inputs[0]["expected_packets"] = 42397
    inputs[0]["total_samples"] = 6783520
    inputs[0]["frame_recv_ms"] = {
        "mean_ms": 5.62,
        "max_ms": 16.4,
    }
    inputs[0]["frame_interval_ms"] = {"mean_ms": 10.0}
    inputs[2]["diag_messages_received"] = 93
    inputs[2]["diag_messages_expected"] = 105
    inputs[2]["diag_messages_lost_estimated"] = 12
    inputs[2]["diag_receive_ratio"] = 93 / 105
    inputs[3]["total_expected"] = 105
    inputs[3]["seconds_since_last_diag"] = 1.0
    inputs[3]["rssi_dbm"] = -53

    report = build_final_report(*inputs)
    text = format_final_report(report)

    assert report["status"] == "WARN"
    assert "Diagnósticos recibidos        : 93/105" in text
    assert "Mensajes esperados            : ≈105 (≈12 perdidos)" in text
    assert "Consistencia ESP32 ↔ PC         : OK" in text
    assert "Evaluación                      : WARN (telemetría UDP 88.6 %)" in text


def test_final_report_highlights_headings_status_and_numeric_values():
    report = build_final_report(*report_inputs())

    text = format_final_report(report, color=True)

    assert "\033[1;96mPDS-TR | RESUMEN DE RENDIMIENTO\033[0m" in text
    assert "\033[1;96m16\033[0m kHz" in text
    assert "\033[1;32mOK\033[0m" in text


def test_final_report_fails_when_session_has_no_valid_serial_frames():
    inputs = report_inputs()
    inputs[0]["received_packets"] = 0
    inputs[0]["expected_packets"] = 0
    inputs[0]["frame_rate_hz"] = None

    report = build_final_report(*inputs)

    assert report["status"] == "FAIL"
    assert next(c for c in report["checks"] if c["name"] == "serial_frames")["status"] == "FAIL"


def test_final_report_warns_on_udp_loss_load_and_sequence_violations():
    inputs = report_inputs()
    inputs[2]["diag_messages_received"] = 9
    inputs[2]["diag_receive_ratio"] = 0.9
    inputs[2]["last_values"]["process_avg_us"] = 6000.0
    inputs[2]["sequence_consistency"]["violations"] = 1

    report = build_final_report(*inputs)
    statuses = {check["name"]: check["status"] for check in report["checks"]}

    assert report["status"] == "WARN"
    assert statuses["udp_receive_ratio"] == "WARN"
    assert statuses["esp32_compute_load"] == "WARN"
    assert statuses["esp32_pc_sequence_consistency"] == "WARN"


def test_period_report_uses_window_deltas_and_does_not_mutate_inputs():
    inputs = report_inputs()
    inputs[1].update(
        window_s=4.0,
        frames_ok=398,
        frames_lost=2,
        frames_rejected=1,
        lost_total=2,
        rejected_total=1,
        samples=63680,
    )
    inputs[3].update(messages_received=0, messages_expected=1, stale=True)
    original = deepcopy(inputs)

    line = format_period_line(*inputs)

    assert line == (
        "PDS-TR | t=00:00:08 | ESP32 prom/máx=276.9/717 µs carga=2.77 % | "
        "PC recep=5.6/16.4 ms interv=10.00 ms | "
        "tramas +398 ok, +2 perd (Σ2), +1 inv (Σ1) | "
        "+63680 muestras | UDP 0/1 (último hace 1 s) | "
        "consist=WARN | WARN: 2 tramas perdidas"
    )
    assert inputs == original


def test_period_report_warns_but_does_not_fail_when_no_frames_arrive():
    inputs = report_inputs()
    inputs[1].update(
        window_s=4.0,
        frames_ok=0,
        frames_lost=0,
        samples=0,
        recv_mean_ms=None,
        recv_max_ms=None,
        interval_mean_ms=None,
    )
    inputs[3].update(messages_received=0, messages_expected=1, stale=True)

    line = format_period_line(*inputs)

    assert "tramas +0 ok, +0 perd (Σ0), +0 inv (Σ0)" in line
    assert "PC recep=N/D/N/D ms interv=N/D ms" in line
    assert line.endswith("consist=OK | WARN: telemetría UDP incompleta")


def test_udp_window_estimates_expected_reports_during_silence():
    receiver = UDPLogReceiver(
        host="127.0.0.1",
        port=0,
        color=False,
        console_reports=False,
        diag_period_s=DIAG_REPORT_MS / 1000,
    )
    receiver._started_at = 100.0
    receiver._diag_window_started_at = 100.0

    snapshot = receiver.window_snapshot(now=104.0)

    assert snapshot["window_s"] == 4.0
    assert snapshot["messages_received"] == 0
    assert snapshot["messages_expected"] == 1
    assert snapshot["seconds_since_last_diag"] == 4.0
    assert snapshot["stale"] is False


def test_udp_window_reports_missing_message_as_expected_and_stale():
    receiver = UDPLogReceiver(
        host="127.0.0.1",
        port=0,
        color=False,
        console_reports=False,
        diag_period_s=DIAG_REPORT_MS / 1000,
    )
    receiver._started_at = 100.0
    receiver._diag_window_started_at = 100.0

    snapshot = receiver.window_snapshot(now=108.0)

    assert snapshot["messages_expected"] == 2
    assert snapshot["seconds_since_last_diag"] == 8.0
    assert snapshot["stale"] is True
