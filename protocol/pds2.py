"""Parser incremental PDS2 (con compatibilidad de lectura PDS1) para PDS-TR.

PDS2: cabecera <4sBBBBIIHHHH (24 B), payload channel-major S24LE,
CRC-32/IEEE little-endian (4 B). PDS1 legacy: <IIIHH (16 B) + S24LE,
sin CRC, formato 0x0018.
"""
from __future__ import annotations

from dataclasses import dataclass
import struct
import zlib
from collections import Counter
from typing import Optional

import numpy as np

PDS2_MAGIC = b"PDS2"
PDS1_MAGIC_VALUE = 0x50445331
PDS1_MAGIC = struct.pack("<I", PDS1_MAGIC_VALUE)
PDS2_HEADER = struct.Struct("<4sBBBBIIHHHH")
PDS1_HEADER = struct.Struct("<IIIHH")
PDS2_VERSION = 1
MODE_ORIGINAL = 0
MODE_GRAVES = 1
CHANNEL_INPUT = 0x01
CHANNEL_FILTERED = 0x02
FORMAT_PCM_S24LE = 1
PDS1_FORMAT_S24LE = 0x0018
HEADER_BYTES = 24
SAMPLE_RATE = 16_000
BLOCK_SAMPLES = 160
S24_BYTES = BLOCK_SAMPLES * 3
ORIGINAL_PAYLOAD_BYTES = S24_BYTES
GRAVES_PAYLOAD_BYTES = 2 * S24_BYTES
ORIGINAL_FRAME_BYTES = HEADER_BYTES + ORIGINAL_PAYLOAD_BYTES + 4  # 508
GRAVES_FRAME_BYTES = HEADER_BYTES + GRAVES_PAYLOAD_BYTES + 4    # 988
UINT32_MASK = 0xFFFFFFFF
UINT32_HALF_RANGE = 0x80000000


@dataclass(frozen=True)
class AudioFrame:
    protocol: str
    sequence: int
    sample_rate: int
    num_samples: int
    mode: int
    channel_mask: int
    input_samples: np.ndarray
    filtered_samples: Optional[np.ndarray] = None
    payload_bytes: int = 0
    frame_bytes: int = 0

    @property
    def mode_name(self) -> str:
        return "GRAVES" if self.mode == MODE_GRAVES else "ORIGINAL"


def decode_s24le(data: bytes) -> np.ndarray:
    """Decode signed 24-bit little-endian PCM into a copied int32 array."""
    if len(data) % 3:
        raise ValueError("S24LE payload length must be divisible by 3")
    raw = np.frombuffer(data, dtype=np.uint8).reshape(-1, 3)
    unsigned = (raw[:, 0].astype(np.int32)
                | (raw[:, 1].astype(np.int32) << 8)
                | (raw[:, 2].astype(np.int32) << 16))
    return ((unsigned ^ 0x800000) - 0x800000).astype(np.int32, copy=True)


class PDS2StreamParser:
    """Incremental parser that resynchronizes across arbitrary serial chunks."""
    def __init__(self, expected_sample_rate: int = SAMPLE_RATE,
                 expected_num_samples: int = BLOCK_SAMPLES,
                 accept_pds1: bool = True):
        self.expected_sample_rate = int(expected_sample_rate)
        self.expected_num_samples = int(expected_num_samples)
        self.accept_pds1 = bool(accept_pds1)
        self.buffer = bytearray()
        self.stats = Counter()

    def reset(self) -> None:
        self.buffer.clear()

    def feed(self, data: bytes) -> list[AudioFrame]:
        if data:
            self.buffer.extend(data)
            self.stats["bytes_fed"] += len(data)
        frames: list[AudioFrame] = []
        while True:
            pos2 = self.buffer.find(PDS2_MAGIC)
            pos1 = self.buffer.find(PDS1_MAGIC) if self.accept_pds1 else -1
            candidates = [p for p in (pos2, pos1) if p >= 0]
            if not candidates:
                keep = min(len(self.buffer), 3)
                discard = len(self.buffer) - keep
                if discard:
                    del self.buffer[:discard]
                    self.stats["resync_bytes"] += discard
                break
            pos = min(candidates)
            if pos:
                del self.buffer[:pos]
                self.stats["resync_bytes"] += pos
            if self.buffer.startswith(PDS2_MAGIC):
                frame = self._parse_pds2()
            else:
                frame = self._parse_pds1()
            if frame is None:
                # None means the current candidate is incomplete.
                break
            if frame is False:
                # Invalid candidate: one byte was discarded; resume searching.
                continue
            frames.append(frame)
            self.stats["valid_frames"] += 1
            self.stats[frame.protocol.lower() + "_frames"] += 1
        return frames

    def _parse_pds2(self) -> Optional[AudioFrame]:
        if len(self.buffer) < HEADER_BYTES:
            return None
        try:
            fields = PDS2_HEADER.unpack_from(self.buffer)
        except struct.error:
            return None
        (magic, version, mode, mask, fmt, seq, fs, n, hbytes,
         payload_bytes, reserved) = fields
        expected_mask = CHANNEL_INPUT if mode == MODE_ORIGINAL else CHANNEL_INPUT | CHANNEL_FILTERED
        expected_payload = ORIGINAL_PAYLOAD_BYTES if mode == MODE_ORIGINAL else GRAVES_PAYLOAD_BYTES
        valid = (magic == PDS2_MAGIC and version == PDS2_VERSION
                 and mode in (MODE_ORIGINAL, MODE_GRAVES)
                 and mask == expected_mask and fmt == FORMAT_PCM_S24LE
                 and fs == self.expected_sample_rate
                 and n == self.expected_num_samples and hbytes == HEADER_BYTES
                 and payload_bytes == expected_payload and reserved == 0)
        if not valid:
            self.stats["invalid_headers"] += 1
            self._discard_one()
            return False
        frame_bytes = HEADER_BYTES + payload_bytes + 4
        if len(self.buffer) < frame_bytes:
            return None
        crc_offset = HEADER_BYTES + payload_bytes
        crc_received = struct.unpack_from("<I", self.buffer, crc_offset)[0]
        crc_actual = zlib.crc32(memoryview(self.buffer)[:crc_offset]) & UINT32_MASK
        if crc_received != crc_actual:
            self.stats["crc_errors"] += 1
            self._discard_one()
            return False
        payload = bytes(self.buffer[HEADER_BYTES:crc_offset])
        input_samples = decode_s24le(payload[:S24_BYTES])
        filtered = decode_s24le(payload[S24_BYTES:]) if mode == MODE_GRAVES else None
        del self.buffer[:frame_bytes]
        self.stats["crc_ok"] += 1
        return AudioFrame("PDS2", seq, fs, n, mode, mask, input_samples,
                         filtered, payload_bytes, frame_bytes)

    def _parse_pds1(self) -> Optional[AudioFrame]:
        if len(self.buffer) < PDS1_HEADER.size:
            return None
        magic, seq, fs, n, fmt = PDS1_HEADER.unpack_from(self.buffer)
        valid = (magic == PDS1_MAGIC_VALUE and fs == self.expected_sample_rate
                 and n == self.expected_num_samples and fmt == PDS1_FORMAT_S24LE)
        if not valid:
            self.stats["invalid_headers"] += 1
            self._discard_one()
            return False
        payload_bytes = n * 3
        frame_bytes = PDS1_HEADER.size + payload_bytes
        if len(self.buffer) < frame_bytes:
            return None
        payload = bytes(self.buffer[PDS1_HEADER.size:frame_bytes])
        samples = decode_s24le(payload)
        del self.buffer[:frame_bytes]
        return AudioFrame("PDS1", seq, fs, n, MODE_ORIGINAL, CHANNEL_INPUT,
                         samples, None, payload_bytes, frame_bytes)

    def _discard_one(self) -> None:
        if self.buffer:
            del self.buffer[0]
            self.stats["resync_bytes"] += 1

