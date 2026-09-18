"""
Configuración global del receptor PC/Python.
Proyecto: PDS-TR - Sistema de adquisición de audio en tiempo real
"""

# ============================================================
# RED
# ============================================================

# IP del PC donde se ejecutará este receptor.
# CAMBIAR por la IP local del laptop.
SERVER_HOST = "0.0.0.0"

# Puerto TCP donde escuchará Python.
SERVER_PORT = 5000


# ============================================================
# ADQUISICIÓN
# ============================================================

SAMPLE_RATE = 16_000       # Hz
ADC_BITS = 12              # bits
ADC_MAX_VALUE = (1 << ADC_BITS) - 1

BLOCK_SAMPLES = 128        # muestras por bloque
SAMPLE_SIZE_BYTES = 2      # uint16 = 2 bytes


# ============================================================
# PROTOCOLO
# ============================================================

# "PDS1" en hexadecimal ASCII.
PACKET_MAGIC = 0x50445331

HEADER_SIZE = 16

PAYLOAD_SIZE = BLOCK_SAMPLES * SAMPLE_SIZE_BYTES

PACKET_SIZE = HEADER_SIZE + PAYLOAD_SIZE


# ============================================================
# BUFFER
# ============================================================

# Número de muestras que puede almacenar el ring buffer.
#
# 8192 muestras / 16000 muestras/s = 512 ms
#
# Es suficiente para absorber pequeñas variaciones entre
# recepción y procesamiento.
RING_BUFFER_SAMPLES = 8192


# ============================================================
# RECEPCIÓN
# ============================================================

TCP_RECV_SIZE = 4096

TCP_BACKLOG = 1

TCP_TIMEOUT = 5.0


# ============================================================
# DEPURACIÓN
# ============================================================

DEBUG = True