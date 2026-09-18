"""PDS-TR - Unidad I
Visualización eficiente de la señal adquirida en el dominio del tiempo.

Responsabilidad
---------------
Mostrar continuamente la señal de entrada recibida desde el ESP32 después
de su conversión/calibración a voltios.

Este módulo NO realiza:
- recepción TCP
- validación del protocolo
- gestión del Ring Buffer de adquisición
- calibración ADC -> voltios
- filtrado digital
- FFT

Arquitectura
------------
TCPReceiver -> RingBuffer -> calibration.py -> metrics.py
                                             |
                                             v
                                      realtime_plot.py

Parámetros de referencia de la Unidad I:
- Fs efectiva: 16 kHz
- ventana visible: 0.5 s
- máximo visible: 8000 muestras
- refresco GUI: configurable (por defecto 30 Hz)

La optimización visual no modifica las muestras almacenadas ni las que
posteriormente puedan utilizar otros módulos de procesamiento.
"""

from __future__ import annotations

from typing import Optional

import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets


class RealtimePlot:
    """Interfaz temporal deslizante optimizada para la Unidad I."""

    def __init__(
        self,
        sample_rate: int = 16_000,
        window_seconds: float = 0.5,
        update_hz: int = 30,
        title: str = "PDS-TR — Señal de entrada en tiempo real",
    ) -> None:
        if sample_rate <= 0:
            raise ValueError("sample_rate debe ser mayor que cero.")
        if window_seconds <= 0:
            raise ValueError("window_seconds debe ser mayor que cero.")
        if update_hz <= 0:
            raise ValueError("update_hz debe ser mayor que cero.")

        self.sample_rate = int(sample_rate)
        self.window_seconds = float(window_seconds)
        self.update_hz = int(update_hz)

        self.max_samples = max(
            1, int(round(self.sample_rate * self.window_seconds))
        )

        # Buffer NumPy fijo para evitar deque -> list -> ndarray en cada frame.
        self._samples = np.empty(self.max_samples, dtype=np.float32)
        self._write_index = 0
        self._sample_count = 0

        # Eje temporal precomputado una sola vez.
        self._time_axis = (
            np.arange(self.max_samples, dtype=np.float32)
            / self.sample_rate
        )

        # Array temporal de trabajo para presentar las muestras en orden
        # cronológico cuando el buffer circular ha dado la vuelta.
        self._display_values = np.empty(
            self.max_samples, dtype=np.float32
        )

        self._dirty = False
        self._metrics_text = ""

        self.app: Optional[QtWidgets.QApplication] = None
        self.window: Optional[QtWidgets.QWidget] = None
        self.plot_widget: Optional[pg.PlotWidget] = None
        self.curve: Optional[pg.PlotDataItem] = None
        self.metrics_label: Optional[QtWidgets.QLabel] = None
        self.timer: Optional[QtCore.QTimer] = None

        self._create_gui(title)

    def _create_gui(self, title: str) -> None:
        """Construye la interfaz sin mezclar texto con el sistema de coordenadas."""
        self.app = QtWidgets.QApplication.instance()
        if self.app is None:
            self.app = QtWidgets.QApplication([])

        self.window = QtWidgets.QWidget()
        self.window.setWindowTitle(title)
        self.window.resize(1100, 600)

        layout = QtWidgets.QVBoxLayout(self.window)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)

        self.metrics_label = QtWidgets.QLabel("", self.window)
        self.metrics_label.setAlignment(
            QtCore.Qt.AlignmentFlag.AlignLeft
            | QtCore.Qt.AlignmentFlag.AlignVCenter
        )
        self.metrics_label.setMinimumHeight(28)
        layout.addWidget(self.metrics_label, stretch=0)

        self.plot_widget = pg.PlotWidget()
        self.plot_widget.setLabel("bottom", "Tiempo", units="s")
        self.plot_widget.setLabel("left", "Amplitud", units="V")
        self.plot_widget.showGrid(x=True, y=True, alpha=0.25)

        # La GUI controla la escala temporal; el eje Y queda disponible para
        # el auto-ranging de la señal calibrada.
        self.plot_widget.setMouseEnabled(x=False, y=True)
        self.plot_widget.setXRange(
            0.0, self.window_seconds, padding=0.0
        )

        self.curve = self.plot_widget.plot(
            pen=pg.mkPen(width=2),
            connect="all",
        )

        # Optimización exclusiva de renderizado:
        # PyQtGraph reduce puntos solo para dibujarlos. Los datos originales
        # del buffer no se modifican.
        self.curve.setDownsampling(auto=True, method="peak")
        self.curve.setClipToView(True)

        layout.addWidget(self.plot_widget, stretch=1)

        self.timer = QtCore.QTimer(self.window)
        self.timer.setTimerType(QtCore.Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._refresh_plot)

        interval_ms = max(
            1, int(round(1000 / self.update_hz))
        )
        self.timer.setInterval(interval_ms)

    def start(self) -> None:
        """Muestra la ventana e inicia el refresco periódico."""
        if self.window is None or self.timer is None:
            raise RuntimeError("La gráfica no está inicializada.")

        self.window.show()
        self.timer.start()

    def stop(self) -> None:
        """Detiene el temporizador y cierra la ventana."""
        if self.timer is not None:
            self.timer.stop()

        if self.window is not None:
            self.window.close()

    def append_samples(self, samples_v: np.ndarray) -> None:
        """Añade muestras calibradas en voltios al historial visible.

        El método está pensado para ser llamado desde el hilo de la GUI
        (como ocurre actualmente en app.py mediante QTimer).
        """
        if not isinstance(samples_v, np.ndarray):
            raise TypeError("samples_v debe ser un numpy.ndarray.")

        if not np.issubdtype(samples_v.dtype, np.number):
            raise ValueError("samples_v debe contener datos numéricos.")

        if samples_v.size == 0:
            return

        values = np.asarray(
            samples_v, dtype=np.float32
        ).reshape(-1)

        if not np.all(np.isfinite(values)):
            raise ValueError("samples_v contiene valores no finitos.")

        n = values.size

        # Si el bloque es mayor que la ventana, solo conservamos la parte
        # más reciente que puede visualizarse.
        if n >= self.max_samples:
            values = values[-self.max_samples:]
            n = values.size
            self._samples[:] = values
            self._write_index = 0
            self._sample_count = self.max_samples
            self._dirty = True
            return

        end = self._write_index + n

        if end <= self.max_samples:
            self._samples[self._write_index:end] = values
        else:
            first = self.max_samples - self._write_index
            self._samples[self._write_index:] = values[:first]
            self._samples[:end - self.max_samples] = values[first:]

        self._write_index = end % self.max_samples
        self._sample_count = min(
            self.max_samples,
            self._sample_count + n,
        )
        self._dirty = True

    def set_metrics(
        self,
        *,
        vdc: float,
        vmin: float,
        vmax: float,
        vpp: float,
    ) -> None:
        """Actualiza las métricas calculadas externamente."""
        self._metrics_text = (
            f"VDC: {float(vdc):.3f} V    "
            f"Vmin: {float(vmin):.3f} V    "
            f"Vmax: {float(vmax):.3f} V    "
            f"Vpp: {float(vpp):.3f} V"
        )

        if self.metrics_label is not None:
            self.metrics_label.setText(self._metrics_text)

    def _copy_chronological_samples(self) -> np.ndarray:
        """Construye la vista cronológica sin modificar el buffer circular."""
        n = self._sample_count

        if n == 0:
            return self._display_values[:0]

        if n < self.max_samples:
            # Antes de llenar el buffer, las muestras comienzan en índice 0.
            self._display_values[:n] = self._samples[:n]
            return self._display_values[:n]

        # Buffer lleno: _write_index apunta a la muestra más antigua.
        first = self.max_samples - self._write_index

        self._display_values[:first] = self._samples[self._write_index:]
        self._display_values[first:] = self._samples[:self._write_index]

        return self._display_values

    def _refresh_plot(self) -> None:
        """Actualiza la curva solo cuando hay nuevas muestras."""
        if (
            not self._dirty
            or self.curve is None
            or self._sample_count == 0
        ):
            return

        values = self._copy_chronological_samples()
        n = values.size

        # El eje temporal ya fue calculado durante la inicialización.
        self.curve.setData(
            self._time_axis[:n],
            values,
            skipFiniteCheck=True,
        )

        # NO llamar setXRange() aquí: el rango ya está fijado en _create_gui().
        self._dirty = False

    def process_events(self) -> None:
        """Procesa eventos pendientes para integraciones con otro bucle."""
        if self.app is not None:
            self.app.processEvents()

    def run(self) -> int:
        """Ejecuta el event loop de Qt para la prueba independiente."""
        self.start()
        return self.app.exec()

    @property
    def buffered_samples(self) -> int:
        """Número de muestras actualmente almacenadas para visualización."""
        return self._sample_count


if __name__ == "__main__":
    # Prueba independiente de GUI.
    # NO representa datos medidos del ESP32.
    fs = 16_000
    duration = 2.0

    t = np.arange(
        int(fs * duration),
        dtype=np.float32,
    ) / fs

    test_signal = (
        1.65 + 0.20 * np.sin(2 * np.pi * 440 * t)
    ).astype(np.float32)

    plot = RealtimePlot(
        sample_rate=fs,
        window_seconds=0.5,
        update_hz=30,
    )

    for start in range(0, len(test_signal), 128):
        block = test_signal[start:start + 128]

        plot.append_samples(block)

        plot.set_metrics(
            vdc=float(np.mean(block)),
            vmin=float(np.min(block)),
            vmax=float(np.max(block)),
            vpp=float(np.ptp(block)),
        )

        plot.process_events()

    raise SystemExit(plot.run())
