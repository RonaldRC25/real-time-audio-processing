# Fase 4 — Integración inicial del consumidor PDS2

## Archivos del overlay

Copiar y reemplazar estos archivos en el proyecto `PC_Python`:

- `app.py`
- `visualisation/realtime_plot.py`
- `network/pds2_serial_receiver.py`

No se incluyen ni modifican PDS1, el firmware, ni el receptor UDP.

## Uso

PDS1 (flujo existente, predeterminado):

```powershell
python app.py --port COM5
```

PDS2 GRAVES (entrada + filtro real del ESP32):

```powershell
python app.py --protocol pds2 --port COM5
```

PDS2 ORIGINAL:

```powershell
python app.py --protocol pds2 --port COM5 --mode original
```

PDS2 a baudrate explícito:

```powershell
python app.py --protocol pds2 --port COM5 --baud 1500000
```

En la ventana PDS2, el selector ORIGINAL/GRAVES solicita el cambio de modo al firmware usando los comandos seriales existentes (`o` y `g`). Al abrir COM se espera 2.5 s para permitir el reinicio USB-UART del ESP32 antes de enviar el modo inicial.

## Comportamiento

- PDS1 conserva el filtro ejecutado en Python y el reporte existente.
- PDS2 no aplica un filtro en PC: la línea naranja representa el canal filtrado recibido desde el ESP32 en GRAVES.
- En ORIGINAL se representa solo el canal de entrada; no se genera una salida artificial.
- El receptor serial y el consumidor gráfico trabajan en hilos separados.
- La telemetría UDP sigue iniciándose y deteniéndose junto con la aplicación.

## Validación local sugerida

1. `python -m pytest tests/`
2. `python app.py --port COM5` para confirmar que PDS1 sigue funcionando.
3. `python app.py --protocol pds2 --port COM5 --mode graves` y observar entrada/salida.
4. Cambiar a ORIGINAL desde el selector y comprobar que desaparece la curva de salida.
5. Cambiar de nuevo a GRAVES y comprobar que vuelve la salida filtrada ESP32.

Nota: la prueba gráfica requiere un entorno con backend GUI de Matplotlib y el ESP32 conectado.
