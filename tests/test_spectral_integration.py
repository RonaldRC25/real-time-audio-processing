from __future__ import annotations

import matplotlib
matplotlib.use("Agg")
import threading
import numpy as np

from processing.spectral_analysis import SlidingSpectrumAnalyzer
from visualisation.realtime_plot import RealtimePlot
from pathlib import Path
import ast


def test_plot_keeps_two_second_time_history_separate_from_spectral_window():
    plot = RealtimePlot(sample_rate=16_000, block_samples=160, history_seconds=2.0)
    analyzer = SlidingSpectrumAnalyzer()
    for _ in range(7):
        x = np.ones(160, dtype=np.float32)
        frame = analyzer.process_block(x)
        plot.push(x, spectral_frame=frame)
    assert len(plot._input) == 1120
    assert plot._spectral_frame is not None
    assert plot._spectral_frame.window_samples == 1024
    plot.close()


def test_push_defers_matplotlib_updates_to_gui_callback(monkeypatch):
    plot = RealtimePlot(sample_rate=16_000, block_samples=160)
    analyzer = SlidingSpectrumAnalyzer()
    frame = None
    for _ in range(7):
        frame = analyzer.process_block(np.ones(160, dtype=np.float32))
    assert frame is not None

    update_threads = []
    for line in (plot.line_input, plot.line_fft_input, plot.line_psd_input):
        original_set_data = line.set_data

        def record_update(*args, _original=original_set_data, **kwargs):
            update_threads.append(threading.get_ident())
            return _original(*args, **kwargs)

        monkeypatch.setattr(line, "set_data", record_update)

    worker = threading.Thread(
        target=plot.push,
        args=(np.ones(160, dtype=np.float32),),
        kwargs={"spectral_frame": frame},
    )
    worker.start()
    worker.join()
    assert update_threads == []

    gui_thread = threading.get_ident()
    plot._update(0)
    assert update_threads
    assert set(update_threads) == {gui_thread}
    assert plot.line_fft_input.get_xdata().size == frame.frequencies_hz.size
    plot.close()


def test_minmax_decimation_preserves_transients_and_time_endpoints():
    signal = np.zeros(10_000, dtype=np.float32)
    signal[1_234] = 4.0
    signal[1_235] = -3.0

    indices = RealtimePlot._minmax_indices(signal, max_points=202)

    assert indices[0] == 0
    assert indices[-1] == signal.size - 1
    assert indices.size <= 202
    assert 1_234 in indices
    assert 1_235 in indices


def test_time_plot_limits_rendered_points_without_truncating_history():
    plot = RealtimePlot(sample_rate=16_000, block_samples=160, history_seconds=1.0)
    plot.fig.canvas.draw()
    signal = np.zeros(16_000, dtype=np.float32)
    signal[1_234] = 4.0
    signal[1_235] = -3.0
    plot.push(signal)

    plot._update(0)

    rendered = plot.line_input.get_ydata()
    point_limit = int(plot.ax_time.bbox.width) * 2
    assert len(plot._input) == signal.size
    assert rendered.size <= point_limit
    assert 4.0 in rendered
    assert -3.0 in rendered
    assert plot.line_input.get_xdata()[-1] == 0
    plot.close()


def test_application_source_wires_analyzer_to_plot_and_resets_on_mode_change():
    source = Path(__file__).resolve().parents[1].joinpath("application.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    methods = {node.name: node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert "_publish_plot_block" in methods
    helper_source = ast.get_source_segment(source, methods["_publish_plot_block"])
    assert "self.spectral_analyzer.process_block" in helper_source
    assert "self.plot.push" in helper_source
    assert "spectral_frame=spectral_frame" in helper_source
    assert source.count("self.spectral_analyzer.reset()") >= 2
