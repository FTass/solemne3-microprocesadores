# Arquitectura implementada

```mermaid
flowchart LR
  subgraph Raspberry
    N1["Arduino n1 · sensores y LED D5"]
    P1["Puente n1 · cola SQLite"]
    M1["Mosquitto TLS"]
    B1["FastAPI · SQLite"]
    N1 <-->|USB serie 9600| P1
    P1 <-->|MQTT QoS 1| M1
    M1 <--> B1
  end
  subgraph PC
    M2["Mosquitto TLS"]
    B2["FastAPI · SQLite"]
    N2["Arduino n2 opcional"]
    P2["Puente n2 · cola SQLite"]
    N2 -. USB serie .-> P2
    P2 -. MQTT .-> M2
    M2 <--> B2
  end
  M2 <-->|"Bridge LAN · micro/eq07/#"| M1
  B1 --> W["Dashboard · REST y SSE"]
  B2 --> W
  M1 <--> L["Latidos retenidos · elección de líder"]
  M2 <--> L
  L --> A["Proceso del líder · agente, exportación y descarga"]
  B1 --> A
  B2 --> A
  A <-->|"Dataset y modelo"| HF["Hugging Face"]
  A <-->|"Políticas, decisiones y memoria"| D["Drive / Apps Script"]
  HF <-->|"Entrenamiento con compuerta"| GH["GitHub Actions"]
  GH <-->|"Ejecución manual del agente"| D
  A -->|"Decisiones y órdenes validadas"| L
```

Cada máquina puede servir su dashboard local. El broker del PC inicia la conexión del bridge y replica el árbol del equipo con QoS 1. El líder publica un latido retenido cada 5 s. Tras 15 s sin latido, el respaldo puede asumir. Después de una partición, las máquinas convergen por término, prioridad e identificador al recibir nuevamente los latidos. Una partición de dos máquinas puede tener dos líderes temporales. El puente junto al único LED mantiene la última barrera de deduplicación y prioridad manual.

En el montaje actual, desconectar el USB de `n1` o apagar la Raspberry interrumpe la adquisición física. El PC conserva el histórico replicado y puede asumir los servicios. La continuidad de adquisición física del segundo nodo requiere el segundo Arduino y su DHT11. El simulador usa una base, un broker y puertos serie virtuales propios.

Las órdenes atraviesan MQTT y el puente serie. El backend registra órdenes manuales autenticadas en SQLite y el puente que escribe al Arduino aplica la prioridad manual durante diez minutos. El estado mostrado como confirmado proviene de la respuesta serial del Arduino.
