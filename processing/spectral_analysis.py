"""
PDS-TR — análisis espectral mediante ventana deslizante.

Recibe bloques de audio del consumidor de application.py; no accede al puerto
serial ni dibuja gráficos. Mantiene las últimas 1024 muestras reales, actualiza
el historial en saltos de 160 muestras, aplica Hann y calcula FFT/PSD.

A Fs=16 kHz:
- Ventana: 1024 muestras = 64 ms.
- Hop: 160 muestras = 10 ms.
- Primera salida espectral: después de acumular 1024 muestras.
- FFT: 1024 muestras reales, sin zero-padding.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
from scipy.signal import welch


@dataclass(frozen=True)
class SpectralFrame:
    frequencies_hz: np.ndarray
    input_amplitude: np.ndarray
    output_amplitude: Optional[np.ndarray]
    psd_frequencies_hz: np.ndarray
    input_psd: np.ndarray
    output_psd: Optional[np.ndarray]
    window_samples: int
    hop_samples: int
    sample_rate: int
    window_duration_s: float
    update_period_s: float
    samples_received: int
    output_available: bool


class SlidingSpectrumAnalyzer:
    """Analizador de espectro con historial deslizante Input/Output."""

    def __init__(
        self,
        sample_rate: int = 16_000,
        block_samples: int = 160,
        window_samples: int = 1024,
        hop_samples: int = 160,
        psd_nperseg: int = 512,
        psd_noverlap: int = 256,
    ) -> None:
        if min(sample_rate, block_samples, window_samples, hop_samples) <= 0:
            raise ValueError("Fs, bloque, ventana y hop deben ser positivos.")
        if window_samples < block_samples:
            raise ValueError("window_samples debe ser >= block_samples.")
        if hop_samples != block_samples:
            raise ValueError(
                "Esta versión espera un bloque por desplazamiento: "
                "hop_samples debe ser igual a block_samples."
            )
        if not 2 <= psd_nperseg <= window_samples:
            raise ValueError("psd_nperseg debe estar entre 2 y window_samples.")
        if not 0 <= psd_noverlap < psd_nperseg:
            raise ValueError("psd_noverlap debe estar entre 0 y psd_nperseg-1.")

        self.fs = int(sample_rate)
        self.block_samples = int(block_samples)
        self.window_samples = int(window_samples)
        self.hop_samples = int(hop_samples)
        self.psd_nperseg = int(psd_nperseg)
        self.psd_noverlap = int(psd_noverlap)
        self._hann = np.hanning(self.window_samples)
        self._hann_sum = float(np.sum(self._hann))
        if self._hann_sum <= 0:
            raise ValueError("La ventana Hann no tiene una suma válida.")

        self.reset()

    @staticmethod
    def _validate_block(block: np.ndarray, name: str) -> np.ndarray:
        values = np.asarray(block, dtype=np.float64)
        if values.ndim != 1 or values.size == 0:
            raise ValueError(f"{name} debe ser un bloque mono no vacío.")
        if not np.all(np.isfinite(values)):
            raise ValueError(f"{name} contiene NaN o infinitos.")
        return values

    def reset(self) -> None:
        """Vacía los historiales; usar al iniciar sesión o cambiar de modo."""
        self._input = np.empty(0, dtype=np.float64)
        self._output = np.empty(0, dtype=np.float64)
        self._output_available = False
        self._samples_received = 0

    def _append(self, history: np.ndarray, block: np.ndarray) -> np.ndarray:
        joined = np.concatenate((history, block))
        return joined[-self.window_samples:]

    def process_block(
        self,
        input_block: np.ndarray,
        output_block: Optional[np.ndarray] = None,
    ) -> Optional[SpectralFrame]:
        """
        Añade un bloque. Devuelve None hasta disponer de una ventana completa.

        Pasa output_block=None en modo ORIGINAL. Para cambiar de ORIGINAL a
        GRAVES (o viceversa), llama reset() antes de procesar el nuevo modo.
        """
        x = self._validate_block(input_block, "input_block")
        if x.size != self.block_samples:
            raise ValueError(
                f"Se esperaban {self.block_samples} muestras; recibidas {x.size}."
            )

        y = None
        if output_block is not None:
            y = self._validate_block(output_block, "output_block")
            if y.size != x.size:
                raise ValueError("Input y Output deben tener el mismo tamaño.")

        self._input = self._append(self._input, x)
        if y is None:
            self._output = np.empty(0, dtype=np.float64)
            self._output_available = False
        else:
            self._output = self._append(self._output, y)
            self._output_available = True

        self._samples_received += x.size

        if self._input.size < self.window_samples:
            return None
        if self._output_available and self._output.size < self.window_samples:
            return None

        input_window = self._input.copy()
        output_window = self._output.copy() if self._output_available else None

        frequencies = np.fft.rfftfreq(self.window_samples, d=1.0 / self.fs)
        input_amplitude = self._amplitude_spectrum(input_window)
        output_amplitude = (
            self._amplitude_spectrum(output_window)
            if output_window is not None else None
        )

        psd_frequencies, input_psd = self._welch_psd(input_window)
        output_psd = (
            self._welch_psd(output_window)[1]
            if output_window is not None else None
        )

        return SpectralFrame(
            frequencies_hz=frequencies,
            input_amplitude=input_amplitude,
            output_amplitude=output_amplitude,
            psd_frequencies_hz=psd_frequencies,
            input_psd=input_psd,
            output_psd=output_psd,
            window_samples=self.window_samples,
            hop_samples=self.hop_samples,
            sample_rate=self.fs,
            window_duration_s=self.window_samples / self.fs,
            update_period_s=self.hop_samples / self.fs,
            samples_received=int(self._samples_received),
            output_available=output_window is not None,
        )

    def _amplitude_spectrum(self, signal: np.ndarray) -> np.ndarray:
        spectrum = np.abs(
            np.fft.rfft(signal * self._hann, n=self.window_samples)
        ) / self._hann_sum

        # Espectro unilateral: no duplicar DC ni Nyquist.
        if self.window_samples % 2 == 0:
            spectrum[1:-1] *= 2.0
        else:
            spectrum[1:] *= 2.0
        return spectrum

    def _welch_psd(self, signal: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        return welch(
            signal,
            fs=self.fs,
            window="hann",
            nperseg=self.psd_nperseg,
            noverlap=self.psd_noverlap,
            detrend="constant",
            scaling="density",
        )

    @property
    def buffered_samples(self) -> int:
        return int(self._input.size)

    @property
    def ready(self) -> bool:
        return self._input.size >= self.window_samples

    @property
    def window_duration_s(self) -> float:
        return self.window_samples / self.fs

    @property
    def update_period_s(self) -> float:
        return self.hop_samples / self.fs
