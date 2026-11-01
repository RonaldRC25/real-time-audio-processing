"""
PDS-TR — panel de visualización profesional en tiempo real.

Colores:
- Entrada/original: azul.
- Salida/filtrada: naranja.
- PSD de entrada: azul.
- PSD de salida: naranja.

No realiza lectura serial ni modifica el audio. Recibe bloques desde app.py.
Dependencias: numpy, matplotlib, scipy.
"""
from __future__ import annotations

from collections import deque
import time
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.animation import FuncAnimation
from matplotlib.gridspec import GridSpec
from matplotlib.ticker import EngFormatter
from scipy.signal import welch


class RealtimePlot:
    def __init__(
        self,
        sample_rate: int = 16000,
        block_samples: int = 160,
        history_seconds: float = 2.0,
        n_fft: int = 1024,
        title: str = "PDS-TR | Monitor de audio en tiempo real",
    ):
        if sample_rate <= 0 or block_samples <= 0 or history_seconds <= 0:
            raise ValueError("Fs, tamaño de bloque e historial deben ser positivos.")
        self.fs = int(sample_rate)
        self.block_samples = int(block_samples)
        self.history_seconds = float(history_seconds)
        self.n_fft = int(n_fft)
        self._max_samples = max(self.block_samples, int(self.fs * self.history_seconds))
        self._input = deque(maxlen=self._max_samples)
        self._output = deque(maxlen=self._max_samples)
        self._last_update = 0.0
        self._frames_received = 0
        self._dropped_visual_frames = 0
        self._latest_metrics = {}
        self._latest_input = np.empty(0, dtype=np.float32)
        self._latest_output = np.empty(0, dtype=np.float32)

        self.colors = {
            "input": "#2F80ED",       # azul
            "output": "#F2994A",      # naranja
            "grid": "#344054",
            "text": "#E7ECF3",
            "muted": "#9AA4B2",
            "background": "#101722",
            "panel": "#172231",
            "good": "#27AE60",
        }

        plt.rcParams.update({
            "font.family": "DejaVu Sans",
            "font.size": 9,
            "axes.titleweight": "semibold",
            "axes.labelcolor": self.colors["text"],
            "xtick.color": self.colors["muted"],
            "ytick.color": self.colors["muted"],
            "text.color": self.colors["text"],
            "axes.edgecolor": self.colors["grid"],
            "figure.facecolor": self.colors["background"],
            "axes.facecolor": self.colors["panel"],
            "savefig.facecolor": self.colors["background"],
        })

        self.fig = plt.figure(figsize=(14, 9), constrained_layout=True)
        self.fig.suptitle(title, fontsize=16, fontweight="bold", color="#FFFFFF")
        gs = GridSpec(3, 2, figure=self.fig, height_ratios=[1.2, 1.0, 0.9])

        self.ax_time = self.fig.add_subplot(gs[0, :])
        self.ax_fft = self.fig.add_subplot(gs[1, 0])
        self.ax_psd = self.fig.add_subplot(gs[1, 1])
        self.ax_metrics = self.fig.add_subplot(gs[2, :])
        self._style_axis(self.ax_time, "Señal temporal", "Tiempo (s)", "Amplitud normalizada")
        self._style_axis(self.ax_fft, "Espectro de amplitud", "Frecuencia (Hz)", "Amplitud")
        self._style_axis(self.ax_psd, "Densidad espectral de potencia (Welch)", "Frecuencia (Hz)", "PSD (normalizada²/Hz)")
        self.ax_metrics.set_facecolor(self.colors["panel"])
        self.ax_metrics.axis("off")

        (self.line_input,) = self.ax_time.plot([], [], color=self.colors["input"], lw=1.25, label="Entrada · original")
        (self.line_output,) = self.ax_time.plot([], [], color=self.colors["output"], lw=1.35, label="Salida · filtrada")
        self.ax_time.legend(loc="upper right", frameon=True, facecolor="#202D3D", edgecolor=self.colors["grid"], labelcolor=self.colors["text"], ncols=2)

        (self.line_fft_input,) = self.ax_fft.plot([], [], color=self.colors["input"], lw=1.35, label="Entrada")
        (self.line_fft_output,) = self.ax_fft.plot([], [], color=self.colors["output"], lw=1.45, label="Salida")
        self.ax_fft.legend(loc="upper right", frameon=False, labelcolor=self.colors["text"])
        (self.line_psd_input,) = self.ax_psd.plot([], [], color=self.colors["input"], lw=1.25, label="Entrada")
        (self.line_psd_output,) = self.ax_psd.plot([], [], color=self.colors["output"], lw=1.35, label="Salida")
        self.ax_psd.set_yscale("log")
        self.ax_psd.legend(loc="upper right", frameon=False, labelcolor=self.colors["text"])
        self.ax_fft.set_xlim(0, self.fs / 2)
        self.ax_psd.set_xlim(0, self.fs / 2)

        self.metric_text = self.ax_metrics.text(
            0.015, 0.92, "Esperando datos del ESP32…",
            transform=self.ax_metrics.transAxes, va="top", ha="left",
            fontsize=10, color=self.colors["text"], family="DejaVu Sans Mono"
        )
        self.status_text = self.fig.text(0.99, 0.012, "SIN DATOS", ha="right", va="bottom", color=self.colors["muted"], fontsize=9)

        self._ani = None

    def _style_axis(self, ax, title, xlabel, ylabel):
        ax.set_title(title, loc="left", pad=8, fontsize=10, color="#FFFFFF")
        ax.set_xlabel(xlabel)
        ax.set_ylabel(ylabel)
        ax.grid(True, color=self.colors["grid"], alpha=0.48, linewidth=0.65)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_color(self.colors["grid"])
        ax.spines["bottom"].set_color(self.colors["grid"])
        ax.tick_params(axis="both", labelsize=8)

    @staticmethod
    def _to_float_array(samples):
        arr = np.asarray(samples, dtype=np.float32)
        if arr.ndim != 1:
            raise ValueError("Los datos de visualización deben ser mono y unidimensionales.")
        if not np.all(np.isfinite(arr)):
            raise ValueError("La señal contiene valores NaN o infinitos.")
        return arr

    def push(self, input_block, output_block, metrics=None):
        """Publica un bloque de entrada/salida; seguro para ser llamado desde hilo receptor."""
        x = self._to_float_array(input_block)
        y = self._to_float_array(output_block)
        if x.size != y.size:
            raise ValueError("Entrada y salida deben tener igual número de muestras.")
        if x.size == 0:
            return
        # deque append por muestra para limitar memoria; bloques típicos de 160 muestras.
        self._input.extend(x.tolist())
        self._output.extend(y.tolist())
        self._latest_input = x.copy()
        self._latest_output = y.copy()
        self._latest_metrics = dict(metrics or {})
        self._frames_received += 1

    def _spectrum(self, x):
        if x.size == 0:
            return np.array([0.0]), np.array([0.0])
        n = min(x.size, self.n_fft)
        segment = x[-n:].astype(np.float64)
        window = np.hanning(n)
        if not np.any(window):
            window = np.ones(n)
        scale = max(float(np.sum(window)), np.finfo(float).eps)
        spec = np.abs(np.fft.rfft(segment * window, n=self.n_fft)) / scale
        if self.n_fft % 2 == 0:
            spec[1:-1] *= 2
        else:
            spec[1:] *= 2
        freqs = np.fft.rfftfreq(self.n_fft, 1 / self.fs)
        return freqs, spec

    def _psd(self, x):
        if x.size < 2:
            return np.array([]), np.array([])
        nperseg = min(self.n_fft, x.size)
        freqs, pxx = welch(x.astype(np.float64), fs=self.fs, window="hann",
                           nperseg=nperseg, noverlap=nperseg // 2,
                           detrend="constant", scaling="density")
        return freqs, pxx

    @staticmethod
    def _rms(x):
        return float(np.sqrt(np.mean(np.square(x.astype(np.float64))))) if x.size else 0.0

    def _draw_metrics(self):
        x = self._latest_input
        y = self._latest_output
        if x.size == 0:
            self.metric_text.set_text("Esperando datos del ESP32…")
            return
        rms_in, rms_out = self._rms(x), self._rms(y)
        peak_in = float(np.max(np.abs(x))) if x.size else 0.0
        peak_out = float(np.max(np.abs(y))) if y.size else 0.0
        dc_in = float(np.mean(x))
        dc_out = float(np.mean(y))
        extra = self._latest_metrics
        latency = extra.get("latency_ms", None)
        seq = extra.get("sequence", None)
        line1 = f"ENTRADA  RMS {rms_in: .5f}   Pico {peak_in: .5f}   Media {dc_in: .5f}"
        line2 = f"SALIDA   RMS {rms_out: .5f}   Pico {peak_out: .5f}   Media {dc_out: .5f}"
        line3 = f"Bloques recibidos: {self._frames_received}"
        if seq is not None:
            line3 += f"   |   Secuencia: {seq}"
        if latency is not None:
            line3 += f"   |   Latencia reportada: {float(latency):.2f} ms"
        self.metric_text.set_text(line1 + "\n" + line2 + "\n" + line3)
        self.metric_text.set_color(self.colors["text"])

    def _update(self, _frame):
        if not self._input:
            return (self.line_input, self.line_output, self.line_fft_input,
                    self.line_fft_output, self.line_psd_input, self.line_psd_output,
                    self.metric_text, self.status_text)
        x_hist = np.asarray(self._input, dtype=np.float32)
        y_hist = np.asarray(self._output, dtype=np.float32)
        n = min(x_hist.size, y_hist.size)
        x_hist, y_hist = x_hist[-n:], y_hist[-n:]
        t = np.arange(n, dtype=np.float64) / self.fs
        t = t - t[-1] if n else t
        self.line_input.set_data(t, x_hist)
        self.line_output.set_data(t, y_hist)
        self.ax_time.set_xlim(-self.history_seconds, 0)
        max_abs = max(float(np.max(np.abs(x_hist))), float(np.max(np.abs(y_hist))), 1e-4)
        self.ax_time.set_ylim(-max_abs * 1.15, max_abs * 1.15)

        x = self._latest_input
        y = self._latest_output
        fx, ax = self._spectrum(x)
        fy, ay = self._spectrum(y)
        self.line_fft_input.set_data(fx, ax)
        self.line_fft_output.set_data(fy, ay)
        max_amp = max(float(np.max(ax)), float(np.max(ay)), 1e-6)
        self.ax_fft.set_ylim(0, max_amp * 1.15)
        self.ax_fft.set_xlim(0, self.fs / 2)

        fpx, pxx = self._psd(x)
        fpy, pyy = self._psd(y)
        self.line_psd_input.set_data(fpx, np.maximum(pxx, 1e-15))
        self.line_psd_output.set_data(fpy, np.maximum(pyy, 1e-15))
        psd_values = np.concatenate([pxx[pxx > 0], pyy[pyy > 0]]) if pxx.size and pyy.size else np.array([])
        if psd_values.size:
            self.ax_psd.set_ylim(max(float(np.min(psd_values)) * 0.5, 1e-15),
                                 max(float(np.max(psd_values)) * 2.0, 1e-14))
        self._draw_metrics()
        self.status_text.set_text("EN VIVO  •  16 kHz  •  S24LE")
        return (self.line_input, self.line_output, self.line_fft_input,
                self.line_fft_output, self.line_psd_input, self.line_psd_output,
                self.metric_text, self.status_text)

    def show(self, interval_ms: int = 100):
        """Abre la ventana interactiva; llamar desde el hilo principal."""
        if self._ani is None:
            self._ani = FuncAnimation(self.fig, self._update, interval=interval_ms,
                                      blit=False, cache_frame_data=False)
        plt.show()

    def save_snapshot(self, path: str = "PDS_TR_snapshot.png", dpi: int = 160):
        """Guarda la figura actual."""
        self.fig.savefig(path, dpi=dpi, bbox_inches="tight")

    def close(self):
        if self._ani is not None:
            self._ani.event_source.stop()
        plt.close(self.fig)
