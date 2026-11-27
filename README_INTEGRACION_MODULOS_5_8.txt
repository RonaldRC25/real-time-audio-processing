PC_PYTHON - ACTUALIZACIÓN INTEGRADA MÓDULOS 5–8
================================================

Este ZIP se integra en la RAÍZ del proyecto PC_Python. No contiene una
carpeta contenedora superior. Se basa en los archivos que el usuario adjuntó
para config/settings.py y config/app_config.py.

MÓDULOS 5–8
------------
signal_processing/metrics.py
config/app_config.py
config/settings.py
cli.py

ACTUALIZACIONES DE MÓDULOS PREVIOS NECESARIAS PARA EL ACOPLAMIENTO
------------------------------------------------------------------
application.py
network/serial_session.py
network/pds2_serial_receiver.py
processing/preprocess.py
processing/filter.py

Se incluyen las actualizaciones previas de PDS2 receiver, preprocess y filter
para que el paquete sea coherente con el firmware v0.4.0 y con el árbol
declarado. Aplicar el ZIP sobre la raíz PC_Python, aceptando reemplazar
los archivos listados. No borrar módulos restantes del proyecto.

CONFIGURACIÓN
------------
- Se conservan los parámetros de PDS1 de settings.py adjunto.
- El baudrate y los tiempos de inicio/handshake PDS2 se configuran en
  settings.py. Los tamanos de trama viven en sus modulos de protocolo para
  evitar definiciones duplicadas.
- PDS1: cabecera 16 B, 160 muestras S24LE, trama 496 B.
- PDS2 ORIGINAL: cabecera 24 B + 480 B payload + CRC32 = 508 B.
- PDS2 GRAVES: cabecera 24 B + 960 B payload + CRC32 = 988 B.
- Baudrate por defecto: PDS1 921600; PDS2 1500000 (configurable con --baud).

HANDSHAKE PDS2 v0.4.0
--------------------
El firmware requiere START -> READY -> SYNC_ACK -> PDC2 SYNC_OK para iniciar
audio. El handshake se ejecuta automaticamente en PDS2 y no puede omitirse;
se retiro la opcion `--sync`, que solo etiquetaba la sesion. El cierre usa
STOP/x y valida END_STREAM, `drain_status` y FINAL_ACK; un snapshot UDP sin
confirmacion serial no representa cierre normal.

MÉTRICAS
-------
`signal_processing/metrics.py` ofrece utilidades de comparacion, pero la
aplicacion runtime actual no las conecta. Por tanto no se producen RMSE ni
metricas equivalentes PC/ESP32 en la sesion normal.

RUTAS ZIP
---------
Todos los paths son relativos a la raíz del proyecto, conforme a
TREE_Y_CONEXIONES_PC_PYTHON.txt. No se incluyen __pycache__, .pyc ni archivos
fuera de las rutas de módulos.

VALIDACIÓN
---------
La suite completa del proyecto actual termina con 68 pruebas aprobadas y se
validaron rutas sinteticas PDC2. No se realizo prueba fisica con el ESP32 ni
se verifico firmware compilado/flasheado.
