from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class BaseDatos:
    def __init__(self, ruta: str | Path):
        self.ruta = Path(ruta)
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conexion = sqlite3.connect(
            str(self.ruta),
            check_same_thread=False,
            isolation_level=None,
        )
        self._conexion.row_factory = sqlite3.Row
        self._crear_esquema()

    def cerrar(self) -> None:
        with self._lock:
            self._conexion.close()

    def _crear_esquema(self) -> None:
        with self._lock:
            self._conexion.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA foreign_keys=ON;

                CREATE TABLE IF NOT EXISTS lecturas (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    nodo TEXT NOT NULL,
                    seq INTEGER,
                    ts TEXT NOT NULL,
                    temp_C REAL,
                    hum_pct REAL,
                    luz_lux REAL,
                    dist_cm REAL,
                    bpm REAL,
                    movimiento INTEGER,
                    simulado INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(nodo, seq)
                );

                CREATE TABLE IF NOT EXISTS estados_nodos (
                    nodo TEXT PRIMARY KEY,
                    estado TEXT NOT NULL,
                    motivo TEXT,
                    ts TEXT,
                    simulado INTEGER NOT NULL DEFAULT 0,
                    actualizado_ts TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS estados_actuadores (
                    actuador TEXT PRIMARY KEY,
                    nodo TEXT,
                    estado TEXT NOT NULL,
                    ts TEXT,
                    orden_id TEXT,
                    restante_s INTEGER NOT NULL DEFAULT 0,
                    actualizado_ts TEXT NOT NULL,
                    simulado INTEGER NOT NULL DEFAULT 0,
                    patron TEXT
                );

                CREATE TABLE IF NOT EXISTS decisiones_agente (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    decision_id TEXT,
                    recibido_ts TEXT NOT NULL,
                    payload TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS estado_cluster (
                    id INTEGER PRIMARY KEY CHECK(id = 1),
                    lider TEXT,
                    prioridad INTEGER,
                    termino INTEGER,
                    seq INTEGER,
                    ts TEXT,
                    degradado INTEGER NOT NULL DEFAULT 0,
                    motivos_degradado TEXT NOT NULL DEFAULT '[]',
                    nodos TEXT NOT NULL DEFAULT '{}',
                    actualizado_ts TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ordenes_manuales (
                    id TEXT PRIMARY KEY,
                    actuador TEXT NOT NULL,
                    accion TEXT NOT NULL,
                    duracion_s INTEGER NOT NULL,
                    motivo TEXT NOT NULL,
                    expira TEXT NOT NULL,
                    recibido_ts TEXT NOT NULL,
                    publicado INTEGER NOT NULL DEFAULT 0
                );

                CREATE INDEX IF NOT EXISTS idx_lecturas_nodo_ts
                    ON lecturas(nodo, ts);
                CREATE INDEX IF NOT EXISTS idx_decisiones_recibido
                    ON decisiones_agente(recibido_ts);
                """
            )
            self._conexion.execute("BEGIN IMMEDIATE")
            with self._conexion:
                columnas = {columna["name"] for columna in self._conexion.execute("PRAGMA table_info(estados_actuadores)")}
                if "simulado" not in columnas:
                    self._conexion.execute(
                        "ALTER TABLE estados_actuadores ADD COLUMN simulado INTEGER NOT NULL DEFAULT 0"
                    )
                if "patron" not in columnas:
                    self._conexion.execute("ALTER TABLE estados_actuadores ADD COLUMN patron TEXT")
            self._conexion.execute(
                "CREATE INDEX IF NOT EXISTS idx_decisiones_id ON decisiones_agente(decision_id)"
            )

    def disponible(self) -> bool:
        with self._lock:
            try:
                self._conexion.execute("SELECT 1 FROM lecturas LIMIT 1").fetchone()
            except sqlite3.Error:
                return False
        return True

    def guardar_lectura(self, nodo: str, mensaje: dict[str, Any]) -> dict[str, Any]:
        lecturas = mensaje.get("lecturas")
        if not isinstance(lecturas, dict):
            raise ValueError("lecturas debe ser un objeto")
        seq = mensaje.get("seq")
        ts = mensaje.get("ts")
        if type(seq) is not int or not 0 < seq <= (1 << 63) - 1 or not isinstance(ts, str):
            raise ValueError("seq y ts son obligatorios")

        fila = {
            "nodo": nodo,
            "seq": seq,
            "ts": ts,
            "temp_C": lecturas.get("temp_C"),
            "hum_pct": lecturas.get("hum_pct"),
            "luz_lux": lecturas.get("luz_lux"),
            "dist_cm": lecturas.get("dist_cm"),
            "bpm": lecturas.get("bpm"),
            "movimiento": lecturas.get("movimiento"),
            "simulado": int(bool(mensaje.get("simulado", False))),
        }
        with self._lock:
            self._conexion.execute(
                """
                INSERT OR IGNORE INTO lecturas
                    (nodo, seq, ts, temp_C, hum_pct, luz_lux, dist_cm, bpm, movimiento, simulado)
                VALUES
                    (:nodo, :seq, :ts, :temp_C, :hum_pct, :luz_lux, :dist_cm, :bpm, :movimiento, :simulado)
                """,
                fila,
            )
        return fila

    def guardar_estado_nodo(self, nodo: str, mensaje: dict[str, Any]) -> dict[str, Any]:
        estado = str(mensaje.get("estado", "")).strip().lower()
        if estado not in {"online", "offline", "desconocido"}:
            raise ValueError("estado de nodo inválido")
        fila = {
            "nodo": nodo,
            "estado": estado,
            "motivo": mensaje.get("motivo"),
            "ts": mensaje.get("ts"),
            "simulado": int(bool(mensaje.get("simulado", False))),
            "actualizado_ts": utc_now(),
        }
        with self._lock:
            self._conexion.execute(
                """
                INSERT INTO estados_nodos
                    (nodo, estado, motivo, ts, simulado, actualizado_ts)
                VALUES (:nodo, :estado, :motivo, :ts, :simulado, :actualizado_ts)
                ON CONFLICT(nodo) DO UPDATE SET
                    estado=excluded.estado,
                    motivo=excluded.motivo,
                    ts=excluded.ts,
                    simulado=excluded.simulado,
                    actualizado_ts=excluded.actualizado_ts
                """,
                fila,
            )
        return fila

    def guardar_estado_actuador(self, actuador: str, mensaje: dict[str, Any]) -> dict[str, Any]:
        estado = str(mensaje.get("estado", "")).strip().lower()
        if estado not in {"encendido", "apagado", "parpadeando"}:
            raise ValueError("estado de actuador inválido")
        patron = mensaje.get("patron") if estado == "parpadeando" else None
        if estado == "parpadeando" and patron not in ("listo", "cambio_lider", "prueba"):
            raise ValueError("patrón de LED inválido")
        fila = {
            "actuador": actuador,
            "nodo": mensaje.get("nodo"),
            "estado": estado,
            "ts": mensaje.get("ts"),
            "orden_id": mensaje.get("id"),
            "restante_s": int(mensaje.get("restante_s", 0)),
            "patron": patron,
            "simulado": int(bool(mensaje.get("simulado", False))),
            "actualizado_ts": utc_now(),
        }
        with self._lock:
            self._conexion.execute(
                """
                INSERT INTO estados_actuadores
                    (actuador, nodo, estado, ts, orden_id, restante_s, actualizado_ts, simulado, patron)
                VALUES (:actuador, :nodo, :estado, :ts, :orden_id, :restante_s, :actualizado_ts, :simulado, :patron)
                ON CONFLICT(actuador) DO UPDATE SET
                    nodo=excluded.nodo,
                    estado=excluded.estado,
                    ts=excluded.ts,
                    orden_id=excluded.orden_id,
                    restante_s=excluded.restante_s,
                    actualizado_ts=excluded.actualizado_ts,
                    simulado=excluded.simulado,
                    patron=excluded.patron
                """,
                fila,
            )
        return fila

    def guardar_decision(self, mensaje: dict[str, Any]) -> dict[str, Any]:
        fila = {
            "decision_id": mensaje.get("id"),
            "recibido_ts": utc_now(),
            "payload": json.dumps(mensaje, ensure_ascii=False),
        }
        with self._lock:
            self._conexion.execute(
                """
                INSERT INTO decisiones_agente (decision_id, recibido_ts, payload)
                SELECT :decision_id, :recibido_ts, :payload
                WHERE NOT EXISTS (
                    SELECT 1 FROM decisiones_agente WHERE decision_id = :decision_id
                )
                """,
                fila,
            )
        return {"id": fila["decision_id"], "recibido_ts": fila["recibido_ts"], **mensaje}

    def guardar_estado_cluster(self, mensaje: dict[str, Any]) -> dict[str, Any]:
        motivos = mensaje.get("motivos_degradado", [])
        nodos = mensaje.get("nodos", {})
        if not isinstance(motivos, list) or not all(isinstance(motivo, str) for motivo in motivos):
            raise ValueError("motivos_degradado debe ser una lista de textos")
        if not isinstance(nodos, dict):
            raise ValueError("nodos debe ser un objeto")
        fila = {
            "lider": mensaje.get("lider"),
            "prioridad": mensaje.get("prioridad"),
            "termino": mensaje.get("termino"),
            "seq": mensaje.get("seq"),
            "ts": mensaje.get("ts"),
            "degradado": int(bool(mensaje.get("degradado", False))),
            "motivos_degradado": json.dumps(motivos),
            "nodos": json.dumps(nodos),
            "actualizado_ts": utc_now(),
        }
        with self._lock:
            self._conexion.execute(
                """
                INSERT INTO estado_cluster
                    (id, lider, prioridad, termino, seq, ts, degradado, motivos_degradado, nodos, actualizado_ts)
                VALUES (1, :lider, :prioridad, :termino, :seq, :ts, :degradado, :motivos_degradado, :nodos, :actualizado_ts)
                ON CONFLICT(id) DO UPDATE SET
                    lider=excluded.lider,
                    prioridad=excluded.prioridad,
                    termino=excluded.termino,
                    seq=excluded.seq,
                    ts=excluded.ts,
                    degradado=excluded.degradado,
                    motivos_degradado=excluded.motivos_degradado,
                    nodos=excluded.nodos,
                    actualizado_ts=excluded.actualizado_ts
                """,
                fila,
            )
        return {**fila, "motivos_degradado": motivos, "nodos": nodos}

    def guardar_orden_manual(self, orden: dict[str, Any], publicado: bool = False) -> None:
        fila = {
            "id": orden["id"],
            "actuador": orden["actuador"],
            "accion": orden["accion"],
            "duracion_s": int(orden["duracion_s"]),
            "motivo": orden["motivo"],
            "expira": orden["expira"],
            "recibido_ts": utc_now(),
            "publicado": int(publicado),
        }
        with self._lock:
            self._conexion.execute(
                """
                INSERT INTO ordenes_manuales
                    (id, actuador, accion, duracion_s, motivo, expira, recibido_ts, publicado)
                VALUES (:id, :actuador, :accion, :duracion_s, :motivo, :expira, :recibido_ts, :publicado)
                ON CONFLICT(id) DO UPDATE SET publicado = MAX(publicado, excluded.publicado)
                """,
                fila,
            )

    def ultima_orden_manual(self, actuador: str = "led") -> datetime | None:
        with self._lock:
            fila = self._conexion.execute(
                "SELECT MAX(recibido_ts) FROM ordenes_manuales WHERE publicado = 1 AND actuador = ?",
                (actuador,),
            ).fetchone()
        return datetime.fromisoformat(fila[0]) if fila[0] else None

    def lecturas(self, nodo: str | None = None, desde: str | None = None,
                 hasta: str | None = None, limit: int = 100, simulado: bool | None = None) -> list[dict]:
        clausulas: list[str] = []
        parametros: list[Any] = []
        if nodo:
            clausulas.append("nodo = ?")
            parametros.append(nodo)
        if desde:
            clausulas.append("ts >= ?")
            parametros.append(desde)
        if hasta:
            clausulas.append("ts <= ?")
            parametros.append(hasta)
        if simulado is not None:
            clausulas.append("simulado = ?")
            parametros.append(int(simulado))
        where = " WHERE " + " AND ".join(clausulas) if clausulas else ""
        parametros.append(min(max(limit, 1), 5000))
        with self._lock:
            filas = self._conexion.execute(
                f"SELECT * FROM lecturas{where} ORDER BY ts DESC, seq DESC LIMIT ?",
                parametros,
            ).fetchall()
        return [dict(fila) for fila in filas]

    def ultima_lectura(self, nodo: str) -> dict | None:
        with self._lock:
            fila = self._conexion.execute(
                "SELECT * FROM lecturas WHERE nodo = ? ORDER BY ts DESC, seq DESC LIMIT 1",
                (nodo,),
            ).fetchone()
        return dict(fila) if fila else None

    def estados_nodos(self) -> list[dict]:
        with self._lock:
            filas = self._conexion.execute(
                "SELECT * FROM estados_nodos ORDER BY nodo"
            ).fetchall()
        return [dict(fila) for fila in filas]

    def estados_actuadores(self) -> list[dict]:
        with self._lock:
            filas = self._conexion.execute(
                "SELECT * FROM estados_actuadores ORDER BY actuador"
            ).fetchall()
        return [dict(fila) for fila in filas]

    def ultima_decision(self) -> dict | None:
        with self._lock:
            fila = self._conexion.execute(
                "SELECT * FROM decisiones_agente ORDER BY recibido_ts DESC, id DESC LIMIT 1"
            ).fetchone()
        if not fila:
            return None
        resultado = json.loads(fila["payload"])
        resultado["recibido_ts"] = fila["recibido_ts"]
        return resultado

    def decisiones(self, limit: int = 100) -> list[dict]:
        with self._lock:
            filas = self._conexion.execute(
                """
                SELECT decision_id, recibido_ts, payload
                FROM decisiones_agente
                ORDER BY recibido_ts DESC, id DESC
                LIMIT ?
                """,
                (min(max(limit, 1), 500),),
            ).fetchall()
        decisiones = []
        for fila in filas:
            decision = json.loads(fila["payload"])
            decision.setdefault("id", fila["decision_id"])
            decision["recibido_ts"] = fila["recibido_ts"]
            decisiones.append(decision)
        return decisiones

    def estado_cluster(self) -> dict | None:
        with self._lock:
            fila = self._conexion.execute(
                "SELECT * FROM estado_cluster WHERE id = 1"
            ).fetchone()
        if not fila:
            return None
        resultado = dict(fila)
        resultado["motivos_degradado"] = json.loads(resultado["motivos_degradado"])
        resultado["nodos"] = json.loads(resultado["nodos"])
        return resultado

    def lecturas_desde(
        self, desde: datetime | None, *, nodo: str = "n1", simulado: bool = False,
        despues_id: int | None = None,
    ) -> list[dict]:
        clausula = ""
        parametros = [nodo, int(simulado)]
        if despues_id is not None:
            clausula = " AND id > ?"
            parametros.append(despues_id)
        elif desde is not None:
            clausula = " AND ts > ?"
            parametros.append(desde.strftime("%Y-%m-%dT%H:%M:%SZ"))
        with self._lock:
            filas = self._conexion.execute(
                f"""
                SELECT {"id," if despues_id is not None else ""} ts AS timestamp,
                       temp_C AS temp_C, hum_pct AS hum_pct, luz_lux AS luz_lux,
                       dist_cm AS dist_cm, bpm AS bpm, movimiento AS movimiento
                FROM lecturas WHERE nodo = ? AND simulado = ?{clausula}
                ORDER BY ts, id
                """,
                parametros,
            ).fetchall()
        return [dict(fila) for fila in filas]
