# PC_Python — integración PDS2 y telemetría ESP32 v0.3

Este paquete conserva la integración GUI de Fase 4 (selector ORIGINAL/GRAVES) y es una copia de código fuente del proyecto PC_Python actualizado para
recibir el firmware `PDS_TR_ESP32_PDS2_v0_3_telemetry.ino`.

## Cambios

- `network/udp_log_receiver.py` reconoce los contadores acumulativos nuevos:
  - `pds2_frames_enqueued_total`
  - `pds2_frames_written_total`
- Los contadores acumulativos no se promedian. El receptor conserva el total
  observado y calcula incrementos por ventana entre reportes.
- `utils/session_report.py` centraliza el formato del reporte UDP y el resumen
  final PDS2. El reporte distingue:
  - ESP32: bloques, tiempos, errores I2S, cola PDS2, UART, descartes y errores Serial.
  - PC: tramas PDS2 válidas, pérdidas de secuencia, CRC, cabeceras inválidas y
    errores del receptor Serial.
  - UDP: datagramas, JSON, recepción esperada/observada, pérdidas estimadas y RSSI.
- La relación de recepción del reporte periódico usa el mismo intervalo que los
  contadores mostrados (por ejemplo, `1/2 = 50 %`), no el ratio acumulado de sesión.
- `app.py` usa el reporte común para la ventana UDP y el resumen final PDS2.
- Se configura UTF-8 en la consola principal y en la consola UDP separada para
  reducir caracteres corruptos en Windows.
- Se agregaron pruebas para los contadores, deltas por ventana, ratio UDP y
  resumen final PDS2.

## Ejecución

Desde la carpeta del proyecto, con el entorno virtual y dependencias instaladas:

```bash
python app.py --protocol pds2 --mode graves --port COM6 --udp-telemetry
```

- Cambia `COM6` por el puerto COM real.
- El baudrate PDS2 predeterminado es `1500000`.
- `--udp-telemetry` abre una consola independiente de reportes UDP en Windows.
- Sin `--udp-telemetry`, los reportes se mantienen en la terminal principal.
- Cierra Arduino Serial Monitor antes de iniciar la aplicación.

## Pruebas

La suite completa se ejecutó con las dependencias del proyecto disponibles:
**55 pruebas aprobadas**.

No se validó una sesión física ESP32-PC desde este entorno; la prueba real debe
confirmar que los campos UDP del firmware v0.3 llegan y aparecen en ambos
reportes.
