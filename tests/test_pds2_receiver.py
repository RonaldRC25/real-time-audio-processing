import unittest
import numpy as np
from network.pds2_serial_receiver import PDS2SerialReceiver
from protocol.pds2 import AudioFrame, MODE_ORIGINAL, MODE_GRAVES, CHANNEL_INPUT, CHANNEL_FILTERED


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
        self.assertEqual(len(self.input.data), 320)
        self.assertEqual(len(self.filtered.data), 160)
        self.assertEqual(self.rx.statistics()["current_mode"], "GRAVES")
        self.rx._accept_frame(frame(3, MODE_ORIGINAL))
        self.assertEqual(len(self.filtered.data), 0)  # stale filtered block cleared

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


if __name__ == "__main__":
    unittest.main()
