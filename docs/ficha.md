# Ficha del proyecto · Equipo 07, grupo F

| Campo | Definición |
| --- | --- |
| Proyecto | **Microclima**. Monitoreo de un espacio interior y alerta anticipada ante subidas de temperatura. |
| Nodo físico `n1` | Arduino UNO por USB a la Raspberry Pi. DHT11 en D2 (`temp_C`, `hum_pct`), PIR en D4 (`movimiento`), BH1750 en A4/A5 (`luz_lux`), HY-SRF05 en D9/D10 (`dist_cm`), Pulse Sensor en A0 (`bpm`). |
| Nodo opcional `n2` | Arduino UNO por USB al PC, con firmware para un DHT11 en D2 si el laboratorio entrega el segundo conjunto. La configuración actual usa un único Arduino físico. |
| Variable crítica | Temperatura ambiente de `n1`, en °C. Las comparaciones usan la misma serie para evitar mezclar sensores en lugares distintos. |
| Horizonte | 120 s, seis ventanas de 20 s. Da tiempo para advertir una subida y permite comparar contra la persistencia con las mediciones históricas. El agente usa también una proyección de tendencia de hasta 300 s. |
| Actuador | LED externo en D5, con resistencia limitadora y retorno a GND. Señaliza una condición que requiere atención. |
| Decisión | Enciende si el pronóstico alcanza 27,5 °C o si una pendiente de al menos 0,05 °C/min proyecta cruzarlos en 300 s. Apaga cuando lectura y pronóstico bajan a 26,5 °C o menos y la última acción activa fue encender. |
| Estado seguro | LED apagado. El firmware lo aplica si durante 60 s no recibe latidos ni órdenes válidas. La pérdida de datos del modelo inhibe nuevas órdenes del agente. |
| Límites | Cuatro acciones por hora y cinco minutos entre acciones del agente. Seis alertas por hora. Duración normal de 120 s y permitida entre 10 y 300 s. La orden manual tiene prioridad durante diez minutos. |

Ficha reconstruida desde el firmware, el modelo publicado y `politicas.json`. La aprobación previa y la aceptación del montaje con un Arduino se verifican con el docente.
