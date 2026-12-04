import numpy as np

from processing.filter import ButterworthLowPass
from processing.filter_comparison import FirmwareFilterComparator
from processing.preprocess import DCBlocker, quantize_s24_normalized, to_normalized
from protocol.pds2 import (
    AudioFrame,
    CHANNEL_FILTERED,
    CHANNEL_INPUT,
    MODE_GRAVES,
    MODE_ORIGINAL,
    SAMPLE_RATE,
)

BLOCK_SAMPLES = 160
S24_SCALE = 1 << 23


class FirmwareModel:
    def __init__(self):
        self.dc_blocker = DCBlocker()
        self.butterworth = ButterworthLowPass()
        self.mode = None

    def frame(self, sequence, mode, input_samples):
        if self.mode != mode:
            self.butterworth.reset()
            self.mode = mode
        dc_output = self.dc_blocker.process(to_normalized(input_samples))
        filtered = None
        channel_mask = CHANNEL_INPUT
        if mode == MODE_GRAVES:
            filtered_float = quantize_s24_normalized(
                self.butterworth.process(dc_output)
            )
            filtered = np.rint(filtered_float * S24_SCALE).astype(np.int32)
            channel_mask |= CHANNEL_FILTERED
        return AudioFrame(
            protocol="PDS2",
            sequence=sequence,
            sample_rate=SAMPLE_RATE,
            num_samples=BLOCK_SAMPLES,
            mode=mode,
            channel_mask=channel_mask,
            input_samples=input_samples,
            filtered_samples=filtered,
        )


def _input_block(offset):
    indices = np.arange(BLOCK_SAMPLES, dtype=np.float64) + offset
    values = (
        500_000
        + 1_500_000 * np.sin(2 * np.pi * 120 * indices / SAMPLE_RATE)
        + 300_000 * np.sin(2 * np.pi * 1_200 * indices / SAMPLE_RATE)
    )
    return np.rint(values).astype(np.int32)


def test_comparison_matches_quantized_pc_reference_across_modes():
    model = FirmwareModel()
    comparator = FirmwareFilterComparator(warmup_blocks=0)
    frames = [
        model.frame(100, MODE_ORIGINAL, _input_block(0)),
        model.frame(101, MODE_ORIGINAL, _input_block(BLOCK_SAMPLES)),
        model.frame(102, MODE_GRAVES, _input_block(2 * BLOCK_SAMPLES)),
        model.frame(103, MODE_GRAVES, _input_block(3 * BLOCK_SAMPLES)),
    ]

    for frame in frames:
        comparator.process_frame(frame, initial_sequence=100)

    summary = comparator.summary(stream_complete=True)

    assert summary.comparable
    assert summary.frames == 2
    assert summary.samples == 2 * BLOCK_SAMPLES
    assert summary.rmse == 0
    assert summary.mae == 0
    assert summary.max_abs_error == 0


def test_sequence_gap_invalidates_comparison_metrics():
    model = FirmwareModel()
    comparator = FirmwareFilterComparator(warmup_blocks=0)
    first = model.frame(7, MODE_GRAVES, _input_block(0))
    after_gap = model.frame(9, MODE_GRAVES, _input_block(2 * BLOCK_SAMPLES))

    comparator.process_frame(first, initial_sequence=7)
    comparator.process_frame(after_gap, initial_sequence=7)
    summary = comparator.summary(stream_complete=True)

    assert not summary.comparable
    assert summary.sequence_gaps == 1
    assert summary.samples == BLOCK_SAMPLES
    assert summary.rmse is None


def test_default_warmup_counts_original_frames_before_comparison():
    model = FirmwareModel()
    comparator = FirmwareFilterComparator()
    frames = [
        model.frame(50 + index, MODE_ORIGINAL, _input_block(index * BLOCK_SAMPLES))
        for index in range(20)
    ]
    frames.append(
        model.frame(
            70,
            MODE_GRAVES,
            _input_block(20 * BLOCK_SAMPLES),
        )
    )

    for frame in frames:
        comparator.process_frame(frame, initial_sequence=50)

    summary = comparator.summary(stream_complete=True)

    assert summary.comparable
    assert summary.warmup_frames == 20
    assert summary.frames == 1
    assert summary.rmse == 0


def test_unconfirmed_serial_close_invalidates_comparison():
    model = FirmwareModel()
    comparator = FirmwareFilterComparator(warmup_blocks=0)
    frame = model.frame(3, MODE_GRAVES, _input_block(0))
    comparator.process_frame(frame, initial_sequence=3)

    summary = comparator.summary(stream_complete=False)

    assert not summary.comparable
    assert summary.reason == "cierre serial sin END_STREAM y FINAL_ACK válidos"
