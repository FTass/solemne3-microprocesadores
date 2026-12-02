"""Arduino falso para probar el puente sin hardware (solo para pruebas).

Se conecta al otro extremo de un par de pty creado con socat y se porta como el firmware:
manda la trama del Arduino cada 2 s y, si es el nodo con LED, aplica las órdenes, contesta cada
latido con el estado del LED y lo apaga si pasan 60 s sin orden ni latido (modo seguro).
n1 manda CSV, como el Arduino A real, y n2 manda JSON. Cada 10 tramas manda una humedad inválida
para probar el descarte.

    socat pty,raw,echo=0,link=/tmp/tty_puente pty,raw,echo=0,link=/tmp/tty_arduino &
    python -m puente.arduino_falso --puerto /tmp/tty_arduino --nodo n2
    python -m puente.soleme_captura --nodo n2 --puerto /tmp/tty_puente
"""

from __future__ import annotations

import argparse
import json
import random
import time

import serial

MODO_SEGURO_S = 60  # sin orden válida ni latido durante este tiempo, el LED se apaga


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Arduino falso sobre un puerto virtual")
    parser.add_argument("--puerto", required=True)
    parser.add_argument("--nodo", choices=["n1", "n2"], default="n2")
    parser.add_argument("--intervalo", type=float, default=2.0)
    args = parser.parse_args(argv)

    puerto = serial.Serial(args.puerto, 9600, timeout=0.1)
    tiene_led = args.nodo == "n2"
    temp, hum = 23.4, 51.8
    tramas, proxima = 0, time.monotonic()
    ultimo_id, ultimo_contacto = None, time.monotonic()
    led = {"estado": "apagado", "id": "", "hasta": 0.0}

    def reportar():
        restante = max(0, round(led["hasta"] - time.monotonic())) if led["estado"] == "encendido" else 0
        puerto.write((json.dumps({"led": led["estado"], "id": led["id"], "restante_s": restante}) + "\n").encode())

    def apagar(id_orden):
        led.update(estado="apagado", id=id_orden, hasta=0.0)
        reportar()

    if tiene_led:
        reportar()  # al arrancar, como el firmware: LED apagado

    while True:
        ahora = time.monotonic()
        if ahora >= proxima:
            proxima += args.intervalo
            tramas += 1
            temp += random.uniform(-0.1, 0.1)
            hum += random.uniform(-0.3, 0.3)
            invalida = tramas % 10 == 0
            if args.nodo == "n1":  # Arduino A, CSV: temperatura,humedad,lux,distancia,bpm,movimiento
                humedad = "nan" if invalida else f"{hum:.2f}"
                linea = (f"{temp:.2f},{humedad},{random.uniform(340, 350):.1f},"
                         f"{random.uniform(40, 45):.2f},{random.randint(60, 90)},{random.randint(0, 1)}")
            else:                  # Arduino B, JSON (95 %RH está fuera del rango del DHT11)
                linea = json.dumps({"temp_C": round(temp, 1), "hum_pct": 95.0 if invalida else round(hum, 1)})
            puerto.write((linea + "\n").encode())

        if led["estado"] == "encendido" and ahora >= led["hasta"]:  # terminó la duración
            apagar(led["id"])
        if led["estado"] == "encendido" and ahora - ultimo_contacto >= MODO_SEGURO_S:
            apagar("modo_seguro")
            print("Modo seguro: LED apagado", flush=True)

        crudo = puerto.readline()
        if not crudo or not tiene_led:
            continue
        try:
            mensaje = json.loads(crudo)
        except ValueError:
            continue
        if "latido" in mensaje:
            ultimo_contacto = ahora
            reportar()
            print("Latido", flush=True)
            continue
        if mensaje.get("ttl_s", 0) <= 0 or mensaje.get("id") == ultimo_id:
            print("Orden descartada por el Arduino:", mensaje, flush=True)
            continue
        ultimo_id, ultimo_contacto = mensaje["id"], ahora
        if mensaje["accion"] == "encender":
            led.update(estado="encendido", id=mensaje["id"], hasta=ahora + mensaje["duracion_s"])
            reportar()
        else:
            apagar(mensaje["id"])
        print("Orden aplicada:", mensaje, flush=True)


if __name__ == "__main__":
    main()
