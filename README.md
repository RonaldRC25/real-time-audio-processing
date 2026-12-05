# PDS-TR

**PDS-TR** is a real-time digital signal acquisition, transmission, and processing system built around an ESP32. It acquires audio from an INMP441 microphone, displays and compares the original and filtered signals, and presents the results through a Python graphical interface.

<p align="center">
  <img src="docs/diagrama_sistema/diagrama_system.png"
       alt="PDS-TR functional architecture and real-time audio processing flow"
       width="900">
</p>

<p align="center">
  <em>System overview: acquisition, processing, transport, and visualization.</em>
</p>

## Features

- 16 kHz mono audio acquisition.
- PDS1/PDS2 transport over USB serial.
- **ORIGINAL** and **GRAVES** modes.
- Low-frequency filter running on the ESP32.
- Optional comparison against a Python reference implementation.
- UDP telemetry for session status, processing load, and diagnostics.
- FFT and PSD analysis using a 1024-sample sliding window.
- Handshake, controlled shutdown, and final session report.
- Time-domain and spectral visualization of input and output.

## System architecture

```text
INMP441 -> ESP32 -> USB-serial PDS1/PDS2 -> PC Python -> GUI
                       |
                       +----> Optional UDP telemetry
```

The firmware and main modules are organized as follows:

| Component | Responsibility |
|---|---|
| `PDS_TR_ESP32_PDS2_v0_4_0_session/` | ESP32 firmware, I2S acquisition, filtering, and PDS2/PDC2 protocols |
| `network/` | Serial/UDP receivers and session coordination |
| `protocol/` | Headers, decoding, CRC, and control messages |
| `processing/` | Preprocessing, filters, and spectral analysis |
| `buffer/` | Circular audio buffers |
| `visualisation/` | Time-domain and spectral visualization |
| `utils/` | Evaluation and final session reports |
| `tests/` | Unit and synthetic integration tests |

## Requirements

- Windows, macOS, or Linux.
- Python 3.10 or later.
- Compatible ESP32 board.
- Arduino ESP32 core 3.0 or later to flash the firmware.
- Available USB serial port.

The software is designed to run on all three platforms using `pyserial`.
Repeated hardware validation has not yet been performed on macOS or Linux, so
their support is expected compatibility rather than verified hardware
certification. On Windows, UDP telemetry opens in a separate console; on
macOS and Linux, telemetry remains in the main terminal.

Install the dependencies:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

On macOS or Linux, activate the virtual environment with:

```bash
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Configuration

Before running the project, review [config/settings.py](config/settings.py):

- Serial port and interface.
- Sample rate and block size.
- UDP address and telemetry intervals.
- Session validation thresholds.
- FFT and PSD parameters.

Set local network credentials in the firmware, and do not commit them to the
repository:

```cpp
#define DIAG_WIFI_SSID       ""
#define DIAG_WIFI_PASSWORD   ""
#define DIAG_PC_IP           ""
```

## Usage

Run PDS1:

```powershell
python app.py --protocol pds1 --port COM6
```

Serial port examples by operating system:

```text
Windows: COM6
Linux:   /dev/ttyUSB0 or /dev/ttyACM0
macOS:   /dev/cu.usbmodemXXXX or /dev/cu.SLAB_USBtoUART
```

Run PDS2 in GRAVES mode:

```powershell
python app.py --protocol pds2 --port COM6 --mode graves
```

Run PDS2 with UDP telemetry:

```powershell
python app.py --protocol pds2 --port COM6 --mode graves --udp-telemetry
```

Compare the ESP32 filter against the PC reference filter:

```powershell
python app.py --protocol pds2 --port COM6 --mode graves --compare-filter
```

Replace the port with the one used by your system. Close the Arduino Serial
Monitor before starting PDS2. General command:

```bash
python app.py --protocol pds2 --port PUERTO_REAL --mode graves
```

## Hardware diagrams

<p align="center">
  <img src="docs/circuito/clasic_circuit.jpg"
       alt="Classic PDS-TR circuit wiring diagram"
       width="720">
</p>

<p align="center">
  <em>Main system connections.</em>
</p>

<p align="center">
  <img src="docs/circuito/circuito_cyberpunk_componentes.png"
       alt="PDS-TR circuit component diagram"
       width="720">
</p>

<p align="center">
  <em>Component layout and electrical connections.</em>
</p>

## Spectral analysis

The GUI uses a sliding window containing **1024 real samples**, equivalent to
64 ms at 16 kHz. Each new block advances the window by 160 samples, or 10 ms.

- FFT: 1024 points, no zero-padding, Hann window.
- Frequency resolution: 15.625 Hz.
- PSD: Welch method with 512-sample segments and 256-sample overlap.
- First complete spectrum: after 1024 samples have been accumulated.
- The history resets on mode changes to prevent mixing ORIGINAL and GRAVES data.

## Tests

Run the complete test suite:

```powershell
python -m pytest -q
```

Run the focused spectral analysis tests with:

```powershell
python -m pytest -q tests/test_spectral_analysis.py tests/test_spectral_integration.py
```

Automated tests cover protocols, receivers, channel synchronization, and
spectral analysis. GUI and hardware validation require a connected ESP32.

## Experimental validation

During extended tests lasting more than 10 minutes, the main metrics remained
consistent and the visualization stayed continuous and smooth. Some sessions
recorded frames with altered data and a CRC mismatch, averaging approximately
**1.5 frames**.

The receiver rejected these frames because they failed CRC validation. This
observation should not be confused with sequence gaps or assumed to indicate
complete frame loss; no perceptible interruption in the interface was
observed. Interpret metrics per session alongside the total frame count,
duration, and serial/UDP logs.

These results are preliminary experimental observations. Record repeated
sessions before drawing conclusions about representative rates or variability.

## Firmware

The firmware v0.4.0 guide, PDC2 handshake, and acceptance criteria are
documented in [docs/FIRMWARE.md](docs/FIRMWARE.md).

## Support this project

<p align="center">
  <img src="docs/assets/star.gif"
       alt="Animated golden star"
       width="220">
  <br>
  <strong>⭐ If you find this project useful, please give it a star!</strong>
  <br>
  Your support motivates us to keep improving the project and sharing more up-to-date versions.
</p>

