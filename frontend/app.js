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

  function updateMetrics() {
    const preferred = latestForNode("n1") || latestForNode("n2");
    const tempSource = state.readings.find((reading) => reading.temp_C != null);
    const humiditySource = state.readings.find((reading) => reading.hum_pct != null);
    const lightSource = state.readings.find((reading) => reading.luz_lux != null);
    const distanceSource = state.readings.find((reading) => reading.dist_cm != null);

    setText("#temperature-value", tempSource ? Number(tempSource.temp_C).toFixed(1) : "--.-");
    setText("#humidity-value", humiditySource ? Number(humiditySource.hum_pct).toFixed(0) : "--");
    setText("#light-value", lightSource ? Number(lightSource.luz_lux).toLocaleString("es-CL", { maximumFractionDigits: 0 }) : "---");
    setText("#distance-value", distanceSource ? Number(distanceSource.dist_cm).toFixed(1) : "---");

    for (const [selector, source] of [
      ["#temperature-node", tempSource],
      ["#humidity-node", humiditySource],
      ["#light-node", lightSource],
      ["#distance-node", distanceSource],
    ]) {
      setText(selector, source ? `${source.nodo.toUpperCase()} · ${formatAge(source.ts)}` : "Esperando lectura");
    }
    setText("#last-updated", preferred ? formatTime(preferred.ts) : "Esperando datos");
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
      label.textContent = status ? (online ? "En línea" : "Desconectado") : "Sin reporte";
      value.textContent = reading
        ? `Temp. ${reading.temp_C == null ? "—" : `${Number(reading.temp_C).toFixed(1)} °C`}${reading.hum_pct == null ? "" : ` · ${Number(reading.hum_pct).toFixed(0)}%`}`
        : "Sin lecturas recibidas";
    }
    setText("#online-count", String(active));
    setText("#sensor-count", String(state.nodes.length));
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
    const safeMode = actuator.orden_id === "modo_seguro";
    status.className = `actuator-state${isOn ? " on" : ""}${safeMode ? " safe" : ""}`;
    status.innerHTML = `<i class="state-dot ${isOn ? "online" : "unknown"}"></i> ${safeMode ? "Modo seguro · apagado" : isOn ? "Encendido" : "Apagado"}`;
  }

  function updateDecision(decision) {
    if (!decision) return;
    const mode = decision.modo_operacion || "reglas";
    setText("#agent-mode-label", `${mode.toUpperCase()}${mode === "reglas" ? " ACTIVAS" : ""}`);
    const action = decision.accion || decision.accion_recomendada || decision.accion_ejecutada || "sin acción";
    const reason = decision.motivo || decision.detalle || "Decisión recibida desde el agente.";
    setText("#agent-decision-title", `Última acción: ${String(action).replaceAll("_", " ")}`);
    setText("#agent-decision-summary", reason);
    const applicationState = decision.aplicada === false ? " · no aplicada" : "";
    setText("#agent-state", `${mode}${applicationState}`);
    const prediction = decision.valor_predicho ?? decision.prediccion?.valor_predicho;
    setText("#agent-prediction", prediction == null ? "—" : `${Number(prediction).toFixed(2)} °C`);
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
    if (!state.health) {
      alerts.push("Backend no disponible.");
    } else if (!state.health.mqtt_conectado) {
      alerts.push("Broker MQTT desconectado; no se reciben datos ni se publican órdenes.");
    }

    const offlineNodes = state.nodes
      .filter((node) => node.estado === "offline")
      .map((node) => node.nodo.toUpperCase());
    if (offlineNodes.length) {
      alerts.push(`Nodo(s) sin conexión: ${offlineNodes.join(", ")}.`);
    }
    if (state.cluster?.degradado) {
      const reasons = state.cluster.motivos_degradado || [];
      alerts.push(`Clúster degradado${reasons.length ? `: ${reasons.join(", ")}` : "."}`);
    }
    if (state.actuators.some((actuator) => actuator.orden_id === "modo_seguro")) {
      alerts.push("Actuador en modo seguro; el LED permanece apagado.");
    }

    const panel = $("#system-alerts");
    panel.hidden = alerts.length === 0;
    panel.textContent = alerts.join(" ");
  }

  function drawChart() {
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
    const series = ["n1", "n2"].map((node) => ({
      node,
      color: node === "n1" ? "#2db49c" : "#e8a24e",
      values: [...state.readings]
        .filter((reading) => reading.nodo === node && Number.isFinite(Number(reading.temp_C)))
        .sort((a, b) => new Date(a.ts) - new Date(b.ts))
        .slice(-50),
    })).filter((item) => item.values.length);

    if (!series.length) {
      setText("#chart-max", "--°");
      setText("#chart-mid", "--°");
      setText("#chart-min", "--°");
      setText("#chart-start", "Sin lecturas");
      setText("#chart-end", "Esperando datos");
      return;
    }
    const allValues = series.flatMap((item) => item.values.map((reading) => Number(reading.temp_C)));
    let low = Math.floor(Math.min(...allValues) - 0.5);
    let high = Math.ceil(Math.max(...allValues) + 0.5);
    if (high - low < 2) { low -= 1; high += 1; }
    const mid = (low + high) / 2;
    setText("#chart-max", `${high.toFixed(0)}°`);
    setText("#chart-mid", `${mid.toFixed(1)}°`);
    setText("#chart-min", `${low.toFixed(0)}°`);
    const first = series.flatMap((item) => item.values).sort((a, b) => new Date(a.ts) - new Date(b.ts))[0];
    const last = series.flatMap((item) => item.values).sort((a, b) => new Date(a.ts) - new Date(b.ts)).at(-1);
    setText("#chart-start", formatTime(first?.ts, false));
    setText("#chart-end", formatTime(last?.ts, false));
    ctx.clearRect(0, 0, width, height);

    for (const item of series) {
      if (item.values.length === 1) {
        const x = width / 2;
        const y = pad.top + (high - Number(item.values[0].temp_C)) / (high - low) * (height - pad.top - pad.bottom);
        ctx.beginPath();
        ctx.fillStyle = item.color;
        ctx.arc(x, y, 3.2, 0, Math.PI * 2);
        ctx.fill();
        continue;
      }
      ctx.beginPath();
      item.values.forEach((reading, index) => {
        const x = pad.left + index / (item.values.length - 1) * (width - pad.left - pad.right);
        const y = pad.top + (high - Number(reading.temp_C)) / (high - low) * (height - pad.top - pad.bottom);
        if (index === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.strokeStyle = item.color;
      ctx.lineWidth = 2;
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      ctx.stroke();
    }
  }

  async function refreshDashboard(showError = false) {
    try {
      const [health, readingData, nodeData] = await Promise.all([
        request("/api/salud"),
        request("/api/lecturas?limit=5000"),
        request("/api/estado"),
      ]);
      state.readings = readingData.lecturas || [];
      state.health = health;
      state.nodes = nodeData.nodos || [];
      state.actuators = nodeData.actuadores || [];
      setConnection(
        true,
        health.mqtt_conectado ? "En vivo" : "API activa · MQTT sin conexión",
        health.mqtt_conectado,
      );
      updateMetrics();
      updateNodeCards();
      updateActuator();
      drawChart();

      const decisionData = await request("/api/decisiones?limit=1").catch(() => null);
      updateDecision(decisionData?.decisiones?.[0]);
      updateLeader(nodeData.cluster);
    } catch (error) {
      state.health = null;
      setConnection(false, "Backend desconectado");
      updateAlerts();
      if (showError) toast(`No se pudo consultar la API: ${error.message}`, true);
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
        if (navigator.onLine) connectEvents();
      }, 4000);
    };
    for (const eventName of ["lectura", "estado_nodo", "estado_actuador", "decision_agente", "estado_cluster", "orden_manual"]) {
      source.addEventListener(eventName, (event) => {
        try {
          const data = JSON.parse(event.data);
          if (eventName === "decision_agente") updateDecision(data);
          if (eventName === "estado_cluster") updateLeader(data);
          if (eventName === "orden_manual") toast(`Orden manual ${data.accion} registrada`);
          window.clearTimeout(state.refreshTimer);
          state.refreshTimer = window.setTimeout(() => refreshDashboard(), 250);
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
    const buttons = [...$("#manual-order-form").querySelectorAll("button[type=submit]")];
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

  function init() {
    updateClock();
    window.setInterval(updateClock, 1000);
    $("#manual-order-form").addEventListener("submit", submitManualOrder);
    $("#order-duration").addEventListener("input", (event) => {
      setText("#duration-value", `${event.target.value} s`);
    });
    $("#refresh-button").addEventListener("click", () => refreshDashboard(true));
    $("#chart-refresh").addEventListener("click", () => refreshDashboard(true));
    $("#retry-connection").addEventListener("click", () => refreshDashboard(true));
    window.addEventListener("resize", drawChart);
    refreshDashboard();
    connectEvents();
  }

  init();
})();
