import struct
import unittest
import zlib

import numpy as np

from protocol.pds2 import (
    PDS2_HEADER, PDS1_HEADER, PDS1_MAGIC_VALUE, PDS1_FORMAT_S24LE,
    PDS2StreamParser, MODE_ORIGINAL, MODE_GRAVES, CHANNEL_INPUT,
    CHANNEL_FILTERED, FORMAT_PCM_S24LE, SAMPLE_RATE, BLOCK_SAMPLES,
    HEADER_BYTES, S24_BYTES, ORIGINAL_PAYLOAD_BYTES,
    GRAVES_PAYLOAD_BYTES, ORIGINAL_FRAME_BYTES, GRAVES_FRAME_BYTES,
    decode_s24le,
)
from protocol.control import (
    PDC2CRCError,
    PDC2StreamParser,
    PDC2Type,
    encode_pdc2_frame,
)


def encode_s24le(values):
    out = bytearray()
    for value in values:
        v = int(value) & 0xFFFFFF
        out.extend((v & 0xFF, (v >> 8) & 0xFF, (v >> 16) & 0xFF))
    return bytes(out)


def make_pds2(mode=MODE_ORIGINAL, sequence=0, input_values=None, filtered_values=None):
    if input_values is None:
        input_values = np.zeros(BLOCK_SAMPLES, dtype=np.int32)
    payload = encode_s24le(input_values)
    mask = CHANNEL_INPUT
    if mode == MODE_GRAVES:
        if filtered_values is None:
            filtered_values = np.zeros(BLOCK_SAMPLES, dtype=np.int32)
        payload += encode_s24le(filtered_values)
        mask |= CHANNEL_FILTERED
    header = PDS2_HEADER.pack(
        b"PDS2", 1, mode, mask, FORMAT_PCM_S24LE, sequence & 0xFFFFFFFF,
        SAMPLE_RATE, BLOCK_SAMPLES, HEADER_BYTES, len(payload), 0)
    body = header + payload
    return body + struct.pack("<I", zlib.crc32(body) & 0xFFFFFFFF)


def make_pds1(sequence=0, values=None):
    if values is None:
        values = np.zeros(BLOCK_SAMPLES, dtype=np.int32)
    payload = encode_s24le(values)
    header = PDS1_HEADER.pack(PDS1_MAGIC_VALUE, sequence, SAMPLE_RATE,
                             BLOCK_SAMPLES, PDS1_FORMAT_S24LE)
    return header + payload


class TestPDS2Parser(unittest.TestCase):
    def test_sizes_and_golden_crc(self):
        self.assertEqual(PDS2_HEADER.size, 24)
        self.assertEqual(ORIGINAL_PAYLOAD_BYTES, 480)
        self.assertEqual(GRAVES_PAYLOAD_BYTES, 960)
        self.assertEqual(len(make_pds2()), ORIGINAL_FRAME_BYTES)
        self.assertEqual(len(make_pds2(MODE_GRAVES)), GRAVES_FRAME_BYTES)
        self.assertEqual(zlib.crc32(b"123456789") & 0xFFFFFFFF, 0xCBF43926)
        # Agreed PDS2 golden vector: sequence 0x01020304, 160 zero samples.
        header = PDS2_HEADER.pack(b"PDS2", 1, MODE_ORIGINAL, CHANNEL_INPUT,
                                  FORMAT_PCM_S24LE, 0x01020304, SAMPLE_RATE,
                                  BLOCK_SAMPLES, HEADER_BYTES, 480, 0)
        body = header + bytes(480)
        self.assertEqual(zlib.crc32(body) & 0xFFFFFFFF, 0x5D0E3474)

    def test_s24_signed_boundaries(self):
        values = [-8388608, -1, 0, 1, 8388607]
        decoded = decode_s24le(encode_s24le(values))
        np.testing.assert_array_equal(decoded, np.array(values, dtype=np.int32))

    def test_original_has_input_only(self):
        values = np.arange(BLOCK_SAMPLES, dtype=np.int32) - 80
        parser = PDS2StreamParser()
        frames = parser.feed(make_pds2(MODE_ORIGINAL, 12, values))
        self.assertEqual(len(frames), 1)
        frame = frames[0]
        self.assertEqual(frame.mode, MODE_ORIGINAL)
        self.assertIsNone(frame.filtered_samples)
        np.testing.assert_array_equal(frame.input_samples, values)

    def test_graves_channel_major(self):
        x = np.arange(BLOCK_SAMPLES, dtype=np.int32) - 100
        y = 1000 - np.arange(BLOCK_SAMPLES, dtype=np.int32)
        parser = PDS2StreamParser()
        frame = parser.feed(make_pds2(MODE_GRAVES, 13, x, y))[0]
        self.assertEqual(frame.mode, MODE_GRAVES)
        np.testing.assert_array_equal(frame.input_samples, x)
        np.testing.assert_array_equal(frame.filtered_samples, y)

    def test_partial_chunks_and_noise_resync(self):
        frame_bytes = make_pds2(MODE_GRAVES, 20)
        parser = PDS2StreamParser()
        self.assertEqual(parser.feed(b"noise" + frame_bytes[:87]), [])
        frames = parser.feed(frame_bytes[87:])
        self.assertEqual(len(frames), 1)
        self.assertGreaterEqual(parser.stats["resync_bytes"], 5)

    def test_bad_crc_rejects_then_recovers_next_frame(self):
        bad = bytearray(make_pds2(MODE_ORIGINAL, 30))
        bad[-1] ^= 0x80
        good = make_pds2(MODE_ORIGINAL, 31)
        parser = PDS2StreamParser()
        frames = parser.feed(bytes(bad) + good)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0].sequence, 31)
        self.assertEqual(parser.stats["crc_errors"], 1)

    def test_legacy_pds1_accepted(self):
        values = np.arange(BLOCK_SAMPLES, dtype=np.int32) * -2
        parser = PDS2StreamParser(accept_pds1=True)
        frame = parser.feed(make_pds1(77, values))[0]
        self.assertEqual(frame.protocol, "PDS1")
        self.assertEqual(frame.sequence, 77)
        self.assertIsNone(frame.filtered_samples)
        np.testing.assert_array_equal(frame.input_samples, values)

    def test_pds1_can_be_disabled(self):
        parser = PDS2StreamParser(accept_pds1=False)
        self.assertEqual(parser.feed(make_pds1()), [])


class TestPDC2Parser(unittest.TestCase):
    def test_fragmented_frame_and_candidate_parser_share_validation(self):
        session_id = b"session1"
        payload = struct.pack("<IIII", 17, 4, 640, 40) + bytes(8)
        encoded = encode_pdc2_frame(PDC2Type.END_STREAM, session_id, payload)
        parser = PDC2StreamParser()

        self.assertEqual(parser.feed(encoded[:9]), [])
        frame = parser.feed(encoded[9:])[0]
        self.assertEqual(frame.decode_end_stream()["last_sequence"], 17)
        self.assertEqual(parser.parse_candidate(encoded), frame)

    def test_final_ack_rejects_unknown_drain_status(self):
        session_id = b"session1"
        payload = struct.pack("<II", 4, 640) + bytes((3, 1)) + bytes(10)
        frame = PDC2StreamParser().feed(
            encode_pdc2_frame(PDC2Type.FINAL_ACK, session_id, payload)
        )[0]

        with self.assertRaisesRegex(ValueError, "drain_status"):
            frame.decode_final_ack()

    def test_crc_failure_is_shared_by_stream_and_candidate_parser(self):
        encoded = bytearray(
            encode_pdc2_frame(PDC2Type.SYNC_OK, b"session1", bytes(16))
        )
        encoded[-1] ^= 0x01
        parser = PDC2StreamParser()

        self.assertEqual(parser.feed(bytes(encoded)), [])
        self.assertEqual(parser.stats["crc_errors"], 1)
        with self.assertRaises(PDC2CRCError):
            parser.parse_candidate(encoded)


if __name__ == "__main__":
    unittest.main()
