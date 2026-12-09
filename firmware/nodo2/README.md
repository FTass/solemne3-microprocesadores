# Arduino n2 opcional

Arduino UNO con DHT11 en D2 y salida JSON por USB a 9600 baudios. El PC puede servir el respaldo con el nodo ausente. El firmware se compiló sin un segundo Arduino físico conectado.

```bash
arduino-cli compile --fqbn arduino:avr:uno firmware/nodo2
.venv/bin/python -m puente.soleme_captura --nodo n2 --puerto /dev/serial/by-id/<dispositivo>
```
