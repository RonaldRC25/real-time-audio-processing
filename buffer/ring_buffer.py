"""
Ring Buffer para muestras ADC recibidas desde el ESP32.

Diseñado para separar:
    recepción TCP
de:
    procesamiento DSP
"""

import threading

import numpy as np


class RingBuffer:
    """
    Buffer circular thread-safe para muestras uint16.
    """

    def __init__(self, capacity: int):
        if capacity <= 0:
            raise ValueError(
                "La capacidad debe ser mayor que cero."
            )

        self.capacity = capacity

        self.buffer = np.zeros(
            capacity,
            dtype=np.uint16,
        )

        self.write_index = 0
        self.read_index = 0
        self.size = 0

        self.lock = threading.Lock()

        self.total_written = 0
        self.total_read = 0
        self.total_overwritten = 0

    def write(self, samples: np.ndarray) -> int:
        """
        Inserta muestras en el buffer.

        Si el buffer está lleno, las muestras más antiguas
        se sobrescriben.

        Retorna:
            número de muestras escritas.
        """

        samples = np.asarray(
            samples,
            dtype=np.uint16,
        ).ravel()

        if samples.size == 0:
            return 0

        with self.lock:

            for sample in samples:

                self.buffer[self.write_index] = sample

                self.write_index = (
                    (self.write_index + 1)
                    % self.capacity
                )

                if self.size < self.capacity:

                    self.size += 1

                else:
                    # El buffer estaba lleno.
                    # Avanzamos también el índice de lectura.
                    self.read_index = (
                        (self.read_index + 1)
                        % self.capacity
                    )

                    self.total_overwritten += 1

                self.total_written += 1

        return samples.size

    def read(self, num_samples: int) -> np.ndarray:
        """
        Extrae hasta num_samples del buffer.

        Retorna:
            numpy.ndarray uint16
        """

        if num_samples <= 0:
            return np.empty(
                0,
                dtype=np.uint16,
            )

        with self.lock:

            count = min(
                num_samples,
                self.size,
            )

            if count == 0:
                return np.empty(
                    0,
                    dtype=np.uint16,
                )

            result = np.empty(
                count,
                dtype=np.uint16,
            )

            first_part = min(
                count,
                self.capacity - self.read_index,
            )

            result[:first_part] = self.buffer[
                self.read_index:
                self.read_index + first_part
            ]

            remaining = count - first_part

            if remaining > 0:
                result[first_part:] = self.buffer[
                    :remaining
                ]

            self.read_index = (
                (self.read_index + count)
                % self.capacity
            )

            self.size -= count

            self.total_read += count

            return result

    def available(self) -> int:
        """Número de muestras actualmente disponibles."""

        with self.lock:
            return self.size

    def free_space(self) -> int:
        """Espacio libre disponible."""

        with self.lock:
            return self.capacity - self.size

    def clear(self):
        """Vacía el buffer."""

        with self.lock:
            self.write_index = 0
            self.read_index = 0
            self.size = 0

    def statistics(self) -> dict:
        """Devuelve estadísticas del buffer."""

        with self.lock:
            return {
                "capacity": self.capacity,
                "available": self.size,
                "free": self.capacity - self.size,
                "total_written": self.total_written,
                "total_read": self.total_read,
                "total_overwritten": self.total_overwritten,
            }