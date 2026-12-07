# Guía de despliegue del clúster (Raspberry Pi + PC)

Esta guía explica cómo levantar el clúster MQTT con redundancia (bridge Mosquitto + elección automática de líder + modo degradado) en las dos máquinas del proyecto (**Raspberry Pi** y **PC de respaldo**).

> **Importante (seguridad y rúbrica):** nunca subas `.env`, `broker/passwd`, `broker/bridge.conf` ni `broker/certs/` al repositorio (están en `.gitignore`). Las contraseñas y la CA se comparten entre compañeros por canal privado.

---

## Requisitos previos en ambas máquinas

1. Tener el repositorio actualizado en la misma rama/versión (`main` o `tag v1.0`).
2. Tener instalado Mosquitto (`mosquitto` y `mosquitto_passwd`):
   - Raspberry Pi OS / Ubuntu / Debian: `sudo apt update && sudo apt install -y mosquitto mosquitto-clients openssl`
   - Arch / Omarchy: `sudo pacman -S mosquitto openssl`
3. Crear y preparar el entorno virtual Python en la raíz del repositorio:
   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r puente/requirements.txt -r modelo/requirements.txt -r agente/requirements.txt
   ```
4. Verificar que ambas máquinas estén en la **misma red local** y que el puerto **8883/TCP** de la Raspberry Pi sea accesible desde el PC.

---

## 1. Configuración en la Raspberry Pi (`raspi`, nodo `n1` + LED)

1. Crear `.env` a partir de `.env.example` y completar:
   ```env
   EQUIPO_ID=eq07
   MQTT_BROKER_HOST=localhost
   MQTT_BROKER_PORT=8883
   MQTT_CA_CERT=broker/certs/ca.crt

   MQTT_PASS_NODO_N1=<clave>
   MQTT_PASS_NODO_N2=<clave>
   MQTT_PASS_BACKEND=<clave>
   MQTT_PASS_AGENTE=<clave>
   MQTT_PASS_LIDER=<clave>
   MQTT_PASS_BRIDGE=<clave>

   CLUSTER_MAQUINA_ID=raspi
   CLUSTER_PRIORIDAD=100
   ```
   *(Completar también las variables de Hugging Face y Google Drive cuando se usen).*

2. Generar usuarios y certificados TLS (el script detecta automáticamente la IP local de la Raspberry):
   ```bash
   broker/crear_usuarios.sh
   broker/crear_certificados.sh
   ```
   *(Si la Raspberry cambia de IP al conectar en otra red, vuelve a correr `broker/crear_certificados.sh` y copia el certificado actualizado a `/etc/mosquitto/certs/`).*

3. Configurar Mosquitto como servicio `systemd`:
   ```bash
   sudo mkdir -p /etc/mosquitto/certs
   sudo cp broker/servicios/mosquitto-eq07.conf.template /etc/mosquitto/conf.d/eq07.conf
   sudo cp broker/acl /etc/mosquitto/eq07.acl
   sudo cp broker/passwd /etc/mosquitto/eq07.passwd
   sudo cp broker/certs/ca.crt broker/certs/servidor.crt broker/certs/servidor.key /etc/mosquitto/certs/
   sudo chown mosquitto:mosquitto /etc/mosquitto/eq07.acl /etc/mosquitto/eq07.passwd /etc/mosquitto/certs/servidor.key
   sudo chmod 600 /etc/mosquitto/eq07.acl /etc/mosquitto/eq07.passwd /etc/mosquitto/certs/servidor.key
   sudo chmod 644 /etc/mosquitto/certs/ca.crt /etc/mosquitto/certs/servidor.crt
   sudo systemctl enable --now mosquitto
   sudo systemctl restart mosquitto
   ```

4. Instalar y levantar los servicios del puente y clúster:
   ```bash
   sudo puente/servicios/instalar_servicios.sh --rol raspi
   ```

5. Compartir **por canal privado** con el compañero que maneja el PC:
   - La IP de la Raspberry Pi (`hostname -I`).
   - Las mismas 6 contraseñas `MQTT_PASS_*`.
   - Los archivos `broker/certs/ca.crt` y `broker/certs/ca.key`.

---

## 2. Configuración en el PC de respaldo (`pc`, nodo `n2`)

1. Copiar `ca.crt` y `ca.key` recibidos desde la Raspberry en `broker/certs/` y emitir el certificado TLS del PC con esa misma CA:
   ```bash
   mkdir -p broker/certs
   # (copiar aquí ca.crt y ca.key de la Raspberry)
   broker/crear_certificados.sh
   ```

2. Crear `.env` a partir de `.env.example` usando las **mismas** 6 claves `MQTT_PASS_*` y además:
   ```env
   EQUIPO_ID=eq07
   MQTT_BROKER_HOST=localhost
   MQTT_BROKER_PORT=8883
   MQTT_CA_CERT=broker/certs/ca.crt

   CLUSTER_MAQUINA_ID=pc
   CLUSTER_PRIORIDAD=50
   BRIDGE_REMOTE_HOST=<IP_DE_LA_RASPBERRY>
   BRIDGE_REMOTE_PORT=8883
   ```

3. Generar el archivo de contraseñas local:
   ```bash
   broker/crear_usuarios.sh
   ```

4. Configurar Mosquitto **con el bridge** (el bridge se configura **solo en el PC**, apuntando a la Raspberry, para evitar bucles):

   ### Opción A: PC con Linux y `systemd` (recomendada para la demostración)
   ```bash
   sudo mkdir -p /etc/mosquitto/certs
   sudo cp broker/servicios/mosquitto-eq07.conf.template /etc/mosquitto/conf.d/eq07.conf
   sudo cp broker/acl /etc/mosquitto/eq07.acl
   sudo cp broker/passwd /etc/mosquitto/eq07.passwd
   sudo cp broker/certs/ca.crt broker/certs/servidor.crt broker/certs/servidor.key /etc/mosquitto/certs/
   sudo chown mosquitto:mosquitto /etc/mosquitto/eq07.acl /etc/mosquitto/eq07.passwd /etc/mosquitto/certs/servidor.key
   sudo chmod 600 /etc/mosquitto/eq07.acl /etc/mosquitto/eq07.passwd /etc/mosquitto/certs/servidor.key
   sudo chmod 644 /etc/mosquitto/certs/ca.crt /etc/mosquitto/certs/servidor.crt

   # Generar y activar el bridge hacia la Raspberry
   broker/configurar_bridge.sh --ca /etc/mosquitto/certs/ca.crt --salida /tmp/eq07-bridge.conf
   sudo mv /tmp/eq07-bridge.conf /etc/mosquitto/conf.d/eq07-bridge.conf
   sudo chown mosquitto:mosquitto /etc/mosquitto/conf.d/eq07-bridge.conf
   sudo chmod 600 /etc/mosquitto/conf.d/eq07-bridge.conf

   sudo systemctl enable --now mosquitto
   sudo systemctl restart mosquitto

   # Instalar y levantar los servicios del PC
   sudo puente/servicios/instalar_servicios.sh --rol pc
   ```

   ### Opción B: PC sin `systemd` (desarrollo / macOS / ejecución manual)
   - Terminal 1 (broker + bridge):
     ```bash
     broker/configurar_bridge.sh
     broker/levantar_broker.sh --con-bridge -v
     ```
   - Terminal 2 (monitor de liderazgo + puente del nodo `n2`):
     ```bash
     puente/servicios/iniciar_pc_local.sh
     # (o con --simulado si todavía no está conectado el Arduino B)
     ```

---

## 3. Verificación y Pruebas de Caos (para evidencia del informe)

### Verificar estado normal del clúster
En ambas máquinas:
```bash
cat puente/datos/estado_lider.json
```
- En la Raspberry debe aparecer `"rol": "lider"`, `"es_lider": true`, `"lider_actual": "raspi"`.
- En el PC debe aparecer `"rol": "respaldo"`, `"es_lider": false`, `"lider_actual": "raspi"`.

Para revisar logs en Linux (`systemd`):
```bash
journalctl -u mosquitto -u eq07-lider -u eq07-puente@n1 -f   # en Raspberry (usar @n2 en PC)
```

### Prueba de Caos 2 — Caída de la máquina líder
1. Apagar la Raspberry Pi (o desconectarla de la red) y activar cronómetro.
2. Observar `puente/datos/estado_lider.json` o el log de `eq07-lider` en el PC:
   - En **~15 s** (requisito de rúbrica: **< 30 s**), el PC cambia a `"rol": "lider"`, `"es_lider": true` con `termino` incrementado.
   - Si el nodo `n1` dejó de enviar o perdió conexión, el campo `"degradado"` pasa a `true` indicando `"nodo_n1_offline"`.
3. Volver a encender la Raspberry Pi:
   - El bridge reconecta automáticamente (`restart_timeout 5`).
   - La Raspberry se reincorpora como `"rol": "respaldo"` reconociendo al PC como líder, **sin doble liderazgo (sin split-brain)**.
4. Registrar el tiempo medido y capturas de logs para el informe técnico.

### Prueba de Caos 4 — Corte de Internet
1. Cortar el acceso a Internet manteniendo la red local entre Raspberry y PC.
2. Verificar que:
   - Los puentes locales siguen publicando telemetría en Mosquitto y el bridge replica entre ambas máquinas.
   - El latido del líder (`micro/eq07/cluster/lider`) continúa cada 5 s sin interrupción.
   - Cuando vuelve Internet, `export_dataset.py` y `consumir_decision.py` retoman la sincronización en el siguiente ciclo.

### Prueba previa en un solo PC (sin Raspberry)
Si cualquiera del equipo quiere verificar el bridge TLS y el failover en su propio computador antes del laboratorio:
```bash
broker/probar_cluster_local.sh
```
