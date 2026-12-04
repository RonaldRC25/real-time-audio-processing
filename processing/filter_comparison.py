"""Compara el filtro PC con el canal GRAVES recibido del ESP32."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Optional

import numpy as np

from processing.filter import ButterworthLowPass
from processing.preprocess import DCBlocker, quantize_s24_normalized, to_normalized
from protocol.pds2 import AudioFrame, MODE_GRAVES

UINT32_MASK = 0xFFFFFFFF
UINT32_HALF_RANGE = 0x80000000


@dataclass(frozen=True)
class FilterComparisonSummary:
    comparable: bool
    reason: Optional[str]
    frames: int
    samples: int
    warmup_frames: int
    sequence_gaps: int
    rmse: Optional[float]
    mae: Optional[float]
    max_abs_error: Optional[float]
    correlation: Optional[float]


class FirmwareFilterComparator:
    """Genera en PC la referencia DC-blocker + Butterworth del firmware.

    El DC blocker se alimenta con todos los frames, incluso en ORIGINAL,
    porque el firmware mantiene su estado entre cambios de modo. La referencia
    Butterworth se reinicia al cambiar de modo, igual que en el ESP32.
    """

    def __init__(
        self, sample_rate: int = 16_000, warmup_blocks: int = 20
    ) -> None:
        if isinstance(warmup_blocks, bool) or not isinstance(warmup_blocks, int):
            raise TypeError("warmup_blocks debe ser int")
        if warmup_blocks < 0:
            raise ValueError("warmup_blocks debe ser >= 0")
        self._dc_blocker = DCBlocker()
        self._butterworth = ButterworthLowPass(sample_rate=sample_rate)
        self._warmup_remaining = warmup_blocks
        self._warmup_frames = 0
        self._last_sequence: Optional[int] = None
        self._last_mode: Optional[int] = None
        self._invalid_reason: Optional[str] = None
        self._sequence_gaps = 0
        self._frames = 0
        self._samples = 0
        self._sum_sq_error = 0.0
        self._sum_abs_error = 0.0
        self._max_abs_error = 0.0
        self._sum_esp32 = 0.0
        self._sum_pc = 0.0
        self._sum_esp32_sq = 0.0
        self._sum_pc_sq = 0.0
        self._sum_product = 0.0

    def _invalidate(self, reason: str) -> None:
        if self._invalid_reason is None:
            self._invalid_reason = reason

    def _check_sequence(
        self, sequence: int, initial_sequence: Optional[int]
    ) -> None:
        sequence &= UINT32_MASK
        if self._last_sequence is None:
            if initial_sequence is None:
                self._invalidate("no se recibió initial_sequence de SYNC_OK")
            else:
                delta = (sequence - (int(initial_sequence) & UINT32_MASK)) & UINT32_MASK
                if delta:
                    if delta < UINT32_HALF_RANGE:
                        self._sequence_gaps += delta
                        self._invalidate(
                            f"faltan {delta} frames al inicio del flujo"
                        )
                    else:
                        self._invalidate("secuencia inicial anterior a SYNC_OK")
        else:
            delta = (sequence - self._last_sequence) & UINT32_MASK
            if delta != 1:
                if 1 < delta < UINT32_HALF_RANGE:
                    self._sequence_gaps += delta - 1
                    self._invalidate(
                        f"hay {delta - 1} frames perdidos en la secuencia"
                    )
                else:
                    self._invalidate("secuencia duplicada o fuera de orden")
        self._last_sequence = sequence

    def process_frame(
        self, frame: AudioFrame, *, initial_sequence: Optional[int]
    ) -> None:
        """Procesa un frame recibido; ambos canales se comparan por secuencia."""
        self._check_sequence(frame.sequence, initial_sequence)
        if self._last_mode != frame.mode:
            self._butterworth.reset()
            self._last_mode = frame.mode

        dc_output = self._dc_blocker.process(to_normalized(frame.input_samples))
        in_warmup = self._warmup_remaining > 0
        if in_warmup:
            self._warmup_remaining -= 1
            self._warmup_frames += 1
        if in_warmup:
            return
        if frame.mode != MODE_GRAVES:
            return
        if frame.filtered_samples is None:
            self._invalidate("frame GRAVES sin canal filtrado del ESP32")
            return

        pc_quantized = quantize_s24_normalized(
            self._butterworth.process(dc_output)
        )
        if self._invalid_reason is not None:
            return

        esp32 = to_normalized(frame.filtered_samples).astype(np.float64)
        pc = pc_quantized.astype(np.float64)
        error = esp32 - pc
        self._frames += 1
        self._samples += int(error.size)
        self._sum_sq_error += float(np.dot(error, error))
        self._sum_abs_error += float(np.sum(np.abs(error)))
        self._max_abs_error = max(
            self._max_abs_error, float(np.max(np.abs(error)))
        )
        self._sum_esp32 += float(np.sum(esp32))
        self._sum_pc += float(np.sum(pc))
        self._sum_esp32_sq += float(np.dot(esp32, esp32))
        self._sum_pc_sq += float(np.dot(pc, pc))
        self._sum_product += float(np.dot(esp32, pc))

    def summary(self, *, stream_complete: bool) -> FilterComparisonSummary:
        reason = self._invalid_reason
        if reason is None and not stream_complete:
            reason = "cierre serial sin END_STREAM y FINAL_ACK válidos"
        if reason is None and self._samples == 0:
            reason = "no se recibieron frames GRAVES comparables"
        comparable = reason is None

        if not comparable:
            return FilterComparisonSummary(
                False, reason, self._frames, self._samples,
                self._warmup_frames, self._sequence_gaps,
                None, None, None, None,
            )

        count = float(self._samples)
        mean_esp32 = self._sum_esp32 / count
        mean_pc = self._sum_pc / count
        variance_esp32 = max(0.0, self._sum_esp32_sq / count - mean_esp32**2)
        variance_pc = max(0.0, self._sum_pc_sq / count - mean_pc**2)
        covariance = self._sum_product / count - mean_esp32 * mean_pc
        denominator = math.sqrt(variance_esp32 * variance_pc)
        correlation = covariance / denominator if denominator else None

        return FilterComparisonSummary(
            True,
            None,
            self._frames,
            self._samples,
            self._warmup_frames,
            self._sequence_gaps,
            math.sqrt(self._sum_sq_error / count),
            self._sum_abs_error / count,
            self._max_abs_error,
            correlation,
        )


def format_filter_comparison(summary: FilterComparisonSummary) -> str:
    """Formatea el resultado sin presentar como válido un segmento incompleto."""
    lines = [
        "Comparación de filtro PC vs ESP32 (GRAVES)",
        f"  Estado                         : {'VÁLIDA' if summary.comparable else 'NO VÁLIDA'}",
        f"  Frames / muestras comparados   : {summary.frames}/{summary.samples}",
        f"  Frames omitidos como warm-up  : {summary.warmup_frames}",
        f"  Huecos de secuencia            : {summary.sequence_gaps}",
    ]
    if summary.comparable:
        lines.extend([
            f"  RMSE / MAE (escala normalizada): {summary.rmse:.8g}/{summary.mae:.8g}",
            f"  Error absoluto máximo          : {summary.max_abs_error:.8g}",
            f"  Correlación                    : "
            f"{summary.correlation:.8g}" if summary.correlation is not None
            else "  Correlación                    : N/D",
        ])
    else:
        lines.append(f"  Motivo                         : {summary.reason}")
    return "\n".join(lines)
