"""
PDS-TR: preparación de audio S24LE recibido desde el ESP32.
No convierte las muestras del INMP441 a voltios ni a dB SPL.
"""
from __future__ import annotations
import numpy as np

S24_MIN = -(1 << 23)
S24_MAX = (1 << 23) - 1
S24_SCALE = float(1 << 23)

def to_normalized(samples, *, remove_dc: bool = False) -> np.ndarray:
    """
    Convierte muestras enteras S24 decodificadas a float32 en [-1, 1).
    Si remove_dc=True, elimina la media del bloque (opcional; altera el contenido
    de muy baja frecuencia, así que dejar desactivado para comparaciones fieles).
    """
    arr = np.asarray(samples)
    if arr.ndim != 1:
        raise ValueError("Se esperaba una señal mono unidimensional.")
    if arr.size == 0:
        return np.empty(0, dtype=np.float32)
    if not np.issubdtype(arr.dtype, np.integer):
        raise TypeError("Se esperaban muestras enteras S24 decodificadas.")
    if np.any(arr < S24_MIN) or np.any(arr > S24_MAX):
        raise ValueError("Hay muestras fuera del rango válido de 24 bits.")
    x = arr.astype(np.float32) / np.float32(S24_SCALE)
    if remove_dc:
        x = x - np.mean(x, dtype=np.float64).astype(np.float32)
    return np.asarray(x, dtype=np.float32)

def validate_float_signal(samples) -> np.ndarray:
    """Valida y devuelve una señal mono flotante sin modificar su escala."""
    x = np.asarray(samples, dtype=np.float32)
    if x.ndim != 1:
        raise ValueError("Se esperaba una señal mono unidimensional.")
    if not np.all(np.isfinite(x)):
        raise ValueError("La señal contiene NaN o infinito.")
    return x
