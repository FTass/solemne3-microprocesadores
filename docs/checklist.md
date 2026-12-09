# Checklist de la Solemne 3 · Equipo 07

La evaluación pide demostrar el ciclo completo en vivo, con fallas provocadas por el docente. El PDF incluye «2 Arduino o 1» en la figura, pero el requisito de firmware y el nivel logrado piden dos nodos. El montaje actual tiene `n1` físico y `n2` disponible como firmware o simulación. La aceptación de esta configuración se confirma con el docente.

| Criterio | Puntos | Implementado y comprobado | Pendiente para cerrar |
| --- | ---: | --- | --- |
| Firmware | 15 | `n1` compilado, grabado y confirmado por UART en el Arduino de la Raspberry. `n2` y prueba aislada del LED compilados. Cableado D5 confirmado por el equipo, encendido confirmado por el Arduino y modo seguro observado en 59,86 s. | Revisar el BH1750. Entregó lux al principio y luego falló I²C. El firmware mantiene el resto del ciclo y muestra marca de dato inválido. Confirmar segundo nodo físico o aceptación del montaje. |
| Redes y MQTT | 15 | Dos brokers con usuarios, ACL, TLS, persistencia y bridge por LAN. Se verificó denegación a `nodo_n2`, rechazo de orden vencida, prioridad manual y recuperación de 14 secuencias sin saltos en 5,54 s. | Desconectar físicamente el USB y documentar continuidad en `n2` si se dispone del segundo Arduino. |
| Clúster y redundancia | 15 | Raspberry y PC con SQLite local. El PC asumió como líder en 12,42 s al detener el broker de la Raspberry. Prueba de procesos en un PC con dos Mosquitto, 14,93 s. | Medir apagado completo de la máquina y corte real de Internet con LAN conservada. La adquisición física se detiene al apagar la Raspberry. |
| Frontend y backend | 15 | Dashboard real y virtual, seis rutas, SSE, histórico, estado del agente, señalización de datos inválidos e históricos y orden autenticada. El Arduino confirmó encendido en 0,90 s y el estado llegó a ambas bases. CI del backend verificado en la revisión original. | Ejecutar CI sobre la revisión final que vaya a quedar en la entrega. |
| Datos y modelo | 15 | Exportación desde SQLite comprobada a destino local. El entrenamiento local reprodujo MAE 0,02034 °C frente a 0,02177 °C de persistencia. La versión 2 publicada pasó el SHA-256 y se usa en vivo. | Configurar el repositorio y token de Hugging Face. Demostrar la exportación periódica y descarga reales, y guardar el registro del workflow de entrenamiento de la entrega. |
| Agente | 15 | Agente por reglas leyendo SQLite real, guardarraíles y caché. En simulación pronosticó 29,14 °C y encendió el LED virtual. El equipo informó una activación física previa con tendencia ascendente. | Repetir ante el docente el disparo autónomo físico por temperatura. Configurar Apps Script y compartir `Agente_eq07/`. Verificar sincronización y alertas al recuperar Internet. |
| Análisis y defensa | 10 | Ficha, arquitectura, informe con resultados y video de respaldo de las pruebas obtenidas. | Confirmar aprobación de la ficha, acceso del docente, participación por integrante, tag final `v1.0`, demostración y defensa individual. |

## Lista de entrega

- [x] [Ficha](ficha.md), [arquitectura](arquitectura.md), [despliegue](despliegue_cluster.md) y [README](../README.md).
- [x] Pruebas de API, workflows y `.env.example`.
- [x] [Informe técnico](informe_tecnico.pdf) con las siete preguntas y resultados medidos.
- [x] [Video de respaldo](video_respaldo.mp4) con la web y la simulación identificada.
- [ ] Ficha aprobada y validación del número de nodos físicos por el docente.
- [ ] Carpeta de Drive compartida y variables, secretos y endpoints de nube configurados.
- [ ] Evidencias de apagado total, corte real de Internet y nueva activación por calentamiento del DHT11.
- [ ] Verificar accesos al repositorio y versionar como `v1.0` el commit que se use en la demostración.
