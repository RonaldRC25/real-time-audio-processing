"""
PDS-TR - Unidad I
Métricas básicas de la señal adquirida.

Responsabilidad:
    Calcular métricas temporales sobre un bloque de muestras ya
    convertido a voltios por signal/calibration.py.

Métricas implementadas:
    - VDC  : valor medio de la señal
    - Vmin : mínimo
    - Vmax : máximo
    - Vpp  : valor pico a pico

Este módulo NO realiza:
    - recepción TCP
    - gestión del Ring Buffer
    - calibración ADC -> voltios
    - filtrado digital
    - FFT
    - visualización

Flujo:
    ADC -> calibration.py -> metrics.py -> realtime_plot.py
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class SignalMetrics:
    """Conjunto de métricas temporales de un bloque de señal."""

    vdc: float
    vmin: float
    vmax: float
    vpp: float
    samples: int


class SignalMetricsCalculator:
    """Calcula métricas temporales de una señal expresada en voltios."""

    @staticmethod
    def calculate(samples_v: np.ndarray) -> SignalMetrics:
        """
        Calcula VDC, Vmin, Vmax y Vpp.

        Parameters
        ----------
        samples_v : numpy.ndarray
            Array numérico con muestras expresadas en voltios.

        Returns
        -------
        SignalMetrics
            Métricas calculadas sobre el bloque.

        Raises
        ------
        TypeError
            Si samples_v no es numpy.ndarray.
        ValueError
            Si el array está vacío o no es numérico.
        """
        if not isinstance(samples_v, np.ndarray):
            raise TypeError("samples_v debe ser un numpy.ndarray.")

        if not np.issubdtype(samples_v.dtype, np.number):
            raise ValueError("samples_v debe contener datos numéricos.")

        if samples_v.size == 0:
            raise ValueError("No se pueden calcular métricas de un bloque vacío.")

        signal = samples_v.astype(np.float32, copy=False)

        vdc = float(np.mean(signal))
        vmin = float(np.min(signal))
        vmax = float(np.max(signal))
        vpp = vmax - vmin

        return SignalMetrics(
            vdc=vdc,
            vmin=vmin,
            vmax=vmax,
            vpp=float(vpp),
            samples=int(signal.size),
        )


def calculate_metrics(samples_v: np.ndarray) -> SignalMetrics:
    """
    Función de conveniencia para calcular métricas de un bloque.

    Ejemplo
    -------
    metrics = calculate_metrics(voltage_block)

    print(metrics.vdc)
    print(metrics.vpp)
    """
    return SignalMetricsCalculator.calculate(samples_v)


if __name__ == "__main__":
    # Prueba independiente del módulo.
    test_signal = np.array(
        [1.60, 1.70, 1.55, 1.80, 1.65],
        dtype=np.float32,
    )

    metrics = calculate_metrics(test_signal)

    print("Prueba metrics.py")
    print("-" * 40)
    print(f"Muestras : {metrics.samples}")
    print(f"VDC      : {metrics.vdc:.4f} V")
    print(f"Vmin     : {metrics.vmin:.4f} V")
    print(f"Vmax     : {metrics.vmax:.4f} V")
    print(f"Vpp      : {metrics.vpp:.4f} V")
