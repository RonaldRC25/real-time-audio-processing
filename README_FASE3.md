# PDS-TR — Fase 3: receptor PDS2 en Python

Este paquete es un **overlay** para integrar en el proyecto `PC_Python` existente. No reemplaza ni elimina la aplicación, el RingBuffer, la GUI o el receptor PDS1 actual.

## Archivos

- `protocol/pds2.py`: parser incremental PDS2, CRC-32/IEEE, S24LE y compatibilidad de lectura PDS1.
- `network/pds2_serial_receiver.py`: hilo USB-Serial a 2 Mbps; enruta el canal de entrada y el canal filtrado ESP32 a RingBuffers `int32` separados; estadísticas de secuencia y comando `send_mode()`.
- `tests/`: pruebas unitarias sin hardware.

## Protocolo implementado

- PDS2 header `<4sBBBBIIHHHH`, 24 bytes.
- 16 kHz, 160 muestras por bloque, S24LE.
- ORIGINAL: 480 B payload / 508 B trama; entrada solamente.
- GRAVES: 960 B payload / 988 B trama; input channel primero, filtered channel después.
- CRC-32/IEEE sobre header + payload; CRC uint32 little-endian al final.
- Sequence uint32, wrap-around soportado.
- PDS1 legacy: `<IIIHH` + 480 B S24LE, 496 B sin CRC; opcionalmente aceptado.

## Integración en el proyecto PC_Python

1. Copia `protocol/pds2.py` a `PC_Python/protocol/pds2.py`.
2. Copia `network/pds2_serial_receiver.py` a `PC_Python/network/pds2_serial_receiver.py`.
3. Conserva el `RingBuffer` existente de audio S24LE (`numpy.int32`), que debe implementar `write()`, `clear()` y `statistics()`.
4. Crea dos buffers de 8192 muestras, uno para input y otro para filtered:

```python
from buffer.ring_buffer import RingBuffer
from network.pds2_serial_receiver import PDS2SerialReceiver

input_ring = RingBuffer(8192)
filtered_ring = RingBuffer(8192)
receiver = PDS2SerialReceiver(
    input_ring=input_ring,
    filtered_ring=filtered_ring,
    port="COM6",
    baudrate=2_000_000,
)
receiver.start()
# Para cambiar modo mientras el receptor está activo:
receiver.send_mode("ORIGINAL")  # transmite b'o'
receiver.send_mode("GRAVES")   # transmite b'g'
# Al cerrar:
receiver.stop()
```

5. En ORIGINAL, `filtered_ring` queda vacío; al cambiar de GRAVES a ORIGINAL, el buffer filtrado se limpia para evitar mostrar datos antiguos como salida actual.
6. No aplicar un filtro host-side en este receptor. El canal `filtered_ring` contiene la salida calculada en el ESP32. La bandera `--theory-filter` y la integración de GUI quedan para las fases posteriores.
7. El callback `on_frame`, si se usa, corre en el hilo serial; no actualizar widgets GUI directamente desde él.

## Ejecutar pruebas

Desde la raíz del paquete extraído:

```bash
python -m pytest -q

Alternativa: `python -m unittest discover -s tests -v`
```

Dependencias del proyecto: `numpy`; para abrir el COM, `pyserial`:

```bash
python -m pip install numpy pyserial
```

Las pruebas unitarias usan tramas sintéticas y no requieren ESP32. La validación de transmisión real se mantiene con el script `validate_pds2_serial.py` ya usado en la Fase 2.

## Estado

Este paquete valida parser, decodificación, CRC, recuperación de sincronismo, compatibilidad PDS1 y routing de canales con pruebas sintéticas. La recepción en vivo con el ESP32 y la integración completa en `app.py` todavía deben probarse en tu PC.
