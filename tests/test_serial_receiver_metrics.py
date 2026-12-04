"""Pruebas de las métricas de SerialReceiver (secuencia, rechazadas, ventana, tasa).

No abren puertos reales: se invoca _process_frame() directamente y, para el
ensamblado por trozos, se inyecta un puerto serial falso con reloj controlado.
"""
from __future__ import annotations

import pytest

from config.settings import (
    PACKET_MAGIC, BLOCK_SAMPLES, SAMPLE_SIZE_BYTES, SAMPLE_RATE, FORMAT_ID_S24LE,
)
from network import serial_receiver as sr
from network.serial_receiver import SerialReceiver
from protocol.packet import HEADER_STRUCT


class FakeRing:
    def __init__(self):
        self.writes = []

    def write(self, samples):
        self.writes.append(samples)

    def statistics(self):
        return {"available": len(self.writes)}


class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def clock(monkeypatch):
    c = FakeClock()
    monkeypatch.setattr(sr.time, "perf_counter", c)
    return c


@pytest.fixture
def rx():
    return SerialReceiver(FakeRing(), port="COM_TEST")


def make_frame(seq, fs=SAMPLE_RATE, n=BLOCK_SAMPLES, fmt=FORMAT_ID_S24LE):
    header = HEADER_STRUCT.pack(PACKET_MAGIC, seq, fs, n, fmt)
    payload = bytes(n * SAMPLE_SIZE_BYTES)
    return header, payload


def feed(rx, seq, **kw):
    h, p = make_frame(seq, **kw)
    rx._process_frame(h, p)


# ----------------------------------------------------------------- secuencia
def test_gap_counts_lost_and_accounting_identity(rx):
    for seq in (0, 1, 4):
        feed(rx, seq)
    s = rx.statistics()
    assert s["received_packets"] == 3
    assert s["lost_packets"] == 2
    assert s["expected_packets"] == 5
    assert s["received_packets"] + s["lost_packets"] + s["rejected_packets"] == s["expected_packets"]
    assert s["first_sequence"] == 0 and s["last_sequence"] == 4
    assert rx.last_sequence == 4


def test_rejected_frame_does_not_inflate_lost(rx):
    feed(rx, 0)
    feed(rx, 1, fs=8000)          # Fs incorrecta: llega, pero se rechaza
    feed(rx, 2)
    s = rx.statistics()
    assert s["lost_packets"] == 0
    assert s["rejected_packets"] == 1
    assert s["sample_rate_mismatches"] == 1
    assert s["received_packets"] == 2
    assert len(rx.ring_buffer.writes) == 2
    assert s["expected_packets"] == 3


def test_rejected_wrong_num_samples_and_format(rx):
    feed(rx, 0)
    feed(rx, 1, n=128)
    feed(rx, 2, fmt=0x0010)
    s = rx.statistics()
    assert s["rejected_packets"] == 2
    assert s["invalid_packets"] == 1
    assert s["format_mismatches"] == 1
    assert s["lost_packets"] == 0
    assert s["received_packets"] == 1


def test_duplicate_is_out_of_order_not_written_not_rejected(rx):
    feed(rx, 0)
    feed(rx, 1)
    feed(rx, 1)
    s = rx.statistics()
    assert s["out_of_order_packets"] == 1
    assert s["rejected_packets"] == 0
    assert len(rx.ring_buffer.writes) == 2
    assert s["expected_packets"] == 2


def test_sender_restart_is_detected_and_stream_resumes(rx):
    for seq in (100, 101, 102):
        feed(rx, seq)
    for seq in (0, 1, 2, 3):      # el ESP32 reinició: la secuencia vuelve a 0
        feed(rx, seq)
    s = rx.statistics()
    assert s["stream_restarts"] == 1
    assert s["out_of_order_packets"] == 2        # 0 y 1 descartadas
    assert s["received_packets"] == 5            # 100,101,102 + 2,3
    assert s["lost_packets"] == 0
    assert s["last_sequence"] == 3
    assert s["received_packets"] + s["lost_packets"] + s["rejected_packets"] == s["expected_packets"]


def test_repeated_same_sequence_never_triggers_restart(rx):
    for seq in (10, 11):
        feed(rx, seq)
    for _ in range(5):
        feed(rx, 10)              # duplicados idénticos, no correlativos
    s = rx.statistics()
    assert s["stream_restarts"] == 0
    assert s["out_of_order_packets"] == 5


def test_update_sequence_legacy_api(rx):
    rx._update_sequence(5)
    rx._update_sequence(8)
    assert rx.lost_packets == 2


def test_uint32_wraparound_has_no_loss(rx):
    for seq in (0xFFFFFFFE, 0xFFFFFFFF, 0, 1):
        feed(rx, seq)
    s = rx.statistics()
    assert s["lost_packets"] == 0
    assert s["received_packets"] == 4


# ------------------------------------------------------------ intervalo / tasa
def test_interval_only_between_contiguous_frames(rx, clock):
    for seq, t in ((0, 1000.000), (1, 1000.010), (3, 1000.040)):   # 3 sigue a un hueco
        clock.t = t
        feed(rx, seq)
    snap = rx.window_snapshot()
    assert snap["interval_mean_ms"] == pytest.approx(10.0)
    assert snap["interval_max_ms"] == pytest.approx(10.0)
    assert rx.statistics()["frame_interval_ms"]["count"] == 1


def test_effective_rate_and_fs(rx, clock):
    for i in range(101):
        clock.t = 1000.0 + i * 0.010
        feed(rx, i)
    s = rx.statistics()
    assert s["frame_rate_hz"] == pytest.approx(100.0, rel=1e-6)
    assert s["effective_fs_hz"] == pytest.approx(16000.0, rel=1e-6)


def test_effective_rate_counts_lost_frames_as_produced(rx, clock):
    for seq, t in ((0, 0.00), (1, 0.01), (5, 0.05)):
        clock.t = 1000.0 + t
        feed(rx, seq)
    assert rx.statistics()["frame_rate_hz"] == pytest.approx(100.0, rel=1e-6)


# -------------------------------------------------------------------- ventana
def test_window_snapshot_deltas_and_reset(rx, clock):
    clock.t = 1000.0
    rx._window_started = 1000.0
    for seq in (0, 1, 2, 5):      # hueco de 2
        feed(rx, seq)
    clock.t = 1004.0
    snap = rx.window_snapshot()
    assert snap["window_s"] == pytest.approx(4.0)
    assert snap["frames_ok"] == 4
    assert snap["frames_lost"] == 2
    assert snap["frames_rejected"] == 0
    assert snap["samples"] == 4 * BLOCK_SAMPLES
    assert snap["lost_total"] == 2

    feed(rx, 6)
    snap2 = rx.window_snapshot()
    assert snap2["frames_ok"] == 1 and snap2["frames_lost"] == 0
    assert snap2["lost_total"] == 2                  # el total se conserva
    assert snap2["last_sequence"] == 6


def test_window_empty_returns_none_means(rx):
    snap = rx.window_snapshot()
    assert snap["frames_ok"] == 0
    assert snap["recv_mean_ms"] is None and snap["interval_mean_ms"] is None


# ------------------------------------------------------- recepción por trama
class FakeSerial:
    """Entrega (dt, bytes) y avanza el reloj; al agotarse detiene el receptor."""

    def __init__(self, rx, clock, script):
        self.rx, self.clock, self.script = rx, clock, list(script)
        self.in_waiting = 0
        self.closed = False

    def read(self, n):
        if not self.script:
            self.rx.running = False
            return b""
        dt, data = self.script.pop(0)
        self.clock.t += dt
        return data

    def close(self):
        self.closed = True


def run_loop(rx, clock, script):
    fake = FakeSerial(rx, clock, script)
    rx.serial_port = fake
    rx.running = True
    rx._receive_loop()
    return fake


def test_assembly_time_when_frame_arrives_in_two_chunks(rx, clock):
    h, p = make_frame(0)
    data = h + p
    run_loop(rx, clock, [(0.000, data[:100]), (0.006, data[100:])])
    snap = rx.window_snapshot()
    assert snap["frames_ok"] == 1
    assert snap["recv_mean_ms"] == pytest.approx(6.0, abs=1e-6)
    assert snap["recv_max_ms"] == pytest.approx(6.0, abs=1e-6)


def test_assembly_time_zero_when_frame_in_single_chunk(rx, clock):
    h, p = make_frame(0)
    run_loop(rx, clock, [(0.001, h + p)])
    assert rx.window_snapshot()["recv_max_ms"] == pytest.approx(0.0, abs=1e-9)


def test_two_frames_in_one_chunk_and_resync_garbage(rx, clock):
    h0, p0 = make_frame(0)
    h1, p1 = make_frame(1)
    garbage = b"\x01\x02\x03"
    run_loop(rx, clock, [(0.0, garbage + h0 + p0 + h1 + p1)])
    s = rx.statistics()
    assert s["received_packets"] == 2
    assert s["resync_bytes"] == len(garbage)
    assert s["lost_packets"] == 0
    # Dos tramas del mismo trozo: intervalo ≈ 0 (efecto del buffer del host).
    assert s["frame_interval_ms"]["max_ms"] == pytest.approx(0.0, abs=1e-9)


def test_loop_closes_port_on_exit(rx, clock):
    fake = run_loop(rx, clock, [])
    assert fake.closed is True and rx.serial_port is None
