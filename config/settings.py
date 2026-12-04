"""
Configuración global del proyecto PDS-TR.
Transporte de audio: USB-serial, protocolo PDS1/PDS2.
Formato: muestras PCM de 24 bits con signo, empaquetadas en 3 bytes (S24LE).

Actualización: centralización de parámetros de diagnóstico, umbrales de
evaluación y tiempos de cierre controlado de sesión.
"""

# USB-serial (ajustar al puerto real del sistema operativo)
# Ejemplos: COM6 (Windows), /dev/ttyUSB0 (Linux), /dev/cu.usbmodemXXXX (macOS).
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
# PDS-TR | Métricas de sesión y cierre controlado
# =============================================================================

# --- Derivados de la trama ----------------------------------------------------
FRAME_SIZE_BYTES = HEADER_SIZE + BLOCK_SAMPLES * SAMPLE_SIZE_BYTES   # 496
BLOCK_PERIOD_MS = 1000.0 * BLOCK_SAMPLES / SAMPLE_RATE               # 10.0
EXPECTED_FRAME_RATE_HZ = SAMPLE_RATE / BLOCK_SAMPLES                 # 100.0

# --- Reporte periódico --------------------------------------------------------
REPORT_PERIOD_S = 4.0

# --- Telemetría UDP del firmware ----------------------------------------------
# DEBE coincidir con DIAG_REPORT_MS del firmware (hoy 4000 ms = 400 bloques).
DIAG_REPORT_MS = 4000
DIAG_PERIOD_BLOCKS = round(DIAG_REPORT_MS * SAMPLE_RATE / (1000 * BLOCK_SAMPLES))
# Sin JSON durante UDP_STALE_FACTOR × periodo => telemetría obsoleta.
UDP_STALE_FACTOR = 1.5

# --- Consistencia ESP32 <-> PC ------------------------------------------------
# |blocks_processed - (última_secuencia_serial + 1)| permitido, en tramas.
CONSISTENCY_TOLERANCE_FRAMES = 50

# --- Reinicio del emisor ------------------------------------------------------
SEQUENCE_RESTART_FRAMES = 3

# --- Umbrales de evaluación (utils/session_report.py) -------------------------
UDP_MIN_RECEIVE_RATIO = 0.95      # WARN si recibidos/esperados < 95 %
ESP32_LOAD_WARN_PCT = 50.0        # WARN si la carga media de cómputo supera 50 %
FRAME_RATE_TOLERANCE_PCT = 0.5    # WARN si la tasa efectiva se desvía > 0,5 %

# --- Cierre controlado de sesión ----------------------------------------------
# Tiempo máximo (s) para esperar telemetría final UDP y ACK serial antes de
# forzar el cierre. 0 deshabilita la espera de confirmación final.
SESSION_FINAL_ACK_TIMEOUT_S = 6.0
# Tiempo máximo (s) para drenar bytes pendientes del receptor serial en cierre
# normal antes de forzar el cierre del puerto.
SERIAL_DRAIN_TIMEOUT_S = 1.5
# Tiempo máximo (s) de espera del hilo receptor en cierre forzado.
SERIAL_FORCED_JOIN_TIMEOUT_S = 2.0

# --- Validaciones de configuración --------------------------------------------
if SAMPLE_RATE <= 0 or BLOCK_SAMPLES <= 0:
    raise ValueError("SAMPLE_RATE y BLOCK_SAMPLES deben ser positivos")
if DIAG_REPORT_MS <= 0 or DIAG_PERIOD_BLOCKS <= 0:
    raise ValueError("DIAG_REPORT_MS / DIAG_PERIOD_BLOCKS deben ser positivos")
if UDP_STALE_FACTOR <= 0:
    raise ValueError("UDP_STALE_FACTOR debe ser positivo")
if SESSION_FINAL_ACK_TIMEOUT_S < 0 or SERIAL_DRAIN_TIMEOUT_S < 0:
    raise ValueError("Los timeouts de cierre no pueden ser negativos")

# --- Coherencia con el firmware -----------------------------------------------
# El firmware escribe 0x0018 en el campo 'reserved' de la cabecera (PCM S24LE).
if FORMAT_ID_S24LE != 0x0018:
    raise ValueError(
        f"FORMAT_ID_S24LE={FORMAT_ID_S24LE:#06x} no coincide con el firmware (0x0018)."
    )


# --- PDS2/PDC2 v0.4.0 (separado de la trama PDS1 legacy) -------------------
PDS2_SERIAL_BAUDRATE = 1_500_000
PDS2_HANDSHAKE_TIMEOUT_S = 5.0
PDS2_STARTUP_DELAY_S = 2.5

if PDS2_SERIAL_BAUDRATE <= 0 or PDS2_HANDSHAKE_TIMEOUT_S <= 0:
    raise ValueError("Baudrate y timeout de handshake PDS2 deben ser positivos")
if PDS2_STARTUP_DELAY_S < 0:
    raise ValueError("PDS2_STARTUP_DELAY_S no puede ser negativo")


# =============================================================================
# PDS-TR | Análisis espectral en ventana deslizante (PC)
# =============================================================================
# Fs=16 kHz. La ventana contiene 1024 muestras reales (64 ms).
# Cada bloque nuevo desplaza 160 muestras (10 ms). No se aplica zero-padding.
FFT_WINDOW_SAMPLES = 1024
FFT_HOP_SAMPLES = BLOCK_SAMPLES
FFT_WINDOW_TYPE = "hann"

# PSD de Welch: segmentos de 512 muestras con 256 muestras de solapamiento.
PSD_NPERSEG = 512
PSD_NOVERLAP = PSD_NPERSEG // 2

if FFT_WINDOW_SAMPLES < BLOCK_SAMPLES:
    raise ValueError("FFT_WINDOW_SAMPLES debe ser >= BLOCK_SAMPLES")
if FFT_HOP_SAMPLES <= 0 or FFT_HOP_SAMPLES > FFT_WINDOW_SAMPLES:
    raise ValueError("FFT_HOP_SAMPLES debe estar entre 1 y FFT_WINDOW_SAMPLES")
if PSD_NPERSEG < 2 or PSD_NPERSEG > FFT_WINDOW_SAMPLES:
    raise ValueError("PSD_NPERSEG debe estar entre 2 y FFT_WINDOW_SAMPLES")
if not 0 <= PSD_NOVERLAP < PSD_NPERSEG:
    raise ValueError("PSD_NOVERLAP debe estar entre 0 y PSD_NPERSEG-1")
