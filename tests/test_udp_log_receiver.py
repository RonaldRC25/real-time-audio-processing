
"""Prueba local del receptor UDP sin necesitar el ESP32.

Ejecutar desde la raíz del proyecto:
python tests/test_udp_log_receiver.py --self-test --duration 5
"""
from __future__ import annotations

import argparse
import logging
import socket
import sys
import time
from pathlib import Path

# Permite importar módulos del proyecto al ejecutar este archivo.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from network.udp_log_receiver import UDPLogReceiver


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Prueba del receptor UDP de logs PDS-TR"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5001)
    parser.add_argument("--duration", type=float, default=5.0)
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Envía un datagrama de prueba al receptor local",
    )
    args = parser.parse_args()

    if args.duration <= 0:
        parser.error("--duration debe ser mayor que cero")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    receiver = UDPLogReceiver(
        host=args.host,
        port=args.port,
    )

    try:
        receiver.start()

        if args.self_test:
            # En esta prueba el receptor debe escuchar en localhost.
            if args.host not in ("127.0.0.1", "0.0.0.0"):
                parser.error(
                    "--self-test requiere --host 127.0.0.1 o 0.0.0.0"
                )

            with socket.socket(
                socket.AF_INET, socket.SOCK_DGRAM
            ) as sender:
                sender.sendto(
                    b"PDS-TR TEST UDP logs OK",
                    ("127.0.0.1", args.port),
                )

        deadline = time.monotonic() + args.duration

        while time.monotonic() < deadline:
            time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
            print("UDP stats:", receiver.statistics())

    except KeyboardInterrupt:
        print("\nPrueba interrumpida por el usuario.")

    except OSError as exc:
        print(f"ERROR de socket: {exc}")
        return 1

    finally:
        receiver.stop()

    stats = receiver.statistics()
    print("\n========== RESUMEN UDP ==========")
    for key, value in stats.items():
        print(f"{key:30}: {value}")

    if (
        stats["socket_errors"]
        or stats["decode_errors"]
        or stats["oversize_messages"]
    ):
        print("RESULTADO: prueba con errores")
        return 1

    if args.self_test:
        if stats["packets_received"] < 1:
            print("RESULTADO: no se recibió el datagrama de prueba")
            return 2

        if stats["last_message"] != "PDS-TR TEST UDP logs OK":
            print("RESULTADO: el mensaje recibido no coincide")
            return 3

    print("RESULTADO: prueba UDP superada")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
