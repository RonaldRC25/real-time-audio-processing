"""Métricas de señal y comparación PC-ESP32 por segmentos PDS-TR.

Conserva las métricas temporales de señal en voltios (VDC, Vmin, Vmax, Vpp)
y añade un acumulador de comparación para bloques PDS2 GRAVES alineados.
Cada segmento representa un único modo y se cierra explícitamente al cambiar
el modo o al finalizar la sesión. No realiza recepción ni sincronización serial.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np

UINT32_MASK = 0xFFFFFFFF


@dataclass(frozen=True)
class SignalMetrics:
    """Métricas temporales de un bloque de señal (unidades de entrada)."""
    vdc: float
    vmin: float
    vmax: float
    vpp: float
    samples: int


class SignalMetricsCalculator:
    """Calcula VDC, Vmin, Vmax y Vpp de un array numérico no vacío."""
    @staticmethod
    def calculate(samples_v: np.ndarray) -> SignalMetrics:
        if not isinstance(samples_v, np.ndarray):
            raise TypeError("samples_v debe ser un numpy.ndarray.")
        if not np.issubdtype(samples_v.dtype, np.number):
            raise ValueError("samples_v debe contener datos numéricos.")
        if samples_v.size == 0:
            raise ValueError("No se pueden calcular métricas de un bloque vacío.")
        signal = samples_v.astype(np.float64, copy=False)
        if not np.all(np.isfinite(signal)):
            raise ValueError("samples_v contiene NaN o infinito.")
        vmin = float(np.min(signal))
        vmax = float(np.max(signal))
        return SignalMetrics(float(np.mean(signal)), vmin, vmax,
                            float(vmax - vmin), int(signal.size))


def calculate_metrics(samples_v: np.ndarray) -> SignalMetrics:
    """Función de conveniencia compatible con la API anterior."""
    return SignalMetricsCalculator.calculate(samples_v)


@dataclass(frozen=True)
class ComparisonSegmentResult:
    """Resumen final de una ventana de comparación de un solo modo."""
    segment_id: int
    mode: str
    synchronized: bool
    session_id: Optional[str]
    first_sequence: Optional[int]
    last_sequence: Optional[int]
    accepted_blocks: int
    accepted_samples: int
    rejected_blocks: int
    warmup_blocks: int
    sequence_gaps: int
    rmse: Optional[float]
    mae: Optional[float]
    max_abs_error: Optional[float]
    correlation: Optional[float]
    rms_input: Optional[float]
    rms_esp32: Optional[float]
    duration_seconds: Optional[float]
    comparison_available: bool


class ComparisonSegmentAccumulator:
    """Acumula métricas de una ventana por modo, sin mezclar segmentos.

    add_block() recibe las tres señales correspondientes al MISMO PDS2 frame:
    entrada S24 decodificada/normalizada, salida filtrada ESP32 y referencia PC.
    La asociación por sequence debe garantizarla el llamador. En ORIGINAL no
    se calcula comparación de filtro porque el canal filtrado no se transmite.

    warmup_blocks define cuántos primeros bloques válidos de cada segmento
    se excluyen de métricas (por defecto 0; no impone un descarte arbitrario).
    """
    VALID_MODES = {"ORIGINAL", "GRAVES"}

    def __init__(self, warmup_blocks: int = 0):
        if isinstance(warmup_blocks, bool) or int(warmup_blocks) < 0:
            raise ValueError("warmup_blocks debe ser un entero >= 0")
        self._warmup_blocks_config = int(warmup_blocks)
        self._segment_id = 0
        self._active = False
        self._result: Optional[ComparisonSegmentResult] = None
        self._results: list[ComparisonSegmentResult] = []
        self._reset_segment_state()

    def _reset_segment_state(self) -> None:
        self.mode: Optional[str] = None
        self.synchronized = False
        self.session_id: Optional[str] = None
        self.started_at: Optional[float] = None
        self.ended_at: Optional[float] = None
        self.first_sequence: Optional[int] = None
        self.last_sequence: Optional[int] = None
        self.accepted_blocks = 0
        self.accepted_samples = 0
        self.rejected_blocks = 0
        self.warmup_seen = 0
        self.warmup_blocks = 0  # bloques descartados como warm-up en este segmento
        self.sequence_gaps = 0
        self._input: list[np.ndarray] = []
        self._esp32: list[np.ndarray] = []
        self._pc: list[np.ndarray] = []

    @property
    def active(self) -> bool:
        return self._active

    @property
    def results(self) -> tuple[ComparisonSegmentResult, ...]:
        """Resultados de segmentos cerrados, en orden cronológico."""
        return tuple(self._results)

    def start_segment(self, mode: str, *, synchronized: bool = False,
                       session_id: Optional[str] = None,
                       timestamp: Optional[float] = None) -> int:
        mode = str(mode).strip().upper()
        if mode not in self.VALID_MODES:
            raise ValueError("mode debe ser ORIGINAL o GRAVES")
        if self._active:
            self.close_segment(timestamp=timestamp)
        self._segment_id += 1
        self._reset_segment_state()
        self.mode = mode
        self.synchronized = bool(synchronized)
        self.session_id = None if session_id is None else str(session_id)
        self.started_at = timestamp
        self._active = True
        self._result = None
        return self._segment_id

    def add_block(self, sequence: int, input_samples: np.ndarray,
                  esp32_filtered: Optional[np.ndarray] = None,
                  pc_filtered: Optional[np.ndarray] = None, *,
                  valid: bool = True, timestamp: Optional[float] = None,
                  aligned: bool = True) -> bool:
        if not self._active:
            raise RuntimeError("Debe iniciarse un segmento antes de add_block().")
        seq = int(sequence) & UINT32_MASK
        if not valid or not aligned:
            self.rejected_blocks += 1
            return False
        x = self._as_finite_1d(input_samples, "input_samples")
        if x.size == 0:
            self.rejected_blocks += 1
            return False
        if self.last_sequence is not None:
            delta = (seq - self.last_sequence) & UINT32_MASK
            if delta == 0 or delta >= 0x80000000:
                self.rejected_blocks += 1
                return False
            if delta > 1:
                self.sequence_gaps += delta - 1
        self.last_sequence = seq
        if self.first_sequence is None:
            self.first_sequence = seq
        if timestamp is not None:
            if self.started_at is None:
                self.started_at = float(timestamp)
            self.ended_at = float(timestamp)
        self.accepted_blocks += 1
        if self.warmup_seen < self._warmup_blocks_config:
            self.warmup_seen += 1
            self.warmup_blocks += 1
            return True
        if self.mode != "GRAVES":
            return True
        if esp32_filtered is None or pc_filtered is None:
            self.rejected_blocks += 1
            return False
        y_esp = self._as_finite_1d(esp32_filtered, "esp32_filtered")
        y_pc = self._as_finite_1d(pc_filtered, "pc_filtered")
        if x.size != y_esp.size or x.size != y_pc.size:
            self.rejected_blocks += 1
            return False
        self._input.append(x.copy())
        self._esp32.append(y_esp.copy())
        self._pc.append(y_pc.copy())
        self.accepted_samples += int(x.size)
        return True

    @staticmethod
    def _as_finite_1d(values: np.ndarray, name: str) -> np.ndarray:
        arr = np.asarray(values)
        if arr.ndim != 1 or not np.issubdtype(arr.dtype, np.number):
            raise ValueError(f"{name} debe ser un array numérico 1D")
        arr = arr.astype(np.float64, copy=False)
        if not np.all(np.isfinite(arr)):
            raise ValueError(f"{name} contiene NaN o infinito")
        return arr

    def close_segment(self, *, timestamp: Optional[float] = None) -> ComparisonSegmentResult:
        if not self._active:
            if self._result is None:
                raise RuntimeError("No hay segmento activo ni resultado cerrado.")
            return self._result
        if timestamp is not None:
            self.ended_at = float(timestamp)
        if self.mode == "GRAVES" and self._pc:
            x = np.concatenate(self._input)
            y = np.concatenate(self._esp32)
            ref = np.concatenate(self._pc)
            error = y - ref
            rmse = float(np.sqrt(np.mean(np.square(error))))
            mae = float(np.mean(np.abs(error)))
            max_abs = float(np.max(np.abs(error)))
            rms_input = float(np.sqrt(np.mean(np.square(x))))
            rms_esp32 = float(np.sqrt(np.mean(np.square(y))))
            if np.std(y) > 0 and np.std(ref) > 0:
                corr = float(np.corrcoef(y, ref)[0, 1])
            else:
                corr = None
            available = True
        else:
            rmse = mae = max_abs = corr = rms_input = rms_esp32 = None
            available = False
        duration = (self.ended_at - self.started_at
                    if self.started_at is not None and self.ended_at is not None
                    else None)
        self._result = ComparisonSegmentResult(
            segment_id=self._segment_id, mode=self.mode or "UNKNOWN",
            synchronized=self.synchronized, session_id=self.session_id,
            first_sequence=self.first_sequence, last_sequence=self.last_sequence,
            accepted_blocks=self.accepted_blocks,
            accepted_samples=self.accepted_samples,
            rejected_blocks=self.rejected_blocks,
            warmup_blocks=self.warmup_blocks, sequence_gaps=self.sequence_gaps,
            rmse=rmse, mae=mae, max_abs_error=max_abs, correlation=corr,
            rms_input=rms_input, rms_esp32=rms_esp32,
            duration_seconds=duration, comparison_available=available,
        )
        self._active = False
        self._results.append(self._result)
        return self._result


def calculate_comparison_metrics(input_samples: np.ndarray,
                                esp32_filtered: np.ndarray,
                                pc_filtered: np.ndarray) -> dict[str, float]:
    """Calcula métricas de comparación para arrays ya alineados y del mismo tamaño."""
    x = ComparisonSegmentAccumulator._as_finite_1d(input_samples, "input_samples")
    y = ComparisonSegmentAccumulator._as_finite_1d(esp32_filtered, "esp32_filtered")
    ref = ComparisonSegmentAccumulator._as_finite_1d(pc_filtered, "pc_filtered")
    if x.size == 0 or x.size != y.size or x.size != ref.size:
        raise ValueError("Las señales deben ser no vacías, alineadas y de igual tamaño")
    err = y - ref
    return {
        "samples": int(x.size),
        "rmse": float(np.sqrt(np.mean(err * err))),
        "mae": float(np.mean(np.abs(err))),
        "max_abs_error": float(np.max(np.abs(err))),
        "rms_input": float(np.sqrt(np.mean(x * x))),
        "rms_esp32": float(np.sqrt(np.mean(y * y))),
        "correlation": (float(np.corrcoef(y, ref)[0, 1])
                       if np.std(y) > 0 and np.std(ref) > 0 else float("nan")),
    }
