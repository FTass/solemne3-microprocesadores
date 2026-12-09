"""Arduino falso para probar el puente sin hardware (solo para pruebas).

Se conecta al otro extremo de un par de pty creado con socat y se porta como el firmware:
manda la trama del Arduino cada 2 s y, si es el nodo con LED, aplica las órdenes, contesta cada
latido con el estado del LED y lo apaga si pasan 60 s sin orden ni latido (modo seguro).
Los dos nodos mandan JSON. Cada 10 tramas se envía una humedad inválida.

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

from puente.senales_led import PATRONES_SERIE

MODO_SEGURO_S = 60  # sin orden válida ni latido durante este tiempo, el LED se apaga
DURACION_PATRON = {"listo": 12, "cambio_lider": 5.6, "prueba": 2}
NOMBRES_PATRON = {codigo: nombre for nombre, codigo in PATRONES_SERIE.items()}


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Arduino falso sobre un puerto virtual")
    parser.add_argument("--puerto", required=True)
    parser.add_argument("--nodo", choices=["n1", "n2"], default="n2")
    parser.add_argument("--intervalo", type=float, default=2.0)
    parser.add_argument("--temperatura", type=float, default=24.0)
    args = parser.parse_args(argv)
    if args.intervalo <= 0 or not 0 <= args.temperatura <= 50:
        parser.error("Se requiere un intervalo positivo y una temperatura entre 0 y 50 °C")

    puerto = serial.Serial(args.puerto, 9600, timeout=0.1)
    tiene_led = args.nodo == "n1"
    hum = 51.8
    tramas, proxima = 0, time.monotonic()
    ordenes_vistas, ultimo_contacto = {}, time.monotonic()
    modo_seguro = False
    led = {"estado": "apagado", "id": "", "hasta": 0.0, "patron": None}

    def reportar():
        restante = max(0, round(led["hasta"] - time.monotonic())) if led["estado"] == "encendido" else 0
        mensaje = {"led": led["estado"], "id": led["id"], "restante_s": restante}
        if led["patron"]:
            mensaje["patron"] = led["patron"]
        puerto.write((json.dumps(mensaje) + "\n").encode())

    def apagar(id_orden):
        led.update(estado="apagado", id=id_orden, hasta=0.0, patron=None)
        reportar()

    if tiene_led:
        reportar()  # al arrancar, como el firmware: LED apagado

    while True:
        ahora = time.monotonic()
        if ahora >= proxima:
            proxima += args.intervalo
            tramas += 1
            temp = min(50, max(0, args.temperatura + random.uniform(-0.1, 0.1)))
            invalida = tramas % 10 == 0
            trama = {"nodo": args.nodo, "seq": tramas, "temp_C": round(temp, 1),
                     "hum_pct": 95.0 if invalida else hum}
            if tiene_led:
                trama.update(luz_lux=random.choice([0, 345]), dist_cm=42.0,
                             bpm=random.randint(60, 90), movimiento=random.randint(0, 1))
            puerto.write((json.dumps(trama) + "\n").encode())

        if led["estado"] != "apagado" and ahora >= led["hasta"]:
            apagar(led["id"])
        if tiene_led and not modo_seguro and ahora - ultimo_contacto >= MODO_SEGURO_S:
            modo_seguro = True
            apagar("modo_seguro")
            print("Modo seguro: LED apagado", flush=True)

        crudo = puerto.readline()
        if not crudo or not tiene_led:
            continue
        try:
            mensaje = json.loads(crudo)
        except ValueError:
            continue
        if mensaje == {"latido": 1}:
            ultimo_contacto = ahora
            if modo_seguro:
                led["id"] = ""
            modo_seguro = False
            reportar()
            print("Latido", flush=True)
            continue
        ordenes_vistas = {id_: instante for id_, instante in ordenes_vistas.items() if ahora - instante < 600}
        id_orden = mensaje.get("id")
        accion = mensaje.get("accion")
        ttl = mensaje.get("ttl_s")
        duracion = mensaje.get("duracion_s")
        codigo = mensaje.get("p")
        patron = NOMBRES_PATRON.get(codigo) if type(codigo) is int else None
        if patron:
            if (not modo_seguro and led["estado"] == "apagado" and isinstance(id_orden, str)
                    and id_orden not in ordenes_vistas):
                ordenes_vistas[id_orden] = ahora
                led.update(estado="parpadeando", id=id_orden, patron=patron, hasta=ahora + DURACION_PATRON[patron])
                reportar()
                print("Patrón iniciado:", patron, flush=True)
            continue
        if (not isinstance(id_orden, str) or not id_orden or id_orden in ordenes_vistas
                or accion not in ("encender", "apagar")
                or type(ttl) is not int or not 0 < ttl <= 600
                or type(duracion) is not int or not 10 <= duracion <= 300):
            print("Orden descartada por el Arduino:", mensaje, flush=True)
            continue
        ordenes_vistas[id_orden] = ultimo_contacto = ahora
        modo_seguro = False
        if accion == "encender":
            led.update(estado="encendido", id=id_orden, hasta=ahora + duracion, patron=None)
            reportar()
        else:
            apagar(id_orden)
        print("Orden aplicada:", mensaje, flush=True)


if __name__ == "__main__":
    main()
