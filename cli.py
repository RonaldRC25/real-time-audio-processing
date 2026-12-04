"""Interfaz de línea de comandos para el monitor PDS-TR."""
from __future__ import annotations

import argparse
from typing import Optional

from config.app_config import AppConfig
from config.settings import SERIAL_BAUDRATE, SERIAL_PORT, PDS2_SERIAL_BAUDRATE


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="app.py",
        description=(
            "PDS-TR: monitor PDS1/PDS2 por USB-serial con telemetría UDP "
            "opcional. PDS2 v0.4.0 ejecuta el handshake de protocolo automáticamente."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        epilog=(
            "Ejemplos:\n"
            "  python app.py --protocol pds1 --port COM6\n"
            "  python app.py --protocol pds2 --port /dev/ttyUSB0\n"
            "  python app.py --protocol pds2 --port /dev/cu.usbmodemXXXX\n"
            "  python app.py --protocol pds2 --mode graves\n"
            "  python app.py --protocol pds2  # handshake obligatorio del firmware\n"
        ),
    )
    parser.add_argument("--port", default=SERIAL_PORT, metavar="PUERTO",
                        help="Puerto serial: COMx en Windows, /dev/tty* en Linux o /dev/cu.* en macOS.")
    parser.add_argument("--protocol", choices=("pds1", "pds2"), default="pds1",
                        help="Protocolo de audio: PDS1 legacy o PDS2.")
    parser.add_argument("--mode", choices=("original", "graves"), default="graves",
                        help="Modo inicial solicitado para PDS2.")
    parser.add_argument("--baud", type=int, default=None, metavar="BAUD",
                        help="Baudrate serial; por defecto 921600 para PDS1 y 1500000 para PDS2.")
    parser.add_argument("--udp-telemetry", action="store_true",
                        help="Activa la consola separada para reportes UDP.")
    parser.add_argument(
        "--compare-filter",
        action="store_true",
        help=(
            "Calcula en PC DC blocker + Butterworth y compara con el canal "
            "filtrado ESP32. Requiere PDS2 y cierre serial íntegro."
        ),
    )
    return parser


def parse_args(argv: Optional[list[str]] = None) -> AppConfig:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.baud is not None and args.baud <= 0:
        parser.error("--baud debe ser un entero positivo.")
    if not args.port or not args.port.strip():
        parser.error("--port no puede estar vacío.")
    if args.compare_filter and args.protocol != "pds2":
        parser.error("--compare-filter solo está disponible con --protocol pds2.")
    baudrate = args.baud
    if baudrate is None:
        baudrate = PDS2_SERIAL_BAUDRATE if args.protocol == "pds2" else SERIAL_BAUDRATE
    return AppConfig(
        port=args.port,
        protocol=args.protocol,
        mode=args.mode.upper(),
        baudrate=baudrate,
        udp_telemetry=args.udp_telemetry,
        compare_filter=args.compare_filter,
    )


def main() -> None:
    config = parse_args()
    from application import Application
    Application(config).run()


if __name__ == "__main__":
    main()
