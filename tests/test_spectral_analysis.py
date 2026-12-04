from __future__ import annotations

import numpy as np
import pytest

from processing.spectral_analysis import SlidingSpectrumAnalyzer


def make_analyzer():
    return SlidingSpectrumAnalyzer(
        sample_rate=16_000, block_samples=160, window_samples=1024,
        hop_samples=160, psd_nperseg=512, psd_noverlap=256,
    )


def test_waits_until_1024_real_samples_are_accumulated():
    analyzer = make_analyzer()
    block = np.ones(160, dtype=np.float32)
    for _ in range(6):
        assert analyzer.process_block(block) is None
    frame = analyzer.process_block(block)
    assert frame is not None
    assert frame.window_samples == 1024
    assert frame.samples_received == 1120


def test_sliding_window_discards_oldest_160_samples():
    analyzer = make_analyzer()
    blocks = [np.full(160, i, dtype=np.float32) for i in range(7)]
    for block in blocks:
        frame = analyzer.process_block(block)
    assert frame is not None
    expected = np.concatenate(blocks)[-1024:]
    np.testing.assert_allclose(analyzer._input, expected)


def test_fft_uses_1024_point_grid_without_zero_padding():
    analyzer = make_analyzer()
    block = np.ones(160, dtype=np.float32)
    frame = None
    for _ in range(7):
        frame = analyzer.process_block(block)
    assert frame is not None
    assert len(frame.frequencies_hz) == 1024 // 2 + 1
    assert frame.frequencies_hz[1] - frame.frequencies_hz[0] == pytest.approx(15.625)


def test_input_output_channels_remain_synchronised():
    analyzer = make_analyzer()
    for i in range(7):
        x = np.full(160, i, dtype=np.float32)
        y = x * 2.0
        frame = analyzer.process_block(x, y)
    assert frame is not None and frame.output_available
    np.testing.assert_allclose(analyzer._output, analyzer._input * 2.0)
    assert frame.output_amplitude is not None
    assert frame.output_psd is not None


def test_original_mode_has_no_output_spectrum():
    analyzer = make_analyzer()
    for _ in range(7):
        frame = analyzer.process_block(np.ones(160, dtype=np.float32), None)
    assert frame is not None
    assert not frame.output_available
    assert frame.output_amplitude is None
    assert frame.output_psd is None


def test_reset_clears_history_and_requires_new_full_window():
    analyzer = make_analyzer()
    block = np.ones(160, dtype=np.float32)
    for _ in range(7):
        analyzer.process_block(block, block)
    analyzer.reset()
    assert analyzer.buffered_samples == 0
    assert not analyzer.ready
    for _ in range(6):
        assert analyzer.process_block(block) is None
    assert analyzer.process_block(block) is not None


def test_rejects_wrong_block_length_and_mismatched_channels():
    analyzer = make_analyzer()
    with pytest.raises(ValueError):
        analyzer.process_block(np.ones(159))
    with pytest.raises(ValueError):
        analyzer.process_block(np.ones(160), np.ones(80))
