PDS-TR — módulo FIR antialias y decimador por 2

Archivos:
- fir_antialias.h: módulo C++ header-only para Arduino ESP32.
- fir_coefficients.csv: coeficientes en coma flotante.
- verify_response.py: vuelve a calcular y graficar la respuesta (requiere numpy, scipy, matplotlib).
- design_summary.txt: especificaciones y resultados.

Integración:
1. Copiar fir_antialias.h a la carpeta del sketch o al directorio del proyecto.
2. Incluir: #include "fir_antialias.h"
3. Crear una instancia: PDSAntialias::FirDecimator2 antialias;
4. Para cada muestra ADC a 32 kHz, convertirla a float en unidades consistentes y llamar:
   float y;
   if (antialias.process(sample, y)) { ... salida a 16 kHz ... }
5. Mantener la misma instancia entre bloques; NO reiniciar por bloque.
6. La salida y conserva la escala de la entrada. Si el ADC está en cuentas, y también queda en cuentas aproximadamente.
7. El código no está integrado al firmware completo ni probado en hardware. Primero hacer prueba de compilación y medir tiempos.
8. Importante: la decimación debe ocurrir DESPUÉS del FIR. El filtro no sustituye un filtro analógico antes del ADC.
