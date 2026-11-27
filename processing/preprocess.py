"""PDS-TR: preparación de muestras S24LE y DC blocker del firmware v0.4.0.

La señal se normaliza a float32 y el DC blocker reproduce el cálculo por
muestra del ESP32 (DC_R=0.995f). No convierte PCM a voltios ni dB SPL.
"""
from __future__ import annotations
import numpy as np

S24_MIN = -(1 << 23)
S24_MAX = (1 << 23) - 1
S24_SCALE = np.float32(1 << 23)
DC_BLOCKER_R = np.float32(0.995)


def to_normalized(samples, *, remove_dc: bool = False) -> np.ndarray:
    """Convierte muestras enteras S24 decodificadas a float32 [-1, 1)."""
    arr = np.asarray(samples)
    if arr.ndim != 1:
        raise ValueError("Se esperaba una señal mono unidimensional.")
    if arr.size == 0:
        return np.empty(0, dtype=np.float32)
    if not np.issubdtype(arr.dtype, np.integer):
        raise TypeError("Se esperaban muestras enteras S24 decodificadas.")
    if np.any(arr < S24_MIN) or np.any(arr > S24_MAX):
        raise ValueError("Hay muestras fuera del rango válido de 24 bits.")
    x = arr.astype(np.float32) / S24_SCALE
    if remove_dc:
        # Eliminación de media por bloque; no equivale al DC blocker del ESP32.
        x = x - np.float32(np.mean(x, dtype=np.float64))
    return np.asarray(x, dtype=np.float32)


class DCBlocker:
    """IIR y[n]=x[n]-x[n-1]+R*y[n-1], con estado persistente float32."""
    def __init__(self, r: float = float(DC_BLOCKER_R)):
        if not 0.0 < float(r) < 1.0:
            raise ValueError("r debe estar en el intervalo (0, 1)")
        self.r = np.float32(r)
        self.reset()

    def reset(self) -> None:
        self.x1 = np.float32(0.0)
        self.y1 = np.float32(0.0)

    def process(self, samples) -> np.ndarray:
        x = np.asarray(samples, dtype=np.float32)
        if x.ndim != 1:
            raise ValueError("Se esperaba una señal mono unidimensional.")
        if not np.all(np.isfinite(x)):
            raise ValueError("La señal contiene NaN o infinito.")
        y = np.empty(x.size, dtype=np.float32)
        for i, sample in enumerate(x):
            # Mantener redondeo float32 como en las variables float del ESP32.
            value = np.float32(np.float32(sample - self.x1) + np.float32(self.r * self.y1))
            self.x1 = np.float32(sample)
            self.y1 = value
            y[i] = value
        return y


def validate_float_signal(samples) -> np.ndarray:
    """Valida y devuelve una señal mono flotante sin modificar su escala."""
    x = np.asarray(samples, dtype=np.float32)
    if x.ndim != 1:
        raise ValueError("Se esperaba una señal mono unidimensional.")
    if not np.all(np.isfinite(x)):
        raise ValueError("La señal contiene NaN o infinito.")
    return x


def quantize_s24_normalized(samples) -> np.ndarray:
    """Modela floatToS24() del ESP32 y devuelve la señal tras S24LE.

    lroundf redondea los empates alejándose de cero; se replica explícitamente.
    """
    x = validate_float_signal(samples).astype(np.float32, copy=False)
    scaled = x.astype(np.float64) * float(1 << 23)
    rounded = np.where(scaled >= 0.0, np.floor(scaled + 0.5), np.ceil(scaled - 0.5))
    quantized = np.clip(rounded, -(1 << 23), (1 << 23) - 1).astype(np.int32)
    return quantized.astype(np.float32) / S24_SCALE
