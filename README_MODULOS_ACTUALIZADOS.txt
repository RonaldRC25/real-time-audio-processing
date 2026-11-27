PDS-TR - MODULOS 1 A 4 ACTUALIZADOS
===================================

Contenido del ZIP (rutas relativas a la raiz del proyecto PC_Python):

1. network/pds2_serial_receiver.py
2. application.py
3. processing/preprocess.py
4. processing/filter.py

Cambios principales:
- Receiver: demultiplexado serial PDS2/PDC2, validacion CRC PDC2,
  START/READY/SYNC_ACK/SYNC_OK y correlacion por session_id. Audio se
  entrega directamente a RingBuffers; no mantiene una cola de frames sin
  consumidor.
- Application: coordina handshake, cierre, drenaje del consumidor y
  presentacion de los canales de entrada/filtrado.
- Preprocess: normalización S24, DC blocker float32 (R=0.995) y cuantización
  S24 equivalente a floatToS24 del firmware.
- Filter: biquads Direct Form II Transposed en float32 con coeficientes del
  fir_bass_filter.h del firmware v0.4.0.

Compatibilidad de inicio:
El firmware PDS_TR_ESP32_PDS2_v0_4_0_session requiere START/READY/SYNC_ACK/
SYNC_OK para transmitir. El handshake se ejecuta automaticamente; `--sync`
se retiro porque era una etiqueta sin efecto sobre la ejecucion.

Comparación:
`signal_processing/metrics.py` contiene utilidades de comparacion, pero la
aplicacion runtime actual no las invoca. No se debe interpretar el reporte
final PDS2 como una comparacion numerica del filtro PC frente al ESP32.

Cierre:
- END_STREAM valida secuencia y conteo de tramas frente a la recepcion PC.
- FINAL_ACK requiere `drain_status == 0` y contadores concordantes con
  END_STREAM para considerarse exitoso.
- Serial y UDP se detienen antes de solicitar al consumidor que procese los
  bloques completos pendientes.

Validaciones realizadas en este entorno:
- py_compile de los cuatro módulos: correcto.
- Prueba sintética de equivalencia aritmética float32 del filtro: correcta.
- Prueba de cuantización S24: correcta.
- Prueba de PDC2 SYNC_OK y PDS2 fragmentados: correcta.
- Prueba simulada START/READY/SYNC_ACK/SYNC_OK con session_id: correcta.
- Suite completa del proyecto actual: 68 pruebas aprobadas.

No se ha validado una sesión física con ESP32 ni se ha compilado/flasheado
firmware en hardware.
