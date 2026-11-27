"""Evaluación y formato de los informes de sesión PDS-TR."""
from __future__ import annotations

import math
import os
import re
import sys
from typing import Any, Mapping, Optional

from config.settings import (
    AUDIO_BITS,
    BLOCK_SAMPLES,
    BLOCK_PERIOD_MS,
    CONSISTENCY_TOLERANCE_FRAMES,
    ESP32_LOAD_WARN_PCT,
    EXPECTED_FRAME_RATE_HZ,
    FRAME_SIZE_BYTES,
    FRAME_RATE_TOLERANCE_PCT,
    SAMPLE_FORMAT,
    SAMPLE_RATE,
    UDP_MIN_RECEIVE_RATIO,
    UDP_STALE_FACTOR,
    DIAG_REPORT_MS,
)

__all__ = [
    "build_final_report",
    "format_final_report",
    "format_period_line",
    "format_udp_period_line",
    "format_pds2_final_report",
    "supports_color",
]

_STATUS_ORDER = {"OK": 0, "WARN": 1, "INCOMPLETE": 2, "FAIL": 3}
_NUMBER_PATTERN = re.compile(r"(?<![\w])[-+]?\d+(?:\.\d+)?%?")
_STATUS_PATTERN = re.compile(r"\b(OK|WARN|INCOMPLETE|FAIL)\b")


def _number(values: Mapping[str, Any], key: str) -> Optional[float]:
    value = values.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _nested(values: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = values.get(key)
    return value if isinstance(value, Mapping) else {}


def _check(
    name: str,
    status: str,
    message: str,
    observed: Any = None,
    threshold: Any = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "status": status,
        "observed": observed,
        "threshold": threshold,
        "message": message,
    }


def supports_color() -> bool:
    """Return whether stdout is an interactive terminal that supports ANSI."""
    return bool(
        hasattr(sys.stdout, "isatty")
        and sys.stdout.isatty()
        and os.getenv("NO_COLOR") is None
        and os.getenv("TERM", "") != "dumb"
    )


def _paint(value: str, code: str, enabled: bool) -> str:
    if not enabled:
        return value
    return f"\033[{code}m{value}\033[0m"


def _colorize_report(text: str, enabled: bool) -> str:
    if not enabled:
        return text

    styled_lines: list[str] = []
    for line in text.splitlines():
        if (
            line.startswith("PDS-TR | RESUMEN")
            or line.startswith("1. ")
            or line.startswith("2. ")
            or line.startswith("3. ")
            or line.startswith("4. ")
            or line.startswith("5. ")
            or line == "=" * 66
        ):
            styled_lines.append(_paint(line, "1;96", True))
            continue

        line = _NUMBER_PATTERN.sub(lambda match: _paint(match.group(), "1;96", True), line)

        def style_status(match: re.Match[str]) -> str:
            status = match.group()
            color = {"OK": "32", "WARN": "33", "INCOMPLETE": "35", "FAIL": "31"}.get(status, "0")
            return _paint(status, f"1;{color}", True)

        styled_lines.append(_STATUS_PATTERN.sub(style_status, line))
    return "\n".join(styled_lines)


def _udp_session_counts(
    udp_stats: Mapping[str, Any],
    udp_window: Mapping[str, Any],
) -> tuple[int, int, int]:
    received = int(_number(udp_stats, "diag_messages_received") or 0)
    estimated = int(_number(udp_stats, "diag_messages_expected") or 0)
    total_expected = _number(udp_window, "total_expected")
    if total_expected is not None:
        estimated = max(estimated, int(total_expected))

    silence = _number(udp_window, "seconds_since_last_diag")
    if silence is None:
        silence = _number(udp_stats, "seconds_since_last_message")
    trailing_missing = (
        max(0, int((silence + 1e-9) // (DIAG_REPORT_MS / 1000.0)))
        if silence is not None
        else 0
    )
    expected = max(received, estimated + trailing_missing)
    lost_estimated = int(_number(udp_stats, "diag_messages_lost_estimated") or 0)
    lost = max(0, expected - received, lost_estimated)
    return received, expected, lost


def _build_performance_metrics(
    serial_stats: Mapping[str, Any],
    serial_window: Mapping[str, Any],
    udp_stats: Mapping[str, Any],
    udp_window: Mapping[str, Any],
) -> dict[str, Any]:
    process_values = _nested(udp_stats, "last_values")
    if not process_values:
        process_values = _nested(udp_stats, "numeric_last_values")
    frame_recv = _nested(serial_stats, "frame_recv_ms")
    frame_interval = _nested(serial_stats, "frame_interval_ms")

    process_avg_us = _number(process_values, "process_avg_us")
    process_max_us = _number(process_values, "process_max_us")
    udp_received, udp_expected, udp_lost = _udp_session_counts(udp_stats, udp_window)
    udp_ratio = udp_received / udp_expected if udp_expected else None
    rssi = _number(udp_window, "rssi_dbm")
    if rssi is None:
        rssi = _number(process_values, "wifi_rssi_dbm")

    return {
        "elapsed_s": _number(serial_stats, "elapsed_s"),
        "sample_rate_hz": SAMPLE_RATE,
        "sample_format": SAMPLE_FORMAT,
        "audio_bits": AUDIO_BITS,
        "block_samples": BLOCK_SAMPLES,
        "block_period_ms": BLOCK_PERIOD_MS,
        "frame_size_bytes": FRAME_SIZE_BYTES,
        "esp32_process_avg_us": process_avg_us,
        "esp32_process_max_us": process_max_us,
        "esp32_load_pct": (
            process_avg_us / (BLOCK_PERIOD_MS * 1000.0) * 100.0
            if process_avg_us is not None
            else None
        ),
        "pc_receive_mean_ms": _number(frame_recv, "mean_ms"),
        "pc_receive_max_ms": _number(frame_recv, "max_ms"),
        "pc_interval_mean_ms": _number(frame_interval, "mean_ms"),
        "valid_frames": int(_number(serial_stats, "received_packets") or 0),
        "lost_frames": int(_number(serial_stats, "lost_packets") or 0),
        "invalid_frames": int(_number(serial_stats, "rejected_packets") or 0),
        "accepted_samples": int(_number(serial_stats, "total_samples") or 0),
        "diag_messages_received": udp_received,
        "diag_messages_expected": udp_expected,
        "diag_messages_lost": udp_lost,
        "udp_errors": sum(
            int(_number(udp_stats, key) or 0)
            for key in ("socket_errors", "decode_errors", "oversize_messages")
        ),
        "rssi_dbm": rssi,
        "udp_receive_pct": udp_ratio * 100.0 if udp_ratio is not None else None,
        "sequence_consistency": next(
            (
                check["status"]
                for check in _evaluate(
                    serial_stats, serial_window, udp_stats, udp_window, final=True
                )["checks"]
                if check["name"] == "esp32_pc_sequence_consistency"
            ),
            "N/A",
        ),
    }


def _evaluate(
    serial_stats: Mapping[str, Any],
    serial_window: Mapping[str, Any],
    udp_stats: Mapping[str, Any],
    udp_window: Mapping[str, Any],
    *,
    final: bool,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    received = _number(
        serial_stats if final else serial_window,
        "received_packets" if final else "frames_ok",
    )
    lost = _number(
        serial_stats if final else serial_window,
        "lost_packets" if final else "frames_lost",
    )
    rejected = _number(
        serial_stats if final else serial_window,
        "rejected_packets" if final else "frames_rejected",
    )
    received = received or 0.0
    lost = lost or 0.0
    rejected = rejected or 0.0

    if final:
        traffic_status = "OK" if received > 0 else "FAIL"
        traffic_message = (
            "Se recibieron tramas seriales válidas."
            if received > 0
            else "No se recibieron tramas seriales válidas durante la sesión."
        )
    else:
        traffic_status = "OK" if received > 0 else "WARN"
        traffic_message = (
            "Se recibieron tramas seriales válidas en esta ventana."
            if received > 0
            else "No se recibieron tramas seriales válidas en esta ventana."
        )
    checks.append(_check("serial_frames", traffic_status, traffic_message, received))

    if final:
        expected = _number(serial_stats, "expected_packets")
        accounted = received + lost + rejected
        if expected is not None:
            accounting_ok = math.isclose(accounted, expected, abs_tol=0.0)
            checks.append(
                _check(
                    "serial_sequence_accounting",
                    "OK" if accounting_ok else "FAIL",
                    "La cuenta de recibidas, perdidas y rechazadas coincide con la secuencia."
                    if accounting_ok
                    else "La cuenta serial no coincide con las tramas esperadas por secuencia.",
                    accounted,
                    expected,
                )
            )

    if final:
        frame_rate = _number(serial_stats, "frame_rate_hz")
    else:
        window_s = _number(serial_window, "window_s")
        produced_frames = received + lost
        frame_rate = (
            produced_frames / window_s
            if produced_frames > 0 and window_s is not None and window_s > 0
            else None
        )
    if frame_rate is not None:
        deviation_pct = abs(frame_rate - EXPECTED_FRAME_RATE_HZ) / EXPECTED_FRAME_RATE_HZ * 100
        rate_ok = deviation_pct <= FRAME_RATE_TOLERANCE_PCT
        checks.append(
            _check(
                "serial_frame_rate",
                "OK" if rate_ok else "WARN",
                "La tasa serial está dentro de tolerancia."
                if rate_ok
                else "La tasa serial se desvía del valor configurado.",
                round(frame_rate, 3),
                {
                    "expected_hz": EXPECTED_FRAME_RATE_HZ,
                    "tolerance_pct": FRAME_RATE_TOLERANCE_PCT,
                },
            )
        )

    if lost > 0 or rejected > 0:
        checks.append(
            _check(
                "serial_losses",
                "WARN",
                "Se detectaron pérdidas de secuencia o tramas rechazadas."
                if lost > 0 or rejected > 0
                else "Sin pérdidas ni rechazos.",
                {"lost": int(lost), "rejected": int(rejected)},
                {"lost": 0, "rejected": 0},
            )
        )
    else:
        checks.append(_check("serial_losses", "OK", "Sin pérdidas ni rechazos.", {"lost": 0, "rejected": 0}))

    serial_errors = _number(serial_stats, "serial_errors") or 0.0
    invalid_headers = _number(serial_stats, "invalid_headers") or 0.0
    invalid_packets = _number(serial_stats, "invalid_packets") or 0.0
    serial_faults = serial_errors + invalid_headers + invalid_packets
    checks.append(
        _check(
            "serial_transport",
            "WARN" if serial_faults else "OK",
            "Se registraron errores seriales o tramas inválidas."
            if serial_faults
            else "Sin errores de transporte serial registrados.",
            {
                "serial_errors": int(serial_errors),
                "invalid_headers": int(invalid_headers),
                "invalid_packets": int(invalid_packets),
            },
            0,
        )
    )

    sequence_source = serial_stats if final else serial_window
    out_of_order = _number(
        sequence_source,
        "out_of_order_packets" if final else "out_of_order_total",
    ) or 0.0
    stream_restarts = _number(sequence_source, "stream_restarts") or 0.0
    sequence_events = out_of_order + stream_restarts
    checks.append(
        _check(
            "serial_sequence",
            "WARN" if sequence_events else "OK",
            "Se detectaron tramas fuera de orden o reinicios del emisor."
            if sequence_events
            else "Sin tramas fuera de orden ni reinicios del emisor.",
            {
                "out_of_order": int(out_of_order),
                "stream_restarts": int(stream_restarts),
            },
            0,
        )
    )

    if final:
        udp_messages, udp_expected, _ = _udp_session_counts(udp_stats, udp_window)
    else:
        udp_messages = int(_number(udp_window, "messages_received") or 0)
        udp_expected = int(_number(udp_window, "messages_expected") or 0)
    udp_ratio = (
        udp_messages / udp_expected
        if udp_expected and udp_messages is not None
        else None
    )

    if udp_ratio is None:
        checks.append(
            _check(
                "udp_receive_ratio",
                "N/A",
                "Aún no hay suficientes diagnósticos UDP para calcular la recepción.",
            )
        )
    else:
        ratio_ok = udp_ratio >= UDP_MIN_RECEIVE_RATIO
        checks.append(
            _check(
                "udp_receive_ratio",
                "OK" if ratio_ok else "WARN",
                "La recepción de diagnósticos UDP está dentro del umbral."
                if ratio_ok
                else "La recepción de diagnósticos UDP está por debajo del umbral.",
                round(udp_ratio, 4),
                UDP_MIN_RECEIVE_RATIO,
            )
        )

    stale = udp_window.get("stale")
    if isinstance(stale, bool):
        udp_stale = stale
    else:
        silence = _number(udp_stats, "seconds_since_last_message")
        if silence is None:
            silence = _number(udp_window, "seconds_since_last_diag")
        udp_stale = (
            silence is not None
            and silence > UDP_STALE_FACTOR * DIAG_REPORT_MS / 1000.0
        )
    checks.append(
        _check(
            "udp_freshness",
            "WARN" if udp_stale else "OK",
            "La telemetría UDP está ausente u obsoleta."
            if udp_stale
            else "La telemetría UDP no está obsoleta.",
            udp_window.get("seconds_since_last_diag"),
            UDP_STALE_FACTOR * DIAG_REPORT_MS / 1000.0,
        )
    )

    last_values = _nested(udp_stats, "last_values")
    if not last_values:
        last_values = _nested(udp_stats, "numeric_last_values")
    process_avg_us = _number(last_values, "process_avg_us")
    if process_avg_us is not None:
        load_pct = process_avg_us / (BLOCK_PERIOD_MS * 1000.0) * 100.0
        load_ok = load_pct <= ESP32_LOAD_WARN_PCT
        checks.append(
            _check(
                "esp32_compute_load",
                "OK" if load_ok else "WARN",
                "La carga media de cómputo del ESP32 está dentro del umbral."
                if load_ok
                else "La carga media de cómputo del ESP32 supera el umbral.",
                round(load_pct, 2),
                ESP32_LOAD_WARN_PCT,
            )
        )

    sequence_consistency = _nested(udp_stats, "sequence_consistency")
    violations = _number(
        udp_window if not final else sequence_consistency,
        "sequence_violations" if not final else "violations",
    ) or 0.0
    max_diff = _number(sequence_consistency, "max_abs_diff")
    consistency_bad = violations > 0 or (
        max_diff is not None and max_diff > CONSISTENCY_TOLERANCE_FRAMES
    )
    checks.append(
        _check(
            "esp32_pc_sequence_consistency",
            "WARN" if consistency_bad else "OK",
            "Se detectaron diferencias de secuencia ESP32-PC fuera de tolerancia."
            if consistency_bad
            else "Sin violaciones de consistencia de secuencia ESP32-PC.",
            {
                "violations": int(violations),
                "max_abs_diff": max_diff,
            },
            CONSISTENCY_TOLERANCE_FRAMES,
        )
    )

    udp_errors = sum(
        _number(udp_stats, key) or 0.0
        for key in ("socket_errors", "decode_errors", "oversize_messages")
    )
    checks.append(
        _check(
            "udp_transport",
            "WARN" if udp_errors else "OK",
            "Se registraron errores de socket, decodificación o datagramas sobredimensionados."
            if udp_errors
            else "Sin errores de transporte UDP registrados.",
            int(udp_errors),
            0,
        )
    )

    statuses = [check["status"] for check in checks if check["status"] in _STATUS_ORDER]
    status = max(statuses, key=_STATUS_ORDER.__getitem__) if statuses else "WARN"
    return {
        "status": status,
        "checks": checks,
        "serial": {"statistics": dict(serial_stats), "window": dict(serial_window)},
        "udp": {"statistics": dict(udp_stats), "window": dict(udp_window)},
    }


def format_period_line(
    serial_stats: Mapping[str, Any],
    serial_window: Mapping[str, Any],
    udp_stats: Mapping[str, Any],
    udp_window: Mapping[str, Any],
    *,
    color: bool = False,
) -> str:
    """Evalúa y formatea la línea compacta de sesión para una ventana."""
    report = _evaluate(
        serial_stats, serial_window, udp_stats, udp_window, final=False
    )
    frames_ok = int(_number(serial_window, "frames_ok") or 0)
    frames_lost = int(_number(serial_window, "frames_lost") or 0)
    frames_rejected = int(_number(serial_window, "frames_rejected") or 0)
    lost_total = int(_number(serial_window, "lost_total") or frames_lost)
    rejected_total = int(
        _number(serial_window, "rejected_total") or frames_rejected
    )
    samples = int(_number(serial_window, "samples") or 0)
    elapsed_s = _number(serial_stats, "elapsed_s") or 0.0
    elapsed_text = _format_duration(elapsed_s)

    udp_values = _nested(udp_stats, "last_values")
    if not udp_values:
        udp_values = _nested(udp_stats, "numeric_last_values")
    process_avg_us = _number(udp_values, "process_avg_us")
    process_max_us = _number(udp_values, "process_max_us")
    load_pct = (
        process_avg_us / (BLOCK_PERIOD_MS * 1000.0) * 100.0
        if process_avg_us is not None
        else None
    )

    esp_avg_text = f"{process_avg_us:.1f}" if process_avg_us is not None else "N/D"
    esp_max_text = f"{process_max_us:.0f}" if process_max_us is not None else "N/D"
    load_text = f"{load_pct:.2f}" if load_pct is not None else "N/D"

    recv_mean = _number(serial_window, "recv_mean_ms")
    recv_max = _number(serial_window, "recv_max_ms")
    interval_mean = _number(serial_window, "interval_mean_ms")
    recv_mean_text = f"{recv_mean:.1f}" if recv_mean is not None else "N/D"
    recv_max_text = f"{recv_max:.1f}" if recv_max is not None else "N/D"
    interval_text = f"{interval_mean:.2f}" if interval_mean is not None else "N/D"

    messages = int(_number(udp_window, "messages_received") or 0)
    expected = int(_number(udp_window, "messages_expected") or 0)
    rssi = _number(udp_window, "rssi_dbm")
    if rssi is None:
        rssi = _number(udp_values, "wifi_rssi_dbm")
    age = _number(udp_window, "seconds_since_last_diag")
    udp_incomplete = messages < expected or udp_window.get("stale") is True
    if expected == 0 and messages == 0:
        udp_text = "UDP 0/0 (sin diagnósticos esperados)"
    elif udp_incomplete:
        age_text = f"{age:g} s" if age is not None else "N/D"
        udp_text = f"UDP {messages}/{expected} (último hace {age_text})"
    else:
        rssi_text = f"{rssi:.0f} dBm" if rssi is not None else "N/D"
        udp_text = f"UDP {messages}/{expected} RSSI={rssi_text}"

    sequence_check = next(
        check for check in report["checks"]
        if check["name"] == "esp32_pc_sequence_consistency"
    )
    consistency_warn = (
        sequence_check["status"] == "WARN"
        or frames_lost > 0
        or frames_rejected > 0
    )
    consistency_text = "WARN" if consistency_warn else "OK"

    if frames_lost:
        overall_text = f"WARN: {frames_lost} tramas perdidas"
    elif frames_rejected:
        overall_text = f"WARN: {frames_rejected} tramas inválidas"
    elif udp_incomplete:
        overall_text = "WARN: telemetría UDP incompleta"
    elif report["status"] == "OK":
        overall_text = "OK"
    else:
        overall_text = "WARN: revisar métricas"

    line = (
        f"PDS-TR | t={elapsed_text} | "
        f"ESP32 prom/máx={esp_avg_text}/{esp_max_text} µs carga={load_text} % | "
        f"PC recep={recv_mean_text}/{recv_max_text} ms interv={interval_text} ms | "
        f"tramas +{frames_ok} ok, +{frames_lost} perd (Σ{lost_total}), "
        f"+{frames_rejected} inv (Σ{rejected_total}) | "
        f"+{samples} muestras | {udp_text} | "
        f"consist={consistency_text} | {overall_text}"
    )
    return _colorize_report(line, color)


def format_udp_period_line(
    udp_stats: Mapping[str, Any],
    udp_window: Mapping[str, Any],
    *,
    color: bool = False,
) -> str:
    """Formatea una ventana UDP y los deltas de contadores del firmware."""
    received = int(_number(udp_window, "messages_received") or 0)
    expected = int(_number(udp_window, "messages_expected") or 0)
    ratio = received / expected if expected else None
    ratio_text = f"{ratio * 100:.1f}%" if ratio is not None else "N/D"
    lost = int(_number(udp_window, "messages_lost_estimated") or 0)
    age = _number(udp_window, "seconds_since_last_diag")
    age_text = f"{age:.1f} s" if age is not None else "N/D"
    rssi = _number(udp_window, "rssi_dbm")
    if rssi is None:
        values = _nested(udp_stats, "last_values")
        if not values:
            values = _nested(udp_stats, "numeric_last_values")
        rssi = _number(values, "wifi_rssi_dbm")
    consistency = _nested(udp_stats, "sequence_consistency")
    difference = _number(consistency, "last_diff")
    violations = int(_number(consistency, "violations") or 0)

    deltas = _nested(udp_window, "counter_window_deltas")
    values = _nested(udp_stats, "last_values")
    if not values:
        values = _nested(udp_stats, "numeric_last_values")

    def counter(key: str) -> Optional[str]:
        delta = _number(deltas, key)
        total = _number(values, key)
        if delta is None and total is None:
            return None
        delta_text = f"{delta:+.0f}" if delta is not None else "+0"
        total_text = f"{total:.0f}" if total is not None else "N/D"
        return f"{delta_text}/Σ{total_text}"

    parts = [
        f"UDP | diag +{received}/{expected} ({ratio_text})",
        f"perdidos≈{lost}",
        f"último hace {age_text}",
        f"RSSI={rssi:.0f} dBm" if rssi is not None else "RSSI=N/D",
        f"seq_diff={difference if difference is not None else 'N/D'}",
        f"violaciones={violations}",
    ]

    read_errors = counter("i2s_read_errors_total")
    write_errors = counter("i2s_write_errors_total")
    if read_errors is not None or write_errors is not None:
        parts.append(
            f"I2S r/w={read_errors or '+0/ΣN/D'}/{write_errors or '+0/ΣN/D'}"
        )

    enqueued = counter("pds2_frames_enqueued_total")
    written = counter("pds2_frames_written_total")
    if enqueued is not None or written is not None:
        parts.append(f"PDS2 cola={enqueued or '+0/ΣN/D'} UART={written or '+0/ΣN/D'}")

    dropped = counter("dropped_frames_total")
    serial_errors = counter("serial_errors_total")
    if dropped is not None or serial_errors is not None:
        parts.append(
            f"drop={dropped or '+0/ΣN/D'} "
            f"Serial_err={serial_errors or '+0/ΣN/D'}"
        )

    incomplete = received < expected or udp_window.get("stale") is True
    status = "WARN" if incomplete or violations else "OK"
    parts.append(status)
    return _colorize_report(" | ".join(parts), color)


def build_final_report(
    serial_stats: Mapping[str, Any],
    serial_window: Mapping[str, Any],
    udp_stats: Mapping[str, Any],
    udp_window: Mapping[str, Any],
) -> dict[str, Any]:
    """Evalúa las métricas finales y devuelve un reporte independiente."""
    report = _evaluate(
        serial_stats, serial_window, udp_stats, udp_window, final=True
    )
    metrics = _build_performance_metrics(
        serial_stats, serial_window, udp_stats, udp_window
    )
    if report["status"] == "WARN":
        if metrics["udp_receive_pct"] is not None and metrics["udp_receive_pct"] < UDP_MIN_RECEIVE_RATIO * 100:
            evaluation = f"WARN (telemetría UDP {metrics['udp_receive_pct']:.1f} %)"
        elif metrics["lost_frames"]:
            evaluation = f"WARN ({metrics['lost_frames']} tramas perdidas)"
        elif metrics["invalid_frames"]:
            evaluation = f"WARN ({metrics['invalid_frames']} tramas inválidas)"
        else:
            evaluation = "WARN (revisar métricas)"
    elif report["status"] == "FAIL":
        evaluation = "FAIL (flujo serial inválido o sin tramas recibidas)"
    else:
        evaluation = "OK"
    metrics["evaluation"] = evaluation
    report["metrics"] = metrics
    return report


def format_final_report(
    report: Mapping[str, Any],
    *,
    color: bool = False,
) -> str:
    """Render a final performance report; color emphasizes metrics and status."""
    metrics = _nested(report, "metrics")
    duration = _format_duration(_number(metrics, "elapsed_s") or 0.0)

    def value(key: str, pattern: str, suffix: str = "") -> str:
        number = _number(metrics, key)
        return f"{number:{pattern}}{suffix}" if number is not None else "N/D"

    ratio = _number(metrics, "udp_receive_pct")
    udp_loss = int(_number(metrics, "diag_messages_lost") or 0)
    udp_expected = int(_number(metrics, "diag_messages_expected") or 0)
    udp_expected_text = f"≈{udp_expected}"
    if udp_expected:
        udp_expected_text += f" (≈{udp_loss} perdidos)"
    rssi = _number(metrics, "rssi_dbm")
    consistency = str(metrics.get("sequence_consistency", "N/D"))
    evaluation = str(metrics.get("evaluation", report.get("status", "N/D")))
    if ratio is not None and "telemetría UDP" in evaluation:
        evaluation = f"WARN (telemetría UDP {ratio:.1f} %)"

    lines = [
        "=" * 66,
        "PDS-TR | RESUMEN DE RENDIMIENTO",
        "=" * 66,
        f"Duración de sesión: {duration}",
        "",
        "1. Configuración del flujo",
        f"  Frecuencia de muestreo        : "
        f"{(_number(metrics, 'sample_rate_hz') or 0.0) / 1000:.0f} kHz",
        f"  Formato                       : PCM {metrics.get('sample_format', 'N/D')}",
        f"  Muestras por bloque           : {value('block_samples', '.0f')}",
        f"  Periodo nominal               : {value('block_period_ms', '.0f')} ms",
        f"  Tamaño de trama PDS1          : {value('frame_size_bytes', '.0f')} bytes",
        "",
        "2. Latencia de procesamiento — ESP32",
        f"  Tiempo medio                  : {value('esp32_process_avg_us', '.3f')} µs",
        f"  Tiempo máximo                 : {value('esp32_process_max_us', '.0f')} µs",
        f"  Carga media                   : {value('esp32_load_pct', '.2f')} %",
        "",
        "3. Transporte PDS1 — PC",
        f"  Recepción media por trama     : {value('pc_receive_mean_ms', '.2f')} ms",
        f"  Recepción máxima por trama    : {value('pc_receive_max_ms', '.2f')} ms",
        f"  Intervalo medio entre tramas  : {value('pc_interval_mean_ms', '.2f')} ms",
        "",
        "4. Integridad de recepción PDS1",
        f"  Tramas válidas                : {value('valid_frames', '.0f')}",
        f"  Tramas perdidas               : {value('lost_frames', '.0f')}",
        f"  Tramas inválidas              : {value('invalid_frames', '.0f')}",
        f"  Muestras aceptadas            : {value('accepted_samples', '.0f')}",
        "",
        "5. Estado del diagnóstico UDP",
        f"  Diagnósticos recibidos        : {value('diag_messages_received', '.0f')}/{udp_expected}",
        f"  Mensajes esperados            : {udp_expected_text}",
        f"  Errores de recepción UDP      : {value('udp_errors', '.0f')}",
        f"  RSSI final                    : {f'{rssi:.0f} dBm' if rssi is not None else 'N/D'}",
        "",
        f"Consistencia ESP32 ↔ PC         : {consistency}",
        f"Evaluación                      : {evaluation}",
        "=" * 66,
    ]
    return _colorize_report("\n".join(lines), color)


def format_pds2_final_report(
    serial_stats: Mapping[str, Any],
    udp_stats: Mapping[str, Any],
    udp_window: Mapping[str, Any],
    *,
    color: bool = False,
) -> str:
    """Evalúa y formatea las métricas finales de recepción PDS2.

    Distingue claramente:
    - Estadísticas del PC (tramas válidas, pérdidas por secuencia, etc.)
    - Estadísticas del firmware (encoladas, escritas por UART, etc.)
    - Estado de telemetría final vs periódica
    - Resultado de cierre (normal / timeout / forzado)
    """
    parser = _nested(serial_stats, "parser")
    udp_values = _nested(udp_stats, "last_values")
    if not udp_values:
        udp_values = _nested(udp_stats, "numeric_last_values")
    consistency = _nested(udp_stats, "sequence_consistency")

    received = int(_number(serial_stats, "received_packets") or 0)
    lost = int(_number(serial_stats, "lost_packets") or 0)
    duplicates = int(_number(serial_stats, "duplicate_packets") or 0)
    out_of_order = int(_number(serial_stats, "out_of_order_packets") or 0)
    serial_errors = int(_number(serial_stats, "serial_errors") or 0)
    crc_errors = int(_number(parser, "crc_errors") or 0)
    pdc2_crc_errors = int(_number(serial_stats, "pdc2_crc_errors") or 0)
    pdc2_invalid_frames = int(_number(serial_stats, "pdc2_invalid_frames") or 0)
    invalid_headers = int(_number(parser, "invalid_headers") or 0)
    udp_received = int(_number(udp_stats, "diag_messages_received") or 0)
    udp_expected = int(_number(udp_stats, "diag_messages_expected") or 0)
    window_expected = int(_number(udp_window, "total_expected") or 0)
    udp_expected = max(udp_expected, window_expected)
    udp_ratio = udp_received / udp_expected if udp_expected else None
    process_avg = _number(udp_values, "process_avg_us")
    process_max = _number(udp_values, "process_max_us")
    load_pct = (
        process_avg / (BLOCK_PERIOD_MS * 1000.0) * 100.0
        if process_avg is not None
        else None
    )
    rssi = _number(udp_window, "rssi_dbm")
    if rssi is None:
        rssi = _number(udp_values, "wifi_rssi_dbm")
    sequence_violations = int(_number(consistency, "violations") or 0)
    udp_errors = sum(
        int(_number(udp_stats, key) or 0)
        for key in ("socket_errors", "decode_errors", "oversize_messages", "structure_errors")
    )

    # Información de cierre y snapshot final
    close_result = serial_stats.get("session_close_result") or serial_stats.get("close_mode") or "N/D"
    final_snapshot = bool(udp_stats.get("final_snapshot_received"))
    close_duration = _number(serial_stats, "close_duration_s")
    frames_during_close = int(_number(serial_stats, "frames_during_close") or 0)
    incomplete_at_end = int(_number(serial_stats, "incomplete_frames_at_end") or 0)
    pending_input = int(_number(serial_stats, "pending_input_samples") or 0)
    pending_filtered = int(_number(serial_stats, "pending_filtered_samples") or 0)
    final_ack_received = bool(serial_stats.get("final_ack_received"))
    final_ack_serial = bool(serial_stats.get("final_ack_success"))
    final_ack_info = _nested(serial_stats, "final_ack")
    drain_status = _number(final_ack_info, "drain_status")
    drain_status_names = {0: "OK", 1: "TIMEOUT", 2: "ERROR"}
    drain_status_text = (
        drain_status_names.get(int(drain_status), "INVÁLIDO")
        if drain_status is not None else "N/D"
    )
    end_stream_info = _nested(serial_stats, "end_stream")
    end_stream_consistent = serial_stats.get("end_stream_consistent") is True
    end_stream_errors = serial_stats.get("end_stream_errors") or []
    end_stream_status = (
        "CONSISTENTE" if end_stream_consistent
        else "INCONSISTENTE" if serial_stats.get("end_stream_received")
        else "NO RECIBIDO"
    )
    raw_session_id = serial_stats.get("session_id")
    expected_session_id = None
    if raw_session_id:
        try:
            raw_sid = bytes.fromhex(str(raw_session_id))
            if len(raw_sid) == 8:
                expected_session_id = (
                    raw_sid[0:4][::-1].hex().upper()
                    + raw_sid[4:8][::-1].hex().upper()
                )
            else:
                expected_session_id = str(raw_session_id).upper()
        except ValueError:
            expected_session_id = str(raw_session_id).upper()
    final_session_id = udp_stats.get("final_snapshot_session_id")
    final_session_matches = (
        expected_session_id is None
        or (
            final_session_id is not None
            and str(expected_session_id).upper() == str(final_session_id).upper()
        )
    )

    # Evaluación según reglas del reporte técnico
    if received == 0:
        evaluation = "FAIL (sin tramas PDS2 válidas)"
    elif not final_snapshot and close_result in ("timeout", "forced"):
        # Datos insuficientes para evaluación completa cuando se requiere snapshot final
        evaluation = "INCOMPLETE (snapshot final no confirmado)"
    elif (
        lost or duplicates or out_of_order or serial_errors or crc_errors
        or pdc2_crc_errors or pdc2_invalid_frames or invalid_headers
        or sequence_violations or udp_errors
        or (udp_ratio is not None and udp_ratio < UDP_MIN_RECEIVE_RATIO)
        or (load_pct is not None and load_pct > ESP32_LOAD_WARN_PCT)
        or close_result in ("timeout", "forced")
        or not final_snapshot
        or close_result in ("drain_failed", "integrity_failed", "unverified")
        or not final_ack_serial
        or not end_stream_consistent
        or not final_session_matches
    ):
        evaluation = "WARN (revisar métricas)"
    else:
        evaluation = "OK"

    lines = [
        "=" * 66,
        "PDS-TR | RESUMEN FINAL DE SESIÓN PDS2",
        "=" * 66,
        f"Modo observado                  : {serial_stats.get('current_mode', 'N/D') or 'N/D'}",
        f"Última secuencia                : {serial_stats.get('last_sequence', 'N/D')}",
        f"Estado de cierre                : {close_result}",
        f"Duración de cierre              : {close_duration:.3f} s"
        if close_duration is not None else "Duración de cierre              : N/D",
        f"Snapshot final UDP              : {'CONFIRMADO' if final_snapshot else 'NO RECIBIDO'}",
        f"ID de sesión UDP final          : {final_session_id or 'N/D'}",
        f"ID de sesión coincide           : {'SÍ' if final_session_matches else 'NO'}",
        f"END_STREAM                      : {end_stream_status}",
        f"FINAL_ACK recibido              : {'SÍ' if final_ack_received else 'NO'}",
        f"Estado de drenaje firmware      : {drain_status_text}",
        f"FINAL_ACK válido                : {'SÍ' if final_ack_serial else 'NO'}",
        f"Contadores END_STREAM           : {end_stream_info or 'N/D'}",
        f"Incidencias END_STREAM          : {'; '.join(end_stream_errors) if end_stream_errors else 'ninguna'}",
        "",
        "1. Recepción serial en el PC",
        f"  Tramas válidas recibidas       : {received}",
        f"  Tramas perdidas (secuencia)    : {lost}",
        f"  Duplicadas / fuera de orden    : {duplicates}/{out_of_order}",
        f"  Muestras de entrada            : {int(_number(serial_stats, 'total_samples') or 0)}",
        f"  Muestras filtradas             : {int(_number(serial_stats, 'filtered_samples') or 0)}",
        f"  Errores CRC                    : {crc_errors}",
        f"  Errores CRC PDC2               : {pdc2_crc_errors}",
        f"  Tramas PDC2 inválidas          : {pdc2_invalid_frames}",
        f"  Cabeceras inválidas            : {invalid_headers}",
        f"  Errores seriales               : {serial_errors}",
        f"  Tramas durante cierre          : {frames_during_close}",
        f"  Tramas incompletas al final    : {incomplete_at_end}",
        f"  Muestras pendientes (input)    : {pending_input}",
        f"  Muestras pendientes (filtrado) : {pending_filtered}",
        "",
        "2. Estadísticas del firmware (telemetría)",
        f"  Tramas PDS2 encoladas          : {int(_number(udp_values, 'pds2_frames_enqueued_total') or 0)}",
        f"  Tramas completas escritas UART : {int(_number(udp_values, 'pds2_frames_written_total') or 0)}",
        f"  Carga media ESP32              : {load_pct:.2f} %" if load_pct is not None else "  Carga media ESP32              : N/D",
        f"  Tiempo medio / máximo          : {process_avg:.1f}/{process_max:.0f} µs"
        if process_avg is not None and process_max is not None
        else "  Tiempo medio / máximo          : N/D",
        "",
        "3. Telemetría UDP",
        f"  Diagnósticos recibidos         : {udp_received}/{udp_expected}",
        f"  Ratio de recepción             : {f'{udp_ratio * 100:.1f} %' if udp_ratio is not None else 'N/D'}",
        f"  RSSI final                     : {rssi:.0f} dBm" if rssi is not None else "  RSSI final                     : N/D",
        f"  Errores UDP                    : {udp_errors}",
        f"  Violaciones de secuencia       : {sequence_violations}",
        f"  Telemetría obsoleta            : {'SÍ' if udp_window.get('stale') else 'NO'}",
        "",
        f"Evaluación: {evaluation}",
        "=" * 66,
    ]
    return _colorize_report("\n".join(lines), color)


def _format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"
