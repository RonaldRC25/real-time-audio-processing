
"""
PDS-TR — configuración centralizada de logging.

Uso:
    from utils.logger import setup_logging, get_logger

    setup_logging()
    logger = get_logger(__name__)
"""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional


DEFAULT_LOG_LEVEL = logging.INFO
DEFAULT_LOG_DIR = Path("logs")
DEFAULT_LOG_FILE = "pds_tr.log"

LOG_FORMAT = (
    "%(asctime)s | %(levelname)-8s | "
    "%(name)s | %(message)s"
)

DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def _resolve_level(level: int | str) -> int:
    """Convierte INFO, DEBUG, WARNING, etc. a nivel logging."""
    if isinstance(level, int):
        return level

    name = str(level).strip().upper()
    resolved = logging.getLevelName(name)

    if not isinstance(resolved, int):
        raise ValueError(f"Nivel de logging inválido: {level}")

    return resolved


def setup_logging(
    level: int | str = DEFAULT_LOG_LEVEL,
    log_dir: str | Path = DEFAULT_LOG_DIR,
    log_file: str = DEFAULT_LOG_FILE,
    console: bool = True,
    file_logging: bool = True,
    max_bytes: int = 2_000_000,
    backup_count: int = 3,
) -> logging.Logger:
    """
    Configura los handlers del logger raíz.

    La configuración es idempotente: si se invoca más de una vez,
    no agrega handlers duplicados creados por esta función.
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes debe ser mayor que cero")

    if backup_count < 0:
        raise ValueError("backup_count no puede ser negativo")

    numeric_level = _resolve_level(level)
    root_logger = logging.getLogger()
    root_logger.setLevel(numeric_level)

    formatter = logging.Formatter(
        fmt=LOG_FORMAT,
        datefmt=DATE_FORMAT,
    )

    # Identificadores propios para no eliminar handlers ajenos.
    owned_handlers = [
        handler
        for handler in root_logger.handlers
        if getattr(handler, "_pds_tr_handler", False)
    ]

    for handler in owned_handlers:
        root_logger.removeHandler(handler)
        handler.close()

    if console:
        console_handler = logging.StreamHandler()
        console_handler.setLevel(numeric_level)
        console_handler.setFormatter(formatter)
        console_handler._pds_tr_handler = True
        root_logger.addHandler(console_handler)

    if file_logging:
        directory = Path(log_dir)
        directory.mkdir(parents=True, exist_ok=True)

        file_path = directory / log_file

        file_handler = RotatingFileHandler(
            filename=file_path,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )

        file_handler.setLevel(numeric_level)
        file_handler.setFormatter(formatter)
        file_handler._pds_tr_handler = True

        root_logger.addHandler(file_handler)

    root_logger.info(
        "Logging configurado | nivel=%s | archivo=%s",
        logging.getLevelName(numeric_level),
        str(Path(log_dir) / log_file) if file_logging else "desactivado",
    )

    return root_logger


def get_logger(name: Optional[str] = None) -> logging.Logger:
    """Obtiene un logger con nombre para un módulo."""
    if not name:
        name = "PDS-TR"

    return logging.getLogger(name)


def shutdown_logging() -> None:
    """Cierra los handlers creados por setup_logging()."""
    root_logger = logging.getLogger()

    for handler in list(root_logger.handlers):
        if getattr(handler, "_pds_tr_handler", False):
            root_logger.removeHandler(handler)
            handler.close()
