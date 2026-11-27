PAQUETE DE ACTUALIZACIÓN PDS-TR PC_Python
Fecha: 27-11-2026

Contenido del ZIP: archivos actualizados con rutas relativas a la raíz de PC_Python.
Extraer directamente sobre la carpeta raíz del proyecto y aceptar reemplazar los archivos.
No contiene una copia completa del proyecto ni los archivos que no fueron modificados.

Cambios incluidos en esta integración:
- Asociar UDP con session_id PDS2 tras SYNC_OK (normalización al formato JSON del firmware).
- Rechazar telemetría periódica/final con ID de sesión diferente o ausente cuando hay sesión esperada.
- Separar snapshot final del contador/ratio de diagnósticos periódicos.
- Evitar deadlock al recibir campos numéricos NaN/Infinity.
- Reporte final advierte si falta FINAL_ACK o no coincide el ID de sesión.
- Mantener los módulos integrados de protocolo PDS2/PDC2 y configuración de los paquetes previos.

Verificación realizada al generar: compilación sintáctica de los módulos Python incluidos,
pruebas unitarias específicas de filtros de sesión, ratio periódico y valores no finitos,
y validación de integridad del ZIP. No equivale a una prueba de hardware ESP32-PC.
