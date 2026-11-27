# Actualización PC-Python — Telemetría UDP y cierre controlado de sesión PDS-TR

**Fecha:** 26 de noviembre de 2026  
**Proyecto:** Procesamiento Digital de Señales en Tiempo Real (PDS-TR)  
**Tipo:** Actualización de módulos de recepción, coordinación de sesión y reporte final

---

## 1. Objetivo

Mejorar la confiabilidad del diagnóstico de sesión sin alterar el flujo de audio PDS2:

- Distinguir telemetría periódica de telemetría final confirmada.
- Coordinar un cierre ordenado de receptores (serial + UDP) y del consumidor.
- Diferenciar estadísticas del firmware de las contabilizadas por el PC.
- Detectar pérdida de telemetría, telemetría incompleta o ausencia de snapshot final.
- Mantener compatibilidad de interfaces con la arquitectura existente.

---

## 2. Módulos incluidos en este paquete

| Archivo | Ruta relativa en PC_Python |
|---|---|
| `settings.py` | `config/settings.py` |
| `udp_log_receiver.py` | `network/udp_log_receiver.py` |
| `pds2_serial_receiver.py` | `network/pds2_serial_receiver.py` |
| `serial_session.py` | `network/serial_session.py` |
| `session_report.py` | `utils/session_report.py` |
| `application.py` | `application.py` (raíz de PC_Python) |

---

## 3. Cambios realizados por módulo

### 3.1 `config/settings.py`
- Conserva todos los parámetros existentes (SAMPLE_RATE, DIAG_REPORT_MS, umbrales, etc.).
- Añade parámetros de cierre controlado:
  - `SESSION_FINAL_ACK_TIMEOUT_S` (default 6.0 s)
  - `SERIAL_DRAIN_TIMEOUT_S` (default 1.5 s)
  - `SERIAL_FORCED_JOIN_TIMEOUT_S` (default 2.0 s)
- Validaciones de valores positivos al importar.
- `DIAG_PERIOD_BLOCKS` sigue calculándose desde la configuración.

### 3.2 `network/udp_log_receiver.py`
- Clasificación ampliada de errores: decodificación, estructura, numéricos, oversize, socket.
- Detección de mensajes finales (`event_type="final"`, `final_snapshot=true`, etc.).
- Validación de `session_id` para rechazar finales de otra sesión.
- Método `wait_for_final_snapshot(timeout)` y flag `final_snapshot_received` en estadísticas.
- `stop(wait_final=..., final_timeout=...)` permite esperar el snapshot antes de cerrar el socket.
- Campos nuevos en `statistics()` y `window_snapshot()`: estado de snapshot final, telemetría obsoleta, errores de estructura.

### 3.3 `network/pds2_serial_receiver.py`
- Separación de cierre **normal** vs **forzado**.
- `request_stop()`: marca drenaje sin cerrar el puerto.
- `stop(forced=..., drain_timeout=...)`: drena bytes pendientes en cierre normal; cancela lectura en forzado.
- Estadísticas de cierre: bytes pendientes, tramas durante cierre, tramas incompletas, duración, modo de cierre, ACK final serial.
- `send_stop_command()`: envía señal de parada controlada al firmware (comando `x`).
- Reconocimiento de líneas de control `FINAL_ACK` / `SESSION_END` / `STOP_ACK`.

### 3.4 `network/serial_session.py`
- Máquina de estados: IDLE → OPENING → WAIT_READY → RUNNING → STOP_REQUESTED → WAIT_FINAL_ACK → DRAINING / FORCED_STOP → CLOSED.
- `request_controlled_stop()`: inicia la secuencia (comando al firmware + drenaje).
- `wait_final_ack(timeout)`: espera confirmación serial.
- `stop(forced=...)` coordina el cierre del receptor con el resultado (normal / timeout / forced).
- `session_summary()` para el reporte final.
- Compatibilidad total con el handshake START/READY existente.

### 3.5 `application.py`
- Secuencia de cierre ordenada:
  1. Registrar solicitud de cierre.
  2. Solicitar finalización controlada (serial + firmware).
  3. Mantener receptores activos y esperar snapshot final UDP / ACK serial (o timeout).
  4. Detener receptor serial (con drenaje).
  5. Detener receptor UDP.
  6. Esperar al consumidor de audio.
  7. Generar un único reporte final.
  8. Cerrar visualización.
- Inyecta información de cierre y muestras pendientes en las estadísticas para el reporte.
- No detiene el receptor UDP antes de tener oportunidad de recibir la telemetría final.

### 3.6 `utils/session_report.py`
- Nuevo estado de evaluación **INCOMPLETE** (además de OK / WARN / FAIL).
- `format_pds2_final_report` distingue:
  - Recepción serial en el PC.
  - Estadísticas del firmware (encoladas / UART).
  - Telemetría UDP y estado de snapshot final.
  - Resultado de cierre (normal / timeout / forced).
  - Muestras pendientes en buffers al cierre.
- No declara OK cuando falta el snapshot final verificable o el cierre fue forzado/timeout.
- Soporte de color ANSI para INCOMPLETE.

---

## 4. Dependencias

Sin cambios de dependencias externas. Se requiere:

- Python 3.9+ (anotaciones y typing ya usados).
- `pyserial` (ya requerido por el receptor serial).
- Módulos internos del proyecto: `protocol.pds2`, `buffer.ring_buffer`, `config.app_config`, etc.

---

## 5. Parámetros a verificar tras la instalación

| Parámetro | Valor por defecto | Notas |
|---|---:|---|
| `DIAG_REPORT_MS` | 4000 | Debe coincidir con el firmware |
| `DIAG_PERIOD_BLOCKS` | 400 | Calculado |
| `UDP_STALE_FACTOR` | 1.5 | → umbral de obsolescencia ≈ 6 s |
| `SESSION_FINAL_ACK_TIMEOUT_S` | 6.0 | Tiempo de espera de snapshot final |
| `SERIAL_DRAIN_TIMEOUT_S` | 1.5 | Drenaje de bytes seriales en cierre normal |
| `UDP_MIN_RECEIVE_RATIO` | 0.95 | Umbral WARN de recepción UDP |
| `ESP32_LOAD_WARN_PCT` | 50.0 | Umbral de carga |

---

## 6. Procedimiento de instalación

1. Cerrar completamente PC_Python.
2. Crear una copia de seguridad de los módulos actuales:
   ```bash
   mkdir -p backup_pre_udp_final
   cp config/settings.py network/udp_log_receiver.py network/pds2_serial_receiver.py \
      network/serial_session.py utils/session_report.py application.py backup_pre_udp_final/
   ```
3. Extraer el contenido de este ZIP **dentro** de la carpeta `PC_Python/` (respetando las subcarpetas `config/`, `network/`, `utils/`).
4. Verificar que los archivos quedaron en las rutas correctas.
5. Ejecutar comprobación de sintaxis:
   ```bash
   python -m compileall config network utils application.py
   ```
6. Ejecutar las pruebas automatizadas existentes:
   ```bash
   python -m pytest -q
   ```
7. Iniciar una sesión PDS2 de prueba corta y revisar el reporte final.
8. Mantener la copia de seguridad hasta completar la validación física con el ESP32.

---

## 7. Procedimiento de reversión

Restaurar los archivos desde la copia de seguridad:

```bash
cp backup_pre_udp_final/settings.py          config/
cp backup_pre_udp_final/udp_log_receiver.py  network/
cp backup_pre_udp_final/pds2_serial_receiver.py network/
cp backup_pre_udp_final/serial_session.py    network/
cp backup_pre_udp_final/session_report.py    utils/
cp backup_pre_udp_final/application.py       .
```

---

## 8. Pruebas recomendadas

### Unitarias / de regresión
- JSON válido e inválido, datagrama sobredimensionado, campos ausentes.
- Contador acumulativo normal y reiniciado.
- Telemetría obsoleta y telemetría final válida / de otra sesión.
- Cierre serial normal y forzado, timeout de confirmación final.
- Evaluación WARN e INCOMPLETE.

### Integración
1. Iniciar PDS2 en ORIGINAL y en GRAVES.
2. Verificar recepción de audio y telemetría simultánea.
3. Cambiar de modo durante la sesión.
4. Cerrar la GUI durante la recepción.
5. Simular pérdida de datagramas UDP y ausencia de snapshot final.
6. Verificar que el reporte no declara OK sin datos suficientes.
7. Prueba continua de 10–15 minutos con el ESP32 real.

---

## 9. Limitaciones conocidas

- La confirmación real de cierre depende de que el firmware implemente:
  - Identificación de sesión (`session_id`).
  - Emisión de un snapshot final (`event_type="final"` o `final_snapshot=true`).
  - (Opcional) línea de control serial `FINAL_ACK` / `SESSION_END`.
- El firmware v0.3 debe verificarse directamente; un snapshot local v0.1 no garantiza el soporte.
- Si el firmware no emite snapshot final, el PC declarará explícitamente **INCOMPLETE** o **WARN** en lugar de asumir un cierre limpio.
- El canal UDP permanece independiente: un error UDP no bloquea ni modifica el flujo de audio PDS2.

---

## 10. Compatibilidad requerida con firmware

Para obtener el máximo beneficio de esta actualización el firmware debería:

1. Incluir `session_id` en los mensajes de diagnóstico.
2. Emitir un mensaje final con `event_type="final"` (o `final_snapshot: true`) al terminar la sesión.
3. (Recomendado) Responder a un comando de parada controlada y/o emitir `FINAL_ACK` por serial.

Sin estas capacidades el PC sigue funcionando, pero el reporte marcará la ausencia de confirmación final.

---

## 11. Criterios de aceptación cumplidos en este paquete

- [x] Rutas de importación y nombres de clases/métodos conservados.
- [x] Protocolo binario PDS2 no alterado.
- [x] Canal UDP independiente del canal de audio.
- [x] Cierre normal y forzado diferenciados.
- [x] Contadores firmware vs PC presentados por separado.
- [x] Reporte final no confunde telemetría periódica con final.
- [x] Ausencia de snapshot final registrada explícitamente (INCOMPLETE / WARN).
- [x] Estructura del ZIP respeta la arquitectura de PC_Python.
