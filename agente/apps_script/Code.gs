/**
 * Endpoint HTTP autenticado (Google Apps Script Web App) para el agente IoT.
 *
 * Propiedades requeridas en Script Properties
 * (Configuración del proyecto -> Propiedades de secuencia de comandos):
 *   - DRIVE_API_KEY   : Clave secreta compartida (generar con `openssl rand -hex 32`)
 *   - DRIVE_FOLDER_ID : ID de la carpeta Agente_eqXX/ en Google Drive
 *
 * IMPORTANTE:
 *   - Nunca escriba la clave secreta directamente en este archivo.
 *   - Despliegue como "Aplicación web", Ejecutar como "Yo", Acceso "Cualquier persona".
 *   - Todas las operaciones autenticadas se envían por POST con JSON en el cuerpo
 *     para evitar exponer `api_key` en URLs o historiales.
 */

var ALLOWED_ROOT_FILES = {
  "agente.md": "text/markdown",
  "politicas.json": "application/json",
  "memoria.jsonl": "application/x-ndjson",
  "decision.json": "application/json"
};

function _jsonResponse(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function _constantTimeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string") {
    return false;
  }
  if (a.length !== b.length) {
    return false;
  }
  var diff = 0;
  for (var i = 0; i < a.length; i++) {
    diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  }
  return diff === 0;
}

function _getConfig() {
  var props = PropertiesService.getScriptProperties();
  var apiKey = props.getProperty("DRIVE_API_KEY");
  var folderId = props.getProperty("DRIVE_FOLDER_ID");
  if (!apiKey || !folderId) {
    throw new Error("Faltan DRIVE_API_KEY o DRIVE_FOLDER_ID en Propiedades de secuencia de comandos.");
  }
  return { apiKey: apiKey, folderId: folderId };
}

function _getRootFolder(folderId) {
  return DriveApp.getFolderById(folderId);
}

function _getOrCreateSubfolder(parent, name) {
  var it = parent.getFoldersByName(name);
  if (it.hasNext()) {
    return it.next();
  }
  return parent.createFolder(name);
}

function _findFile(folder, name) {
  var it = folder.getFilesByName(name);
  return it.hasNext() ? it.next() : null;
}

function _upsertFile(folder, name, content, mimeType) {
  var existing = _findFile(folder, name);
  if (existing) {
    existing.setContent(content);
    return { updated: true, id: existing.getId(), name: name };
  }
  var created = folder.createFile(name, content, mimeType || "text/plain");
  return { updated: false, id: created.getId(), name: name };
}

function _sanitizeReportName(filename) {
  if (typeof filename !== "string") {
    throw new Error("Nombre de informe inválido.");
  }
  var clean = filename.replace(/^.*\//, "");
  if (!/^[a-zA-Z0-9._-]+\.md$/.test(clean)) {
    throw new Error("El nombre de informe debe ser seguro y terminar en .md");
  }
  return clean;
}

function _handleRead(root, payload) {
  var fileName = payload.file;
  if (!ALLOWED_ROOT_FILES[fileName]) {
    return { ok: false, error: "Archivo no permitido: " + fileName };
  }
  var f = _findFile(root, fileName);
  if (!f) {
    return { ok: true, exists: false, file: fileName, content: null };
  }
  return {
    ok: true,
    exists: true,
    file: fileName,
    content: f.getBlob().getDataAsString("UTF-8"),
    last_updated: f.getLastUpdated().toISOString()
  };
}

function _handleWriteDecision(root, payload) {
  var content = payload.content;
  if (typeof content !== "string") {
    content = JSON.stringify(content, null, 2);
  }
  JSON.parse(content); // Valida que sea JSON bien formado
  var res = _upsertFile(root, "decision.json", content, "application/json");
  return { ok: true, file: "decision.json", result: res };
}

function _handleAppendMemory(root, payload) {
  var incoming = payload.entries || [];
  if (!Array.isArray(incoming)) {
    return { ok: false, error: "'entries' debe ser una lista." };
  }
  var existingFile = _findFile(root, "memoria.jsonl");
  var lines = [];
  var byId = {};

  if (existingFile) {
    var raw = existingFile.getBlob().getDataAsString("UTF-8");
    var rawLines = raw.split(/\r?\n/);
    for (var i = 0; i < rawLines.length; i++) {
      var ln = rawLines[i].trim();
      if (!ln) continue;
      try {
        var parsed = JSON.parse(ln);
        if (parsed && parsed.id) {
          byId[parsed.id] = lines.length;
        }
        lines.push(parsed);
      } catch (err) {
        // Ignora líneas corruptas en lugar de bloquear el ciclo
      }
    }
  }

  var added = 0;
  var updated = 0;
  for (var j = 0; j < incoming.length; j++) {
    var entry = incoming[j];
    if (!entry || typeof entry !== "object") continue;
    if (entry.id && byId.hasOwnProperty(entry.id)) {
      lines[byId[entry.id]] = entry;
      updated++;
    } else {
      if (entry.id) {
        byId[entry.id] = lines.length;
      }
      lines.push(entry);
      added++;
    }
  }

  var serialized = lines.map(function (item) {
    return JSON.stringify(item);
  }).join("\n");
  if (serialized.length > 0) {
    serialized += "\n";
  }

  _upsertFile(root, "memoria.jsonl", serialized, "application/x-ndjson");
  return { ok: true, added: added, updated: updated, total: lines.length };
}

function _handleWriteReport(root, payload) {
  var name = _sanitizeReportName(payload.filename);
  var content = String(payload.content || "");
  var informesDir = _getOrCreateSubfolder(root, "informes");
  var res = _upsertFile(informesDir, name, content, "text/markdown");
  return { ok: true, file: "informes/" + name, result: res };
}

function _handleSyncBatch(root, payload) {
  var summary = { ok: true };
  if (payload.decision) {
    summary.decision = _handleWriteDecision(root, { content: payload.decision });
  }
  if (payload.memory_entries && payload.memory_entries.length > 0) {
    summary.memory = _handleAppendMemory(root, { entries: payload.memory_entries });
  }
  if (payload.reports && payload.reports.length > 0) {
    summary.reports = [];
    for (var i = 0; i < payload.reports.length; i++) {
      summary.reports.push(_handleWriteReport(root, payload.reports[i]));
    }
  }
  return summary;
}

/**
 * Health check básico sin exponer datos ni requerir clave en la URL.
 */
function doGet(e) {
  return _jsonResponse({
    ok: true,
    service: "agente-drive-endpoint",
    message: "Use POST con JSON y api_key para operar."
  });
}

/**
 * Endpoint principal autenticado.
 * Cuerpo JSON: { "api_key": "...", "action": "health|read|write_decision|append_memory|write_report|sync_batch", ... }
 */
function doPost(e) {
  var lock = LockService.getScriptLock();
  try {
    var cfg = _getConfig();
    if (!e || !e.postData || !e.postData.contents) {
      return _jsonResponse({ ok: false, error: "Cuerpo JSON requerido." });
    }
    var payload = JSON.parse(e.postData.contents);
    if (!_constantTimeEqual(String(payload.api_key || ""), cfg.apiKey)) {
      return _jsonResponse({ ok: false, error: "No autorizado." });
    }

    lock.waitLock(15000);
    var root = _getRootFolder(cfg.folderId);
    var action = payload.action;

    if (action === "health") {
      var informes = _getOrCreateSubfolder(root, "informes");
      return _jsonResponse({
        ok: true,
        folder: root.getName(),
        informes_folder: informes.getName()
      });
    }
    if (action === "read") {
      return _jsonResponse(_handleRead(root, payload));
    }
    if (action === "write_decision") {
      return _jsonResponse(_handleWriteDecision(root, payload));
    }
    if (action === "append_memory") {
      return _jsonResponse(_handleAppendMemory(root, payload));
    }
    if (action === "write_report") {
      return _jsonResponse(_handleWriteReport(root, payload));
    }
    if (action === "sync_batch") {
      return _jsonResponse(_handleSyncBatch(root, payload));
    }

    return _jsonResponse({ ok: false, error: "Acción desconocida: " + action });
  } catch (err) {
    return _jsonResponse({ ok: false, error: String(err && err.message ? err.message : err) });
  } finally {
    try {
      lock.releaseLock();
    } catch (_) {}
  }
}

/**
 * Función auxiliar ejecutable una vez desde el editor de Apps Script
 * para verificar permisos de Drive y asegurar que exista la subcarpeta informes/.
 */
function inicializarCarpeta() {
  var cfg = _getConfig();
  var root = _getRootFolder(cfg.folderId);
  var informes = _getOrCreateSubfolder(root, "informes");
  Logger.log("Carpeta verificada: " + root.getName() + " / " + informes.getName());
}
