import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from config.app_config import AppConfig
from cli import parse_args
import application


class FakeRing:
    def clear(self):
        pass

    def available(self):
        return 0


class FakePlot:
    def __init__(self, **kwargs):
        self.mode = kwargs["mode"]
        self.show_mode_selector = kwargs["show_mode_selector"]

    def set_mode(self, mode):
        self.mode = mode


class FakeReceiver:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def send_mode(self, mode):
        pass


class FakePDS1Receiver(FakeReceiver):
    pass


class FakePDS2Receiver(FakeReceiver):
    def synchronize(self, timeout):
        pass


class FakeUdpReceiver:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


def test_cli_builds_config_for_existing_arguments():
    config = parse_args([
        "--port", "COM_TEST",
        "--protocol", "pds2",
        "--mode", "original",
        "--baud", "1500000",
        "--udp-telemetry",
        "--compare-filter",
    ])

    assert config == AppConfig(
        port="COM_TEST",
        protocol="pds2",
        mode="ORIGINAL",
        baudrate=1_500_000,
        udp_telemetry=True,
        compare_filter=True,
    )


def test_runtime_selects_pds_protocol_and_both_modes(monkeypatch):
    monkeypatch.setattr(application, "RingBuffer", lambda capacity: FakeRing())
    monkeypatch.setattr(application, "SerialReceiver", FakePDS1Receiver)
    monkeypatch.setattr(application, "PDS2SerialReceiver", FakePDS2Receiver)
    monkeypatch.setattr(application, "RealtimePlot", FakePlot)
    monkeypatch.setattr(application, "ButterworthLowPass", lambda **kwargs: object())
    monkeypatch.setattr(application, "UDPLogReceiver", FakeUdpReceiver)

    for protocol in ("pds1", "pds2"):
        for mode in ("ORIGINAL", "GRAVES"):
            runtime = application.PDSRealtimeApp(
                port="COM_TEST",
                protocol=protocol,
                mode=mode,
            )
            receiver_type = (
                FakePDS1Receiver if protocol == "pds1" else FakePDS2Receiver
            )
            assert isinstance(runtime.receiver, receiver_type)
            assert runtime.mode == mode
            assert (runtime.filtered_ring is not None) is (protocol == "pds2")
            assert runtime.plot.mode == ("PDS1" if protocol == "pds1" else mode)
            assert runtime.plot.show_mode_selector is (protocol == "pds2")


def test_application_creates_runtime_from_cli_configuration():
    created = []

    def factory(**kwargs):
        created.append(kwargs)
        return FakeReceiver(**kwargs)

    config = AppConfig(
        port="COM_TEST",
        protocol="pds2",
        mode="ORIGINAL",
        baudrate=1_500_000,
        udp_telemetry=True,
    )
    app = application.Application(config, app_factory=factory)

    runtime = app.create_app()

    assert runtime.kwargs == {
        "port": "COM_TEST",
        "baudrate": 1_500_000,
        "protocol": "pds2",
        "mode": "ORIGINAL",
        "udp_telemetry": True,
        "compare_filter": False,
    }
    assert app.create_app() is runtime
    assert len(created) == 1


def test_compare_filter_cli_requires_pds2():
    with pytest.raises(SystemExit):
        parse_args(["--compare-filter"])


def test_consumer_drains_complete_blocks_after_stop_signal():
    class SampleRing:
        def __init__(self):
            self.samples = np.arange(160, dtype=np.int32)

        def available(self):
            return self.samples.size

        def read(self, count):
            result = self.samples[:count]
            self.samples = self.samples[count:]
            return result

    class PlotRecorder:
        def __init__(self):
            self.blocks = []

        def push(self, *args, **kwargs):
            self.blocks.append(args)

    runtime = application.PDSRealtimeApp.__new__(application.PDSRealtimeApp)
    runtime.protocol = "pds2"
    runtime.mode = "ORIGINAL"
    runtime.input_ring = SampleRing()
    runtime.filtered_ring = SampleRing()
    runtime.receiver = SimpleNamespace(
        current_mode=0,
        statistics=lambda: {"last_sequence": 7},
    )
    runtime.plot = PlotRecorder()
    runtime.stop_event = threading.Event()
    runtime.stop_event.set()
    runtime._last_stats_time = time.monotonic()
    runtime._last_receiver_mode = 0

    runtime._consume_loop()

    assert runtime.input_ring.available() == 0
    assert len(runtime.plot.blocks) == 1


def test_stop_keeps_consumers_running_until_serial_and_udp_stop(monkeypatch):
    observed = []
    stop_event = threading.Event()

    class FakeSession:
        close_result = None

        def request_controlled_stop(self):
            observed.append(("request", stop_event.is_set()))

        def stop(self, forced=False):
            observed.append(("serial_stop", stop_event.is_set()))

    class FakeUdp:
        def stop(self, wait_final=False):
            observed.append(("udp_stop", stop_event.is_set()))

        def statistics(self):
            return {}

        def window_snapshot(self):
            return {}

    class FakePlotClose:
        def close(self):
            pass

    runtime = application.PDSRealtimeApp.__new__(application.PDSRealtimeApp)
    runtime.protocol = "pds2"
    runtime.stop_event = stop_event
    runtime._final_report_printed = False
    runtime._stop_requested_at = None
    runtime._close_result = None
    runtime.serial_session = FakeSession()
    runtime.receiver = SimpleNamespace(statistics=lambda: {})
    runtime.udp_receiver = FakeUdp()
    runtime.input_ring = FakeRing()
    runtime.filtered_ring = FakeRing()
    runtime.consumer_thread = None
    runtime.udp_telemetry_enabled = False
    runtime.plot = FakePlotClose()

    monkeypatch.setattr(application, "SESSION_FINAL_ACK_TIMEOUT_S", 0)
    monkeypatch.setattr(application, "format_pds2_final_report", lambda *args, **kwargs: "report")
    monkeypatch.setattr(application, "supports_color", lambda: False)

    runtime.stop()

    assert observed == [
        ("request", False),
        ("serial_stop", False),
        ("udp_stop", False),
    ]
    assert stop_event.is_set()
