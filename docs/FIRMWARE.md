# PDS-TR Firmware v0.4.0 — Synchronized Sessions (SDD-PDSTR-FW-004)

**Date:** 2026-11-26
**Base version:** v0.3.1
**Status:** Firmware v0.4.0 and PC-side PDS2/PDC2 integration are implemented.
Repeatable hardware validation with a physical ESP32 is still pending.

---

## Security

Network macros are empty in the repository. Set the SSID, password, and IP
only in your local copy before flashing. Do not publish secrets.

---

## Package contents

```text
PDS_TR_ESP32_PDS2_v0_4_0_session/
├── PDS_TR_ESP32_PDS2_v0_4_0_session.ino
└── fir_bass_filter.h

PC_Python/protocol/control.py # PDC2 parser, validators, and commands

FIRMWARE.md
```

---

## Firmware implementation (SDD §4–§8)

### State machine
| State | Behavior |
|---|---|
| **IDLE** | Waits for START. Does not transmit session audio. |
| **READY** | Responds `READY\n` after START and waits for SYNC_ACK. |
| **SYNCED** | Session is active: acquires, processes, and queues PDS2 audio. |
| **STOPPING** | Acquisition is disabled; drains the queue; sends END_STREAM → snapshot → FINAL_ACK. |
| **FINALIZED** | Shutdown is complete; waits for a new START. |

### Startup handshake (SDD §4.2)
```text
PC  --START\n---->  ESP32
PC  <---READY\n---  ESP32
PC  --SYNC_ACK\n--> ESP32
                    (new session_id + reset session counters)
PC  <---PDC2 SYNC_OK---  ESP32
                    (first PDS2 frame is sent only after SYNC_OK)
```

### Shutdown (SDD §7)
```text
PC  --STOP\n / x--> ESP32
                    (enters STOPPING; stops queuing PDS2)
                    (drain marker is placed in the same queue)
PC  <---PDC2 END_STREAM---
PC  <---final UDP snapshot (if Wi-Fi is enabled)---
PC  <---PDC2 FINAL_ACK---
```

### PDC2 protocol (SDD §5)
- `PDC2` magic, 20-byte header, variable payload, CRC-32/IEEE little-endian.
- Types: `0x01 SYNC_OK`, `0x02 END_STREAM`, `0x03 FINAL_ACK`.
- Each control frame includes an 8-byte session ID.
- ACK text is **not** searched for inside the audio stream.

### Statistics (SDD §6)
- **Session counters:** reset when `SYNC_ACK` is accepted (protected by a critical section).
- **Lifetime counters (`life_*`):** are not reset by START/SYNC/STOP.
- UDP telemetry reports **session** counters, `session_id`, and `final_snapshot`.

### Preserved behavior (outside the scope of SDD §1.3)
- 16 kHz sample rate, 160-sample blocks, S24LE PCM, PDS2 v1, CRC-32, I2S, filter, and limiter.

---

## Flashing the firmware

1. Open the `PDS_TR_ESP32_PDS2_v0_4_0_session` folder in the Arduino IDE.
2. Select ESP32 core 3.0 or later and the ESP32 Dev Module board.
3. Optionally, set Wi-Fi values in your local copy only:
   ```cpp
   #define DIAG_WIFI_SSID       "your_ssid"
   #define DIAG_WIFI_PASSWORD   "your_password"
   #define DIAG_PC_IP           "x.x.x.x"
   ```
4. Compile and upload the firmware.
5. **Do not** open the Serial Monitor at 115200 baud while the binary PDS2 stream is active (1,500,000 baud).

---

## PC-Python integration

`protocol/control.py` provides shared validation for headers, CRC, SYNC_OK,
END_STREAM, and FINAL_ACK. `network/pds2_serial_receiver.py` demultiplexes the
PDS2/PDC2 stream; `SerialSession` performs the handshake and controlled
shutdown. The implementation is covered by automated tests, but repeatable
hardware validation with a physical ESP32 is pending.

### Client behavior

| File | Behavior |
|---|---|
| `network/pds2_serial_receiver.py` | Demultiplexes PDS2/PDC2 and validates fields and CRC using the shared parser. |
| `network/serial_session.py` | Runs START → READY → SYNC_ACK → SYNC_OK and STOP → END_STREAM → FINAL_ACK. |
| `application.py` | Keeps the consumer active until serial/UDP shutdown and processes complete buffered blocks. |
| `processing/filter_comparison.py` | With `--compare-filter`, runs a DC blocker and Butterworth filter on the PC and compares results with GRAVES by frame/sequence. |
| `network/udp_log_receiver.py` | Correlates final telemetry by `session_id`. |
| `utils/session_report.py` | Rejects a normal shutdown when END_STREAM is inconsistent, `drain_status` fails, or the ACK is invalid. |

`FINAL_ACK` is successful only when `drain_status == 0`, END_STREAM agrees
with the serial sequence/frame count, and END_STREAM/FINAL_ACK counters match.
A UDP snapshot without serial confirmation is reported as an unverified
shutdown. There is no `--sync` option: the handshake is mandatory for firmware
v0.4.0.

### Sequence managed by `SerialSession`

```python
# Simplified control flow
receiver.start()
serial_session.initialize_pds2()  # START/READY/SYNC_ACK/SYNC_OK
# ... session and PDS2 reception ...
serial_session.request_controlled_stop()  # x
# The receiver validates END_STREAM and FINAL_ACK. The application stops
# serial/UDP, then allows the consumer to process complete blocks remaining
# in the RingBuffers.
```

---

## Firmware acceptance criteria (SDD §11)

| ID | Criterion | Firmware status |
|---|---|---|
| TC-01 | START/READY/SYNC_ACK/SYNC_OK | Implemented |
| TC-02 | No audio before SYNC_OK | Implemented (`session_state == SYNCED`) |
| TC-03 | Session counters reset after sync | Implemented |
| TC-04 | A new session starts without reboot | Implemented (new START→SYNC) |
| TC-05 | Lifetime `life_*` counters are preserved | Implemented |
| TC-06 | PDS2 format/CRC remain unchanged | Yes |
| TC-07 | PDC2 does not search for ACK text in audio | Yes |
| TC-08 | END_STREAM follows pending audio | Queue drain marker |
| TC-09 | FINAL_ACK includes `session_id` | Yes |
| TC-12 | Timeout sets `drain_status=1` | Yes |
| TC-13 | Final UDP snapshot | Yes (when Wi-Fi is enabled) |
| TC-15 | Invalid commands do not block processing | Yes |

Filter comparison is optional and diagnostic; it does not modify the normal
PDS2 output. It skips the first 20 frames to mitigate the DC state before the
handshake. Sequence gaps or an invalid serial shutdown invalidate the
comparison result.

The complete Python test suite reports **82 passing tests**. Repeatable
physical ESP32 validation should be expanded with extended sessions and
sufficient statistical repetitions.

---

## Experimental observation: frames with invalid CRC

During real-world sessions longer than 10 minutes, frames with altered data
and mismatched CRCs have been observed, averaging approximately 1.5 frames.
The recorded system metrics remained consistent, and the interface
visualization stayed smooth.

These frames should not automatically be interpreted as sequence losses:
the receiver rejects frames that fail CRC validation. Their rejection does
not necessarily imply a sequence gap, and no visible interruption in playback
or in the time-domain and spectral views was observed.

For reproducible validation, record the following for each session:

- total duration;
- number of received frames;
- number of frames with invalid CRC;
- number of actual sequence gaps;
- header errors;
- UDP telemetry losses estimated;
- average/maximum ESP32 processing load;
- effective frame rate;
- observations about visual continuity.

---

## Quick manual test (firmware only)

Use a serial terminal at **1500000** baud that supports binary data:

```text
> START
< READY
> SYNC_ACK
< [PDC2 SYNC_OK bytes]
  (PDS2 frames start)
> x
< [PDC2 END_STREAM][PDC2 FINAL_ACK]
```

Without `SYNC_ACK`, no audio should be sent over UART, even if I2S output to
the speaker remains active.
