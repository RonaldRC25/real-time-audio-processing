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
