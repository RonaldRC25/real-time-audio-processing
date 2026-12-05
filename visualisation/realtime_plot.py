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
import threading
import time
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.animation import FuncAnimation
from matplotlib.gridspec import GridSpec
from matplotlib.ticker import EngFormatter
from matplotlib.widgets import RadioButtons


class RealtimePlot:
    def __init__(
        self,
        sample_rate: int = 16000,
        block_samples: int = 160,
        history_seconds: float = 2.0,
        n_fft: int = 1024,
        title: str = "PDS-TR | Monitor de audio en tiempo real",
        mode: str = "PDS1",
        show_mode_selector: bool = False,
        mode_callback=None,
    ):
        if sample_rate <= 0 or block_samples <= 0 or history_seconds <= 0:
            raise ValueError("Fs, tamaño de bloque e historial deben ser positivos.")
        self.fs = int(sample_rate)
        self.block_samples = int(block_samples)
        self.history_seconds = float(history_seconds)
        self.n_fft = int(n_fft)
        self.mode = str(mode).upper()
        self._mode_callback = mode_callback
        self._max_samples = max(self.block_samples, int(self.fs * self.history_seconds))
        self._data_lock = threading.Lock()
        self._input = deque(maxlen=self._max_samples)
        self._output = deque(maxlen=self._max_samples)
        self._frames_received = 0
        self._latest_metrics = {}
        self._latest_input = np.empty(0, dtype=np.float32)
        self._latest_output = np.empty(0, dtype=np.float32)
        self._spectral_frame = None
        self._rendered_spectral_frame = None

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
        self.mode_radio = None
        if show_mode_selector:
            radio_ax = self.fig.add_axes([0.82, 0.895, 0.15, 0.075], facecolor=self.colors["panel"])
            radio_ax.set_title("Modo ESP32", fontsize=8, color=self.colors["text"], pad=2)
            active = 0 if self.mode == "ORIGINAL" else 1
            self.mode_radio = RadioButtons(
                radio_ax, ("ORIGINAL", "GRAVES"), active=active,
                activecolor=self.colors["input"],
            )
            for label in self.mode_radio.labels:
                label.set_color(self.colors["text"])
                label.set_fontsize(8)
            self.mode_radio.on_clicked(self._on_mode_selected)
        self.set_mode(self.mode)

    def _on_mode_selected(self, label):
        mode = str(label).upper()
        if mode not in ("ORIGINAL", "GRAVES"):
            return
        if self._mode_callback is not None:
            self._mode_callback(mode)
        else:
            self.set_mode(mode)

    def set_mode(self, mode):
        """Cambia la presentación y descarta el historial del modo anterior."""
        mode = str(mode).upper()
        self.mode = mode
        with self._data_lock:
            self._input.clear()
            self._output.clear()
            self._latest_input = np.empty(0, dtype=np.float32)
            self._latest_output = np.empty(0, dtype=np.float32)
            self._latest_metrics = {}
            self._spectral_frame = None
        self._set_spectral_frame(None)
        self._rendered_spectral_frame = None
        output_visible = mode in ("GRAVES", "PDS1")
        for line in (self.line_output, self.line_fft_output, self.line_psd_output):
            line.set_visible(output_visible)
        self.line_output.set_label("Salida filtrada · ESP32" if mode == "GRAVES" else "Salida · filtro PC")
        self.line_fft_output.set_label("Salida filtrada · ESP32" if mode == "GRAVES" else "Salida")
        self.line_psd_output.set_label("Salida filtrada · ESP32" if mode == "GRAVES" else "Salida")
        time_handles = [self.line_input] + ([self.line_output] if output_visible else [])
        self.ax_time.legend(
            handles=time_handles, loc="upper right", frameon=True,
            facecolor="#202D3D", edgecolor=self.colors["grid"],
            labelcolor=self.colors["text"], ncols=len(time_handles),
        )
        spec_handles = [self.line_fft_input] + ([self.line_fft_output] if output_visible else [])
        self.ax_fft.legend(handles=spec_handles, loc="upper right", frameon=False,
                           labelcolor=self.colors["text"])
        psd_handles = [self.line_psd_input] + ([self.line_psd_output] if output_visible else [])
        self.ax_psd.legend(handles=psd_handles, loc="upper right", frameon=False,
                          labelcolor=self.colors["text"])
        if mode == "ORIGINAL":
            self.status_text.set_text("ORIGINAL · solo canal de entrada")
        elif mode == "GRAVES":
            self.status_text.set_text("GRAVES · entrada + filtro ESP32")
        else:
            self.status_text.set_text("PDS1 · entrada + filtro PC")
        self.fig.canvas.draw_idle()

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

    def push(self, input_block, output_block=None, metrics=None, spectral_frame=None):
        """Publica entrada y, si existe, salida. None significa canal no transmitido."""
        x = self._to_float_array(input_block)
        y = None if output_block is None else self._to_float_array(output_block)
        if y is not None and x.size != y.size:
            raise ValueError("Entrada y salida deben tener igual número de muestras.")
        if x.size == 0:
            return
        with self._data_lock:
            self._input.extend(x.tolist())
            if y is not None:
                self._output.extend(y.tolist())
            else:
                self._output.clear()
            self._latest_input = x.copy()
            self._latest_output = np.empty(0, dtype=np.float32) if y is None else y.copy()
            self._latest_metrics = dict(metrics or {})
            self._frames_received += 1
            if spectral_frame is not None:
                self._spectral_frame = spectral_frame

    def _set_spectral_frame(self, frame):
        """Actualiza FFT/PSD exclusivamente con una ventana completa del analizador."""
        if frame is None:
            self.line_fft_input.set_data([], [])
            self.line_fft_output.set_data([], [])
            self.line_psd_input.set_data([], [])
            self.line_psd_output.set_data([], [])
            return

        self.line_fft_input.set_data(frame.frequencies_hz, frame.input_amplitude)
        if frame.output_available and frame.output_amplitude is not None:
            self.line_fft_output.set_data(frame.frequencies_hz, frame.output_amplitude)
        else:
            self.line_fft_output.set_data([], [])

        self.line_psd_input.set_data(
            frame.psd_frequencies_hz, np.maximum(frame.input_psd, 1e-15)
        )
        if frame.output_available and frame.output_psd is not None:
            self.line_psd_output.set_data(
                frame.psd_frequencies_hz, np.maximum(frame.output_psd, 1e-15)
            )
        else:
            self.line_psd_output.set_data([], [])

        amp_values = [frame.input_amplitude]
        if frame.output_amplitude is not None:
            amp_values.append(frame.output_amplitude)
        max_amp = max(float(np.max(v)) for v in amp_values if v.size)
        self.ax_fft.set_ylim(0, max(max_amp * 1.15, 1e-6))
        self.ax_fft.set_xlim(0, self.fs / 2)

        psd_values = [frame.input_psd]
        if frame.output_psd is not None:
            psd_values.append(frame.output_psd)
        positive = np.concatenate([v[v > 0] for v in psd_values if v.size])
        if positive.size:
            self.ax_psd.set_ylim(
                max(float(np.min(positive)) * 0.5, 1e-15),
                max(float(np.max(positive)) * 2.0, 1e-14),
            )

    @staticmethod
    def _minmax_indices(samples, max_points):
        """Retiene extremos por segmento para preservar picos al reducir puntos."""
        sample_count = samples.size
        max_points = max(4, int(max_points))
        if sample_count <= max_points:
            return np.arange(sample_count, dtype=np.intp)

        bucket_count = min(sample_count, max(1, (max_points - 2) // 2))
        edges = np.linspace(0, sample_count, bucket_count + 1, dtype=np.intp)
        groups = np.repeat(np.arange(bucket_count), np.diff(edges))
        minima = np.minimum.reduceat(samples, edges[:-1])
        maxima = np.maximum.reduceat(samples, edges[:-1])

        def first_in_each_bucket(mask):
            candidates = np.flatnonzero(mask)
            candidate_groups = groups[candidates]
            first = np.r_[True, candidate_groups[1:] != candidate_groups[:-1]]
            return candidates[first]

        indices = np.concatenate((
            (0, sample_count - 1),
            first_in_each_bucket(samples == minima[groups]),
            first_in_each_bucket(samples == maxima[groups]),
        ))
        return np.unique(indices)

    @staticmethod
    def _rms(x):
        return float(np.sqrt(np.mean(np.square(x.astype(np.float64))))) if x.size else 0.0

    def _draw_metrics(self, x, y, extra, frames_received):
        if x.size == 0:
            self.metric_text.set_text("Esperando datos del ESP32…")
            return
        rms_in = self._rms(x)
        peak_in = float(np.max(np.abs(x))) if x.size else 0.0
        dc_in = float(np.mean(x))
        latency = extra.get("latency_ms", None)
        seq = extra.get("sequence", None)
        line1 = f"ENTRADA  RMS {rms_in: .5f}   Pico {peak_in: .5f}   Media {dc_in: .5f}"
        if y.size:
            rms_out = self._rms(y)
            peak_out = float(np.max(np.abs(y)))
            dc_out = float(np.mean(y))
            line2 = f"SALIDA   RMS {rms_out: .5f}   Pico {peak_out: .5f}   Media {dc_out: .5f}"
        else:
            line2 = "SALIDA   No transmitida en modo ORIGINAL"
        line3 = f"Modo: {extra.get('mode', self.mode)}   |   Bloques recibidos: {frames_received}"
        if seq is not None:
            line3 += f"   |   Secuencia: {seq}"
        if latency is not None:
            line3 += f"   |   Latencia reportada: {float(latency):.2f} ms"
        self.metric_text.set_text(line1 + "\n" + line2 + "\n" + line3)
        self.metric_text.set_color(self.colors["text"])

    def _update(self, _frame):
        with self._data_lock:
            if not self._input:
                return (self.line_input, self.line_output, self.line_fft_input,
                        self.line_fft_output, self.line_psd_input, self.line_psd_output,
                        self.metric_text, self.status_text)
            x_hist = np.asarray(self._input, dtype=np.float32)
            y_hist = np.asarray(self._output, dtype=np.float32)
            latest_input = self._latest_input.copy()
            latest_output = self._latest_output.copy()
            metrics = dict(self._latest_metrics)
            frames_received = self._frames_received
            spectral_frame = self._spectral_frame

        if spectral_frame is not self._rendered_spectral_frame:
            self._set_spectral_frame(spectral_frame)
            self._rendered_spectral_frame = spectral_frame

        if not x_hist.size:
            return (self.line_input, self.line_output, self.line_fft_input,
                    self.line_fft_output, self.line_psd_input, self.line_psd_output,
                    self.metric_text, self.status_text)

        display_width = max(1, int(self.ax_time.bbox.width))
        max_points = display_width * 2
        input_indices = self._minmax_indices(x_hist, max_points)
        t = (input_indices - (x_hist.size - 1)) / self.fs
        self.line_input.set_data(t, x_hist[input_indices])
        if y_hist.size:
            output_indices = self._minmax_indices(y_hist, max_points)
            ty = (output_indices - (y_hist.size - 1)) / self.fs
            self.line_output.set_data(ty, y_hist[output_indices])
        else:
            self.line_output.set_data([], [])
        self.ax_time.set_xlim(-self.history_seconds, 0)
        max_abs = max(float(np.max(np.abs(x_hist))),
                      float(np.max(np.abs(y_hist))) if y_hist.size else 0.0, 1e-4)
        self.ax_time.set_ylim(-max_abs * 1.15, max_abs * 1.15)

        # El espectro se actualiza al recibir un SpectralFrame completo (1024 muestras).
        # La GUI solo dibuja; no calcula FFT/PSD ni bloquea al consumidor con ese trabajo.
        self._draw_metrics(latest_input, latest_output, metrics, frames_received)
        self.status_text.set_text(f"EN VIVO  •  {self.fs / 1000:g} kHz  •  S24LE  •  {self.mode}")
        return (self.line_input, self.line_output, self.line_fft_input,
                self.line_fft_output, self.line_psd_input, self.line_psd_output,
                self.metric_text, self.status_text)

    def show(self, interval_ms: int = 33):
        """Abre la ventana interactiva; llamar desde el hilo principal."""
        if self._ani is None:
            self._ani = FuncAnimation(self.fig, self._update, interval=interval_ms,
                                      blit=False, cache_frame_data=False)
        plt.show()

    def save_snapshot(self, path: str = "PDS_TR_snapshot.png", dpi: int = 160):
        """Guarda la figura actual."""
        self.fig.savefig(path, dpi=dpi, bbox_inches="tight")

    def close(self):
        # Matplotlib may leave event_source=None if the window closes before
        # the animation timer is fully initialised or already stopped.
        if self._ani is not None and self._ani.event_source is not None:
            self._ani.event_source.stop()
        plt.close(self.fig)
