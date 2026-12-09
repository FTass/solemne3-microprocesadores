"""Tramas del Arduino → lecturas validadas.

Cada nodo define en config.toml cómo llegan sus datos ("csv" o "json") y qué variable es cada campo.
Así el mismo puente sirve para el Arduino A y para el B sin tocar código.
"""

from __future__ import annotations

import json
import math


class ParserLecturas:
    """Convierte una línea del Arduino en {variable: valor} y descarta NaN o valores fuera de rango."""

    def __init__(self, formato: str, campos, rangos: dict):
        if formato not in ("csv", "json"):
            raise ValueError(f"formato desconocido: {formato}")
        self.formato = formato
        self.campos = campos  # csv: lista en orden de llegada; json: {clave_del_arduino: variable}
        self.rangos = rangos  # {variable: [mínimo, máximo]} según la hoja de datos

    def parsear(self, linea: str) -> tuple[dict, list[str]] | None:
        """Devuelve (lecturas válidas, motivos de descarte), o None si la línea no es una trama."""
        crudas = self._separar(linea)
        if crudas is None:
            return None
        numeros = {variable: _a_numero(valor) for variable, valor in crudas.items()}
        validas, descartes = {}, []
        for variable, valor in numeros.items():
            if valor is None or math.isnan(valor) or math.isinf(valor):
                descartes.append(f"{variable}={crudas[variable]!r} no es un número válido")
                validas[variable] = None
                continue
            rango = self.rangos.get(variable)
            if rango and not rango[0] <= valor <= rango[1]:
                descartes.append(f"{variable}={valor} fuera de [{rango[0]}, {rango[1]}]")
                validas[variable] = None
                continue
            if variable == "movimiento" and valor not in (0, 1):
                descartes.append(f"{variable}={valor} debe ser cero o uno")
                validas[variable] = None
                continue
            validas[variable] = valor
        return validas, descartes

    def _separar(self, linea: str) -> dict | None:
        """Separa la línea en {variable: valor crudo}; None si no tiene la forma esperada."""
        if self.formato == "csv":
            partes = [parte.strip() for parte in linea.split(",")]
            if len(partes) != len(self.campos):
                return None
            return dict(zip(self.campos, partes))
        try:
            datos = json.loads(linea)
        except ValueError:
            return None
        if not isinstance(datos, dict):
            return None
        crudas = {variable: datos[clave] for clave, variable in self.campos.items() if clave in datos}
        return crudas or None


def _a_numero(valor):
    """'23.4' → 23.4, '78' → 78 (entero), 'nan' → nan; None si no es un número."""
    if isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        return valor
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return None
    if numero.is_integer() and "." not in valor and "e" not in valor.lower():
        return int(numero)
    return numero
