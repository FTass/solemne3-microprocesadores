"""Cliente para el endpoint de Google Apps Script y capa de caché/sincronización offline."""

from __future__ import annotations

import json
import os
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from agente.memoria import (
    combinar_memoria,
    escribir_memoria_archivo,
    leer_memoria_archivo,
    parsear_iso,
    parsear_memoria_jsonl,
)
from agente.reglas import PoliticaInvalida, cargar_politicas_defecto, validar_politicas

DIR_CACHE_DEFECTO = Path(__file__).resolve().parent / "cache_local"


class ErrorDrive(Exception):
    """Error de red, autenticación o respuesta al comunicarse con Google Apps Script."""


def _escribir_atomico(ruta: Path, texto: str) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=ruta.parent, prefix=".tmp_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(texto)
        os.replace(tmp, ruta)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _http_post_json(url: str, payload: dict, timeout: float) -> dict:
    datos = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=datos,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "solemne3-agente",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            cuerpo = resp.read().decode("utf-8")
    except (OSError, urllib.error.URLError) as exc:
        raise ErrorDrive(f"Fallo de conexión con Apps Script: {type(exc).__name__}") from exc
    try:
        res = json.loads(cuerpo)
    except json.JSONDecodeError as exc:
        raise ErrorDrive("Respuesta no JSON desde Apps Script") from exc
    if not isinstance(res, dict):
        raise ErrorDrive("Respuesta inesperada desde Apps Script")
    if not res.get("ok"):
        raise ErrorDrive(f"Apps Script rechazó la operación: {res.get('error', 'sin detalle')}")
    return res


class ClienteDrive:
    """Cliente autenticado para el Web App de Google Apps Script (`agente/apps_script/Code.gs`)."""

    def __init__(
        self,
        endpoint_url: str,
        api_key: str,
        timeout: float = 20.0,
        post_fn: Callable[[str, dict, float], dict] = _http_post_json,
    ):
        if not endpoint_url or not api_key:
            raise ValueError("Se requieren endpoint_url y api_key para ClienteDrive")
        self.endpoint_url = endpoint_url.strip()
        self._api_key = api_key.strip()
        self.timeout = timeout
        self._post_fn = post_fn

    def _llamar(self, action: str, **extra) -> dict:
        cuerpo = {"api_key": self._api_key, "action": action}
        cuerpo.update(extra)
        return self._post_fn(self.endpoint_url, cuerpo, self.timeout)

    def health(self) -> dict:
        return self._llamar("health")

    def leer_archivo(self, nombre: str) -> str | None:
        res = self._llamar("read", file=nombre)
        if not res.get("exists"):
            return None
        return res.get("content")

    def escribir_decision(self, decision: dict) -> dict:
        return self._llamar("write_decision", content=decision)

    def anexar_memoria(self, entradas: list[dict]) -> dict:
        return self._llamar("append_memory", entries=entradas)

    def escribir_informe(self, filename: str, content: str) -> dict:
        return self._llamar("write_report", filename=filename, content=content)

    def sincronizar_lote(
        self,
        decision: dict | None = None,
        memory_entries: list[dict] | None = None,
        reports: list[dict] | None = None,
    ) -> dict:
        payload: dict = {}
        if decision is not None:
            payload["decision"] = decision
        if memory_entries:
            payload["memory_entries"] = memory_entries
        if reports:
            payload["reports"] = reports
        return self._llamar("sync_batch", **payload)


class AlmacenAgente:
    """Gestiona Drive + caché local + cola offline (`pendientes_sync.json`).

    Ante pérdida de Internet (Prueba de caos 4):
    - Lee políticas, memoria y decisiones desde la caché local.
    - Persiste decisiones, memoria e informes en local y los encola en `pendientes_sync.json`.
    - Al volver la conectividad, `sincronizar_pendientes()` sube todo de forma idempotente.
    """

    def __init__(
        self,
        cliente_remoto: ClienteDrive | None = None,
        cache_dir: str | Path = DIR_CACHE_DEFECTO,
    ):
        self.remoto = cliente_remoto
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        (self.cache_dir / "informes").mkdir(parents=True, exist_ok=True)

    @property
    def ruta_politicas(self) -> Path:
        return self.cache_dir / "politicas.json"

    @property
    def ruta_memoria(self) -> Path:
        return self.cache_dir / "memoria.jsonl"

    @property
    def ruta_decision(self) -> Path:
        return self.cache_dir / "decision.json"

    @property
    def ruta_pendientes(self) -> Path:
        return self.cache_dir / "pendientes_sync.json"

    def _leer_pendientes(self) -> dict:
        if not self.ruta_pendientes.exists():
            return {"decision": None, "memory_entries": [], "reports": []}
        try:
            datos = json.loads(self.ruta_pendientes.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"decision": None, "memory_entries": [], "reports": []}
        return {
            "decision": datos.get("decision"),
            "memory_entries": list(datos.get("memory_entries") or []),
            "reports": list(datos.get("reports") or []),
        }

    def _guardar_pendientes(self, pendientes: dict) -> None:
        vacio = (
            pendientes.get("decision") is None
            and not pendientes.get("memory_entries")
            and not pendientes.get("reports")
        )
        if vacio:
            self.ruta_pendientes.unlink(missing_ok=True)
            return
        _escribir_atomico(self.ruta_pendientes, json.dumps(pendientes, ensure_ascii=False, indent=2))

    def _encolar_pendiente(
        self,
        decision: dict | None = None,
        memory_entries: list[dict] | None = None,
        report: dict | None = None,
    ) -> None:
        pend = self._leer_pendientes()
        if decision is not None:
            pend["decision"] = decision
        if memory_entries:
            pend["memory_entries"] = combinar_memoria(pend["memory_entries"], memory_entries)
        if report is not None:
            por_nombre = {r["filename"]: r for r in pend["reports"] if "filename" in r}
            por_nombre[report["filename"]] = report
            pend["reports"] = list(por_nombre.values())
        self._guardar_pendientes(pend)

    def tiene_pendientes(self) -> bool:
        pend = self._leer_pendientes()
        return bool(pend["decision"] or pend["memory_entries"] or pend["reports"])

    def sincronizar_pendientes(self) -> dict:
        """Intenta sincronizar hacia Drive todo lo acumulado durante una desconexión."""
        pend = self._leer_pendientes()
        hay_algo = bool(pend["decision"] or pend["memory_entries"] or pend["reports"])
        if not hay_algo:
            return {"sincronizado": True, "habia_pendientes": False}
        if self.remoto is None:
            return {"sincronizado": False, "habia_pendientes": True, "motivo": "sin_cliente_remoto"}
        try:
            res = self.remoto.sincronizar_lote(
                decision=pend["decision"],
                memory_entries=pend["memory_entries"],
                reports=pend["reports"],
            )
        except ErrorDrive as exc:
            return {"sincronizado": False, "habia_pendientes": True, "motivo": str(exc)}

        self._guardar_pendientes({"decision": None, "memory_entries": [], "reports": []})
        return {
            "sincronizado": True,
            "habia_pendientes": True,
            "decision_subida": pend["decision"] is not None,
            "memorias_subidas": len(pend["memory_entries"]),
            "informes_subidos": len(pend["reports"]),
            "detalle": res,
        }

    def cargar_politicas(self) -> tuple[dict, str]:
        """Carga y valida `politicas.json` desde Drive, caché local o plantilla por defecto."""
        if self.remoto is not None:
            try:
                crudo = self.remoto.leer_archivo("politicas.json")
                if crudo:
                    pol = validar_politicas(json.loads(crudo))
                    _escribir_atomico(self.ruta_politicas, json.dumps(pol, ensure_ascii=False, indent=2))
                    return pol, "drive"
            except (ErrorDrive, json.JSONDecodeError, PoliticaInvalida):
                pass

        if self.ruta_politicas.exists():
            try:
                pol = validar_politicas(json.loads(self.ruta_politicas.read_text(encoding="utf-8")))
                return pol, "cache_local"
            except (OSError, json.JSONDecodeError, PoliticaInvalida):
                pass

        pol = cargar_politicas_defecto()
        _escribir_atomico(self.ruta_politicas, json.dumps(pol, ensure_ascii=False, indent=2))
        return pol, "plantilla_defecto"

    def cargar_memoria(self) -> tuple[list[dict], str]:
        """Carga `memoria.jsonl` desde Drive combinada con la caché local y pendientes."""
        locales = leer_memoria_archivo(self.ruta_memoria)
        pendientes = self._leer_pendientes()["memory_entries"]

        if self.remoto is not None:
            try:
                crudo = self.remoto.leer_archivo("memoria.jsonl")
                remotas = parsear_memoria_jsonl(crudo) if crudo else []
                combinadas = combinar_memoria(combinar_memoria(remotas, locales), pendientes)
                escribir_memoria_archivo(self.ruta_memoria, combinadas)
                return combinadas, "drive"
            except ErrorDrive:
                pass

        combinadas = combinar_memoria(locales, pendientes)
        return combinadas, "cache_local"

    def cargar_decision(self) -> tuple[dict | None, str]:
        """Descarga `decision.json` desde Drive o usa la copia en caché local si no hay red."""
        local = None
        if self.ruta_decision.exists():
            try:
                datos = json.loads(self.ruta_decision.read_text(encoding="utf-8"))
                if isinstance(datos, dict):
                    local = datos
            except (OSError, json.JSONDecodeError):
                pass
        if self.remoto is not None:
            try:
                crudo = self.remoto.leer_archivo("decision.json")
                if crudo:
                    dec = json.loads(crudo)
                    if isinstance(dec, dict):
                        fecha_local = parsear_iso(local.get("generado_en")) if local else None
                        fecha_remota = parsear_iso(dec.get("generado_en"))
                        if fecha_local and (fecha_remota is None or fecha_local > fecha_remota):
                            return local, "cache_local"
                        _escribir_atomico(self.ruta_decision, json.dumps(dec, ensure_ascii=False, indent=2))
                        return dec, "drive"
                if local is None:
                    return None, "drive"
            except (ErrorDrive, json.JSONDecodeError):
                pass
        return (local, "cache_local") if local is not None else (None, "ninguna")

    def guardar_ciclo(
        self,
        decision: dict,
        memoria_completa: list[dict],
        entradas_memoria_delta: list[dict],
        nombre_informe: str,
        contenido_informe: str,
    ) -> dict:
        """Persiste resultados del ciclo en caché local y los sincroniza con Drive (o encola offline)."""
        _escribir_atomico(self.ruta_decision, json.dumps(decision, ensure_ascii=False, indent=2))
        escribir_memoria_archivo(self.ruta_memoria, memoria_completa)
        _escribir_atomico(self.cache_dir / "informes" / nombre_informe, contenido_informe)

        report_item = {"filename": nombre_informe, "content": contenido_informe}
        if self.remoto is None:
            self._encolar_pendiente(decision=decision, memory_entries=entradas_memoria_delta, report=report_item)
            return {"sincronizado": False, "modo_offline": True, "motivo": "sin_cliente_remoto"}

        # Si había pendientes previos, se combinan con el ciclo actual para subir todo junto.
        pend = self._leer_pendientes()
        mem_subir = combinar_memoria(pend["memory_entries"], entradas_memoria_delta)
        por_nombre = {r["filename"]: r for r in pend["reports"] if "filename" in r}
        por_nombre[nombre_informe] = report_item
        reps_subir = list(por_nombre.values())

        try:
            res = self.remoto.sincronizar_lote(
                decision=decision,
                memory_entries=mem_subir,
                reports=reps_subir,
            )
            self._guardar_pendientes({"decision": None, "memory_entries": [], "reports": []})
            return {"sincronizado": True, "modo_offline": False, "detalle": res}
        except ErrorDrive as exc:
            self._encolar_pendiente(decision=decision, memory_entries=entradas_memoria_delta, report=report_item)
            return {"sincronizado": False, "modo_offline": True, "motivo": str(exc)}


def crear_cliente_desde_entorno() -> ClienteDrive | None:
    """Crea `ClienteDrive` a partir de `DRIVE_ENDPOINT_URL` y `DRIVE_API_KEY`, o None si faltan."""
    url = os.environ.get("DRIVE_ENDPOINT_URL", "").strip()
    key = os.environ.get("DRIVE_API_KEY", "").strip()
    if not url or not key:
        return None
    return ClienteDrive(endpoint_url=url, api_key=key)
