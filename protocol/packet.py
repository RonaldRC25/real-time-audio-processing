"""
Protocolo binario PDS1 ESP32 <-> PC.

Cabecera little-endian (16 bytes), formato <IIIHH:
    uint32 magic
    uint32 sequence
    uint32 sample_rate
    uint16 num_samples
    uint16 format_id (0x0018 = S24LE empaquetado)

Payload:
    num_samples muestras con signo de 24 bits, 3 bytes por muestra,
    little-endian (S24LE).

Las muestras decodificadas se devuelven como numpy.int32.
"""

from dataclasses import dataclass
import struct

import numpy as np

from config.settings import (
    PACKET_MAGIC,
    HEADER_SIZE,
    BLOCK_SAMPLES,
    SAMPLE_SIZE_BYTES,
    FORMAT_ID_S24LE,
)

HEADER_FORMAT = "<IIIHH"
HEADER_STRUCT = struct.Struct(HEADER_FORMAT)

@dataclass
class AudioPacket:
    """Bloque de audio recibido desde el ESP32."""
    sequence: int
    sample_rate: int
    num_samples: int
    samples: np.ndarray
    format_id: int = FORMAT_ID_S24LE


def parse_header(data: bytes):
    """Interpreta exactamente los 16 bytes de cabecera."""
    if len(data) != HEADER_SIZE:
        raise ValueError(
            f"Header inválido: se esperaban {HEADER_SIZE} bytes, "
            f"recibidos {len(data)}"
        )
    return HEADER_STRUCT.unpack(data)


def validate_header(
    magic: int,
    sequence: int,
    sample_rate: int,
    num_samples: int,
    reserved: int,
):
    """Valida los campos de cabecera del protocolo PDS1."""
    if magic != PACKET_MAGIC:
        raise ValueError(
            f"Magic inválido: 0x{magic:08X}, esperado 0x{PACKET_MAGIC:08X}"
        )
    if sample_rate <= 0:
        raise ValueError(f"Frecuencia de muestreo inválida: {sample_rate}")
    if num_samples != BLOCK_SAMPLES:
        raise ValueError(
            f"Número de muestras inválido: {num_samples}; "
            f"esperado {BLOCK_SAMPLES}"
        )
    if reserved != FORMAT_ID_S24LE:
        raise ValueError(
            f"Formato inválido: 0x{reserved:04X}; "
            f"esperado S24LE (0x{FORMAT_ID_S24LE:04X})"
        )


def decode_s24le(payload_data: bytes) -> np.ndarray:
    """Decodifica bytes S24LE a un array numpy.int32 con signo."""
    if len(payload_data) % 3:
        raise ValueError("El payload S24LE debe contener múltiplos de 3 bytes.")

    raw = np.frombuffer(payload_data, dtype=np.uint8).reshape(-1, 3)
    unsigned = (
        raw[:, 0].astype(np.int32)
        | (raw[:, 1].astype(np.int32) << 8)
        | (raw[:, 2].astype(np.int32) << 16)
    )
    # Extensión de signo de 24 a 32 bits.
    signed = (unsigned ^ 0x800000) - 0x800000
    return signed.astype(np.int32, copy=False)


def parse_packet(header_data: bytes, payload_data: bytes) -> AudioPacket:
    """Valida y convierte cabecera + payload en un AudioPacket."""
    magic, sequence, sample_rate, num_samples, format_id = parse_header(header_data)
    validate_header(magic, sequence, sample_rate, num_samples, format_id)

    expected_payload_size = num_samples * SAMPLE_SIZE_BYTES
    if len(payload_data) != expected_payload_size:
        raise ValueError(
            f"Payload inválido: se esperaban {expected_payload_size} bytes, "
            f"recibidos {len(payload_data)}"
        )

    samples = decode_s24le(payload_data)
    if samples.size != num_samples:
        raise ValueError(
            f"Cantidad de muestras incorrecta: {samples.size}; esperada {num_samples}"
        )

    return AudioPacket(
        sequence=sequence,
        sample_rate=sample_rate,
        num_samples=num_samples,
        samples=samples,
        format_id=format_id,
    )
