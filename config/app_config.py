"""Configuración validada e inmutable para una sesión de PDS-TR."""
from __future__ import annotations

from dataclasses import dataclass


_VALID_PROTOCOLS = {"pds1", "pds2"}
_VALID_MODES = {"ORIGINAL", "GRAVES"}


@dataclass(frozen=True)
class AppConfig:
    """Parámetros de ejecución de PC_Python.

    ``protocol`` se normaliza a minúsculas y ``mode`` a mayúsculas para
    evitar diferencias por el uso de mayúsculas en CLI/configuración.
    """

    port: str
    protocol: str
    mode: str
    baudrate: int
    udp_telemetry: bool = False
    compare_filter: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.port, str) or not self.port.strip():
            raise ValueError("port debe ser un nombre de puerto serial no vacío")
        object.__setattr__(self, "port", self.port.strip())

        if not isinstance(self.protocol, str):
            raise TypeError("protocol debe ser str")
        protocol = self.protocol.strip().lower()
        if protocol not in _VALID_PROTOCOLS:
            raise ValueError("protocol debe ser 'pds1' o 'pds2'")
        object.__setattr__(self, "protocol", protocol)

        if isinstance(self.mode, str):
            mode = self.mode.strip().upper()
        elif isinstance(self.mode, int) and not isinstance(self.mode, bool):
            mode = {0: "ORIGINAL", 1: "GRAVES"}.get(self.mode, "")
        else:
            mode = ""
        if mode not in _VALID_MODES:
            raise ValueError("mode debe ser ORIGINAL/GRAVES o 0/1")
        object.__setattr__(self, "mode", mode)

        if isinstance(self.baudrate, bool) or not isinstance(self.baudrate, int):
            raise TypeError("baudrate debe ser int")
        if self.baudrate <= 0:
            raise ValueError("baudrate debe ser mayor que cero")

        if not isinstance(self.udp_telemetry, bool):
            raise TypeError("udp_telemetry debe ser bool")

        if not isinstance(self.compare_filter, bool):
            raise TypeError("compare_filter debe ser bool")
        if self.compare_filter and protocol != "pds2":
            raise ValueError("compare_filter solo está disponible con PDS2")
