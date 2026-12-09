# Arduino n1

Arduino UNO con DHT11 en D2, PIR en D4, LED externo en D5, ultrasonido en D9/D10, Pulse Sensor en A0 y BH1750 en A4/A5. El LED usa una resistencia de 220–330 Ω en serie entre D5 y el ánodo, con el cátodo a GND. D5 corresponde al montaje confirmado.

Bibliotecas utilizadas para compilar en Arduino AVR Boards 1.8.8: ArduinoJson 7.4.3, BH1750 1.3.0, DHT sensor library 1.4.7, Adafruit Unified Sensor 1.1.15 y PulseSensor Playground 2.5.0.

```bash
arduino-cli compile --fqbn arduino:avr:uno firmware/nodo1
arduino-cli compile --fqbn arduino:avr:uno firmware/prueba_led
```

`prueba_led` cambia el estado de D5 cada segundo. Detén el puente del puerto antes de cargar el sketch aislado. Después, vuelve a cargar `nodo1` y arranca el puente. Para otro montaje que realmente use D6, agrega `--build-property compiler.cpp.extra_flags=-DEQ07_PIN_LED=6` al compilar ambos sketches.

El firmware reporta JSON a 9600 baudios con secuencia por arranque. El puente conserva su propia secuencia persistente para MQTT. Las muestras inválidas se representan con `null`. El timeout de I²C permite mantener la telemetría y el control del LED si el BH1750 deja de responder.
