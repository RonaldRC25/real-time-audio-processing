"""
Protocolo binario ESP32 <-> PC.

Cabecera:
    uint32 magic
    uint32 sequence
    uint32 sample_rate
    uint16 num_samples
    uint16 reserved

Payload:
    uint16 samples[num_samples]

Total:
    16 bytes de header
    + 256 bytes de muestras
    = 272 bytes
"""

from dataclasses import dataclass
import struct

import numpy as np

from config.settings import (
    PACKET_MAGIC,
    HEADER_SIZE,
    BLOCK_SAMPLES,
    SAMPLE_SIZE_BYTES,
)


# Formato little-endian:
#
# I = uint32
# I = uint32
# I = uint32
# H = uint16
# H = uint16
#
# Total = 16 bytes

HEADER_FORMAT = "<IIIHH"

HEADER_STRUCT = struct.Struct(HEADER_FORMAT)


@dataclass
class AudioPacket:
    """Representa un bloque recibido desde el ESP32."""

    sequence: int
    sample_rate: int
    num_samples: int
    samples: np.ndarray


def parse_header(data: bytes):
    """
    Interpreta los 16 bytes de cabecera.

    Retorna:
        tuple:
            magic
            sequence
            sample_rate
            num_samples
            reserved
    """

    if len(data) != HEADER_SIZE:
        raise ValueError(
            f"Header inválido: se esperaban "
            f"{HEADER_SIZE} bytes, recibidos {len(data)}"
        )

    return HEADER_STRUCT.unpack(data)


def validate_header(
    magic: int,
    sequence: int,
    sample_rate: int,
    num_samples: int,
    reserved: int,
):
    """Valida los campos principales de la cabecera."""

    if magic != PACKET_MAGIC:
        raise ValueError(
            f"Magic inválido: "
            f"0x{magic:08X}, "
            f"esperado 0x{PACKET_MAGIC:08X}"
        )

    if num_samples != BLOCK_SAMPLES:
        raise ValueError(
            f"Número de muestras inválido: "
            f"{num_samples}, "
            f"esperado {BLOCK_SAMPLES}"
        )

    if sample_rate <= 0:
        raise ValueError(
            f"Frecuencia de muestreo inválida: {sample_rate}"
        )


def parse_packet(header_data: bytes, payload_data: bytes) -> AudioPacket:
    """
    Convierte header + payload en un AudioPacket.
    """

    (
        magic,
        sequence,
        sample_rate,
        num_samples,
        reserved,
    ) = parse_header(header_data)

    validate_header(
        magic,
        sequence,
        sample_rate,
        num_samples,
        reserved,
    )

    expected_payload_size = (
        num_samples * SAMPLE_SIZE_BYTES
    )

    if len(payload_data) != expected_payload_size:
        raise ValueError(
            f"Payload inválido: "
            f"se esperaban {expected_payload_size} bytes, "
            f"recibidos {len(payload_data)}"
        )

    # Little-endian uint16.
    samples = np.frombuffer(
        payload_data,
        dtype="<u2",
    ).copy()

    if len(samples) != num_samples:
        raise ValueError(
            f"Cantidad de muestras incorrecta: "
            f"{len(samples)}"
        )

    return AudioPacket(
        sequence=sequence,
        sample_rate=sample_rate,
        num_samples=num_samples,
        samples=samples,
    )