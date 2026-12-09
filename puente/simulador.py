"""Simulador de telemetría: reproduce un CSV histórico como si fuera el Arduino.

Usa el mismo camino que el puente real (validación, cola local y MQTT) y marca cada mensaje
con "simulado": true. Puede levantar varios nodos a la vez. Las columnas del CSV que le tocan
a cada nodo están en config.toml (columnas_simulador).

Uso, desde la raíz del repo:
    python -m puente.simulador                     # n1 y n2 con el CSV histórico del repo
    python -m puente.simulador --nodos n2 --intervalo 0.5 --csv data/otro.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import signal
import threading
import time
from pathlib import Path

from puente.lecturas import ParserLecturas
from puente.soleme_captura import CARPETA, CONFIG_DEFECTO, ENV_DEFECTO, armar_puente, cargar_config, cargar_env

CSV_DEFECTO = CARPETA.parent / "data" / "grupo_1_20261018_sensores.csv"


class FuenteSimulada:
    """Entrega una fila del CSV cada `intervalo_s`, como línea CSV igual a la del Arduino.
    Si el nodo tiene actuador, contesta las órdenes como lo haría el firmware."""

    abierta = True

    def __init__(self, ruta_csv: Path, columnas: list[str], intervalo_s: float, actuador: str = ""):
        self.ruta_csv, self.columnas, self.intervalo_s, self.actuador = ruta_csv, columnas, intervalo_s, actuador
        self._archivo = None
        self._filas = self._abrir_csv()
        self._proxima = time.monotonic()
        self._respuestas = []  # líneas que "manda" el Arduino simulado (estado del actuador)
        self._estado = None    # último estado del actuador simulado

    def leer_linea(self) -> str | None:
        if self._respuestas:
            return self._respuestas.pop(0)
        espera = self._proxima - time.monotonic()
        if espera > 0:
            time.sleep(min(espera, 0.5))
            return None
        self._proxima += self.intervalo_s
        fila = next(self._filas, None)
        if fila is None:  # se terminó el CSV: vuelve a empezar
            self._filas = self._abrir_csv()
            fila = next(self._filas)
        return ",".join(fila[columna] for columna in self.columnas)

    def escribir(self, linea: str) -> bool:
        """Contesta como el firmware: aplica la orden, o responde el latido con el estado del actuador."""
        mensaje = json.loads(linea)
        if "accion" in mensaje:
            encendido = mensaje["accion"] == "encender"
            self._estado = {self.actuador: "encendido" if encendido else "apagado", "id": mensaje["id"],
                            "restante_s": mensaje["duracion_s"] if encendido else 0}
        if self._estado:
            self._respuestas.append(json.dumps(self._estado))
        return True

    def cerrar(self) -> None:
        if self._archivo:
            self._archivo.close()

    def _abrir_csv(self):
        self.cerrar()
        self._archivo = open(self.ruta_csv, newline="", encoding="utf-8")
        lineas = (linea.replace("\0", "") for linea in self._archivo)  # algunos CSV de la Raspi traen bytes nulos
        filas = csv.DictReader(lineas)
        faltan = set(self.columnas) - set(filas.fieldnames or [])
        if faltan:
            raise SystemExit(f"El CSV {self.ruta_csv} no tiene las columnas {sorted(faltan)}")
        return filas


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Simulador de telemetría desde CSV")
    parser.add_argument("--nodos", nargs="+", default=["n1", "n2"])
    parser.add_argument("--csv", type=Path, default=CSV_DEFECTO)
    parser.add_argument("--intervalo", type=float, default=2.0, help="segundos entre filas (el Arduino manda cada ~2 s)")
    parser.add_argument("--presentacion", action="store_true", help="Publica n2 en los tópicos de la presentación")
    parser.add_argument("--broker", help="host[:puerto] del broker; por defecto .env o config.toml")
    parser.add_argument("--config", type=Path, default=CONFIG_DEFECTO)
    parser.add_argument("--env", type=Path, default=ENV_DEFECTO)
    args = parser.parse_args(argv)
    if args.presentacion and args.nodos != ["n2"]:
        parser.error("--presentacion requiere --nodos n2")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    cargar_env(args.env)
    cfg = cargar_config(args.config)

    puentes = []
    for nodo in args.nodos:
        cfg_nodo = cfg["nodos"].get(nodo)
        if cfg_nodo is None:
            raise SystemExit(f"El nodo {nodo} no está en {args.config}")
        columnas = cfg_nodo["columnas_simulador"]
        fuente = FuenteSimulada(args.csv, columnas, args.intervalo, cfg_nodo.get("actuador", ""))
        lector = ParserLecturas("csv", columnas, cfg["rangos"])  # las columnas del CSV ya son las variables
        cliente = f"demo-{nodo}" if args.presentacion else f"sim-{nodo}"
        puentes.append(armar_puente(nodo, cfg, args.broker, fuente, lector, cliente=cliente,
                                    simulado=True, log=logging.getLogger(f"sim.{nodo}"),
                                    presentacion=args.presentacion))

    signal.signal(signal.SIGTERM, lambda *_: [p.detener() for p in puentes])  # kill / systemctl stop
    hilos = [threading.Thread(target=p.ejecutar, name=f"sim-{p.nodo}") for p in puentes]
    for hilo in hilos:
        hilo.start()
    try:
        while any(hilo.is_alive() for hilo in hilos):
            time.sleep(0.5)
    except KeyboardInterrupt:
        logging.getLogger("sim").info("Deteniendo simulador...")
    finally:
        for puente in puentes:
            puente.detener()
        for hilo in hilos:
            hilo.join()


if __name__ == "__main__":
    main()
