"""
PDS-TR: análisis espectral mono para visualización.
FFT de amplitud unilateral y estimación de PSD mediante Welch.
La PSD se expresa en unidades normalizadas^2/Hz, no en V^2/Hz ni dB SPL.
"""
from __future__ import annotations
import numpy as np
from scipy.signal import welch

def amplitude_spectrum(samples, sample_rate: int = 16000,
                       n_fft: int = 1024) -> tuple[np.ndarray, np.ndarray]:
    """
    Devuelve (frecuencias_Hz, amplitud). Aplica ventana Hann y corrección de
    ganancia coherente; amplitud en escala normalizada de la señal de entrada.
    Si n_fft es mayor que el bloque, se completa con ceros.
    """
    x = np.asarray(samples, dtype=np.float64)
    if x.ndim != 1:
        raise ValueError("Se esperaba una señal mono unidimensional.")
    if x.size == 0:
        raise ValueError("No se puede calcular la FFT de un bloque vacío.")
    if sample_rate <= 0 or n_fft < 2:
        raise ValueError("sample_rate debe ser positivo y n_fft >= 2.")
    if not np.all(np.isfinite(x)):
        raise ValueError("La señal contiene NaN o infinito.")
    n = min(x.size, n_fft)
    segment = x[:n]
    window = np.hanning(n)
    window_sum = np.sum(window)
    if window_sum <= 0:
        window = np.ones(n)
        window_sum = float(n)
    spectrum = np.fft.rfft(segment * window, n=n_fft)
    amplitude = np.abs(spectrum) / window_sum
    if n_fft % 2 == 0:
        amplitude[1:-1] *= 2.0
    else:
        amplitude[1:] *= 2.0
    frequencies = np.fft.rfftfreq(n_fft, d=1.0 / sample_rate)
    return frequencies, amplitude.astype(np.float32)

def power_spectral_density(samples, sample_rate: int = 16000,
                           nperseg: int = 1024) -> tuple[np.ndarray, np.ndarray]:
    """
    Devuelve (frecuencias_Hz, PSD) con método Welch.
    La longitud de segmento se adapta a la longitud disponible.
    """
    x = np.asarray(samples, dtype=np.float64)
    if x.ndim != 1:
        raise ValueError("Se esperaba una señal mono unidimensional.")
    if x.size == 0:
        raise ValueError("No se puede calcular PSD de un bloque vacío.")
    if sample_rate <= 0 or nperseg < 2:
        raise ValueError("sample_rate debe ser positivo y nperseg >= 2.")
    if not np.all(np.isfinite(x)):
        raise ValueError("La señal contiene NaN o infinito.")
    segment_length = min(int(nperseg), x.size)
    if segment_length < 2:
        raise ValueError("Se necesitan al menos dos muestras para estimar PSD.")
    f, pxx = welch(x, fs=sample_rate, window="hann",
                   nperseg=segment_length, noverlap=segment_length // 2,
                   detrend="constant", scaling="density")
    return f, pxx.astype(np.float32)
