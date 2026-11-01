"""
PDS-TR: Butterworth pasa-bajos idéntico en respuesta al fir_bass_filter.h.
Fs=16 kHz, fc=350 Hz, orden 4, dos secciones SOS.
Python usa float64 para el cálculo; el firmware usa float32, por lo que puede
haber diferencias numéricas pequeñas. El estado se conserva entre bloques.
"""
from __future__ import annotations
import numpy as np
from scipy.signal import sosfilt

SAMPLE_RATE_HZ = 16000
CUTOFF_HZ = 350.0
ORDER = 4

# Filas en formato SciPy SOS: [b0, b1, b2, a0, a1, a2].
# Los valores proceden del archivo fir_bass_filter.h del usuario.
SOS = np.array([
    [1.8752829218e-05, 3.7505658436e-05, 1.8752829218e-05,
     1.0, -1.7585378618, 7.7527992235e-01],
    [1.0, 2.0, 1.0, 1.0, -1.8824380255, 9.0035967056e-01],
], dtype=np.float64)

class ButterworthLowPass:
    """Filtro pasa-bajos con estado persistente entre llamadas."""

    def __init__(self, sample_rate: int = SAMPLE_RATE_HZ,
                 cutoff_hz: float = CUTOFF_HZ):
        if sample_rate != SAMPLE_RATE_HZ or not np.isclose(cutoff_hz, CUTOFF_HZ):
            raise ValueError(
                "Los coeficientes fijados corresponden a Fs=16000 Hz y fc=350 Hz."
            )
        self.sample_rate = int(sample_rate)
        self.cutoff_hz = float(cutoff_hz)
        self.reset()

    def reset(self) -> None:
        """Reinicia los estados; llamar al inicio de una captura, no por bloque."""
        self.zi = np.zeros((SOS.shape[0], 2), dtype=np.float64)

    def process(self, samples) -> np.ndarray:
        """Filtra un bloque mono y devuelve float32, conservando el estado."""
        x = np.asarray(samples, dtype=np.float64)
        if x.ndim != 1:
            raise ValueError("Se esperaba una señal mono unidimensional.")
        if not np.all(np.isfinite(x)):
            raise ValueError("La señal contiene NaN o infinito.")
        if x.size == 0:
            return np.empty(0, dtype=np.float32)
        y, self.zi = sosfilt(SOS, x, zi=self.zi)
        return y.astype(np.float32)

# Alias funcional para llamadas simples; cada llamada filtra desde estado cero.
def lowpass(samples) -> np.ndarray:
    """Filtra un bloque aislado. Para audio continuo, usa una instancia persistente."""
    return ButterworthLowPass().process(samples)
