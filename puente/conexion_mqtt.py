"""Conexión del puente con el broker (paho-mqtt 2.x).

- Last Will: si el puente se cae sin despedirse, el broker publica por él el estado "offline" retenido.
- Sesión persistente (clean_session=False): mientras el puente está desconectado, el broker le guarda
  las órdenes QoS 1 y se las entrega al volver.
- Los estados retenidos se vuelven a publicar en cada reconexión.
- TLS (si config.toml lo activa): conexión cifrada y verificación del certificado del broker con nuestra CA.
"""

from __future__ import annotations

import json
import logging
import queue
import threading

import paho.mqtt.client as mqtt


class ConexionMQTT:
    def __init__(self, cliente_id, usuario, clave, host, puerto, keepalive_s,
                 topico_estado, ultima_voluntad: dict, topico_ordenes=None, ca=None, log=None, *,
                 topicos_senales=None):
        self.log = log or logging.getLogger(__name__)
        self.host, self.puerto, self.keepalive_s = host, puerto, keepalive_s
        self.tls = ca is not None
        self.topico_ordenes = topico_ordenes
        self.ordenes = queue.Queue()  # órdenes recibidas; las procesa el hilo principal del puente
        self.topicos_senales = topicos_senales or {}
        self.senales = queue.Queue()
        self.conectado = threading.Event()
        self._retenidos = {}          # tópico → último estado publicado
        self._candado = threading.Lock()

        # VERSION2: firma de callbacks de paho 2.x (con reason_code y properties)
        self.cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=cliente_id, clean_session=False)
        self.cliente.username_pw_set(usuario, clave)
        self.cliente.will_set(topico_estado, json.dumps(ultima_voluntad), qos=1, retain=True)
        self.cliente.reconnect_delay_set(min_delay=1, max_delay=10)
        if self.tls:
            # Cifra la conexión y verifica que el broker tenga un certificado firmado por nuestra CA
            # y emitido para el host al que nos conectamos.
            self.cliente.tls_set(ca_certs=str(ca))
        self.cliente.on_connect = self._al_conectar
        self.cliente.on_disconnect = self._al_desconectar
        self.cliente.on_subscribe = self._al_suscribir
        self.cliente.on_message = self._al_recibir

    def iniciar(self) -> None:
        """Conecta en segundo plano. Si el broker no está, paho reintenta solo."""
        self.cliente.connect_async(self.host, self.puerto, keepalive=self.keepalive_s)
        self.cliente.loop_start()

    def detener(self) -> None:
        self.cliente.disconnect()  # desconexión limpia: el broker no publica el Last Will
        self.cliente.loop_stop()

    def publicar(self, topico: str, texto: str) -> mqtt.MQTTMessageInfo:
        """QoS 1 sin retener. El MQTTMessageInfo permite esperar el PUBACK."""
        return self.cliente.publish(topico, texto, qos=1, retain=False)

    def publicar_retenido(self, topico: str, mensaje: dict) -> mqtt.MQTTMessageInfo | None:
        """Publica un estado retenido y lo recuerda para repetirlo al reconectar."""
        texto = json.dumps(mensaje, ensure_ascii=False)
        with self._candado:
            self._retenidos[topico] = texto
        if not self.conectado.is_set():
            return None
        return self.cliente.publish(topico, texto, qos=1, retain=True)

    def _al_conectar(self, cliente, userdata, flags, codigo, propiedades):
        if codigo.is_failure:
            self.log.error("El broker rechazó la conexión: %s", codigo)
            return
        self.log.info("Conectado al broker %s:%s%s", self.host, self.puerto, " (TLS)" if self.tls else "")
        if self.topico_ordenes:
            cliente.subscribe(self.topico_ordenes, qos=1)
        if self.topicos_senales:
            cliente.subscribe([(topico, 1) for topico in self.topicos_senales])
        with self._candado:
            retenidos = dict(self._retenidos)
        for topico, texto in retenidos.items():
            cliente.publish(topico, texto, qos=1, retain=True)
        self.conectado.set()

    def _al_desconectar(self, cliente, userdata, flags, codigo, propiedades):
        if self.conectado.is_set():
            self.log.warning("Se perdió el broker (%s): la telemetría queda en la cola local", codigo)
        self.conectado.clear()

    def _al_suscribir(self, cliente, userdata, mid, codigos, propiedades):
        if any(codigo.is_failure for codigo in codigos):
            self.log.error("El broker negó la suscripción a %s (revisar la ACL)", self.topico_ordenes)

    def _al_recibir(self, cliente, userdata, mensaje):
        texto = mensaje.payload.decode("utf-8", errors="replace")
        if mensaje.topic == self.topico_ordenes:
            self.ordenes.put(texto)
        elif mensaje.topic in self.topicos_senales:
            evento = self.topicos_senales[mensaje.topic]
            if not mensaje.retain or evento == "lider":
                self.senales.put((evento, texto))
