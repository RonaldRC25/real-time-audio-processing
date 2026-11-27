"""Pruebas de las métricas de diagnóstico de UDPLogReceiver.

Se inyectan datagramas con _handle_datagram() (sin sockets) y un reloj explícito;
una prueba de integración usa un socket UDP real en el loopback.
"""
from __future__ import annotations

import json
import socket
import time

import pytest

from network.udp_log_receiver import UDPLogReceiver

ADDR = ("192.168.1.5", 55891)
PERIOD_BLOCKS = 400  # 4000 ms / 10 ms por bloque


def diag(blocks, **extra):
    msg = {
        "type": "pds_tr_diag", "uptime_ms": blocks * 10, "mode": "MIC", "filter": "GRAVES",
        "fs_hz": 16000, "block_samples": 160, "block_period_ms": 10.0,
        "blocks_processed": blocks, "process_avg_us": 276.954, "process_max_us": 717,
        "input_peak_dbfs": -15.07, "limiter_activations_total": 0,
        "i2s_read_errors_total": 0, "i2s_write_errors_total": 0,
        "dropped_frames_total": 0, "serial_errors_total": 0,
        "pds2_frames_enqueued_total": blocks, "pds2_frames_written_total": blocks,
        "wifi_rssi_dbm": -53,
    }
    msg.update(extra)
    return json.dumps(msg).encode("utf-8")


def make_rx(**kw):
    kw.setdefault("color", False)
    kw.setdefault("console_reports", False)
    kw.setdefault("diag_period_blocks", PERIOD_BLOCKS)
    kw.setdefault("diag_period_s", 4.0)
    return UDPLogReceiver(host="127.0.0.1", port=0, **kw)


def feed(rx, blocks, now, **extra):
    rx._handle_datagram(diag(blocks, **extra), ADDR, now=now)


# --------------------------------------------------------- esperados / perdidos
def test_no_loss_all_messages_expected():
    rx = make_rx()
    for i, b in enumerate((797, 1197, 1597)):
        feed(rx, b, now=100.0 + 4 * i)
    s = rx.statistics()
    assert s["diag_messages_received"] == 3
    assert s["diag_messages_expected"] == 3
    assert s["diag_messages_lost_estimated"] == 0
    assert s["diag_receive_ratio"] == 1.0
    assert s["valid_json_messages"] == 3


def test_missing_message_is_estimated_from_blocks_gap():
    rx = make_rx()
    for b, t in ((797, 100.0), (1197, 104.0), (1997, 112.0)):   # falta el de 1597
        feed(rx, b, now=t)
    s = rx.statistics()
    assert s["diag_messages_received"] == 3
    assert s["diag_messages_expected"] == 4
    assert s["diag_messages_lost_estimated"] == 1
    assert s["diag_receive_ratio"] == pytest.approx(0.75)


def test_reproduces_real_session_ratio():
    """93 recibidos con Δblocks total = 41600 => ≈105 esperados, ≈12 perdidos."""
    rx = make_rx()
    blocks, now, kept = 797, 100.0, 0
    # 104 periodos reales; solo llegan 93 mensajes (12 perdidos intercalados).
    lost_idx = {5, 9, 14, 20, 33, 41, 47, 58, 66, 73, 85, 97}
    feed(rx, blocks, now)
    for i in range(1, 105):
        blocks += PERIOD_BLOCKS
        now += 4.0
        if i in lost_idx:
            continue
        feed(rx, blocks, now)
    s = rx.statistics()
    assert s["diag_messages_received"] == 93
    assert s["diag_messages_expected"] == 105
    assert s["diag_messages_lost_estimated"] == 12
    assert s["diag_receive_ratio"] == pytest.approx(93 / 105)


def test_counter_reset_is_not_counted_as_loss():
    rx = make_rx()
    for b, t in ((797, 100.0), (1197, 104.0), (120, 108.0)):    # reinicio del ESP32
        feed(rx, b, now=t)
    s = rx.statistics()
    assert s["diag_counter_resets"] == 1
    assert s["diag_messages_lost_estimated"] == 0
    assert s["diag_messages_expected"] == 3


def test_non_diag_and_invalid_messages_are_ignored_by_diag_counters():
    rx = make_rx()
    rx._handle_datagram(b'{"type":"otro","x":1}', ADDR, now=1.0)
    rx._handle_datagram(b"texto plano", ADDR, now=2.0)
    rx._handle_datagram(b"\xff\xfe", ADDR, now=3.0)
    s = rx.statistics()
    assert s["packets_received"] == 3
    assert s["valid_json_messages"] == 1
    assert s["decode_errors"] == 2  # malformed JSON and non-UTF-8 are both decode errors
    assert s["diag_messages_received"] == 0 and s["diag_messages_expected"] == 0
    assert s["diag_receive_ratio"] is None


def test_existing_semantics_are_preserved():
    rx = make_rx()
    feed(rx, 797, now=1.0)
    feed(rx, 1197, now=5.0)
    s = rx.statistics()
    assert s["counter_deltas"]["blocks_processed"] == 400
    assert s["measurement_min"]["wifi_rssi_dbm"] == -53
    assert s["last_values"]["process_avg_us"] == 276.954


# -------------------------------------------------------------- consistencia
def test_sequence_consistency_within_tolerance():
    seqs = iter([795, 1190, 1595])         # secuencia serial al llegar cada JSON
    rx = make_rx(sequence_provider=lambda: next(seqs), consistency_tolerance_frames=50)
    for b, t in ((797, 100.0), (1197, 104.0), (1597, 108.0)):
        feed(rx, b, now=t)
    c = rx.statistics()["sequence_consistency"]
    assert c["checked"] == 3
    assert c["violations"] == 0
    assert c["last_diff"] == 1597 - (1595 + 1)
    assert c["max_abs_diff"] == 1197 - (1190 + 1)  # 6


def test_sequence_consistency_violation_is_counted():
    rx = make_rx(sequence_provider=lambda: 100, consistency_tolerance_frames=50)
    feed(rx, 797, now=100.0)               # diff = 696 > 50
    c = rx.statistics()["sequence_consistency"]
    assert c["violations"] == 1 and c["max_abs_diff"] == 696
    assert rx.window_snapshot(now=101.0)["sequence_violations"] == 1


def test_provider_none_or_error_does_not_break_reception():
    calls = {"n": 0}

    def provider():
        calls["n"] += 1
        if calls["n"] == 1:
            return None                     # serial aún sin tramas
        raise RuntimeError("fallo")

    rx = make_rx(sequence_provider=provider)
    feed(rx, 797, now=1.0)
    feed(rx, 1197, now=5.0)
    s = rx.statistics()
    assert s["diag_messages_received"] == 2
    assert s["sequence_consistency"]["checked"] == 0


# ------------------------------------------------------------------- ventana
def test_window_snapshot_counts_and_resets():
    rx = make_rx()
    feed(rx, 797, now=100.0)
    feed(rx, 1597, now=108.0)               # falta uno
    w = rx.window_snapshot(now=109.0)
    assert (w["messages_received"], w["messages_expected"], w["messages_lost_estimated"]) == (2, 3, 1)
    assert w["rssi_dbm"] == -53
    assert w["stale"] is False
    assert w["last_values"]["process_max_us"] == 717

    w2 = rx.window_snapshot(now=110.0)
    assert (w2["messages_received"], w2["messages_expected"]) == (0, 0)
    assert w2["total_received"] == 2 and w2["total_expected"] == 3   # totales intactos


def test_stale_flag_after_silence():
    rx = make_rx()                          # stale tras 1,5 × 4 s = 6 s
    feed(rx, 797, now=100.0)
    assert rx.window_snapshot(now=105.9)["stale"] is False
    assert rx.window_snapshot(now=106.5)["stale"] is True
    feed(rx, 1197, now=107.0)
    assert rx.window_snapshot(now=108.0)["stale"] is False


def test_stale_when_never_received_since_start():
    rx = make_rx()
    rx._started_at = 50.0
    assert rx.window_snapshot(now=55.0)["stale"] is False
    assert rx.window_snapshot(now=57.0)["stale"] is True


# ------------------------------------------------------------ console_reports
def test_console_reports_flag(capsys):
    quiet = make_rx(report_interval_s=0.001)
    quiet._started_at = 0.0
    quiet._last_report_at = 0.0
    feed(quiet, 797, now=1.0)
    assert capsys.readouterr().out == ""

    loud = make_rx(report_interval_s=0.001, console_reports=True)
    loud._started_at = 0.0
    loud._last_report_at = 0.0
    feed(loud, 797, now=1.0)
    assert "REPORTE PERIÓDICO" in capsys.readouterr().out


def test_stop_is_silent_when_console_reports_false(capsys):
    rx = make_rx()
    rx.start()
    rx.stop()
    assert capsys.readouterr().out == ""


# ------------------------------------------------------------ integración UDP
def test_real_udp_socket_roundtrip():
    rx = make_rx(socket_timeout=0.05)
    rx.start()
    try:
        port = rx._socket.getsockname()[1]
        tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            for b in (797, 1197):
                tx.sendto(diag(b), ("127.0.0.1", port))
        finally:
            tx.close()
        deadline = time.time() + 2.0
        while time.time() < deadline and rx.statistics()["diag_messages_received"] < 2:
            time.sleep(0.01)
        s = rx.statistics()
        assert s["diag_messages_received"] == 2
        assert s["diag_messages_expected"] == 2
        assert s["socket_errors"] == 0
    finally:
        rx.stop()


def test_pds2_cumulative_counters_track_interval_deltas():
    rx = make_rx()
    feed(rx, 400, now=100.0,
         i2s_read_errors_total=1, i2s_write_errors_total=2,
         dropped_frames_total=3, serial_errors_total=4,
         pds2_frames_enqueued_total=400, pds2_frames_written_total=397)
    # First sample establishes a baseline; the absolute ESP32 totals remain visible.
    first = rx.window_snapshot(now=101.0)
    assert first["counter_window_deltas"]["dropped_frames_total"] == 0
    assert first["last_values"]["dropped_frames_total"] == 3

    feed(rx, 800, now=104.0,
         i2s_read_errors_total=2, i2s_write_errors_total=3,
         dropped_frames_total=5, serial_errors_total=5,
         pds2_frames_enqueued_total=800, pds2_frames_written_total=795)
    second = rx.window_snapshot(now=105.0)
    assert second["counter_window_deltas"]["i2s_read_errors_total"] == 1
    assert second["counter_window_deltas"]["i2s_write_errors_total"] == 1
    assert second["counter_window_deltas"]["dropped_frames_total"] == 2
    assert second["counter_window_deltas"]["serial_errors_total"] == 1
    assert second["counter_window_deltas"]["pds2_frames_enqueued_total"] == 400
    assert second["counter_window_deltas"]["pds2_frames_written_total"] == 398
    assert rx.statistics()["counter_deltas"]["dropped_frames_total"] == 2
