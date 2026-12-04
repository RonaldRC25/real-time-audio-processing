"""Prueba intermedia PDS-TR: receptor serial + consumidor del RingBuffer.

Colocar en la raiz del proyecto Python (donde existen config/, network/,
protocol/ y buffer/). No abre GUI ni realiza DSP.

Ejemplo Windows:
    python test_ringbuffer_consumer.py --port COM6 --duration 60
Ejemplos Linux/macOS:
    python test_ringbuffer_consumer.py --port /dev/ttyUSB0 --duration 60
    python test_ringbuffer_consumer.py --port /dev/cu.usbmodemXXXX --duration 60
"""

from __future__ import annotations

import argparse
import logging
import threading
import time

from buffer.ring_buffer import RingBuffer
from config.settings import RING_BUFFER_SAMPLES, SAMPLE_RATE
from network.serial_receiver import SerialReceiver


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Prueba serial PDS-TR con consumo concurrente del RingBuffer"
    )
    parser.add_argument(
        "--port",
        required=True,
        help="Puerto serial del ESP32: COM6, /dev/ttyUSB0 o /dev/cu.usbmodemXXXX",
    )
    parser.add_argument("--baud", type=int, default=921600, help="Baudios (default: 921600)")
    parser.add_argument("--duration", type=float, default=60.0, help="Duracion de prueba en segundos")
    parser.add_argument(
        "--consumer-hz", type=float, default=30.0,
        help="Frecuencia del consumidor simulada (default: 30 Hz, como la GUI)"
    )
    parser.add_argument(
        "--max-read", type=int, default=1024,
        help="Maximo de muestras por ciclo de consumo (default: 1024)"
    )
    args = parser.parse_args()

    if args.duration <= 0 or args.consumer_hz <= 0 or args.max_read <= 0:
        parser.error("duration, consumer-hz y max-read deben ser mayores que cero")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    ring = RingBuffer(RING_BUFFER_SAMPLES)
    receiver = SerialReceiver(ring_buffer=ring, port=args.port, baudrate=args.baud)
    stop_consumer = threading.Event()
    consumer_stats = {
        "samples_consumed": 0,
        "cycles": 0,
        "empty_cycles": 0,
        "max_available_seen": 0,
        "last_batch": 0,
    }
    consumer_lock = threading.Lock()

    def consume_loop() -> None:
        period = 1.0 / args.consumer_hz
        deadline = time.monotonic()
        while not stop_consumer.is_set():
            deadline += period
            batch = ring.read(args.max_read)
            with consumer_lock:
                consumer_stats["cycles"] += 1
                consumer_stats["samples_consumed"] += int(batch.size)
                consumer_stats["last_batch"] = int(batch.size)
                if batch.size == 0:
                    consumer_stats["empty_cycles"] += 1
                available = ring.statistics()["available"]
                consumer_stats["max_available_seen"] = max(
                    consumer_stats["max_available_seen"], available
                )
            delay = deadline - time.monotonic()
            if delay > 0:
                stop_consumer.wait(delay)
            else:
                # No acumular retraso indefinidamente si Windows se retrasa.
                deadline = time.monotonic()

    try:
        receiver.start()
        consumer = threading.Thread(target=consume_loop, name="RingBufferConsumer", daemon=True)
        consumer.start()
        start = time.monotonic()
        print(
            f"Prueba durante {args.duration:.1f} s | {args.port} | {args.baud} baudios | "
            f"consumidor {args.consumer_hz:g} Hz, maximo {args.max_read} muestras/ciclo."
        )
        print("No abras el Monitor Serial del IDE mientras se ejecuta esta prueba.")

        while time.monotonic() - start < args.duration:
            time.sleep(2.0)
            rx = receiver.statistics()
            rb = rx["ring_buffer"]
            with consumer_lock:
                cs = dict(consumer_stats)
            print(
                f"RX={rx['received_packets']:6d} pkt | perdidos={rx['lost_packets']:4d} | "
                f"muestras RX={rx['total_samples']:9d} | leidas={cs['samples_consumed']:9d} | "
                f"buffer={rb['available']:5d}/{rb['capacity']} | "
                f"sobrescritas={rb['total_overwritten']:7d} | "
                f"vacias={cs['empty_cycles']:4d} | serial_err={rx['serial_errors']}"
            )
    except KeyboardInterrupt:
        print("\nPrueba interrumpida por el usuario.")
    finally:
        stop_consumer.set()
        if 'consumer' in locals():
            consumer.join(timeout=2.0)
        receiver.stop()

    rx = receiver.statistics()
    rb = rx["ring_buffer"]
    with consumer_lock:
        cs = dict(consumer_stats)

    elapsed = max(time.monotonic() - start, 1e-9) if 'start' in locals() else 0.0
    expected_samples = elapsed * SAMPLE_RATE
    accounted = rb["total_read"] + rb["available"] + rb["total_overwritten"]

    print("\n========== RESUMEN FINAL ==========")
    print(f"Duracion aproximada             : {elapsed:.2f} s")
    print(f"Paquetes recibidos              : {rx['received_packets']}")
    print(f"Paquetes perdidos por secuencia : {rx['lost_packets']}")
    print(f"Cabeceras/paquetes invalidos    : {rx['invalid_headers']}/{rx['invalid_packets']}")
    print(f"Errores serial                  : {rx['serial_errors']}")
    print(f"Muestras recibidas               : {rx['total_samples']}")
    print(f"Muestras consumidas              : {cs['samples_consumed']}")
    print(f"Muestras leidas segun RingBuffer : {rb['total_read']}")
    print(f"Muestras disponibles al final    : {rb['available']}")
    print(f"Muestras sobrescritas            : {rb['total_overwritten']}")
    print(f"Maximo disponible observado      : {cs['max_available_seen']}")
    print(f"Ciclos consumidor / vacios       : {cs['cycles']} / {cs['empty_cycles']}")
    print(f"Tasa recibida                     : {rx['total_samples'] / elapsed:.1f} muestras/s")
    print(f"Referencia nominal                : {SAMPLE_RATE} muestras/s")
    print(f"Balance RingBuffer (read+avail+overwritten): {accounted}")
    print(f"Muestras RX                       : {rx['total_samples']}")

    if rx["received_packets"] == 0:
        print("RESULTADO: SIN TRAMAS. Revisa COM, firmware y baud rate.")
        return 2
    if rx["lost_packets"] or rx["serial_errors"] or rx["invalid_headers"] or rx["invalid_packets"]:
        print("RESULTADO: revisar errores del transporte/protocolo antes de avanzar.")
        return 1
    if rb["total_overwritten"] > 0:
        print("RESULTADO: el consumidor no vacio el buffer con suficiente rapidez; hubo sobrescritura.")
        return 1
    if accounted != rx["total_samples"]:
        print("RESULTADO: el balance del RingBuffer no coincide; revisar contadores o concurrencia.")
        return 1
    print("RESULTADO: prueba superada; recepcion y consumo concurrente sin sobrescrituras.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
