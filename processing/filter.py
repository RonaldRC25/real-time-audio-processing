"""Filtro Butterworth PDS-TR, réplica float32 del fir_bass_filter.h.

Fs=16 kHz, fc=350 Hz, orden 4, 2 biquads Direct Form II Transposed.
El estado persiste entre bloques y se reinicia en cambios ORIGINAL/GRAVES,
como hace el firmware cuando recibe 'o' o 'g'.
"""
from __future__ import annotations
import numpy as np

SAMPLE_RATE_HZ = 16000
CUTOFF_HZ = 350.0
ORDER = 4
# [b0,b1,b2,a1,a2], copiados del fir_bass_filter.h del firmware v0.4.0.
COEFFS = np.array([
    [1.8752829218e-05, 3.7505658436e-05, 1.8752829218e-05,
     -1.7585378618, 7.7527992235e-01],
    [1.0, 2.0, 1.0, -1.8824380255, 9.0035967056e-01],
], dtype=np.float32)


class ButterworthLowPass:
    """Pasa-bajos mono; reproduce la aritmética float32 del firmware."""
    def __init__(self, sample_rate: int = SAMPLE_RATE_HZ,
                 cutoff_hz: float = CUTOFF_HZ):
        if sample_rate != SAMPLE_RATE_HZ or not np.isclose(cutoff_hz, CUTOFF_HZ):
            raise ValueError("Coeficientes fijados para Fs=16000 Hz y fc=350 Hz.")
        self.sample_rate = int(sample_rate)
        self.cutoff_hz = float(cutoff_hz)
        self.reset()

    def reset(self) -> None:
        self.z1 = np.zeros(2, dtype=np.float32)
        self.z2 = np.zeros(2, dtype=np.float32)

    def process(self, samples) -> np.ndarray:
        x = np.asarray(samples, dtype=np.float32)
        if x.ndim != 1:
            raise ValueError("Se esperaba una señal mono unidimensional.")
        if not np.all(np.isfinite(x)):
            raise ValueError("La señal contiene NaN o infinito.")
        yout = np.empty(x.size, dtype=np.float32)
        for n, sample in enumerate(x):
            y = np.float32(sample)
            for section, c in enumerate(COEFFS):
                # Orden de operaciones equivalente al C++ del firmware.
                out = np.float32(np.float32(c[0] * y) + self.z1[section])
                z1_new = np.float32(np.float32(c[1] * y) - np.float32(c[3] * out))
                z1_new = np.float32(z1_new + self.z2[section])
                z2_new = np.float32(np.float32(c[2] * y) - np.float32(c[4] * out))
                self.z1[section] = z1_new
                self.z2[section] = z2_new
                y = out
            yout[n] = y
        return yout


def lowpass(samples) -> np.ndarray:
    """Filtra un bloque aislado desde estado cero; usar instancia en streaming."""
    return ButterworthLowPass().process(samples)
