"""
PDS-TR - Unidad I
Conversión y calibración de muestras ADC -> voltios.

Este módulo solo realiza la conversión/calibración. No implementa TCP,
Ring Buffer, filtrado, FFT ni visualización.

Modelo lineal:
    V = ADC * slope + offset

La escala nominal incluida es solo para pruebas. La calibración final
debe determinarse experimentalmente con el hardware.
"""
from __future__ import annotations

from dataclasses import dataclass
import numpy as np


@dataclass(frozen=True)
class CalibrationConfig:
    """Parámetros de la conversión ADC -> voltios."""
    adc_max: int = 4095
    v_full_scale: float = 3.3
    slope: float | None = None
    offset: float = 0.0

    def __post_init__(self) -> None:
        if self.adc_max <= 0:
            raise ValueError("adc_max debe ser mayor que cero.")
        if self.v_full_scale <= 0:
            raise ValueError("v_full_scale debe ser mayor que cero.")
        if self.slope is not None and self.slope <= 0:
            raise ValueError("slope debe ser mayor que cero.")

    @property
    def effective_slope(self) -> float:
        """Pendiente efectiva en V/código."""
        if self.slope is not None:
            return self.slope
        return self.v_full_scale / self.adc_max


class ADCCalibrator:
    """Convierte bloques de códigos ADC a voltios."""

    def __init__(self, config: CalibrationConfig | None = None):
        self.config = config or CalibrationConfig()

    def to_voltage(
        self,
        samples: np.ndarray,
        *,
        clip_to_adc_range: bool = True,
    ) -> np.ndarray:
        """
        Convierte un array ADC a voltios.

        Parameters
        ----------
        samples : numpy.ndarray
            Códigos ADC.
        clip_to_adc_range : bool
            Limita los códigos al intervalo [0, adc_max].

        Returns
        -------
        numpy.ndarray
            Señal en voltios, dtype float32.
        """
        if not isinstance(samples, np.ndarray):
            raise TypeError("samples debe ser un numpy.ndarray.")
        if not np.issubdtype(samples.dtype, np.number):
            raise ValueError("samples debe contener datos numéricos.")

        adc = samples.astype(np.float32, copy=False)

        if clip_to_adc_range:
            adc = np.clip(adc, 0.0, float(self.config.adc_max))

        voltage = (
            adc * self.config.effective_slope
            + self.config.offset
        )

        return voltage.astype(np.float32, copy=False)

    def to_voltage_scalar(self, sample: int | float) -> float:
        """Convierte una muestra ADC individual a voltios."""
        adc = float(np.clip(sample, 0.0, self.config.adc_max))
        return float(
            adc * self.config.effective_slope + self.config.offset
        )

    def with_two_point_calibration(
        self,
        adc1: float,
        voltage1: float,
        adc2: float,
        voltage2: float,
    ) -> "ADCCalibrator":
        """
        Devuelve un nuevo calibrador usando dos puntos medidos.

        Modelo:
            V = slope * ADC + offset
        """
        if adc1 == adc2:
            raise ValueError("adc1 y adc2 deben ser diferentes.")

        slope = (voltage2 - voltage1) / (adc2 - adc1)
        offset = voltage1 - slope * adc1

        if slope <= 0:
            raise ValueError("La pendiente calculada debe ser positiva.")

        config = CalibrationConfig(
            adc_max=self.config.adc_max,
            v_full_scale=self.config.v_full_scale,
            slope=float(slope),
            offset=float(offset),
        )
        return ADCCalibrator(config)

    @property
    def slope(self) -> float:
        return self.config.effective_slope

    @property
    def offset(self) -> float:
        return self.config.offset


def calibrate_samples(
    samples: np.ndarray,
    *,
    adc_max: int = 4095,
    v_full_scale: float = 3.3,
    slope: float | None = None,
    offset: float = 0.0,
) -> np.ndarray:
    """Función de conveniencia para convertir ADC -> voltios."""
    config = CalibrationConfig(
        adc_max=adc_max,
        v_full_scale=v_full_scale,
        slope=slope,
        offset=offset,
    )
    return ADCCalibrator(config).to_voltage(samples)


if __name__ == "__main__":
    samples = np.array([0, 1024, 2048, 3072, 4095], dtype=np.uint16)
    calibrator = ADCCalibrator()

    print("Prueba calibration.py")
    print("-" * 40)
    print("ADC     :", samples)
    print("Voltaje :", calibrator.to_voltage(samples), "V")
    print(f"Pendiente: {calibrator.slope:.9f} V/código")
    print(f"Offset   : {calibrator.offset:.6f} V")
    print()
    print("NOTA: escala nominal; debe validarse experimentalmente.")