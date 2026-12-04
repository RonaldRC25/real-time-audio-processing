#!/usr/bin/env python3
"""Live test of the Phase 3 PDS2SerialReceiver against the ESP32.
Run from the root of the existing PC_Python project after copying the two modules.
"""
import argparse
import time

from buffer.ring_buffer import RingBuffer
from network.pds2_serial_receiver import PDS2SerialReceiver


def delta_stats(before, after, key):
    return int(after.get(key, 0) or 0) - int(before.get(key, 0) or 0)


def run_mode(receiver, mode, seconds):
    receiver.send_mode(mode)
    time.sleep(0.45)  # allow firmware command and mode transition to settle
    before = receiver.statistics()
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        time.sleep(min(1.0, max(0.05, seconds - (time.monotonic() - start))))
    after = receiver.statistics()
    parser_before = before.get("parser", {})
    parser_after = after.get("parser", {})
    frames = delta_stats(before, after, "received_packets")
    mode_frames = delta_stats(before, after,
                              "mode_original_frames" if mode == "ORIGINAL" else "mode_graves_frames")
    lost = delta_stats(before, after, "lost_packets")
    crc_errors = int(parser_after.get("crc_errors", 0)) - int(parser_before.get("crc_errors", 0))
    invalid_headers = int(parser_after.get("invalid_headers", 0)) - int(parser_before.get("invalid_headers", 0))
    filtered_samples = delta_stats(before, after, "filtered_samples")
    input_written = int((after.get("input_ring") or {}).get("total_written", 0)) - int((before.get("input_ring") or {}).get("total_written", 0))
    filtered_written = int((after.get("filtered_ring") or {}).get("total_written", 0)) - int((before.get("filtered_ring") or {}).get("total_written", 0))

    print(f"\n--- {mode} ({seconds:.1f} s) ---")
    print(f"Valid frames accepted : {frames}")
    print(f"Frames in requested mode: {mode_frames}")
    print(f"Sequence gaps (blocks): {lost}")
    print(f"CRC errors            : {crc_errors}")
    print(f"Invalid headers       : {invalid_headers}")
    print(f"Input samples buffered: {input_written}")
    print(f"Filtered samples      : {filtered_written}")
    print(f"Filtered sample count : {filtered_samples}")
    if frames > 0 and mode_frames == frames and crc_errors == 0 and invalid_headers == 0:
        print("RESULT: PASS (valid frames; see sequence-gap count separately)")
    else:
        print("RESULT: CHECK (mode mismatch, corrupt frames, or no valid frames)")
    return frames, mode_frames, lost, crc_errors, invalid_headers


def main():
    ap = argparse.ArgumentParser(description="Live PDS2 receiver Phase 3 test")
    ap.add_argument(
        "--port",
        required=True,
        help="ESP32 serial port: COM6 (Windows), /dev/ttyUSB0 (Linux), or /dev/cu.usbmodemXXXX (macOS)",
    )
    ap.add_argument("--baud", type=int, default=2_000_000)
    ap.add_argument("--duration", type=float, default=10.0, help="seconds per mode")
    ap.add_argument("--mode", choices=("both", "original", "graves"), default="both")
    args = ap.parse_args()
    input_ring = RingBuffer(8192)
    filtered_ring = RingBuffer(8192)
    rx = PDS2SerialReceiver(input_ring, filtered_ring, args.port, args.baud)
    try:
        rx.start()
        print(f"Opened {args.port} @ {args.baud}; waiting for ESP32 startup 2.5 s...")
        time.sleep(2.5)
        modes = ["ORIGINAL", "GRAVES"] if args.mode == "both" else [args.mode.upper()]
        results = [run_mode(rx, mode, args.duration) for mode in modes]
        print("\n=== PHASE 3 SUMMARY ===")
        print(f"Receiver total frames : {rx.statistics()['received_packets']}")
        print(f"Parser CRC OK         : {rx.statistics()['parser'].get('crc_ok', 0)}")
        print(f"Parser CRC errors     : {rx.statistics()['parser'].get('crc_errors', 0)}")
        print(f"Sequence gaps         : {rx.statistics()['lost_packets']}")
        print(f"Input ring stats      : {rx.statistics()['input_ring']}")
        print(f"Filtered ring stats   : {rx.statistics()['filtered_ring']}")
        return 0 if all(r[0] > 0 and r[1] == r[0] and r[3] == 0 for r in results) else 1
    except KeyboardInterrupt:
        print("\nInterrupted")
        return 130
    finally:
        rx.stop()


if __name__ == "__main__":
    raise SystemExit(main())
