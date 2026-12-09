(() => {
  "use strict";

  const DEFAULT_API = window.location.port === "8080"
    ? `${window.location.protocol}//${window.location.hostname}:8000`
    : window.location.origin;
  const configuredApi = window.API_BASE_URL || new URLSearchParams(window.location.search).get("api") || DEFAULT_API;
  const apiBase = configuredApi.replace(/\/+$/, "");
  const state = {
    readings: [],
    nodes: [],
    actuators: [],
    health: null,
    cluster: null,
    decision: null,
    simulacion: false,
    presentacion: false,
    nodeView: "auto",
    refreshing: false,
    eventSource: null,
    refreshTimer: null,
  };
  const $ = (selector) => document.querySelector(selector);

  function setText(selector, value) {
    const element = $(selector);
    if (element) element.textContent = value;
  }

  async function request(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (options.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
    const response = await fetch(`${apiBase}${path}`, {
      ...options,
      headers,
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(body.detail || `Error HTTP ${response.status}`);
    }
    return body;
  }

  function formatTime(value, includeSeconds = true) {
    if (!value) return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return new Intl.DateTimeFormat("es-CL", {
      hour: "2-digit",
      minute: "2-digit",
      ...(includeSeconds ? { second: "2-digit" } : {}),
    }).format(date);
  }

  function formatAge(value) {
    if (!value) return "Sin lecturas recibidas";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return `Última lectura ${value}`;
    const seconds = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
    if (seconds < 10) return "Actualizado hace unos segundos";
    if (seconds < 60) return `Actualizado hace ${seconds} s`;
    return `Última lectura ${formatTime(value)}`;
  }

  function toast(message, isError = false) {
    const region = $("#toast-region");
    const element = document.createElement("div");
    element.className = `toast${isError ? " error" : ""}`;
    element.textContent = message;
    region.append(element);
    window.setTimeout(() => element.remove(), 4800);
  }

  function setConnection(isConnected, label, mqttConnected = false) {
    const dot = $("#live-dot");
    const sidebarDot = $("#sidebar-api-dot");
    dot.classList.toggle("connected", isConnected);
    dot.classList.toggle("disconnected", !isConnected);
    sidebarDot.classList.toggle("connected", isConnected);
    sidebarDot.classList.toggle("disconnected", !isConnected);
    setText("#live-label", label);
    setText("#sidebar-api-label", isConnected ? "API disponible" : "Backend no disponible");
    setText("#mqtt-state", mqttConnected ? "Conectado al broker MQTT" : "MQTT desconectado");
    $(".pulse-ring").classList.toggle("active", mqttConnected);
  }

  function updateClock() {
    setText("#current-time", new Intl.DateTimeFormat("es-CL", {
      hour: "2-digit", minute: "2-digit", second: "2-digit",
    }).format(new Date()));
  }

  function latestForNode(node) {
    return state.readings.find((reading) => reading.nodo === node);
  }

  function esHistorica(lectura) {
    return !state.health?.mqtt_conectado || state.nodes.find((nodo) => nodo.nodo === lectura.nodo)?.estado !== "online"
      || Date.now() - Date.parse(lectura.ts) >= 15000;
  }

  function nodoVisible() {
    if (state.nodeView !== "auto") return state.nodeView;
    return ["n1", "n2"].find((nodo) => {
      const lectura = latestForNode(nodo);
      return lectura && !esHistorica(lectura);
    }) ?? state.readings[0]?.nodo ?? "n1";
  }

  const sensores = {
    temp_C: ["Temperatura", " °C", 1],
    hum_pct: ["Humedad", "%", 0],
    luz_lux: ["Luz", " lux", 0],
    dist_cm: ["Distancia", " cm", 1],
    bpm: ["Pulso", " bpm", 0],
    movimiento: ["Movimiento", "", 0],
  };

  function valorLectura(lectura, campo) {
    if (lectura[campo] == null) return "Sin valor válido";
    if (campo === "movimiento") return lectura[campo] === 1 ? "Sí" : "No";
    const [, unidad, decimales] = sensores[campo];
    return `${Number(lectura[campo]).toFixed(decimales)}${unidad}`;
  }

  function updateMetrics(nodo) {
    const source = latestForNode(nodo);
    $("#node-metrics").dataset.nodo = nodo;
    for (const card of document.querySelectorAll("[data-node-sensor]")) {
      card.hidden = card.dataset.nodeSensor !== nodo;
    }
    for (const [id, campo] of [
      ["temperature", "temp_C"],
      ["humidity", "hum_pct"],
      ["light", "luz_lux"],
      ["distance", "dist_cm"],
    ]) {
      const [, , decimales] = sensores[campo];
      setText(`#${id}-value`, source?.[campo] == null ? "—" : Number(source[campo]).toFixed(decimales));
      const origen = source ? [
        source.nodo.toUpperCase(), source.simulado ? "Simulado" : "Físico",
        esHistorica(source) ? `Histórica ${formatTime(source.ts)}` : formatAge(source.ts),
        source[campo] == null ? "Sin valor válido" : "",
      ].filter(Boolean).join(" · ") : "Esperando lectura";
      setText(`#${id}-node`, origen);
    }
    setText("#last-updated", source ? formatTime(source.ts) : "Esperando datos");
    const resumen = $("#visible-node-status");
    const estado = source ? (esHistorica(source) ? "Histórico" : "En línea") : "Sin lecturas";
    const simulado = source?.simulado || state.nodes.find((item) => item.nodo === nodo)?.simulado;
    const etiqueta = `Viendo Nodo ${nodo.slice(1)} · ${estado}${simulado ? " · Simulado" : ""}`;
    if (resumen.textContent !== etiqueta) resumen.textContent = etiqueta;
  }

  function updateNodeCards() {
    const readingsByNode = new Map();
    for (const reading of state.readings) {
      if (!readingsByNode.has(reading.nodo)) readingsByNode.set(reading.nodo, reading);
    }
    const statuses = new Map(state.nodes.map((node) => [node.nodo, node]));
    let active = 0;

    for (const nodeId of ["n1", "n2"]) {
      const card = document.querySelector(`.node-card[data-node="${nodeId}"]`);
      const status = statuses.get(nodeId);
      const reading = readingsByNode.get(nodeId);
      const dot = card.querySelector(".state-dot");
      const label = card.querySelector(".node-state span");
      const value = card.querySelector(".node-reading");
      const online = status?.estado === "online";
      if (online) active += 1;
      dot.className = `state-dot ${status ? (online ? "online" : "offline") : "unknown"}`;
      const origen = (status?.simulado || reading?.simulado) ? " · Simulado" : "";
      label.textContent = `${status ? (online ? "En línea" : "Desconectado") : "Sin reporte"}${origen}`;
      const campos = nodeId === "n1" ? Object.keys(sensores) : ["temp_C", "hum_pct"];
      value.replaceChildren();
      if (!reading) {
        value.textContent = "Sin lecturas recibidas";
        continue;
      }
      for (const campo of campos) {
        const linea = document.createElement("span");
        linea.textContent = `${sensores[campo][0]} ${valorLectura(reading, campo)}`;
        value.append(linea);
      }
      if (esHistorica(reading)) value.append(`Histórica · ${formatTime(reading.ts)}`);
    }
    setText("#online-count", String(active));
  }

  function updateActuator() {
    const actuator = state.actuators.find((item) => item.actuador === "led") || state.actuators[0];
    const status = $("#actuator-state");
    if (!actuator) {
      status.className = "actuator-state";
      status.innerHTML = '<i class="state-dot unknown"></i> Sin reporte';
      return;
    }
    const isOn = actuator.estado === "encendido";
    const parpadea = actuator.estado === "parpadeando";
    const nombres = {listo: "Sistema listo", cambio_lider: "Cambio de líder", prueba: "Prueba del LED"};
    const safeMode = actuator.orden_id === "modo_seguro";
    const nodoEnLinea = state.nodes.some((node) => node.nodo === actuator.nodo && node.estado === "online");
    const anterior = !state.health?.mqtt_conectado || !nodoEnLinea || Date.now() - Date.parse(actuator.ts) >= 30000;
    status.className = `actuator-state${isOn || parpadea ? " on" : ""}${safeMode ? " safe" : ""}`;
    let etiqueta = safeMode ? "Modo seguro · apagado" : isOn ? "Encendido" : "Apagado";
    if (parpadea) etiqueta = `Parpadeando · ${nombres[actuator.patron] ?? "Aviso"}`;
    status.innerHTML = `<i class="state-dot ${(isOn || parpadea) && !anterior ? "online" : "unknown"}"></i> `;
    status.append(`${anterior ? "Último estado · " : ""}${etiqueta}${actuator.simulado ? " · Simulado" : ""}`);
  }

  function updateDecision(decision) {
    if (!decision) return;
    state.decision = decision;
    const mode = decision.modo_operacion || "reglas";
    setText("#agent-mode-label", `${mode.toUpperCase()}${mode === "reglas" ? " ACTIVAS" : ""}`);
    const action = decision.accion || decision.accion_recomendada || decision.accion_ejecutada || "sin acción";
    const reason = decision.motivo || decision.detalle || "Decisión recibida desde el agente.";
    setText("#agent-decision-title", `Última acción: ${String(action).replaceAll("_", " ")}`);
    setText("#agent-decision-summary", reason);
    const applicationState = decision.aplicada ? " · orden publicada" : " · sin orden";
    setText("#agent-state", `${mode}${applicationState}`);
    const prediction = decision.valor_predicho ?? decision.prediccion?.valor_predicho;
    const fechaPrediccion = decision.prediccion?.timestamp_objetivo;
    const vencida = fechaPrediccion && new Date(fechaPrediccion.endsWith("Z") ? fechaPrediccion : `${fechaPrediccion}Z`) < new Date();
    const horizonte = decision.prediccion?.horizonte_s;
    setText("#agent-prediction", prediction == null ? "—" :
      `${Number(prediction).toFixed(2)} °C${horizonte ? ` · +${horizonte} s` : ""}${vencida ? " · Histórica" : ""}`);
    setText("#agent-time", formatTime(decision.timestamp || decision.procesado_en || decision.generado_en || decision.recibido_ts));
  }

  function updateLeader(leader) {
    state.cluster = leader;
    setText("#leader-name", leader?.lider || "Sin líder");
    setText("#leader-term", leader?.termino == null ? "—" : `TÉRMINO ${leader.termino}`);
    updateAlerts();
  }

  function updateAlerts() {
    const alerts = [];
    if (state.simulacion) alerts.push("Simulación local. Las lecturas y el LED son virtuales.");
    if (state.presentacion) alerts.push("Presentación. Nodo 1 físico en la Raspberry y Nodo 2 simulado en el PC.");
    if (!state.health) {
      alerts.push("Backend no disponible.");
    } else if (!state.health.mqtt_conectado) {
      alerts.push("Broker MQTT desconectado. Se muestran las últimas lecturas guardadas.");
    }
    if (state.health?.sqlite_disponible === false) alerts.push("Base SQLite no disponible.");
    if (state.decision?.modo_operacion === "reglas") {
      alerts.push("Agente en modo reglas.");
      const estado = state.decision.prediccion?.estado;
      if (estado && estado !== "ok") alerts.push(`Predicción no disponible (${estado.replaceAll("_", " ")}).`);
    }

    const offlineNodes = state.nodes
      .filter((node) => node.estado === "offline")
      .map((node) => node.nodo.toUpperCase());
    if (offlineNodes.length) {
      alerts.push(`Nodo(s) sin conexión: ${offlineNodes.join(", ")}.`);
    }
    if (state.cluster?.degradado) {
      const motivos = Array.isArray(state.cluster.motivos_degradado) ? state.cluster.motivos_degradado : [];
      const reasons = motivos
        .filter((reason) => !state.presentacion || !reason.startsWith("nodo_n2_"));
      if (reasons.length) {
        alerts.push(`Clúster degradado. ${reasons.map((reason) => reason.replaceAll("_", " ")).join(", ")}.`);
      }
    }
    if (state.actuators.some((actuator) => actuator.orden_id === "modo_seguro")) {
      alerts.push("Actuador en modo seguro; el LED permanece apagado.");
    }

    const panel = $("#system-alerts");
    panel.hidden = alerts.length === 0;
    panel.textContent = alerts.join(" ");
  }

  function drawChart(nodo) {
    const canvas = $("#temperature-chart");
    if (!canvas) return;
    const bounds = canvas.getBoundingClientRect();
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.max(1, Math.floor(bounds.width * ratio));
    canvas.height = Math.max(1, Math.floor(bounds.height * ratio));
    const ctx = canvas.getContext("2d");
    ctx.scale(ratio, ratio);
    const width = bounds.width;
    const height = bounds.height;
    const pad = { top: 8, right: 7, bottom: 8, left: 4 };
    const nodoEtiqueta = `Nodo ${nodo.slice(1)}`;
    setText("#chart-node-label", nodoEtiqueta);
    $("#chart-node-dot").className = `legend-dot legend-${nodo}`;
    canvas.setAttribute("aria-label", `Gráfico de temperatura · ${nodoEtiqueta}`);
    const serie = {
      color: nodo === "n1" ? "#2db49c" : "#e8a24e",
      values: [...state.readings]
        .filter((reading) => reading.nodo === nodo)
        .reverse()
        .slice(-50),
    };
    const allValues = serie.values.map((reading) => reading.temp_C).filter(Number.isFinite);

    if (!allValues.length) {
      setText("#chart-max", "--°");
      setText("#chart-mid", "--°");
      setText("#chart-min", "--°");
      setText("#chart-start", "Sin lecturas");
      setText("#chart-end", "Esperando datos");
      return;
    }
    let low = Math.floor(Math.min(...allValues) - 0.5);
    let high = Math.ceil(Math.max(...allValues) + 0.5);
    if (high - low < 2) { low -= 1; high += 1; }
    const mid = (low + high) / 2;
    setText("#chart-max", `${high.toFixed(0)}°`);
    setText("#chart-mid", `${mid.toFixed(1)}°`);
    setText("#chart-min", `${low.toFixed(0)}°`);
    const first = serie.values[0];
    const last = serie.values.at(-1);
    const inicio = Date.parse(first.ts);
    const duracion = Math.max(Date.parse(last.ts) - inicio, 1);
    setText("#chart-start", formatTime(first?.ts, false));
    setText("#chart-end", formatTime(last?.ts, false));
    ctx.clearRect(0, 0, width, height);

    ctx.beginPath();
    let puntoAnterior = null;
    for (const reading of serie.values) {
      if (!Number.isFinite(reading.temp_C)) {
        puntoAnterior = null;
        continue;
      }
      const tiempo = Date.parse(reading.ts);
      const x = allValues.length === 1 ? width / 2 :
        pad.left + (tiempo - inicio) / duracion * (width - pad.left - pad.right);
      const y = pad.top + (high - reading.temp_C) / (high - low) * (height - pad.top - pad.bottom);
      if (allValues.length === 1) {
        ctx.fillStyle = serie.color;
        ctx.arc(x, y, 3.2, 0, Math.PI * 2);
        ctx.fill();
        return;
      }
      if (puntoAnterior == null || tiempo - puntoAnterior > 10000) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
      puntoAnterior = tiempo;
    }
    ctx.strokeStyle = serie.color;
    ctx.lineWidth = 2;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.stroke();
  }

  function updateNodeView() {
    const nodo = nodoVisible();
    updateMetrics(nodo);
    drawChart(nodo);
  }

  async function refreshDashboard(showError = false) {
    if (state.refreshing) return;
    state.refreshing = true;
    try {
      const [health, n1, n2, nodeData] = await Promise.all([
        request("/api/salud"),
        request("/api/lecturas?nodo=n1&limit=50"),
        request("/api/lecturas?nodo=n2&limit=50"),
        request("/api/estado"),
      ]);
      state.readings = [...n1.lecturas, ...n2.lecturas].sort((a, b) => Date.parse(b.ts) - Date.parse(a.ts));
      state.health = health;
      state.nodes = nodeData.nodos || [];
      state.actuators = nodeData.actuadores || [];
      state.simulacion = nodeData.simulacion;
      state.presentacion = nodeData.presentacion;
      setConnection(
        true,
        health.mqtt_conectado ? "En vivo" : "API activa · MQTT sin conexión",
        health.mqtt_conectado,
      );
      updateNodeView();
      updateNodeCards();
      updateActuator();

      updateDecision(nodeData.ultima_decision);
      updateLeader(nodeData.cluster);
    } catch (error) {
      state.health = null;
      setConnection(false, "Backend desconectado");
      updateNodeView();
      updateNodeCards();
      updateActuator();
      updateAlerts();
      if (showError) toast(`No se pudo consultar la API: ${error.message}`, true);
    } finally {
      state.refreshing = false;
    }
  }

  function connectEvents() {
    if (state.eventSource) state.eventSource.close();
    const source = new EventSource(`${apiBase}/api/stream`);
    state.eventSource = source;
    source.onopen = () => setText(
      "#live-label",
      state.health?.mqtt_conectado ? "En vivo" : "API activa · MQTT sin conexión",
    );
    source.onerror = () => {
      setText("#live-label", "Reconectando");
      source.close();
      window.setTimeout(() => {
        connectEvents();
      }, 4000);
    };
    for (const eventName of ["lectura", "estado_nodo", "estado_actuador", "decision_agente", "estado_cluster", "orden_manual"]) {
      source.addEventListener(eventName, (event) => {
        try {
          const data = JSON.parse(event.data);
          if (eventName === "decision_agente") updateDecision(data);
          if (eventName === "estado_cluster") updateLeader(data);
          if (eventName === "orden_manual") toast(`Orden manual ${data.accion} registrada`);
          if (state.refreshTimer === null) {
            state.refreshTimer = window.setTimeout(() => {
              state.refreshTimer = null;
              refreshDashboard();
            }, 250);
          }
        } catch {
          toast("Se recibió un evento en formato inválido.", true);
        }
      });
    }
  }

  async function submitManualOrder(event) {
    event.preventDefault();
    const button = event.submitter;
    const feedback = $("#order-feedback");
    const buttons = [...$("#manual-order-form").querySelectorAll("button")];
    const payload = {
      accion: button.value,
      duracion_s: Number($("#order-duration").value),
      motivo: $("#order-reason").value.trim(),
    };
    const actionLabel = payload.accion === "encender" ? "encender" : "apagar";
    if (!window.confirm(
      `¿Confirmas ${actionLabel} el LED durante ${payload.duracion_s} segundos?\nMotivo: ${payload.motivo}`,
    )) return;

    const apiToken = $("#api-token").value.trim();
    if (!apiToken) {
      feedback.className = "form-feedback error";
      feedback.textContent = "Ingresa el token de control configurado en el backend.";
      return;
    }

    feedback.className = "form-feedback";
    feedback.textContent = "";
    buttons.forEach((item) => { item.disabled = true; });
    try {
      const result = await request("/api/actuador/led", {
        method: "POST",
        headers: { Authorization: `Bearer ${apiToken}` },
        body: JSON.stringify(payload),
      });
      feedback.className = "form-feedback success";
      feedback.textContent = `Orden ${result.orden.accion} publicada.`;
      toast(`Orden para el LED publicada (${result.orden.accion}).`);
      $("#order-reason").value = "";
      await refreshDashboard();
    } catch (error) {
      feedback.className = "form-feedback error";
      feedback.textContent = error.message;
      toast(error.message, true);
    } finally {
      buttons.forEach((item) => { item.disabled = false; });
    }
  }

  async function probarLed() {
    const boton = $("#test-led");
    const token = $("#api-token").value.trim();
    const feedback = $("#order-feedback");
    if (!token) {
      feedback.className = "form-feedback error";
      feedback.textContent = "Ingresa el token de control configurado en el backend.";
      $("#api-token").focus();
      return;
    }

    boton.disabled = true;
    try {
      await request("/api/actuador/led/prueba", {method: "POST", headers: {Authorization: `Bearer ${token}`}});
      feedback.className = "form-feedback success";
      feedback.textContent = "Prueba enviada. El LED hará cinco destellos al recibirla.";
    } catch (error) {
      feedback.className = "form-feedback error";
      feedback.textContent = error.message;
    } finally {
      boton.disabled = false;
    }
  }

  function init() {
    updateClock();
    window.setInterval(updateClock, 1000);
    window.setInterval(refreshDashboard, 5000);
    $("#manual-order-form").addEventListener("submit", submitManualOrder);
    $("#test-led").addEventListener("click", probarLed);
    const botonesNodo = [...document.querySelectorAll("[data-node-view]")];
    for (const boton of botonesNodo) {
      boton.addEventListener("click", () => {
        state.nodeView = boton.dataset.nodeView;
        for (const opcion of botonesNodo) {
          opcion.setAttribute("aria-pressed", String(opcion === boton));
        }
        updateNodeView();
      });
    }
    $("#order-duration").addEventListener("input", (event) => {
      setText("#duration-value", `${event.target.value} s`);
    });
    $("#refresh-button").addEventListener("click", () => refreshDashboard(true));
    $("#chart-refresh").addEventListener("click", () => refreshDashboard(true));
    $("#retry-connection").addEventListener("click", () => refreshDashboard(true));
    window.addEventListener("resize", () => drawChart(nodoVisible()));
    refreshDashboard();
    connectEvents();
  }

  init();
})();
