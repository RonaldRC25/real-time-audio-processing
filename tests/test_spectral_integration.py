from __future__ import annotations

import matplotlib
matplotlib.use("Agg")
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
