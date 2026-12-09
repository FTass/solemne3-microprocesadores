/* Nodo n1 - equipo 07. Arduino UNO/Nano ATmega328P.
 * USB serie 9600, JSON por linea, compatible con puente/config.toml.
 * LED externo D5 por defecto -> resistencia 220-330 ohm -> anodo; catodo -> GND.
 * Si el montaje usa D6, compilar con -DEQ07_PIN_LED=6.
 * Requiere ArduinoJson, BH1750, DHT sensor library y PulseSensorPlayground.
 * No conectar Bluetooth a D0/D1 durante el uso por USB.
 */
#define USE_ARDUINO_INTERRUPTS true
#include <Wire.h>
#include <BH1750.h>
#include <DHT.h>
#include <PulseSensorPlayground.h>
#define ARDUINOJSON_POOL_CAPACITY 8
#include <ArduinoJson.h>
#include <math.h>
#include <string.h>

#ifndef EQ07_PIN_LED
#define EQ07_PIN_LED 5
#endif
const uint8_t PIN_DHT = 2, PIN_PIR = 4, PIN_LED = EQ07_PIN_LED;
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
unsigned long seq = 0;

bool ledEncendido = false, modoSeguro = false;
unsigned long ultimoContacto = 0, inicioLed = 0, duracionLed = 0;
char idEstado[41] = "";

enum PatronLed { SIN_PATRON, SISTEMA_LISTO, CAMBIO_LIDER, PRUEBA_LED };
PatronLed patronLed = SIN_PATRON;
char idPatron[41] = "";
uint8_t seriesRestantes = 0, pulsosRestantes = 0, pulsosPorSerie = 0;
uint16_t intervaloPatron = 0, pausaPatron = 0;
bool pulsoEncendido = false, pausaEntreSeries = false;
unsigned long cambioPatron = 0;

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
  if (patronLed != SIN_PATRON) Serial.print(F("parpadeando"));
  else Serial.print(ledEncendido ? F("encendido") : F("apagado"));
  Serial.print(F("\",\"id\":\"")); Serial.print(patronLed != SIN_PATRON ? idPatron : idEstado);
  Serial.print(F("\",\"restante_s\":")); Serial.print(restante);
  if (patronLed != SIN_PATRON) {
    Serial.print(F(",\"patron\":\""));
    if (patronLed == SISTEMA_LISTO) Serial.print(F("listo"));
    else if (patronLed == CAMBIO_LIDER) Serial.print(F("cambio_lider"));
    else Serial.print(F("prueba"));
    Serial.print('"');
  }
  Serial.println('}');
}

void apagar(const char* id) {
  digitalWrite(PIN_LED, LOW);
  patronLed = SIN_PATRON;
  ledEncendido = false;
  duracionLed = 0;
  if (id != idEstado) { strncpy(idEstado, id, sizeof(idEstado)-1); idEstado[40] = '\0'; }
  reportarEstado();
}

void iniciarPatron(PatronLed patron, const char* id, unsigned long ahora) {
  patronLed = patron;
  strcpy(idPatron, id);
  seriesRestantes = patron == PRUEBA_LED ? 1 : 3;
  pulsosPorSerie = patron == SISTEMA_LISTO ? 10 : patron == CAMBIO_LIDER ? 3 : 5;
  pulsosRestantes = pulsosPorSerie;
  intervaloPatron = patron == SISTEMA_LISTO ? 180 : 200;
  pausaPatron = patron == SISTEMA_LISTO ? 600 : 1000;
  pausaEntreSeries = false;
  pulsoEncendido = true;
  cambioPatron = ahora + intervaloPatron;
  digitalWrite(PIN_LED, HIGH);
  reportarEstado();
}

void revisarPatron(unsigned long ahora) {
  if (patronLed == SIN_PATRON || (long)(ahora - cambioPatron) < 0) return;
  if (pulsoEncendido) {
    pulsoEncendido = false;
    digitalWrite(PIN_LED, LOW);
    --pulsosRestantes;
  } else if (pausaEntreSeries || pulsosRestantes > 0) {
    pausaEntreSeries = false;
    pulsoEncendido = true;
    digitalWrite(PIN_LED, HIGH);
  } else {
    if (--seriesRestantes == 0) {
      patronLed = SIN_PATRON;
      reportarEstado();
      return;
    }
    pausaEntreSeries = true;
    pulsosRestantes = pulsosPorSerie;
    cambioPatron = ahora + pausaPatron;
    return;
  }
  cambioPatron = ahora + intervaloPatron;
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

void recibirLatido(unsigned long ahora) {
  revisarSeguridad(ahora);
  ultimoContacto = ahora;
  if (modoSeguro) idEstado[0] = '\0';
  modoSeguro = false;
  reportarEstado();
}

void procesarTrama(unsigned long edadMs) {
  unsigned long ahora = millis();
  if (strcmp_P(rx, PSTR("{\"latido\":1}")) == 0) {
    recibirLatido(ahora);
    return;
  }
  // Trama canónica del puente para avisos: {"p":2,"id":"eq07-led-..."}.
  // Es corta y se valida en RX sin asignar memoria del heap.
  if (strncmp_P(rx, PSTR("{\"p\":"), 5) == 0) {
    if (edadMs >= 3000UL || modoSeguro || ledEncendido || patronLed != SIN_PATRON) return;
    if (rx[5] < '1' || rx[5] > '3' || strncmp_P(rx + 6, PSTR(",\"id\":\""), 7) != 0) return;
    char* id = rx + 13;
    char* cierre = strchr(id, '"');
    if (!cierre || strcmp_P(cierre, PSTR("\"}")) != 0) return;
    *cierre = '\0';
    if (idValido(id) && strcmp(id, idPatron) != 0) {
      iniciarPatron(static_cast<PatronLed>(rx[5] - '0'), id, ahora);
    }
    return;
  }
  doc.clear();
  if (deserializeJson(doc, rx) || !doc.is<JsonObject>()) return;
  revisarSeguridad(ahora);
  // El latido es una trama independiente, no una orden.
  if (doc.size() == 1 && doc["latido"].is<int>() && doc["latido"].as<int>() == 1) {
    recibirLatido(ahora);
    return;
  }
  if (doc.containsKey("latido")) return;
  const char* id = doc["id"].as<const char*>();
  if (!idValido(id) || !doc["ttl_s"].is<long>()) return;
  long ttl = doc["ttl_s"].as<long>();
  if (ttl <= 0 || ttl > 600 || edadMs >= (unsigned long)ttl * 1000UL) return;
  const char* accion = doc["accion"].as<const char*>();
  if (!accion || !doc["duracion_s"].is<long>()) return;
  long duracion = doc["duracion_s"].as<long>();
  if (duracion < 10 || duracion > 300) return;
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
  patronLed = SIN_PATRON;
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
  Serial.print(F("{\"nodo\":\"n1\",\"seq\":")); Serial.print(++seq);
  Serial.print(F(",\"temp_C\":")); imprimirValor(t,0,50,2);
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
  reportarEstado();
  Wire.begin();
#if defined(ARDUINO_ARCH_AVR) || defined(WIRE_HAS_TIMEOUT)
  // Arduino AVR expone setWireTimeout aunque algunas versiones no definan WIRE_HAS_TIMEOUT.
  Wire.setWireTimeout(25000UL,true);
#endif
  bhOk=inicializarBH1750();
  dht.begin();
  pinMode(PIN_TRIGGER,OUTPUT); digitalWrite(PIN_TRIGGER,LOW);
  pinMode(PIN_ECHO,INPUT); pinMode(PIN_PIR,INPUT);
  pulseSensor.analogInput(PIN_PULSO); pulseSensor.setThreshold(525);
  pulsoOk=pulseSensor.begin();
  ultimoEnvio=ultimoContacto=ultimoIntentoBH=millis();
}

void loop() {
  unsigned long ahora=millis();
  revisarSeguridad(ahora);
  revisarPatron(ahora);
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
