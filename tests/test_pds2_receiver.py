import unittest
import threading
import struct
import zlib
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np
from network.pds2_serial_receiver import PDS2SerialReceiver
from protocol.pds2 import (
    AudioFrame,
    MODE_ORIGINAL,
    MODE_GRAVES,
    CHANNEL_INPUT,
    CHANNEL_FILTERED,
    PDS2_HEADER,
    FORMAT_PCM_S24LE,
    SAMPLE_RATE,
    BLOCK_SAMPLES,
    HEADER_BYTES,
)
from protocol.control import PDC2Type, encode_pdc2_frame
from network.serial_session import SerialSession, SessionState


class FakeRing:
    def __init__(self, capacity=4096):
        self.capacity = capacity
        self.data = []
        self.total_written = 0
        self.total_read = 0
        self.total_overwritten = 0
    def write(self, samples):
        values = np.asarray(samples, dtype=np.int32).ravel().tolist()
        self.data.extend(values)
        self.total_written += len(values)
        if len(self.data) > self.capacity:
            drop = len(self.data) - self.capacity
            self.data = self.data[drop:]
            self.total_overwritten += drop
        return len(values)
    def clear(self):
        self.data.clear()
    def statistics(self):
        return {"capacity": self.capacity, "available": len(self.data),
                "total_written": self.total_written,
                "total_read": self.total_read,
                "total_overwritten": self.total_overwritten}


def frame(seq, mode=MODE_ORIGINAL):
    x = np.full(160, seq & 0x7FFFFF, dtype=np.int32)
    y = np.full(160, (seq + 100) & 0x7FFFFF, dtype=np.int32) if mode == MODE_GRAVES else None
    mask = CHANNEL_INPUT | (CHANNEL_FILTERED if y is not None else 0)
    return AudioFrame("PDS2", seq, 16000, 160, mode, mask, x, y, 480 if y is None else 960,
                     508 if y is None else 988)


def encoded_audio_frame(sequence):
    payload = bytes(BLOCK_SAMPLES * 3)
    header = PDS2_HEADER.pack(
        b"PDS2", 1, MODE_ORIGINAL, CHANNEL_INPUT, FORMAT_PCM_S24LE,
        sequence, SAMPLE_RATE, BLOCK_SAMPLES, HEADER_BYTES, len(payload), 0,
    )
    body = header + payload
    return body + struct.pack("<I", zlib.crc32(body) & 0xFFFFFFFF)


class TestPDS2ReceiverStats(unittest.TestCase):
    def setUp(self):
        self.input = FakeRing()
        self.filtered = FakeRing()
        self.rx = PDS2SerialReceiver(self.input, self.filtered, port="COM_TEST")

    def test_routes_real_channels_and_mode(self):
        self.rx._accept_frame(frame(1, MODE_ORIGINAL))
        self.assertEqual(len(self.input.data), 160)
        self.assertEqual(len(self.filtered.data), 0)
        self.rx._accept_frame(frame(2, MODE_GRAVES))
        self.assertEqual(len(self.input.data), 160)  # old-mode input cleared at boundary
        self.assertEqual(len(self.filtered.data), 160)
        self.assertEqual(self.rx.statistics()["current_mode"], "GRAVES")
        self.rx._accept_frame(frame(3, MODE_ORIGINAL))
        self.assertEqual(len(self.filtered.data), 0)  # stale filtered block cleared

    def test_end_stream_and_ack_require_consistent_drain(self):
        session_id = b"session1"
        self.rx._session_id = session_id
        end_payload = struct.pack("<IIII", 101, 2, 320, 20) + bytes(8)
        ack_payload = struct.pack("<II", 2, 320) + bytes((0, 1)) + bytes(10)
        self.rx._feed_mixed_stream(
            encoded_audio_frame(100)
            + encoded_audio_frame(101)
            + encode_pdc2_frame(PDC2Type.END_STREAM, session_id, end_payload)
            + encode_pdc2_frame(PDC2Type.FINAL_ACK, session_id, ack_payload)
        )

        stats = self.rx.statistics()
        self.assertTrue(stats["end_stream_consistent"])
        self.assertTrue(stats["final_ack_received"])
        self.assertTrue(stats["final_ack_success"])

    def test_final_ack_with_failed_drain_is_not_success(self):
        session_id = b"session1"
        self.rx._session_id = session_id
        self.rx._accept_frame(frame(100))
        end_payload = struct.pack("<IIII", 100, 1, 160, 10) + bytes(8)
        self.rx._feed_mixed_stream(
            encode_pdc2_frame(PDC2Type.END_STREAM, session_id, end_payload)
        )
        ack_payload = struct.pack("<II", 1, 160) + bytes((1, 1)) + bytes(10)
        self.rx._feed_mixed_stream(
            encode_pdc2_frame(PDC2Type.FINAL_ACK, session_id, ack_payload)
        )

        stats = self.rx.statistics()
        self.assertTrue(stats["final_ack_received"])
        self.assertEqual(stats["final_ack"]["drain_status"], 1)
        self.assertFalse(stats["final_ack_success"])

        session = SerialSession(self.rx, protocol="pds2")
        session._state = SessionState.WAIT_FINAL_ACK
        session._started = True
        self.assertFalse(session.wait_final_ack(timeout=0.1))
        self.assertEqual(session.close_result, "drain_failed")

    def test_end_stream_detects_missing_final_frame(self):
        session_id = b"session1"
        self.rx._session_id = session_id
        self.rx._accept_frame(frame(100))
        end_payload = struct.pack("<IIII", 101, 2, 320, 20) + bytes(8)
        self.rx._feed_mixed_stream(
            encode_pdc2_frame(PDC2Type.END_STREAM, session_id, end_payload)
        )

        stats = self.rx.statistics()
        self.assertFalse(stats["end_stream_consistent"])
        self.assertIn("last_sequence firmware=101 PC=100", stats["end_stream_errors"])
        self.assertIn("frames firmware=2 PC_received=1", stats["end_stream_errors"])

        ack_payload = struct.pack("<II", 2, 320) + bytes((0, 1)) + bytes(10)
        self.rx._feed_mixed_stream(
            encode_pdc2_frame(PDC2Type.FINAL_ACK, session_id, ack_payload)
        )
        self.assertFalse(self.rx.statistics()["final_ack_success"])

        session = SerialSession(self.rx, protocol="pds2")
        session._state = SessionState.WAIT_FINAL_ACK
        session._started = True
        self.assertFalse(session.wait_final_ack(timeout=0.1))
        self.assertEqual(session.close_result, "integrity_failed")

    def test_sequence_gap_duplicate_and_wrap(self):
        self.rx._accept_frame(frame(0xFFFFFFFE))
        self.rx._accept_frame(frame(0xFFFFFFFF))
        self.rx._accept_frame(frame(0))
        self.rx._accept_frame(frame(2))
        self.rx._accept_frame(frame(2))
        self.rx._accept_frame(frame(1))
        stats = self.rx.statistics()
        self.assertEqual(stats["lost_packets"], 1)
        self.assertEqual(stats["duplicate_packets"], 1)
        self.assertEqual(stats["out_of_order_packets"], 1)

    def test_start_stop_closes_port_and_allows_clean_restart(self):
        opened_ports = []

        class FakeSerial:
            def __init__(self, **kwargs):
                self.is_open = True
                self._read_cancelled = threading.Event()
                opened_ports.append(self)

            def reset_input_buffer(self):
                pass

            def read(self, size):
                self._read_cancelled.wait(1)
                return b""

            def cancel_read(self):
                self._read_cancelled.set()

            def close(self):
                self.is_open = False
                self._read_cancelled.set()

        fake_serial_module = SimpleNamespace(
            Serial=FakeSerial,
            EIGHTBITS=8,
            PARITY_NONE="N",
            STOPBITS_ONE=1,
        )
        with patch.dict("sys.modules", {"serial": fake_serial_module}):
            self.rx.start()
            self.rx.stop()
            self.assertFalse(self.rx.running)
            self.assertFalse(opened_ports[0].is_open)
            self.assertIsNone(self.rx.thread)
            self.assertIsNone(self.rx.serial_port)

            self.rx.start()
            self.rx.stop()
            self.assertEqual(len(opened_ports), 2)


if __name__ == "__main__":
    unittest.main()
