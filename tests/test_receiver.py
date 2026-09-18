"""
Prueba de integración de la arquitectura de recepción.

Simula:

    Transmisor -> TCP -> packet.py -> RingBuffer

No requiere ESP32.
"""

import socket
import struct
import threading
import time

import numpy as np

from config.settings import (
    SERVER_HOST,
    SERVER_PORT,
    PACKET_MAGIC,
    SAMPLE_RATE,
    BLOCK_SAMPLES,
)

from network.tcp_receiver import TCPReceiver
from buffer.ring_buffer import RingBuffer


# ============================================================
# CONFIGURACIÓN DE LA PRUEBA
# ============================================================

NUM_BLOCKS = 20

TEST_FREQUENCY = 440.0


# ============================================================
# GENERACIÓN DE MUESTRAS
# ============================================================

def generate_test_block(block_number: int) -> np.ndarray:
    """
    Genera 128 muestras sintéticas.

    La señal es una senoide de 440 Hz desplazada
    al centro del rango del ADC.

    ADC:
        0 ... 4095

    Centro aproximado:
        2048
    """

    start_sample = (
        block_number * BLOCK_SAMPLES
    )

    n = np.arange(
        start_sample,
        start_sample + BLOCK_SAMPLES,
        dtype=np.float64,
    )

    # Senoide normalizada [-1, 1]
    signal = np.sin(
        2.0
        * np.pi
        * TEST_FREQUENCY
        * n
        / SAMPLE_RATE
    )

    # Amplitud de prueba.
    amplitude = 500.0

    # Offset del ADC.
    dc = 2048.0

    samples = (
        dc
        + amplitude * signal
    )

    # Limitar al rango válido de 12 bits.
    samples = np.clip(
        samples,
        0,
        4095,
    )

    return samples.astype(
        np.uint16
    )


# ============================================================
# CONSTRUCCIÓN DEL PAQUETE
# ============================================================

def build_packet(
    sequence: int,
    samples: np.ndarray,
) -> bytes:
    """
    Construye exactamente el paquete que posteriormente
    deberá construir el ESP32.
    """

    num_samples = len(samples)

    # --------------------------------------------------------
    # CABECERA
    # --------------------------------------------------------

    header = struct.pack(
        "<IIIHH",
        PACKET_MAGIC,
        sequence,
        SAMPLE_RATE,
        num_samples,
        0,
    )

    # --------------------------------------------------------
    # PAYLOAD
    # --------------------------------------------------------

    payload = samples.astype(
        "<u2"
    ).tobytes()

    # --------------------------------------------------------
    # PAQUETE COMPLETO
    # --------------------------------------------------------

    packet = (
        header
        + payload
    )

    return packet


# ============================================================
# TRANSMISOR SIMULADO
# ============================================================

def simulated_sender():
    """
    Simula al ESP32.

    Se conecta al servidor TCP y envía varios bloques.
    """

    time.sleep(0.5)

    print(
        "\n[SIMULADOR] Conectando al receptor..."
    )

    client = socket.socket(
        socket.AF_INET,
        socket.SOCK_STREAM,
    )

    client.connect(
        (
            "127.0.0.1",
            SERVER_PORT,
        )
    )

    print(
        "[SIMULADOR] Conexión establecida."
    )

    try:

        for sequence in range(
            NUM_BLOCKS
        ):

            samples = generate_test_block(
                sequence
            )

            packet = build_packet(
                sequence,
                samples,
            )

            print(
                f"[SIMULADOR] "
                f"SEQ={sequence:03d} "
                f"muestras={len(samples)} "
                f"bytes={len(packet)}"
            )

            client.sendall(
                packet
            )

            # Simulamos el ritmo de bloques.
            #
            # 128 muestras / 16000 Hz
            # = 0.008 s = 8 ms
            time.sleep(0.008)

    finally:

        client.close()

        print(
            "[SIMULADOR] Transmisión finalizada."
        )


# ============================================================
# PRUEBA PRINCIPAL
# ============================================================

def main():

    print("=" * 60)
    print("PRUEBA DE INTEGRACIÓN - PC/PYTHON")
    print("=" * 60)

    print(
        f"Fs:              {SAMPLE_RATE} Hz"
    )

    print(
        f"Muestras/bloque: {BLOCK_SAMPLES}"
    )

    print(
        f"Bloques:          {NUM_BLOCKS}"
    )

    print(
        f"Frecuencia test:  {TEST_FREQUENCY} Hz"
    )

    # --------------------------------------------------------
    # RING BUFFER
    # --------------------------------------------------------

    ring_buffer = RingBuffer(
        capacity=8192
    )

    # --------------------------------------------------------
    # TCP RECEIVER
    # --------------------------------------------------------

    receiver = TCPReceiver(
        ring_buffer=ring_buffer,
        host=SERVER_HOST,
        port=SERVER_PORT,
    )

    # --------------------------------------------------------
    # INICIAR SERVIDOR
    # --------------------------------------------------------

    receiver.start()

    # --------------------------------------------------------
    # INICIAR TRANSMISOR SIMULADO
    # --------------------------------------------------------

    sender_thread = threading.Thread(
        target=simulated_sender,
        name="SimulatedESP32",
        daemon=True,
    )

    sender_thread.start()

    # Esperar a que termine la transmisión.
    sender_thread.join()

    # Dar tiempo al receptor para procesar
    # el último paquete.
    time.sleep(0.2)

    # --------------------------------------------------------
    # ESTADÍSTICAS
    # --------------------------------------------------------

    receiver_stats = (
        receiver.statistics()
    )

    buffer_stats = (
        ring_buffer.statistics()
    )

    print("\n")
    print("=" * 60)
    print("RESULTADOS")
    print("=" * 60)

    print(
        f"Paquetes recibidos : "
        f"{receiver_stats['received_packets']}"
    )

    print(
        f"Paquetes perdidos  : "
        f"{receiver_stats['lost_packets']}"
    )

    print(
        f"Paquetes inválidos : "
        f"{receiver_stats['invalid_packets']}"
    )

    print(
        f"Muestras recibidas : "
        f"{receiver_stats['total_samples']}"
    )

    print(
        f"Última secuencia   : "
        f"{receiver_stats['last_sequence']}"
    )

    print(
        f"Muestras en buffer : "
        f"{buffer_stats['available']}"
    )

    print(
        f"Sobrescrituras     : "
        f"{buffer_stats['total_overwritten']}"
    )

    # --------------------------------------------------------
    # LEER MUESTRAS DEL RING BUFFER
    # --------------------------------------------------------

    received_samples = ring_buffer.read(
        NUM_BLOCKS * BLOCK_SAMPLES
    )

    print(
        f"Muestras extraídas : "
        f"{len(received_samples)}"
    )

    if len(received_samples) > 0:

        print(
            f"ADC mínimo         : "
            f"{received_samples.min()}"
        )

        print(
            f"ADC máximo         : "
            f"{received_samples.max()}"
        )

        print(
            f"ADC medio          : "
            f"{received_samples.mean():.2f}"
        )

    # --------------------------------------------------------
    # VALIDACIONES
    # --------------------------------------------------------

    expected_samples = (
        NUM_BLOCKS
        * BLOCK_SAMPLES
    )

    tests_ok = True

    if receiver_stats[
        "received_packets"
    ] != NUM_BLOCKS:

        print(
            "\n[ERROR] Número incorrecto "
            "de paquetes recibidos."
        )

        tests_ok = False

    if receiver_stats[
        "lost_packets"
    ] != 0:

        print(
            "\n[ERROR] Se detectaron "
            "paquetes perdidos."
        )

        tests_ok = False

    if receiver_stats[
        "invalid_packets"
    ] != 0:

        print(
            "\n[ERROR] Se detectaron "
            "paquetes inválidos."
        )

        tests_ok = False

    if len(received_samples) != expected_samples:

        print(
            "\n[ERROR] Número incorrecto "
            "de muestras."
        )

        tests_ok = False

    if tests_ok:

        print("\n" + "=" * 60)

        print(
            "PRUEBA SUPERADA CORRECTAMENTE"
        )

        print("=" * 60)

    else:

        print("\n" + "=" * 60)

        print(
            "PRUEBA FALLIDA"
        )

        print("=" * 60)

    # --------------------------------------------------------
    # DETENER SERVIDOR
    # --------------------------------------------------------

    receiver.stop()


if __name__ == "__main__":
    main()