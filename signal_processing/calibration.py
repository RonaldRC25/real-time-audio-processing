"""
Conversión de muestras de audio S24LE a amplitud digital normalizada.

IMPORTANTE:
- El INMP441 es un micrófono digital; sus muestras no son lecturas ADC en voltios.
- Esta función normaliza el rango digital, no calibra presión acústica ni voltios.
- Para obtener SPL o presión sonora se requiere calibración acústica independiente.
"""

import numpy as np

S24_MIN = -(1 << 23)
S24_MAX = (1 << 23) - 1
S24_SCALE = float(1 << 23)


def samples_to_normalized(samples: np.ndarray) -> np.ndarray:
    """Convierte muestras S24 con signo a float32 aproximadamente en [-1, 1)."""
    arr = np.asarray(samples)
    if arr.size == 0:
        return np.empty(0, dtype=np.float32)
    if not np.issubdtype(arr.dtype, np.integer):
        raise TypeError("Se esperaban muestras enteras S24 decodificadas.")
    if np.any(arr < S24_MIN) or np.any(arr > S24_MAX):
        raise ValueError("Hay muestras fuera del rango válido de 24 bits.")
    return arr.astype(np.float32) / S24_SCALE


def samples_to_volts(samples: np.ndarray) -> np.ndarray:
    """No disponible sin una calibración física específica del sistema."""
    raise NotImplementedError(
        "El INMP441 entrega audio digital. No conviertas las muestras a voltios "
        "sin definir y validar una calibración física apropiada."
    )
