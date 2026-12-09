// Prueba aislada del LED externo con la misma selección de pin que n1.
#ifndef EQ07_PIN_LED
#define EQ07_PIN_LED 5
#endif

unsigned long ultimoCambio = 0;
bool encendido = false;

void setup() {
  digitalWrite(EQ07_PIN_LED, LOW);
  pinMode(EQ07_PIN_LED, OUTPUT);
}

void loop() {
  unsigned long ahora = millis();
  if (ahora - ultimoCambio < 1000UL) return;
  ultimoCambio = ahora;
  encendido = !encendido;
  digitalWrite(EQ07_PIN_LED, encendido ? HIGH : LOW);
}
