"""Arduino falso para probar el puente sin hardware (solo para pruebas).

Se conecta al otro extremo de un par de pty creado con socat y se porta como el firmware:
manda la trama CSV del Arduino A cada 2 s y, si es el nodo con LED, aplica las órdenes y
reporta el estado. Cada 10 tramas manda una humedad "nan" para probar el descarte.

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


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Arduino falso sobre un puerto virtual")
    parser.add_argument("--puerto", required=True)
    parser.add_argument("--nodo", choices=["n1", "n2"], default="n2")
    parser.add_argument("--intervalo", type=float, default=2.0)
    args = parser.parse_args(argv)

    puerto = serial.Serial(args.puerto, 9600, timeout=0.1)
    temp, hum = 23.4, 51.8
    tramas, proxima = 0, time.monotonic()
    ultimo_id, led_id, led_hasta = None, None, 0.0

    def reportar(estado, id_orden, restante):
        puerto.write((json.dumps({"led": estado, "id": id_orden, "restante_s": restante}) + "\n").encode())

    while True:
        ahora = time.monotonic()
        if ahora >= proxima:
            proxima += args.intervalo
            tramas += 1
            temp += random.uniform(-0.1, 0.1)
            hum += random.uniform(-0.3, 0.3)
            humedad = "nan" if tramas % 10 == 0 else f"{hum:.2f}"
            if args.nodo == "n1":  # temperatura,humedad,lux,distancia,bpm,movimiento
                linea = (f"{temp:.2f},{humedad},{random.uniform(340, 350):.1f},"
                         f"{random.uniform(40, 45):.2f},{random.randint(60, 90)},{random.randint(0, 1)}")
            else:                  # Arduino B: temperatura,humedad
                linea = f"{temp:.2f},{humedad}"
            puerto.write((linea + "\n").encode())

        if led_id and ahora >= led_hasta:  # terminó la duración: vuelve al estado seguro
            reportar("apagado", led_id, 0)
            led_id = None

        crudo = puerto.readline()
        if not crudo:
            continue
        try:
            orden = json.loads(crudo)
        except ValueError:
            continue
        if orden.get("ttl_s", 0) <= 0 or orden.get("id") == ultimo_id:
            print("Orden descartada por el Arduino:", orden, flush=True)
            continue
        ultimo_id = orden["id"]
        if orden["accion"] == "encender":
            led_id, led_hasta = orden["id"], ahora + orden["duracion_s"]
            reportar("encendido", led_id, orden["duracion_s"])
        else:
            led_id = None
            reportar("apagado", orden["id"], 0)
        print("Orden aplicada:", orden, flush=True)


if __name__ == "__main__":
    main()
