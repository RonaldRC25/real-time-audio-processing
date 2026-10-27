"""
Ring Buffer thread-safe para muestras de audio S24LE ya decodificadas.

Las muestras de 24 bits con signo se almacenan como numpy.int32 porque NumPy
no dispone de un tipo entero nativo de 24 bits. No se realiza conversión a
voltios ni normalización en este módulo.
"""

import threading
import numpy as np


class RingBuffer:
    """Buffer circular thread-safe para muestras de audio con signo."""

    def __init__(self, capacity: int):
        if capacity <= 0:
            raise ValueError("La capacidad debe ser mayor que cero.")

        self.capacity = int(capacity)
        self.buffer = np.zeros(self.capacity, dtype=np.int32)
        self.write_index = 0
        self.read_index = 0
        self.size = 0
        self.lock = threading.Lock()

        self.total_written = 0
        self.total_read = 0
        self.total_overwritten = 0

    def write(self, samples: np.ndarray) -> int:
        """Inserta muestras; si se llena, sobrescribe las más antiguas."""
        samples = np.asarray(samples, dtype=np.int32).ravel()
        if samples.size == 0:
            return 0

        # Si el bloque es mayor que la capacidad, conservar solo sus últimas
        # muestras; las anteriores ya no podrían permanecer en el buffer.
        if samples.size > self.capacity:
            skipped = int(samples.size - self.capacity)
            samples = samples[-self.capacity:]
        else:
            skipped = 0

        with self.lock:
            self.total_overwritten += skipped
            for sample in samples:
                self.buffer[self.write_index] = sample
                self.write_index = (self.write_index + 1) % self.capacity

                if self.size < self.capacity:
                    self.size += 1
                else:
                    self.read_index = (self.read_index + 1) % self.capacity
                    self.total_overwritten += 1

                self.total_written += 1

        return int(samples.size)

    def read(self, num_samples: int) -> np.ndarray:
        """Extrae hasta num_samples y devuelve un array numpy.int32."""
        if num_samples <= 0:
            return np.empty(0, dtype=np.int32)

        with self.lock:
            count = min(int(num_samples), self.size)
            if count == 0:
                return np.empty(0, dtype=np.int32)

            result = np.empty(count, dtype=np.int32)
            first_part = min(count, self.capacity - self.read_index)
            result[:first_part] = self.buffer[
                self.read_index:self.read_index + first_part
            ]

            remaining = count - first_part
            if remaining:
                result[first_part:] = self.buffer[:remaining]

            self.read_index = (self.read_index + count) % self.capacity
            self.size -= count
            self.total_read += count
            return result

    def available(self) -> int:
        with self.lock:
            return self.size

    def free_space(self) -> int:
        with self.lock:
            return self.capacity - self.size

    def clear(self):
        with self.lock:
            self.write_index = 0
            self.read_index = 0
            self.size = 0

    def statistics(self) -> dict:
        with self.lock:
            return {
                "capacity": self.capacity,
                "available": self.size,
                "free": self.capacity - self.size,
                "total_written": self.total_written,
                "total_read": self.total_read,
                "total_overwritten": self.total_overwritten,
            }
