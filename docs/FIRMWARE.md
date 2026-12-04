# PDS-TR Firmware v0.4.0 — Sesión sincronizada (SDD-PDSTR-FW-004)

**Fecha:** 26-11-2026  
**Base:** v0.3.1  
**Estado:** Firmware v0.4.0 e integración PDS2/PDC2 en PC implementados;
validación con ESP32 físico pendiente.

---

## Seguridad

Las macros de red quedan vacías en el repositorio. Rellena SSID, clave e IP
solo en tu copia local antes de flashear y no publiques secretos.

---

## Contenido del paquete

```text
PDS_TR_ESP32_PDS2_v0_4_0_session/
├── PDS_TR_ESP32_PDS2_v0_4_0_session.ino
└── fir_bass_filter.h

PC_Python/protocol/control.py # parser, validadores y comandos PDC2

README_v0_4_0.md
```

---

## Qué implementa el firmware (SDD §4–§8)

### Máquina de estados
| Estado | Comportamiento |
|---|---|
| **IDLE** | Espera START. No transmite audio de sesión. |
| **READY** | Tras START; responde `READY\n`. Espera SYNC_ACK. |
| **SYNCED** | Sesión activa: adquiere, procesa y encola PDS2. |
| **STOPPING** | Adquisición deshabilitada; drena cola; END_STREAM → snapshot → FINAL_ACK. |
| **FINALIZED** | Cierre completado; espera nuevo START. |

### Handshake de inicio (SDD §4.2)
```text
PC  --START\n---->  ESP32
PC  <---READY\n---  ESP32
PC  --SYNC_ACK\n--> ESP32
                    (nuevo session_id + reset contadores de sesión)
PC  <---PDC2 SYNC_OK---  ESP32
                    (primera trama PDS2 solo después de SYNC_OK)
```

### Cierre (SDD §7)
```text
PC  --STOP\n / x--> ESP32
                    (estado STOPPING; deja de encolar PDS2)
                    (marcador de drenaje en la misma cola)
PC  <---PDC2 END_STREAM---
PC  <---UDP final (si Wi-Fi)---
PC  <---PDC2 FINAL_ACK---
```

### Protocolo PDC2 (SDD §5)
- Magic `PDC2`, cabecera 20 B, payload variable, CRC-32/IEEE LE.
- Tipos: `0x01 SYNC_OK`, `0x02 END_STREAM`, `0x03 FINAL_ACK`.
- Session ID de 8 bytes en cada trama de control.
- **No** se busca texto de ACK dentro del audio.

### Estadísticas (SDD §6)
- **Sesión:** se reinician al aceptar `SYNC_ACK` (protegido con critical section).
- **Acumulativas (life_*):** no se reinician con START/SYNC/STOP.
- Telemetría UDP reporta contadores de **sesión** + `session_id` + `final_snapshot`.

### Conservado (fuera de alcance SDD §1.3)
- Fs 16 kHz, bloque 160, PCM S24LE, PDS2 v1, CRC-32, I2S, filtro, limitador.

---

## Flashear

1. Abrir carpeta `PDS_TR_ESP32_PDS2_v0_4_0_session` en Arduino IDE.
2. Core ESP32 ≥ 3.0, placa ESP32 Dev Module.
3. (Opcional) Rellenar Wi-Fi solo en local:
   ```cpp
   #define DIAG_WIFI_SSID       "tu_ssid"
   #define DIAG_WIFI_PASSWORD   "tu_clave"
   #define DIAG_PC_IP           "x.x.x.x"
   ```
4. Compilar y subir.
5. **No** abrir Monitor Serie a 115200 con stream PDS2 activo (1 500 000 baud, binario).

---

## Integración PC-Python

`protocol/control.py` proporciona la validación compartida de cabecera, CRC,
SYNC_OK, END_STREAM y FINAL_ACK. `network/pds2_serial_receiver.py`
demultiplexa el flujo PDS2/PDC2; `SerialSession` ejecuta el handshake y el
cierre ordenado. La implementación está cubierta por pruebas automatizadas,
pero no se ha probado con un ESP32 físico.

### Comportamiento validado en el cliente

| Archivo | Cambio |
|---|---|
| `network/pds2_serial_receiver.py` | Demultiplexa PDS2/PDC2 y valida los campos y CRC usando el parser compartido. |
| `network/serial_session.py` | Ejecuta START → READY → SYNC_ACK → SYNC_OK y STOP → END_STREAM → FINAL_ACK. |
| `application.py` | Mantiene el consumidor hasta detener serial/UDP y procesa los bloques completos recibidos. |
| `processing/filter_comparison.py` | Con `--compare-filter`, calcula en PC DC blocker + Butterworth y compara contra GRAVES por frame/secuencia. |
| `network/udp_log_receiver.py` | Correlaciona la telemetría final por `session_id`. |
| `utils/session_report.py` | Rechaza cierre normal con END_STREAM inconsistente, `drain_status` fallido o ACK inválido. |

`FINAL_ACK` solo es exitoso con `drain_status == 0`, END_STREAM coherente
con la secuencia/conteo serial y contadores END_STREAM/FINAL_ACK concordantes.
Un snapshot UDP recibido sin confirmación serial se informa como cierre no
verificado. No hay una opción `--sync`: el handshake es obligatorio para el
firmware v0.4.0.

### Secuencia ejecutada por `SerialSession`

```python
# Flujo de control resumido
receiver.start()
serial_session.initialize_pds2()  # START/READY/SYNC_ACK/SYNC_OK
# ... sesión y recepción PDS2 ...
serial_session.request_controlled_stop()  # x
# El receptor valida END_STREAM y FINAL_ACK; aplicación detiene serial/UDP,
# después permite consumir los bloques completos que queden en RingBuffers.
```

---

## Criterios de aceptación (SDD §11) — firmware

| ID | Criterio | Firmware |
|---|---|---|
| TC-01 | START/READY/SYNC_ACK/SYNC_OK | Implementado |
| TC-02 | No audio antes de SYNC_OK | Implementado (`session_state == SYNCED`) |
| TC-03 | Contadores de sesión en cero tras sync | Implementado |
| TC-04 | Segunda sesión reinicia sin reboot | Implementado (nuevo START→SYNC) |
| TC-05 | Contadores life_* conservados | Implementado |
| TC-06 | PDS2 formato/CRC intactos | Sí |
| TC-07 | PDC2 sin buscar ACK en audio | Sí |
| TC-08 | END_STREAM tras audio pendiente | Marcador de drenaje en cola |
| TC-09 | FINAL_ACK con session_id | Sí |
| TC-12 | Timeout → drain_status=1 | Sí |
| TC-13 | Snapshot UDP final | Sí (si Wi-Fi) |
| TC-15 | Comandos inválidos no bloquean | Sí |

La opción de comparación es diagnóstica, opcional y no modifica la salida
PDS2 normal. Descarta los primeros 20 frames para mitigar el estado DC previo
al handshake; secuencia con huecos o cierre serial inválido anula el resultado.

La suite Python completa registra 82 pruebas aprobadas.
La validación física repetible con el ESP32 debe ampliarse con sesiones
prolongadas y suficientes repeticiones estadísticas.

---

## Observación experimental de tramas con CRC inválido

En sesiones reales prolongadas, superiores a 10 minutos, se han registrado
tramas con datos alterados y CRC no coincidente, con una cantidad mínima de
aproximadamente 1.5 tramas en promedio. Las métricas registradas por el
sistema permanecieron consistentes y la interfaz mostró una reproducción
fluida.

Estas tramas no deben interpretarse automáticamente como tramas perdidas:
el receptor las rechaza al fallar la validación CRC. Su rechazo no implica
necesariamente un hueco de secuencia ni produjo una interrupción visible en
la reproducción ni en las ventanas temporales o espectrales.

Para documentar una validación reproducible conviene conservar, por cada
sesión:

- duración total;
- número de tramas recibidas;
- número de tramas con CRC inválido;
- número de huecos de secuencia reales;
- errores de cabecera;
- pérdidas estimadas por telemetría UDP;
- carga media/máxima del ESP32;
- tasa efectiva de tramas;
- observaciones sobre continuidad visual.

---

## Prueba manual rápida (firmware solo)

Con un terminal serial a **1500000** baud (herramienta que soporte binario):

```text
> START
< READY
> SYNC_ACK
< [bytes PDC2 SYNC_OK]
  (comienzan tramas PDS2)
> x
< [PDC2 END_STREAM][PDC2 FINAL_ACK]
```

Sin `SYNC_ACK`, no debe salir audio por UART aunque el I2S siga activo hacia la bocina.
