"""
Prueba aislada del receptor USB serial, sin GUI ni calibración.

Ejecutar desde la raíz de PC_Python:
    python test_serial_receiver.py --port COM5

Cambia COM5 por el puerto real del ESP32.
"""

import argparse
import logging
import time

from buffer.ring_buffer import RingBuffer
from config.settings import RING_BUFFER_SAMPLES
from network.serial_receiver import SerialReceiver


def main() -> int:
    parser = argparse.ArgumentParser(description="Prueba del receptor serial PDS-TR")
    parser.add_argument("--port", required=True, help="Puerto serial, por ejemplo COM5")
    parser.add_argument("--baud", type=int, default=921600, help="Baud rate (default: 921600)")
    parser.add_argument("--duration", type=float, default=30.0, help="Duración en segundos")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    ring_buffer = RingBuffer(RING_BUFFER_SAMPLES)
    receiver = SerialReceiver(
        ring_buffer=ring_buffer,
        port=args.port,
        baudrate=args.baud,
    )

    try:
        receiver.start()
        start = time.monotonic()
        print(f"Prueba serial durante {args.duration:.1f} s. Ctrl+C para detener.")
        while time.monotonic() - start < args.duration:
            time.sleep(2.0)
            stats = receiver.statistics()
            print("\n--- ESTADÍSTICAS SERIAL ---")
            print(f"Paquetes recibidos : {stats['received_packets']}")
            print(f"Paquetes perdidos  : {stats['lost_packets']}")
            print(f"Fuera de orden     : {stats['out_of_order_packets']}")
            print(f"Cabeceras inválidas: {stats['invalid_headers']}")
            print(f"Bytes resincroniz. : {stats['resync_bytes']}")
            print(f"Errores serial     : {stats['serial_errors']}")
            print(f"Muestras recibidas : {stats['total_samples']}")
            print(f"Buffer disponible  : {stats['ring_buffer']['available']}")
            print(f"Buffer sobrescrito : {stats['ring_buffer']['total_overwritten']}")
            print(f"Última secuencia   : {stats['last_sequence']}")
    except KeyboardInterrupt:
        print("\nPrueba interrumpida por el usuario.")
    finally:
        receiver.stop()

    final_stats = receiver.statistics()
    print("\n=== RESUMEN FINAL ===")
    for key in (
        "received_packets", "lost_packets", "out_of_order_packets",
        "invalid_headers", "invalid_packets", "resync_bytes",
        "total_samples", "total_bytes", "serial_errors",
        "sample_rate_mismatches", "last_sequence",
    ):
        print(f"{key}: {final_stats[key]}")

    if final_stats["received_packets"] == 0:
        print(
            "\nNo se recibieron tramas válidas. Verifica puerto COM, "
            "baud rate, firmware cargado y que ningún monitor serial esté abierto."
        )
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
