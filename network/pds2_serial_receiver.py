"""USB-serial receiver for PDS2, with PDS1 read compatibility.

Writes the ESP32's actual input and filtered channels to separate int32
RingBuffers. No host-side filter is applied here.
"""
from __future__ import annotations

from collections import deque
import logging
import threading
import time
from typing import Optional, Callable

from protocol.pds2 import (PDS2StreamParser, AudioFrame, UINT32_MASK,
                           UINT32_HALF_RANGE, MODE_ORIGINAL, MODE_GRAVES)

logger = logging.getLogger(__name__)
MAX_READ_CHUNK = 8192


class PDS2SerialReceiver:
    def __init__(self, input_ring, filtered_ring=None, port: str = "COM6",
                 baudrate: int = 2_000_000, timeout: float = 0.02,
                 expected_sample_rate: int = 16_000,
                 expected_num_samples: int = 160,
                 accept_pds1: bool = True,
                 on_frame: Optional[Callable[[AudioFrame], None]] = None):
        if not port or not port.strip():
            raise ValueError("Specify a serial port such as COM6")
        if baudrate <= 0 or timeout <= 0:
            raise ValueError("baudrate and timeout must be positive")
        self.input_ring = input_ring
        self.filtered_ring = filtered_ring
        self.port = port
        self.baudrate = int(baudrate)
        self.timeout = float(timeout)
        self.parser = PDS2StreamParser(expected_sample_rate,
                                      expected_num_samples, accept_pds1)
        self.on_frame = on_frame
        self.serial_port = None
        self.thread = None
        self._stop_event = threading.Event()
        self._stats_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._last_sequence = None
        self._last_frame_time = None
        self._intervals = deque(maxlen=512)
        self._current_mode = None
        self._stats = {
            "received_packets": 0, "lost_packets": 0,
            "duplicate_packets": 0, "out_of_order_packets": 0,
            "total_samples": 0, "total_bytes": 0,
            "serial_errors": 0, "mode_original_frames": 0,
            "mode_graves_frames": 0, "filtered_samples": 0,
            "mode_changes": 0,
        }

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive() and not self._stop_event.is_set()

    @property
    def current_mode(self):
        with self._stats_lock:
            return self._current_mode

    def start(self) -> None:
        if self.running:
            logger.warning("PDS2SerialReceiver already running")
            return
        try:
            import serial
        except ImportError as exc:
            raise RuntimeError("Install pyserial: python -m pip install pyserial") from exc
        self.serial_port = serial.Serial(
            port=self.port, baudrate=self.baudrate, bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE, stopbits=serial.STOPBITS_ONE,
            timeout=self.timeout, write_timeout=0.5)
        # The ESP32 may reset when the USB-UART port is opened.
        try:
            self.serial_port.reset_input_buffer()
        except (AttributeError, OSError):
            pass
        self._stop_event.clear()
        self.thread = threading.Thread(target=self._receive_loop,
                                      name="PDS2SerialReceiver", daemon=True)
        self.thread.start()
        logger.info("PDS2 serial opened: %s @ %d baud", self.port, self.baudrate)

    def stop(self, join_timeout: float = 2.0) -> None:
        self._stop_event.set()
        port = self.serial_port
        if port is not None:
            try:
                if hasattr(port, "cancel_read"):
                    port.cancel_read()
                port.close()
            except Exception:
                logger.debug("Serial close raised during stop", exc_info=True)
        if self.thread is not None and self.thread.is_alive():
            self.thread.join(join_timeout)
        self.serial_port = None

    def send_mode(self, mode) -> None:
        """Send firmware command 'o' (ORIGINAL) or 'g' (GRAVES)."""
        if isinstance(mode, str):
            value = mode.strip().upper()
            if value == "ORIGINAL":
                command = b"o"
            elif value == "GRAVES":
                command = b"g"
            else:
                raise ValueError("mode must be ORIGINAL or GRAVES")
        elif mode == MODE_ORIGINAL:
            command = b"o"
        elif mode == MODE_GRAVES:
            command = b"g"
        else:
            raise ValueError("mode must be ORIGINAL/0 or GRAVES/1")
        if self.serial_port is None or not self.serial_port.is_open:
            raise RuntimeError("Serial port is not open")
        with self._write_lock:
            self.serial_port.write(command)
            self.serial_port.flush()

    def _receive_loop(self) -> None:
        port = self.serial_port
        try:
            while not self._stop_event.is_set() and port is not None:
                waiting = int(getattr(port, "in_waiting", 0))
                read_size = min(max(waiting, 1), MAX_READ_CHUNK)
                chunk = port.read(read_size)
                if not chunk:
                    continue
                with self._stats_lock:
                    self._stats["total_bytes"] += len(chunk)
                frames = self.parser.feed(chunk)
                for frame in frames:
                    self._accept_frame(frame)
        except Exception as exc:
            if not self._stop_event.is_set():
                with self._stats_lock:
                    self._stats["serial_errors"] += 1
                logger.exception("PDS2 serial receiver failed: %s", exc)
        finally:
            logger.info("PDS2 serial receive thread stopped")

    def _accept_frame(self, frame: AudioFrame) -> None:
        now = time.perf_counter()
        with self._stats_lock:
            if self._last_sequence is not None:
                delta = (frame.sequence - self._last_sequence) & UINT32_MASK
                if delta == 0:
                    self._stats["duplicate_packets"] += 1
                elif delta < UINT32_HALF_RANGE:
                    if delta > 1:
                        self._stats["lost_packets"] += delta - 1
                    self._last_sequence = frame.sequence
                else:
                    self._stats["out_of_order_packets"] += 1
            else:
                self._last_sequence = frame.sequence
            if self._last_frame_time is not None:
                self._intervals.append((now - self._last_frame_time) * 1000.0)
            self._last_frame_time = now
            if self._current_mode is not None and self._current_mode != frame.mode:
                self._stats["mode_changes"] += 1
                if frame.mode == MODE_ORIGINAL and self.filtered_ring is not None:
                    # Avoid leaving old GRAVES samples displayed as live output.
                    self.filtered_ring.clear()
            self._current_mode = frame.mode
            self._stats["received_packets"] += 1
            self._stats["total_samples"] += frame.num_samples
            if frame.mode == MODE_GRAVES:
                self._stats["mode_graves_frames"] += 1
            else:
                self._stats["mode_original_frames"] += 1
            if frame.filtered_samples is not None:
                self._stats["filtered_samples"] += int(frame.filtered_samples.size)

        self.input_ring.write(frame.input_samples)
        if frame.filtered_samples is not None and self.filtered_ring is not None:
            self.filtered_ring.write(frame.filtered_samples)
        if self.on_frame is not None:
            try:
                # Callback executes on receiver thread; do not update GUI directly.
                self.on_frame(frame)
            except Exception:
                logger.exception("PDS2 on_frame callback failed")

    def statistics(self) -> dict:
        with self._stats_lock:
            result = dict(self._stats)
            result["last_sequence"] = self._last_sequence
            result["current_mode"] = (None if self._current_mode is None else
                                      "GRAVES" if self._current_mode == MODE_GRAVES else "ORIGINAL")
            intervals = list(self._intervals)
            result["frame_interval_ms_avg"] = (sum(intervals) / len(intervals) if intervals else None)
            result["frame_rate_hz_est"] = (1000.0 / result["frame_interval_ms_avg"]
                                           if result["frame_interval_ms_avg"] else None)
        result["parser"] = dict(self.parser.stats)
        result["input_ring"] = self.input_ring.statistics() if hasattr(self.input_ring, "statistics") else None
        result["filtered_ring"] = (self.filtered_ring.statistics()
                                   if self.filtered_ring is not None and hasattr(self.filtered_ring, "statistics")
                                   else None)
        return result
