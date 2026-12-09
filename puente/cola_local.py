"""Cola local en SQLite para no perder telemetría cuando el broker no responde.

Cada mensaje se guarda antes de publicarse y se marca como enviado solo cuando llega su PUBACK.
El seq sale de la misma tabla (AUTOINCREMENT): es monotónico, sobrevive a reinicios y no deja huecos.
También guarda los id de las órdenes ya aplicadas, para descartar repetidas aunque el puente se reinicie.
"""

from __future__ import annotations

import json
import sqlite3
import threading

CONSERVAR_ENVIADOS = 1000  # historial corto de lo ya enviado, para revisar en caso de problemas


class ColaLocal:
    def __init__(self, ruta):
        # El hilo principal y el despachador comparten la conexión: el candado evita que se crucen.
        self._candado = threading.Lock()
        self._db = sqlite3.connect(str(ruta), check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")  # resiste mejor un corte de luz a mitad de escritura
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS cola (
                seq     INTEGER PRIMARY KEY AUTOINCREMENT,  -- nunca reutiliza un número, aunque se borren filas
                topico  TEXT    NOT NULL,
                mensaje TEXT    NOT NULL,                   -- JSON; el seq se completa al leerlo
                enviado INTEGER NOT NULL DEFAULT 0          -- 1 cuando llegó el PUBACK
            );
            CREATE TABLE IF NOT EXISTS ordenes_vistas (
                id       TEXT PRIMARY KEY,
                recibida TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS prioridad_manual (
                id INTEGER PRIMARY KEY CHECK(id = 1),
                recibida TEXT NOT NULL
            );
            """
        )
        self.limpiar()

    def encolar(self, topico: str, mensaje: dict) -> int:
        """Guarda el mensaje en disco y devuelve su seq."""
        with self._candado:
            cursor = self._db.execute(
                "INSERT INTO cola (topico, mensaje) VALUES (?, ?)",
                (topico, json.dumps(mensaje, ensure_ascii=False)),
            )
            return cursor.lastrowid

    def siguiente(self) -> tuple[int, str, str] | None:
        """El pendiente más antiguo como (seq, tópico, JSON listo), o None si no queda nada."""
        with self._candado:
            fila = self._db.execute(
                "SELECT seq, topico, mensaje FROM cola WHERE enviado = 0 ORDER BY seq LIMIT 1"
            ).fetchone()
        if fila is None:
            return None
        seq, topico, texto = fila
        mensaje = json.loads(texto)
        mensaje["seq"] = seq
        return seq, topico, json.dumps(mensaje, ensure_ascii=False)

    def marcar_enviado(self, seq: int) -> None:
        with self._candado:
            self._db.execute("UPDATE cola SET enviado = 1 WHERE seq = ?", (seq,))

    def pendientes(self) -> int:
        with self._candado:
            return self._db.execute("SELECT COUNT(*) FROM cola WHERE enviado = 0").fetchone()[0]

    def orden_vista(self, id_orden: str) -> bool:
        with self._candado:
            return self._db.execute("SELECT 1 FROM ordenes_vistas WHERE id = ?", (id_orden,)).fetchone() is not None

    def registrar_orden(self, id_orden: str, manual: bool = False) -> None:
        with self._candado:
            self._db.execute(
                "INSERT OR IGNORE INTO ordenes_vistas (id, recibida) VALUES (?, datetime('now'))", (id_orden,)
            )
            if manual:
                self._db.execute(
                    "INSERT OR REPLACE INTO prioridad_manual VALUES (1, datetime('now'))"
                )

    def prioridad_manual_activa(self) -> bool:
        with self._candado:
            fila = self._db.execute(
                "SELECT 1 FROM prioridad_manual WHERE recibida > datetime('now', '-600 seconds')"
            ).fetchone()
        return fila is not None

    def limpiar(self) -> None:
        """Borra lo ya enviado (salvo los últimos) y los id de órdenes de hace más de 7 días."""
        with self._candado:
            self._db.execute(
                "DELETE FROM cola WHERE enviado = 1 AND seq <= (SELECT MAX(seq) FROM cola) - ?",
                (CONSERVAR_ENVIADOS,),
            )
            self._db.execute("DELETE FROM ordenes_vistas WHERE recibida < datetime('now', '-7 days')")

    def cerrar(self) -> None:
        with self._candado:
            self._db.close()
