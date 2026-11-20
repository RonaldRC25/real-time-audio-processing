"""
Configuración global del proyecto PDS-TR.
Transporte de audio: USB-serial, protocolo PDS1.
Formato: muestras PCM de 24 bits con signo, empaquetadas en 3 bytes (S24LE).
"""

# USB-serial (ajustar al puerto COM real)
SERIAL_PORT = "COM6"
SERIAL_BAUDRATE = 921600
SERIAL_TIMEOUT = 0.05

# Diagnósticos UDP/Wi-Fi
UDP_LOG_HOST = "0.0.0.0"
UDP_LOG_PORT = 5001
UDP_LOG_MAX_MESSAGE_BYTES = 2048
UDP_LOG_REPORT_INTERVAL_S = 4.0
UDP_LOG_SOCKET_TIMEOUT_S = 0.5
UDP_LOG_RECV_BUFFER_BYTES = 65535

# Audio
SAMPLE_RATE = 16_000
AUDIO_BITS = 24
SAMPLE_FORMAT = "S24LE"
SAMPLE_SIZE_BYTES = 3
CHANNELS = 1
BLOCK_SAMPLES = 160                 # 10 ms a 16 kHz

# Protocolo PDS1: cabecera <IIIHH = 16 bytes
# reserved = 0x0018 identifica muestras S24LE empaquetadas.
PACKET_MAGIC = 0x50445331
HEADER_SIZE = 16
FORMAT_ID_S24LE = 0x0018
PAYLOAD_SIZE = BLOCK_SAMPLES * SAMPLE_SIZE_BYTES
PACKET_SIZE = HEADER_SIZE + PAYLOAD_SIZE

# Buffer y consumidor
RING_BUFFER_SAMPLES = 8192
CONSUMER_READ_BLOCKS = 8

# Visualización y diagnóstico
GUI_UPDATE_HZ = 30
PLOT_WINDOW_SECONDS = 0.5
CONSUMER_STALL_THRESHOLD_MS = 60.0
CONSUMER_TIMING_WINDOW_SIZE = 256
LOG_LEVEL = "INFO"
DEBUG = True

# Compatibilidad temporal con módulos TCP antiguos
SERVER_HOST = "0.0.0.0"
SERVER_PORT = 5000
TCP_RECV_SIZE = 4096
TCP_BACKLOG = 1
TCP_TIMEOUT = 5.0

# =============================================================================
# PDS-TR | Métricas de sesión — AÑADIR AL FINAL de config/settings.py
# Requiere que ya existan: HEADER_SIZE, BLOCK_SAMPLES, SAMPLE_SIZE_BYTES,
# SAMPLE_RATE y FORMAT_ID_S24LE.
# =============================================================================

# --- Derivados de la trama PDS1 ----------------------------------------------
FRAME_SIZE_BYTES = HEADER_SIZE + BLOCK_SAMPLES * SAMPLE_SIZE_BYTES   # 496
BLOCK_PERIOD_MS = 1000.0 * BLOCK_SAMPLES / SAMPLE_RATE               # 10.0
EXPECTED_FRAME_RATE_HZ = SAMPLE_RATE / BLOCK_SAMPLES                 # 100.0

# --- Reporte periódico --------------------------------------------------------
REPORT_PERIOD_S = 4.0

# --- Telemetría UDP del firmware ----------------------------------------------
# DEBE coincidir con DIAG_REPORT_MS del .ino (hoy 4000 ms = 400 bloques).
DIAG_REPORT_MS = 4000
DIAG_PERIOD_BLOCKS = round(DIAG_REPORT_MS * SAMPLE_RATE / (1000 * BLOCK_SAMPLES))
# Sin JSON durante UDP_STALE_FACTOR × periodo => "sin datos".
UDP_STALE_FACTOR = 1.5

# --- Consistencia ESP32 <-> PC -------------------------------------------------
# |blocks_processed - (última_secuencia_serial + 1)| permitido, en tramas.
# 50 tramas = 0,5 s; un valor mayor indica retardo de UDP/serial o reinicio.
CONSISTENCY_TOLERANCE_FRAMES = 50

# --- Reinicio del emisor ---------------------------------------------------------
# Tramas consecutivas con secuencia "antigua" y correlativa entre sí que se
# interpretan como reinicio del ESP32 (la secuencia vuelve a 0).
SEQUENCE_RESTART_FRAMES = 3

# --- Umbrales de evaluación (los usará utils/session_report.py) ------------------
UDP_MIN_RECEIVE_RATIO = 0.95      # WARN si recibidos/esperados < 95 %
ESP32_LOAD_WARN_PCT = 50.0        # WARN si la carga media de cómputo supera 50 %
FRAME_RATE_TOLERANCE_PCT = 0.5    # WARN si la tasa efectiva se desvía > 0,5 %

# --- Coherencia con el firmware ---------------------------------------------------
# El .ino escribe 0x0018 en el campo 'reserved' de la cabecera (PCM S24LE).
if FORMAT_ID_S24LE != 0x0018:
    raise ValueError(
        f"FORMAT_ID_S24LE={FORMAT_ID_S24LE:#06x} no coincide con el firmware (0x0018)."
    )