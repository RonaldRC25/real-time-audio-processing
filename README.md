# PDS-TR

**PDS-TR** es un sistema de adquisición, transmisión y procesamiento digital de señales en tiempo real para un ESP32. Adquiere audio de un INMP441, permite visualizar y comparar la señal original y filtrada, y presenta los resultados mediante una interfaz gráfica en Python.

<p align="center">
  <img src="docs/diagrama_sistema/diagrama_sistema.png"
       alt="Diagrama general del funcionamiento del sistema PDS-TR"
       width="900">
</p>

<p align="center">
  <em>Arquitectura general: adquisición, procesamiento, transporte y visualización.</em>
</p>

## Funcionalidades

- Adquisición de audio mono a 16 kHz.
- Transporte PDS1/PDS2 por USB-serial.
- Modos **ORIGINAL** y **GRAVES**.
- Filtro de graves ejecutado en el ESP32.
- Comparación opcional con una implementación de referencia en Python.
- Telemetría UDP con estado de sesión, carga de procesamiento y diagnósticos.
- FFT y PSD mediante una ventana deslizante de 1024 muestras.
- Handshake, cierre controlado y reporte final de sesión.
- Visualización temporal y espectral de entrada y salida.

## Arquitectura general

```text
INMP441 -> ESP32 -> USB-serial PDS1/PDS2 -> PC Python -> GUI
                       |
                       +----> Telemetría UDP opcional
```

El firmware y los módulos principales están organizados así:

| Componente | Responsabilidad |
|---|---|
| `PDS_TR_ESP32_PDS2_v0_4_0_session/` | Firmware ESP32, adquisición I2S, filtro y protocolo PDS2/PDC2 |
| `network/` | Receptores serial/UDP y coordinación de sesiones |
| `protocol/` | Cabeceras, decodificación, CRC y mensajes de control |
| `processing/` | Preprocesamiento, filtros y análisis espectral |
| `buffer/` | Buffer circular para bloques de audio |
| `visualisation/` | Representación temporal y espectral |
| `utils/` | Evaluación y reporte final de sesiones |
| `tests/` | Pruebas unitarias e integración sintética |

## Requisitos

- Windows, macOS o Linux.
- Python 3.10 o superior.
- ESP32 compatible.
- Arduino ESP32 core 3.0 o posterior para flashear el firmware.
- Puerto USB-serial disponible.

El software puede ejecutarse en las tres plataformas mediante `pyserial`.
La ejecución física no ha sido validada de manera repetible en macOS y Linux,
por lo que estos pasos corresponden a compatibilidad prevista y no a una
certificación probada en hardware. En Windows, la consola UDP separada se
abre automáticamente; en macOS y Linux, el resumen permanece en la terminal
principal.

Instalar las dependencias:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

## Configuración

Antes de ejecutar el proyecto, revise [config/settings.py](config/settings.py):

- Puerto e interfaz serial.
- Frecuencia de muestreo y tamaño de bloque.
- Dirección UDP y intervalos de telemetría.
- Umbrales de validación de sesión.
- Parámetros de FFT y PSD.

En el firmware, configure las credenciales locales sin subirlas al repositorio:

```cpp
#define DIAG_WIFI_SSID       ""
#define DIAG_WIFI_PASSWORD   ""
#define DIAG_PC_IP           ""
```

## Ejecución

PDS1:

```powershell
python app.py --protocol pds1 --port COM6
```

Ejemplos según el sistema operativo:

```text
Windows: COM6
Linux:   /dev/ttyUSB0 o /dev/ttyACM0
macOS:   /dev/cu.usbmodemXXXX o /dev/cu.SLAB_USBtoUART
```

PDS2 en modo GRAVES:

```powershell
python app.py --protocol pds2 --port COM6 --mode graves
```

PDS2 con telemetría UDP:

```powershell
python app.py --protocol pds2 --port COM6 --mode graves --udp-telemetry
```

Comparar el filtro ESP32 con el filtro teórico del PC:

```powershell
python app.py --protocol pds2 --port COM6 --mode graves --compare-filter
```

Cambie el puerto por el correspondiente a su sistema. Cierre el Monitor Serial
de Arduino antes de iniciar PDS2. La sintaxis general es:

```bash
python app.py --protocol pds2 --port PUERTO_REAL --mode graves
```

## Diagramas de hardware

<p align="center">
  <img src="docs/circuito/clasic_circuit.jpg"
       alt="Diagrama clásico de conexiones del circuito PDS-TR"
       width="720">
</p>

<p align="center">
  <em>Conexiones principales del sistema.</em>
</p>

<p align="center">
  <img src="docs/circuito/circuito_cyberpunk_componentes.png"
       alt="Diagrama de componentes del circuito PDS-TR"
       width="720">
</p>

<p align="center">
  <em>Distribución de componentes y conexiones eléctricas.</em>
</p>

## Análisis espectral

La GUI utiliza una ventana deslizante que contiene **1024 muestras reales**, equivalentes a 64 ms a 16 kHz. Cada nuevo bloque desplaza la ventana 160 muestras, es decir, 10 ms.

- FFT: 1024 puntos, sin zero-padding y con ventana Hann.
- Resolución frecuencial: 15.625 Hz.
- PSD: Welch con segmentos de 512 muestras y solapamiento de 256.
- Muestra completa: primera actualización después de acumular 1024 muestras.
- Al cambiar de modo se reinicia el historial para evitar mezclar ORIGINAL y GRAVES.

## Pruebas

Ejecutar la suite completa:

```powershell
python -m pytest -q
```

Las pruebas dirigidas al análisis espectral pueden ejecutarse con:

```powershell
python -m pytest -q tests/test_spectral_analysis.py tests/test_spectral_integration.py
```

Las pruebas automatizadas cubren protocolos, receptores, sincronía de canales y análisis espectral. La validación gráfica y física requiere el ESP32 conectado.

## Validación experimental

Durante pruebas prolongadas con el sistema implementado, superiores a
10 minutos, se ha observado consistencia en las métricas principales y una
visualización continua y fluida. En algunas sesiones se registraron tramas
cuyos datos estaban alterados y cuyo CRC no coincidió, con una cantidad mínima
de aproximadamente **1.5 tramas en promedio**.

Estas tramas fueron rechazadas por el receptor al detectar que su contenido
no superaba la validación CRC. Esto no representa necesariamente una pérdida
de tramas completa ni produjo una interrupción perceptible en la interfaz.
Las métricas deben interpretarse por sesión junto con el número total de
tramas, la duración y el registro serial/UDP.

Las pruebas prolongadas y su cálculo estadístico deben registrarse como
observaciones experimentales hasta contar con suficientes sesiones repetibles
para estimar una tasa y una desviación representativas.

## Firmware

La guía técnica del firmware v0.4.0, el handshake PDC2 y los criterios de aceptación están en [docs/FIRMWARE.md](docs/FIRMWARE.md).

