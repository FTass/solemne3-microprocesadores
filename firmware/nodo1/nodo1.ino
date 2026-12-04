/* Nodo n1 - equipo 07. Arduino UNO/Nano ATmega328P.
 * USB serie 9600, JSON por linea, compatible con puente/config.toml.
 * LED externo D6 -> resistencia 220-330 ohm -> anodo; catodo -> GND.
 * Requiere ArduinoJson 6.x, BH1750, DHT sensor library y PulseSensorPlayground.
 * No conectar Bluetooth a D0/D1 durante el uso por USB.
 */
#define USE_ARDUINO_INTERRUPTS true
#include <Wire.h>
#include <BH1750.h>
#include <DHT.h>
#include <PulseSensorPlayground.h>
#include <ArduinoJson.h>
#include <math.h>
#include <string.h>

const uint8_t PIN_DHT = 2, PIN_PIR = 4, PIN_LED = 5;
const uint8_t PIN_TRIGGER = 9, PIN_ECHO = 10, PIN_PULSO = A0;
const unsigned long PERIODO_MS = 2000UL, SEGURO_MS = 60000UL;
const unsigned long REINTENTO_BH_MS = 10000UL;
const unsigned long CACHE_MS = 600000UL;
DHT dht(PIN_DHT, DHT11);
BH1750 lightMeter;
PulseSensorPlayground pulseSensor;

bool bhOk = false, pulsoOk = false, movimiento = false;
int bpm = 0;
unsigned long ultimoLatidoPulso = 0, ultimoEnvio = 0, ultimoIntentoBH = 0;

bool ledEncendido = false, modoSeguro = false;
unsigned long ultimoContacto = 0, inicioLed = 0, duracionLed = 0;
char idEstado[41] = "";

// Memoria acotada: no se expulsa un ID durante la ventana maxima de vigencia.
// Si se llena, se rechazan nuevas ordenes y se apaga preventivamente.
struct OrdenVista { char id[41]; unsigned long instante; };
const uint8_t MAX_IDS = 12;
OrdenVista vistas[MAX_IDS] = {};
char rx[160];
uint8_t rxLen = 0;
bool rxDesbordado = false;
unsigned long inicioTrama = 0;
StaticJsonDocument<256> doc;

bool rango(float v, float minimo, float maximo) {
  return !isnan(v) && !isinf(v) && v >= minimo && v <= maximo;
}

bool inicializarBH1750() {
  return lightMeter.begin(BH1750::CONTINUOUS_HIGH_RES_MODE, 0x23) ||
         lightMeter.begin(BH1750::CONTINUOUS_HIGH_RES_MODE, 0x5C);
}

float leerDistancia() {
  digitalWrite(PIN_TRIGGER, LOW); delayMicroseconds(2);
  digitalWrite(PIN_TRIGGER, HIGH); delayMicroseconds(10);
  digitalWrite(PIN_TRIGGER, LOW);
  unsigned long us = pulseIn(PIN_ECHO, HIGH, 30000UL);
  return us ? us * 0.0343f / 2.0f : NAN;
}

void reportarEstado() {
  unsigned long restante = 0;
  if (ledEncendido) {
    unsigned long transcurrido = millis() - inicioLed;
    if (transcurrido < duracionLed) restante = (duracionLed - transcurrido + 999UL) / 1000UL;
  }
  Serial.print(F("{\"led\":\""));
  Serial.print(ledEncendido ? F("encendido") : F("apagado"));
  Serial.print(F("\",\"id\":\"")); Serial.print(idEstado);
  Serial.print(F("\",\"restante_s\":")); Serial.print(restante);
  Serial.println('}');
}

void apagar(const char* id) {
  digitalWrite(PIN_LED, LOW);
  ledEncendido = false;
  duracionLed = 0;
  if (id != idEstado) { strncpy(idEstado, id, sizeof(idEstado)-1); idEstado[40] = '\0'; }
  reportarEstado();
}

void revisarSeguridad(unsigned long ahora) {
  if (!modoSeguro && ahora - ultimoContacto >= SEGURO_MS) {
    modoSeguro = true;
    apagar("modo_seguro");
  } else if (ledEncendido && ahora - inicioLed >= duracionLed) {
    apagar(idEstado);
  }
}

bool idValido(const char* id) {
  if (!id) return false;
  size_t n = strlen(id);
  if (n == 0 || n > 40) return false;
  for (size_t i=0; i<n; ++i) {
    char c=id[i];
    if (!((c>='a' && c<='z') || (c>='A' && c<='Z') ||
          (c>='0' && c<='9') || c=='_' || c=='.' || c==':' || c=='-')) return false;
  }
  return true;
}

// Devuelve -2 si repetida, -1 si no queda espacio, o indice libre.
int buscarOrden(const char* id, unsigned long ahora) {
  int libre = -1;
  for (uint8_t i=0; i<MAX_IDS; ++i) {
    if (vistas[i].id[0] && ahora - vistas[i].instante >= CACHE_MS) vistas[i].id[0] = '\0';
    if (!vistas[i].id[0]) { if (libre < 0) libre=i; }
    else if (strcmp(vistas[i].id,id)==0) return -2;
  }
  return libre;
}

void procesarTrama(unsigned long edadMs) {
  doc.clear();
  if (deserializeJson(doc, rx) || !doc.is<JsonObject>()) return;
  unsigned long ahora = millis();
  revisarSeguridad(ahora);
  // El latido es una trama independiente, no una orden.
  if (doc.size() == 1 && doc["latido"].is<int>() && doc["latido"].as<int>() == 1) {
    ultimoContacto = ahora; modoSeguro = false; reportarEstado(); return;
  }
  if (doc.containsKey("latido")) return;
  const char* id = doc["id"].as<const char*>();
  const char* accion = doc["accion"].as<const char*>();
  if (!idValido(id) || !accion || !doc["duracion_s"].is<long>() || !doc["ttl_s"].is<long>()) return;
  long duracion = doc["duracion_s"].as<long>(), ttl = doc["ttl_s"].as<long>();
  if (duracion < 10 || duracion > 300 || ttl <= 0 || ttl > 600) return;
  if (edadMs >= (unsigned long)ttl * 1000UL) return;
  bool encender = strcmp(accion,"encender") == 0;
  if (!encender && strcmp(accion,"apagar") != 0) return;
  int posicion = buscarOrden(id, ahora);
  if (posicion == -2) return;
  if (posicion < 0) {
    // Cache llena: no ejecutar orden como valida. Apagado preventivo local.
    apagar("cache_llena"); return;
  }
  strcpy(vistas[posicion].id, id); vistas[posicion].instante = ahora;
  ultimoContacto = ahora; modoSeguro = false;
  if (encender) {
    strcpy(idEstado,id);
    inicioLed = ahora; duracionLed = (unsigned long)duracion * 1000UL;
    ledEncendido = true; digitalWrite(PIN_LED,HIGH); reportarEstado();
  } else apagar(id);
}

void atenderSerie() {
  // Presupuesto acotado por vuelta: no bloquear sensores ni watchdog.
  for (uint8_t i=0; i<64 && Serial.available()>0; ++i) {
    char c = (char)Serial.read();
    if (c == '\n') {
      if (!rxDesbordado && rxLen) { rx[rxLen]='\0'; procesarTrama(millis()-inicioTrama); }
      rxLen=0; rxDesbordado=false;
    } else if (c != '\r' && !rxDesbordado) {
      if (rxLen==0) inicioTrama=millis();
      if (rxLen < sizeof(rx)-1) rx[rxLen++]=c;
      else rxDesbordado=true;
    }
  }
}

void imprimirValor(float v, float minimo, float maximo, uint8_t decimales) {
  if (rango(v,minimo,maximo)) Serial.print(v,decimales);
  else Serial.print(F("null"));
}

void enviarLecturas(unsigned long ahora) {
  float t = dht.readTemperature(), h = dht.readHumidity();
  float lux = NAN;
  if (bhOk) {
    lux = lightMeter.readLightLevel();
    if (!rango(lux,0,65535)) { bhOk=false; ultimoIntentoBH=ahora; }
  } else if (ahora - ultimoIntentoBH >= REINTENTO_BH_MS) {
    ultimoIntentoBH=ahora; bhOk=inicializarBH1750();
  }
  float distancia = leerDistancia();
  // Vaciar RX antes de transmitir: a 9600 bps la salida puede ocupar decenas de ms.
  atenderSerie();
  revisarSeguridad(millis());
  if (digitalRead(PIN_PIR)==HIGH) movimiento=true;
  // Priorizar la respuesta de control si la UART todavia esta ocupada.
  if (Serial.availableForWrite() < 60) return;
  Serial.print(F("{\"temp_C\":")); imprimirValor(t,0,50,2);
  Serial.print(F(",\"hum_pct\":")); imprimirValor(h,20,90,2);
  Serial.print(F(",\"luz_lux\":")); imprimirValor(lux,0,65535,1);
  Serial.print(F(",\"dist_cm\":")); imprimirValor(distancia,2,400,2);
  Serial.print(F(",\"bpm\":"));
  if (pulsoOk && bpm>0 && bpm<=240 && millis()-ultimoLatidoPulso<=5000UL) Serial.print(bpm);
  else Serial.print(F("null"));
  Serial.print(F(",\"movimiento\":")); Serial.print(movimiento ? 1 : 0);
  Serial.println('}'); movimiento=false;
}

void setup() {
  digitalWrite(PIN_LED,LOW); pinMode(PIN_LED,OUTPUT);
  Serial.begin(9600);
  Wire.begin();
#ifdef WIRE_HAS_TIMEOUT
  Wire.setWireTimeout(25000UL,true);
#endif
  bhOk=inicializarBH1750();
  dht.begin();
  pinMode(PIN_TRIGGER,OUTPUT); digitalWrite(PIN_TRIGGER,LOW);
  pinMode(PIN_ECHO,INPUT); pinMode(PIN_PIR,INPUT);
  pulseSensor.analogInput(PIN_PULSO); pulseSensor.setThreshold(525);
  pulsoOk=pulseSensor.begin();
  ultimoEnvio=ultimoContacto=ultimoIntentoBH=millis();
  reportarEstado();
}

void loop() {
  unsigned long ahora=millis();
  revisarSeguridad(ahora);
  atenderSerie();
  if (pulsoOk && pulseSensor.sawStartOfBeat()) {
    int nuevo=pulseSensor.getBeatsPerMinute();
    if (nuevo>0 && nuevo<=240) { bpm=nuevo; ultimoLatidoPulso=millis(); }
    else bpm=0;
  }
  if (digitalRead(PIN_PIR)==HIGH) movimiento=true;
  ahora=millis();
  if (ahora-ultimoEnvio>=PERIODO_MS) {
    ultimoEnvio=ahora; enviarLecturas(ahora);
  }
  revisarSeguridad(millis());
}
