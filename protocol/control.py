"""Comandos seriales y parser incremental PDC2 para PDS-TR v0.4.0.

PDC2: cabecera de 20 bytes (<4sBBHHH8s), payload variable y CRC-32/IEEE
little-endian de 4 bytes. El flujo serial puede contener PDS2 y PDC2
intercalados; este parser solo reconoce PDC2. La demultiplexación completa
se integra en el receptor serial.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from enum import Enum, IntEnum
import struct
import zlib


class ControlCommand(Enum):
    """Comandos seriales de un byte/línea."""
    MODE_ORIGINAL = b"o"
    MODE_GRAVES = b"g"
    START = b"START\n"
    READY = b"READY\n"
    SYNC_ACK = b"SYNC_ACK\n"
    STOP = b"x"


MODE_ORIGINAL = 0
MODE_GRAVES = 1
VALID_MODE_NAMES = {"ORIGINAL", "GRAVES"}

PDC2_MAGIC = b"PDC2"
PDC2_VERSION = 1
PDC2_HEADER = struct.Struct("<4sBBHHH8s")
PDC2_HEADER_BYTES = 20
PDC2_CRC_BYTES = 4
PDC2_MAX_PAYLOAD = 64
PDC2_MAX_FRAME_BYTES = PDC2_HEADER_BYTES + PDC2_MAX_PAYLOAD + PDC2_CRC_BYTES
PDC2_UINT32_MASK = 0xFFFFFFFF


class PDC2Type(IntEnum):
    SYNC_OK = 0x01
    END_STREAM = 0x02
    FINAL_ACK = 0x03


class PDC2HeaderError(ValueError):
    """La cabecera o el tamaño de una trama PDC2 no es válido."""


class PDC2CRCError(ValueError):
    """El CRC de una trama PDC2 no coincide."""


@dataclass(frozen=True)
class PDC2Frame:
    """Trama PDC2 validada, con session_id preservado como bytes."""
    version: int
    message_type: int
    flags: int
    session_id: bytes
    payload: bytes
    frame_bytes: int

    @property
    def type_name(self) -> str:
        try:
            return PDC2Type(self.message_type).name
        except ValueError:
            return f"UNKNOWN_0x{self.message_type:02X}"

    @property
    def session_id_hex(self) -> str:
        return self.session_id.hex().upper()

    def decode_sync_ok(self) -> dict[str, int]:
        """Decodifica el payload SYNC_OK definido por el firmware v0.4.0."""
        if self.message_type != PDC2Type.SYNC_OK:
            raise ValueError("la trama no es SYNC_OK")
        if len(self.payload) != 16:
            raise ValueError("payload SYNC_OK debe tener 16 bytes")
        fs, block_samples, period_ms, initial_sequence, reserved = struct.unpack(
            "<IHHII", self.payload
        )
        if reserved != 0:
            raise ValueError("campo reservado SYNC_OK debe ser cero")
        return {
            "sample_rate": fs,
            "block_samples": block_samples,
            "period_ms": period_ms,
            "initial_sequence": initial_sequence,
        }

    def decode_end_stream(self) -> dict[str, int]:
        """Decodifica END_STREAM (24 B): secuencia, frames, muestras, duración."""
        if self.message_type != PDC2Type.END_STREAM:
            raise ValueError("la trama no es END_STREAM")
        if len(self.payload) != 24:
            raise ValueError("payload END_STREAM debe tener 24 bytes")
        last_sequence, frames, samples, duration_ms = struct.unpack_from(
            "<IIII", self.payload
        )
        if any(self.payload[16:24]):
            raise ValueError("bytes reservados END_STREAM deben ser cero")
        return {
            "last_sequence": last_sequence,
            "frames": frames,
            "samples": samples,
            "duration_ms": duration_ms,
        }

    def decode_final_ack(self) -> dict[str, int]:
        """Decodifica FINAL_ACK (20 B), incluidos los flags de cierre."""
        if self.message_type != PDC2Type.FINAL_ACK:
            raise ValueError("la trama no es FINAL_ACK")
        if len(self.payload) != 20:
            raise ValueError("payload FINAL_ACK debe tener 20 bytes")
        frames, samples = struct.unpack_from("<II", self.payload)
        drain_status = self.payload[8]
        udp_snapshot_requested = self.payload[9]
        if any(self.payload[10:20]):
            raise ValueError("bytes reservados FINAL_ACK deben ser cero")
        if drain_status not in (0, 1, 2):
            raise ValueError("drain_status FINAL_ACK debe ser 0, 1 o 2")
        if udp_snapshot_requested not in (0, 1):
            raise ValueError("udp_snapshot_requested FINAL_ACK debe ser 0 o 1")
        return {
            "frames": frames,
            "samples": samples,
            "drain_status": drain_status,
            "udp_snapshot_requested": udp_snapshot_requested,
        }


def _pdc2_frame_size_from_header(data: bytes | bytearray | memoryview,
                                 max_payload: int) -> int | None:
    if len(data) < PDC2_HEADER_BYTES:
        return None
    try:
        magic, version, _, flags, payload_len, reserved, _ = (
            PDC2_HEADER.unpack_from(data)
        )
    except struct.error as exc:
        raise PDC2HeaderError("cabecera PDC2 incompleta") from exc
    if (magic != PDC2_MAGIC or version != PDC2_VERSION or flags != 0
            or reserved != 0 or payload_len > max_payload):
        raise PDC2HeaderError("cabecera PDC2 inválida")
    return PDC2_HEADER_BYTES + payload_len + PDC2_CRC_BYTES


def _decode_pdc2_candidate(data: bytes | bytearray | memoryview,
                           max_payload: int) -> PDC2Frame:
    frame_len = _pdc2_frame_size_from_header(data, max_payload)
    if frame_len is None or len(data) != frame_len:
        raise PDC2HeaderError("tamaño de trama PDC2 inválido")
    _, version, msg_type, flags, payload_len, _, session_id = (
        PDC2_HEADER.unpack_from(data)
    )
    crc_offset = PDC2_HEADER_BYTES + payload_len
    crc_received = struct.unpack_from("<I", data, crc_offset)[0]
    crc_actual = zlib.crc32(bytes(data[:crc_offset])) & PDC2_UINT32_MASK
    if crc_received != crc_actual:
        raise PDC2CRCError("CRC PDC2 inválido")
    payload = bytes(data[PDC2_HEADER_BYTES:crc_offset])
    return PDC2Frame(version, msg_type, flags, bytes(session_id), payload, frame_len)


def normalize_mode(mode: str | int) -> str:
    """Normaliza un modo a ORIGINAL o GRAVES."""
    if isinstance(mode, str):
        normalized = mode.strip().upper()
        if normalized in VALID_MODE_NAMES:
            return normalized
    elif isinstance(mode, int) and not isinstance(mode, bool):
        if mode == MODE_ORIGINAL:
            return "ORIGINAL"
        if mode == MODE_GRAVES:
            return "GRAVES"
    raise ValueError("mode debe ser ORIGINAL/GRAVES o 0/1")


def encode_mode_command(mode: str | int) -> bytes:
    return (ControlCommand.MODE_ORIGINAL.value if normalize_mode(mode) == "ORIGINAL"
            else ControlCommand.MODE_GRAVES.value)


def encode_start_command() -> bytes:
    return ControlCommand.START.value


def encode_ready_response() -> bytes:
    return ControlCommand.READY.value


def encode_sync_ack_command() -> bytes:
    """PC confirma READY; firmware v0.4.0 responde con PDC2 SYNC_OK."""
    return ControlCommand.SYNC_ACK.value


def encode_stop_command() -> bytes:
    """Solicitud de parada compatible con el firmware v0.4.0 (comando x)."""
    return ControlCommand.STOP.value


def parse_control_line(data: bytes) -> str | None:
    """Interpreta solo líneas ASCII de control, nunca un flujo binario bruto."""
    if not isinstance(data, bytes):
        raise TypeError("data debe ser bytes")
    try:
        line = data.decode("ascii").strip().upper()
    except UnicodeDecodeError:
        return None
    if line in {"READY", "START", "SYNC_ACK", "STOP"}:
        return line
    return None


class PDC2StreamParser:
    """Parser incremental PDC2; admite fragmentación y resincronización.

    No consume ni interpreta PDS2. El receptor debe enrutar bytes hacia este
    parser y PDS2StreamParser mediante un demultiplexor por magic.
    """
    def __init__(self, max_payload: int = PDC2_MAX_PAYLOAD):
        if isinstance(max_payload, bool) or not isinstance(max_payload, int):
            raise TypeError("max_payload debe ser int")
        if not 0 <= max_payload <= 0xFFFF:
            raise ValueError("max_payload debe estar entre 0 y 65535")
        self.max_payload = max_payload
        self.buffer = bytearray()
        self.stats = Counter()

    def reset(self) -> None:
        self.buffer.clear()

    def candidate_size(self, data: bytes | bytearray | memoryview) -> int | None:
        """Devuelve el tamaño total si hay cabecera completa; None si es parcial."""
        return _pdc2_frame_size_from_header(data, self.max_payload)

    def parse_candidate(self, data: bytes | bytearray | memoryview) -> PDC2Frame:
        """Valida una trama PDC2 aislada, compartiendo reglas con feed()."""
        return _decode_pdc2_candidate(data, self.max_payload)

    def feed(self, data: bytes) -> list[PDC2Frame]:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("data debe ser bytes-like")
        if data:
            self.buffer.extend(data)
            self.stats["bytes_fed"] += len(data)
        frames: list[PDC2Frame] = []
        while True:
            pos = self.buffer.find(PDC2_MAGIC)
            if pos < 0:
                # Retener hasta 3 bytes por si el magic queda fragmentado.
                discard = max(0, len(self.buffer) - (len(PDC2_MAGIC) - 1))
                if discard:
                    del self.buffer[:discard]
                    self.stats["resync_bytes"] += discard
                break
            if pos:
                del self.buffer[:pos]
                self.stats["resync_bytes"] += pos
            try:
                frame_len = self.candidate_size(self.buffer)
            except PDC2HeaderError:
                self.stats["invalid_headers"] += 1
                self._discard_one()
                continue
            if frame_len is None or len(self.buffer) < frame_len:
                break
            try:
                frame = self.parse_candidate(bytes(self.buffer[:frame_len]))
            except PDC2CRCError:
                self.stats["crc_errors"] += 1
                self._discard_one()
                continue
            del self.buffer[:frame_len]
            frames.append(frame)
            self.stats["valid_frames"] += 1
            self.stats[frame.type_name.lower()] += 1
        return frames

    def _discard_one(self) -> None:
        if self.buffer:
            del self.buffer[0]
            self.stats["resync_bytes"] += 1


def encode_pdc2_frame(message_type: int | PDC2Type, session_id: bytes,
                      payload: bytes = b"", flags: int = 0) -> bytes:
    """Codifica una trama PDC2 conforme al layout del firmware.

    Útil para tests y vectores de protocolo; el PC normalmente solo recibe
    tramas PDC2 y envía SYNC_ACK como línea ASCII.
    """
    if not isinstance(session_id, bytes) or len(session_id) != 8:
        raise ValueError("session_id debe ser bytes de exactamente 8 bytes")
    if not isinstance(payload, bytes):
        raise TypeError("payload debe ser bytes")
    if len(payload) > PDC2_MAX_PAYLOAD:
        raise ValueError("payload excede PDC2_MAX_PAYLOAD")
    if flags != 0:
        raise ValueError("flags PDC2 reservados; deben ser cero")
    header = PDC2_HEADER.pack(PDC2_MAGIC, PDC2_VERSION, int(message_type),
                             flags, len(payload), 0, session_id)
    body = header + payload
    return body + struct.pack("<I", zlib.crc32(body) & PDC2_UINT32_MASK)
