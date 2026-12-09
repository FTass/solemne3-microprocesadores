// Nodo opcional n2. Arduino UNO, DHT11 en D2, USB serial a 9600 baudios.
#include <DHT.h>
#include <math.h>

DHT dht(2, DHT11);
const unsigned long PERIODO_MS = 2000;
unsigned long ultimoEnvio = 0, secuencia = 0;

void imprimirMedicion(float valor, float minimo, float maximo) {
  if (isfinite(valor) && valor >= minimo && valor <= maximo) Serial.print(valor, 1);
  else Serial.print(F("null"));
}

void setup() {
  Serial.begin(9600);
  dht.begin();
  ultimoEnvio = millis();
}

void loop() {
  unsigned long ahora = millis();
  if (ahora - ultimoEnvio < PERIODO_MS) return;
  ultimoEnvio = ahora;
  Serial.print(F("{\"nodo\":\"n2\",\"seq\":")); Serial.print(++secuencia);
  Serial.print(F(",\"temp_C\":")); imprimirMedicion(dht.readTemperature(), 0, 50);
  Serial.print(F(",\"hum_pct\":")); imprimirMedicion(dht.readHumidity(), 20, 90);
  Serial.println('}');
}
