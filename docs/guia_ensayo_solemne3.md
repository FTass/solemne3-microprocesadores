# Ensayo de la Solemne 3 en el laboratorio

Guía para el **PC ya configurado** y la Raspberry Pi `zero2`. Basta con encender el equipo, conectar el hardware y usar los servicios existentes. La demostración usa **Nodo 1 físico** en la Raspberry, con el Arduino y el LED en D5, y **Nodo 2 simulado** en el PC. Confirmen con el docente que acepta el segundo nodo simulado. La pauta exige usar exactamente el tag `v1.0` en la demostración. Ese tag aún no aparece en el repositorio local revisado.

- **Panel para mostrar al docente.** [Presentación en el PC](http://127.0.0.1:8002/). Incluye ambos nodos y sigue disponible cuando se apaga la Raspberry.
- **Panel auxiliar del PC.** [Vista de datos físicos](http://127.0.0.1:8001/). Puede usarse para contrastar las lecturas reales de n1.
- **Simulación completamente local.** [Simulador aislado](http://127.0.0.1:8000/). Sus nodos y LED son virtuales. Úsenlo como respaldo e identifíquenlo explícitamente.

## 1. Encendido y validación antes de la demostración

### 1.1. Al llegar al laboratorio

1. **En el PC**, conecta la alimentación e inicia tu sesión. Abre el repositorio en una terminal. Los servicios de usuario arrancan al iniciar sesión.
2. **En la Raspberry**, conecta el Arduino por USB. Comprueba el cableado del LED externo en D5 y conecta la alimentación de la Raspberry. Si el Arduino ya estaba conectado, basta encender la Raspberry. Los servicios habilitados de Mosquitto, puente USB, backend, liderazgo y agente arrancan al iniciar.
3. **Conecta ambos equipos a una red en la que puedan comunicarse.** Prefiere una LAN o un punto de acceso ya conocido por la Raspberry. Si el Wi-Fi del laboratorio separa a sus clientes, usa una red local conocida que permita el tráfico entre ambos. La Raspberry debe poder asociarse a esa red automáticamente o desde su terminal local.
4. **Abre el panel del PC en el puerto 8002.** Deja esa pestaña abierta durante toda la demostración.

**Cómo interviene Tailscale.** El bridge del PC intenta llegar a la Raspberry por `zero2.local:8883` en la LAN y tiene `100.83.221.20:8883` como respaldo por Tailscale. Si funciona la LAN, Tailscale es opcional. Si van a usar el respaldo virtual, el PC y la Raspberry deben estar conectados a su red de Tailscale y disponer de conectividad suficiente. Para la prueba de corte de Internet, comprueben primero que el enlace funciona por la **LAN**. La página `127.0.0.1:8002` siempre sale del PC.

### 1.2. Terminales de verificación

**Terminal A, en el PC.** Desde la raíz del repositorio:

~~~bash
cd "$HOME/Documentos/Desarrollo/proyectos/activos/solemne3-microprocesadores"
systemctl --user is-active \
  eq07-broker-pc eq07-lider-pc eq07-agente-pc \
  eq07-web-pc eq07-web-demo-pc eq07-nodo2-demo-pc

getent ahostsv4 zero2.local
curl -fsS http://zero2.local:8000/api/salud | jq .
ss -tn state established '( dport = :8883 )'
~~~

Para confirmar la ruta por LAN, compara la IP de `zero2.local` que muestra `getent` con la dirección remota de `ss`. Si usan Tailscale, `tailscale status` en el PC y en la Raspberry permite verificar la conexión antes de abrir el panel.

Si algún servicio del PC está inactivo, usa el siguiente arranque conjunto. La web de presentación inicia su simulador de n2 como dependencia.

~~~bash
systemctl --user start eq07-agente-pc eq07-web-demo-pc
~~~

Para ver el estado que usará el docente:

~~~bash
watch -n 1 "curl -fsS http://127.0.0.1:8002/api/estado | jq '{mqtt_conectado, lider: .cluster.lider, nodos: [.nodos[] | {nodo, estado, simulado}], led: .actuadores[0].estado, prediccion: .prediccion.estado}'"
~~~

**Terminal B, en la Raspberry por SSH.** Intenta primero la LAN. Usa la segunda línea si recurren a Tailscale. Si ninguna sesión remota está disponible, los mismos comandos funcionan desde una terminal local en la Raspberry.

~~~bash
ssh microp@zero2.local
# Alternativa por Tailscale
ssh microp@100.83.221.20
~~~

Una vez dentro de SSH:

~~~bash
systemctl --user is-active \
  eq07-broker-raspi eq07-puente-raspi eq07-backend-raspi \
  eq07-lider-raspi eq07-agente-raspi
curl -fsS http://127.0.0.1:8000/api/salud
~~~

Si hace falta restablecer el arranque de la Raspberry:

~~~bash
systemctl --user start eq07-agente-raspi eq07-puente-raspi
~~~

Para observar eventos del proyecto en esa terminal:

~~~bash
journalctl _UID="$(id -u)" --user-unit eq07-puente-raspi.service -f -o cat
~~~

Pulsa **Ctrl+C** para salir de la visualización de logs y volver a la terminal. El puente sigue funcionando.

### 1.3. Punto de partida antes de cualquier prueba

- **MQTT conectado, `raspi` como líder y ambos nodos en línea.** El panel identifica a n2 como simulado. Consulta cada nodo y verifica que su lectura se actualice. Deja el selector en **Automático** para el relevo. **Nodo 1** y **Nodo 2** eligen qué lecturas se muestran. Ambas fuentes siguen enviando y sus estados permanecen visibles.
- **Predicción operativa.** Espera a que el agente complete una ventana de lecturas nuevas y ejecute un ciclo. Debe aparecer su predicción de **temperatura a 120 s**. El dato de n2 simulado sirve para mostrar continuidad de telemetría durante la falla.
- **LED.** La señal de sistema listo es **3×10** cuando el PC confirma una lectura física reciente y hay un líder vigente. Si quieres comprobar el LED antes de la prueba térmica, pulsa **Probar LED**, que manda **cinco destellos**. Si pulsas **Encender LED** o **Apagar LED**, la prioridad manual dura **10 minutos** y puede impedir el disparo del agente.
- **Token del panel.** Desde la raíz del repositorio, en el PC, copia el token al portapapeles y pégalo en el campo del dashboard. El comando no imprime la credencial.

~~~bash
awk '/^API_TOKEN=/ { sub(/^[^=]*=/, ""); printf "%s", $0; exit }' \
  .cache/eq07-real/runtime.env | wl-copy
~~~

Si el **PC ya es líder** por una prueba anterior, la Raspberry puede haber regresado como respaldo y el comportamiento es correcto. Para volver a empezar con `raspi` como líder, deja la Raspberry y su monitor activos, ejecuta `systemctl --user stop eq07-lider-pc` en el PC, espera que el panel muestre `raspi` y ejecuta `systemctl --user start eq07-lider-pc`. Solo se detiene el monitor de liderazgo del PC durante esa preparación.

## 2. Pruebas de caos solicitadas por la rúbrica

El docente puede elegir el orden. Antes de cada prueba, toma una captura del estado normal. Anota hora inicial, tiempo hasta el resultado y una evidencia de recuperación. Un reinicio manual de toda la pila interferiría con la medición. Al terminar cada prueba, restaura el componente que provocó la falla y espera el estado de partida.

| N.º | Falla | Criterio de la pauta |
| --- | --- | --- |
| 1 | USB de un Arduino desconectado | Nodo fuera de línea en menos de **30 s** y el otro sigue enviando. |
| 2 | Máquina líder apagada | El respaldo asume en menos de **30 s** y su dashboard sigue disponible. |
| 3 | Mosquitto detenido | El puente guarda y reenvía al recuperar el broker, sin saltos de secuencia. |
| 4 | Internet cortado y LAN operativa | Telemetría, web y actuador disponibles en LAN. El agente guarda en caché y sincroniza al regresar Internet. |
| 5 | Orden con rol sin permiso y orden vencida | El broker rechaza la primera y el puente descarta la segunda antes de escribir al Arduino. |
| 6 | Condición del agente provocada | El agente detecta la tendencia, acciona el LED, alerta y deja su informe en Drive. |
| 7 | Clave del LLM invalidada | El agente conserva su capacidad de decidir con reglas. La implementación actual usa reglas desde el inicio. |

### Prueba 1. Desconectar y reconectar el USB del Arduino

1. Deja el panel 8002 en **Automático**, con n1 y n2 en línea. Anota la hora y una lectura reciente de cada nodo.
2. Desconecta **solo el USB entre la Raspberry y el Arduino** e inicia el cronómetro. Sigue mirando el panel del PC.
3. Marca el tiempo al ver n1 **Desconectado**. El gráfico en **Automático** debe mostrar n2. Selecciona **Nodo 1** para exhibir su histórico y vuelve a **Automático** para mostrar que n2 sigue entregando nuevas muestras.
4. Reconecta el USB. Comprueba que n1 vuelve a aparecer en línea y que sus lecturas avanzan. El puente debería reabrir el puerto automáticamente.
5. **Evidencia.** Captura del resultado con los estados y tiempos y, si puedes, el mensaje `usb_desconectado` o `sin_datos` del puente. Aclara que la continuidad de n2 corresponde a un simulador en el PC.

### Prueba 2. Apagar la Raspberry mientras es líder

1. Comprueba **`raspi` líder**, n1 y n2 en línea, y panel 8002 en **Automático**. Ten el cronómetro listo.
2. Apaga la Raspberry e inicia el cronómetro al provocar la falla. Para un ensayo controlado, ejecuta `sudo poweroff` desde su terminal. La sesión SSH se cerrará. Si el docente pide un corte de alimentación, inicia el cronómetro al desconectar la alimentación.
3. Mantén abierto el panel del PC. N1 quedará fuera de línea con sus lecturas históricas. Verifica que el gráfico siga cambiando con n2, que está en el PC, y cronometra hasta que el líder pase a **`pc`**. El objetivo es **menos de 30 s**.
4. Enseña el estado del LED. Si el Arduino se alimenta solo por USB desde la Raspberry, el LED se apaga al perder alimentación. Si el Arduino sigue alimentado, el firmware pasa a modo seguro al vencer los **60 s** sin comunicación válida. La prueba 3 permite demostrar el modo seguro del firmware con el Arduino todavía alimentado.
5. Vuelve a encender la Raspberry. Comprueba que regresan n1 y sus lecturas sin reiniciar el dashboard. El PC puede conservar el liderazgo. Si necesitas restablecer `raspi` para la siguiente prueba, usa el procedimiento de la sección 1.3 **después** de registrar la evidencia.
6. **Evidencia.** Captura de `raspi → pc`, cronómetro, estado de n1 y nuevas lecturas de n2. Si el Arduino quedó sin conexión, muestra el relevo en el dashboard. El LED físico solo puede parpadear por cambio de líder si su puente recibe el nuevo latido.

**Si el docente elige apagar el PC**, prepara primero `pc` como líder. Desde la Raspberry, detén `eq07-lider-raspi`, espera a que el PC asuma y vuelve a iniciar el monitor de la Raspberry. Antes del corte, verifica desde un navegador que permanecerá encendido el panel [de la Raspberry](http://zero2.local:8000/), con el líder `pc` y el Nodo 1 físico en línea. Apaga el PC y mide hasta que el panel muestre `raspi` como líder. Nodo 1 debe seguir enviando. Nodo 2 simulado se detiene junto con el PC.

### Prueba 3. Detener Mosquitto en la Raspberry y verificar el reenvío

1. En el **PC**, conserva la secuencia anterior a la parada en la misma terminal.

~~~bash
SEQ_INICIO=$(curl -fsS http://127.0.0.1:8002/api/lecturas/n1/latest | jq -er .seq)
printf 'Secuencia inicial: %s\n' "$SEQ_INICIO"
~~~

2. En la **Raspberry**, detén solo Mosquitto. Deja conectados Raspberry y Arduino.

~~~bash
systemctl --user stop eq07-broker-raspi
journalctl _UID="$(id -u)" --user-unit eq07-puente-raspi.service -n 25 --no-pager -o cat
~~~

3. Espera entre 15 y 20 segundos y vuelve a consultar el log. Debe mostrar pérdida del broker y nuevas secuencias en cola. Para demostrar también el **modo seguro**, enciende el LED durante **120 s** antes de detener el broker. Mantén el corte unos **65 s** con el Arduino alimentado. El log del puente debe registrar `modo_seguro` y el Arduino debe apagar el LED. Haz esta variante después de la prueba térmica o espera a que venza la prioridad manual antes de repetirla.
4. Restaura el broker y cronometra hasta que lleguen de nuevo las muestras. El resto de los servicios permanece en ejecución.

~~~bash
systemctl --user start eq07-broker-raspi
~~~

5. En el **PC**, espera que `n1` vuelva a enviar y comprueba que el tramo contiene secuencias consecutivas. Para una pausa corta, la consulta de 200 filas cubre el tramo.

~~~bash
curl -fsS 'http://127.0.0.1:8002/api/lecturas?nodo=n1&limit=200' |
jq --argjson inicio "$SEQ_INICIO" '
  [.lecturas[].seq | select(. >= $inicio)] | sort as $seq
  | {
      desde: $seq[0], hasta: $seq[-1], total: ($seq | length),
      faltantes: [range($seq[0]; $seq[-1] + 1) | select(. as $n | ($seq | index($n)) == null)]
    }
'
~~~

6. **Evidencia.** Registro de cola, resultado con `desde` igual a la secuencia inicial, `hasta` mayor y `faltantes: []`, y tiempo de reenvío. Si esta prueba también provocó cambio de líder, restablece `raspi` después de guardar los resultados.

### Prueba 4. Cortar Internet conservando la red local

1. Empieza con `zero2.local` operativo desde el PC y ambos equipos en la misma LAN. Mantén el panel 8002 abierto. Si solo funciona el acceso por Tailscale, prepara primero un enlace local entre máquinas.
2. Con permiso de quien administra la red, corta **solo la salida a Internet**. En un punto de acceso móvil que permita conservar la red local, deshabilita los datos móviles y mantén activo el punto de acceso. En un router propio, desconecta su enlace WAN y mantén encendidos el router y el Wi-Fi. Deja conectados el Arduino y la Raspberry.
3. Confirma que la red local sigue operativa y que se perdió la salida externa. Comprueba que ambos equipos quedaron sin salida a Internet si tienen otras conexiones activas. En el PC:

~~~bash
curl -fsS --max-time 4 http://zero2.local:8000/api/salud
curl -fsS --max-time 5 https://huggingface.co/ -o /dev/null
~~~

   La primera consulta debe responder y la segunda debería fallar con el corte. Comprueba nuevas lecturas y que **Probar LED** aún hace cinco destellos. El agente local debe seguir trabajando por reglas y generar sus registros de caché.
4. Antes de reconectar Internet, revisa `pendientes_sync.json` y `informes/` dentro del directorio `--cache-dir` del agente de la máquina líder. Puedes localizarlo con `systemctl --user cat eq07-agente-raspi | grep -- --cache-dir` en la Raspberry. Si el líder es el PC, su caché está en `.cache/eq07-real/agente/`. Reconecta Internet y espera el siguiente ciclo. Con el endpoint y la clave del equipo configurados, el archivo de pendientes se vacía o desaparece y los informes se ven en Drive. Sin credenciales, registra el funcionamiento por LAN y la caché. La sincronización real queda pendiente.
5. **Evidencia.** Fallo de la consulta externa, respuesta de la API local, lectura nueva, confirmación del LED y, cuando esté configurada la nube, muestra del informe sincronizado. Para ensayar solo la lógica de caché y sincronización con un endpoint simulado:

~~~bash
.venv/bin/python -m pytest -q agente/tests/test_drive_y_ciclo.py -k modo_offline
~~~

### Prueba 5. Rechazo por ACL y por vencimiento

1. Con ambos brokers activos, deja el LED apagado para observar que sigue así. Abre el log del puente en la Raspberry:

~~~bash
journalctl _UID="$(id -u)" --user-unit eq07-puente-raspi.service --since "2 minutes ago" -f -o cat
~~~

2. En la raíz del proyecto, en el **PC**, ejecuta el siguiente bloque. Lee las claves que ya están en el equipo y prueba el tópico del LED en el broker local con TLS. El rol `nodo_n2` solo publica telemetría. El rol `agente` sí puede publicar órdenes.

~~~bash
.venv/bin/python - <<'PY'
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from puente.consumir_decision import PublicadorPahoMQTT

archivo = Path(".cache/eq07-real/runtime.env")
config = dict(linea.split("=", 1) for linea in archivo.read_text().splitlines() if "=" in linea)
topico = "micro/eq07/actuador/led/cmd"

def enviar(rol, variable, vigencia, nombre):
    expira = datetime.now(timezone.utc) + timedelta(seconds=vigencia)
    orden = {
        "id": f"eq07-{nombre}-{uuid4().hex[:8]}", "actuador": "led",
        "accion": "apagar", "duracion_s": 10, "origen": "agente",
        "motivo": f"Ensayo de {nombre}",
        "expira": expira.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    publicador = PublicadorPahoMQTT(
        host=config["MQTT_BROKER_HOST"], port=int(config["MQTT_BROKER_PORT"]),
        username=rol, password=config[variable], ca_certs=config["MQTT_CA_CERT"],
    )
    publicador.publicar(topico, orden)
    return orden["id"]

try:
    enviar("nodo_n2", "MQTT_PASS_NODO_N2", 90, "acl")
except OSError as error:
    if "not authorized" not in str(error).lower():
        raise
    print("Primera orden rechazada por la ACL:", error)
else:
    raise SystemExit("La ACL permitió la primera orden. Revisar antes de continuar.")

id_orden = enviar("agente", "MQTT_PASS_AGENTE", -60, "vencida")
print("Orden vencida publicada. Busca 'vencida' y este ID en el log del puente:", id_orden)
PY
~~~

3. **Evidencia.** La terminal del PC muestra `Not authorized` para la primera orden. La Raspberry muestra `Orden rechazada (vencida)` con el ID de la segunda. La orden vencida se detiene en el puente antes de llegar por USB. El LED permanece apagado.

### Prueba 6. Provocar una subida de temperatura

1. Parte con n1 físico en línea, agente en reglas y predicción válida. Si enviaron una orden manual de encendido o apagado, dejen pasar **10 minutos** desde esa orden. Revisen también si ya se alcanzó el límite de **4 acciones del agente por hora** o si todavía corren los **5 minutos** entre acciones.
2. Calienta suavemente el DHT11 con la mano, sin tocar cables ni el LED. Vigila la tendencia y mantén la condición el tiempo suficiente para que el agente evalúe una ventana nueva. La política puede encender el LED si la predicción llega a **27,5 °C**, o si la tendencia permite proyectar ese cruce con la pendiente exigida.
3. Espera una decisión nueva. En el panel debe aparecer la acción **encender**, su motivo y la predicción, y el Arduino debe confirmar el LED **fijo en D5**. El botón manual queda sin usar durante esta prueba.
4. Deja de calentar y permite que la temperatura se recupere. Guarda la decisión, la confirmación del LED, el aviso y el informe del ciclo. Muestra el aviso que registró el agente y el informe en la carpeta `Agente_eq07/` de Drive. Si solo tienes el informe en caché, preséntalo como evidencia local y deja Drive pendiente. La entrega por Telegram se verifica aparte si está configurada.
5. **Respaldo.** Si el sensor físico no cruza el umbral a tiempo, abre la simulación aislada del puerto **8000** y muestra la decisión con temperatura simulada sobre el umbral. Verifica el registro en `.cache/eq07-simulacion/agente.log` y el informe en `.cache/eq07-simulacion/agente/informes/`. Identifica esta demostración como simulada. Si el simulador no está activo después de reiniciar el PC, arráncalo desde la raíz del repositorio en una terminal aparte:

~~~bash
export PATH="$PWD/.venv/mosquitto/usr/bin:$PATH"
export LD_LIBRARY_PATH="$PWD/.venv/mosquitto/usr/lib64"
puente/servicios/simular_pc.sh
~~~

### Prueba 7. Comprobar el agente en modo reglas

1. Indica que el agente de este proyecto **arranca en modo reglas**. No hay un proveedor LLM configurado ni una clave que invalidar. Aclara este caso al docente antes de ejecutar el equivalente de la prueba.
2. Muestra la indicación **Reglas activas** y una decisión con su motivo. Puedes reutilizar el caso térmico físico de la prueba 6 o mostrar el equivalente identificado en el puerto 8000. El pronóstico y las reglas determinan la orden.
3. Si el docente quiere corroborar la decisión desde terminal, ejecuta las pruebas de predicción y tendencia que usan el motor de reglas.

~~~bash
.venv/bin/python -m pytest -q agente/tests/test_reglas_y_memoria.py -k 'caos_6 or anticipado'
~~~

4. **Evidencia.** Modo de operación, decisión y motivo del agente. Registra esta demostración como operación por reglas sin LLM, con la equivalencia que acepte el docente.

### Ensayo aislado y cierre

Para practicar el relevo en el mismo PC, con dos brokers separados de la instalación en uso:

~~~bash
export PATH="$PWD/.venv/mosquitto/usr/bin:$PATH"
export LD_LIBRARY_PATH="$PWD/.venv/mosquitto/usr/lib64"
broker/probar_cluster_local.sh --presentacion
~~~

Esta prueba usa procesos locales para representar a las dos máquinas. Mide el cambio de líder y verifica por la API que el Nodo 2 simulado sigue incrementando su secuencia. En el último ensayo aislado se midieron **12,11 s** y la secuencia de n2 pasó de **2 a 8**. En el montaje real se midieron **12,42 s** al detener solo el broker de la Raspberry. Registra por separado el corte de la máquina completa y el corte real de Internet cuando los hagas en el laboratorio.

Antes de guardar la evidencia final, deja encendida la Raspberry, ambos nodos reportando y el navegador en el puerto 8002. Los tiempos que cuenten para la evaluación son los que se midan durante cada prueba solicitada.
