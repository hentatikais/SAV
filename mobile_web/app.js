/* SAV Terrain PWA — Visites, Enlèvements BE-, Livraisons BL-SAV-, Finances RG-30, Scan QR & File Hors-Ligne */

const CONSTAT_REGLAGE = "Réglage effectué sur place";
const CONSTAT_PIECE_CMD = "Pièce de rechange à commander";
const CONSTAT_HORS_GARANTIE = "Dommage client / hors garantie";
const CONSTAT_RETOUR_ATELIER = "Retour atelier indispensable";

const CHIP_COLOR_CLASSES = {
  [CONSTAT_REGLAGE]: "chip-ok",
  [CONSTAT_PIECE_CMD]: "chip-blue",
  [CONSTAT_HORS_GARANTIE]: "chip-warn",
  [CONSTAT_RETOUR_ATELIER]: "chip-danger",
};

const EXCLUSIFS = {
  [CONSTAT_REGLAGE]: [CONSTAT_RETOUR_ATELIER, CONSTAT_PIECE_CMD],
  [CONSTAT_RETOUR_ATELIER]: [CONSTAT_REGLAGE],
  [CONSTAT_PIECE_CMD]: [CONSTAT_REGLAGE],
};

const state = {
  token: localStorage.getItem("sav_jwt") || "",
  userRole: localStorage.getItem("sav_role") || "",
  constatsRef: [],
  transportRef: { chauffeurs: [], camions: [], chauffeur_defaut: "" },
  allMissions: [],
  missionFilter: "TOUTES",
  selectedConstats: new Set(),
  currentDetail: null,
  rawTranscription: "",
  lastPdfUrl: "",
  lastPdfNumero: "",
  lastMissionPdfUrl: "",
  lastMissionPdfNumero: "",
  mediaRecorder: null,
  audioChunks: [],
  recording: false,
  qrStream: null,
  qrRafId: null,
  syncing: false,
};

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}

const $ = (id) => document.getElementById(id);

/* =========================================================================
   FILE HORS-LIGNE & CACHE LOCAL INDEXEDDB (RG-38)
   ========================================================================= */
function openOfflineDB() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open("sav_offline_db", 2);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains("queue")) {
        db.createObjectStore("queue", { keyPath: "id", autoIncrement: true });
      }
      if (!db.objectStoreNames.contains("cache")) {
        db.createObjectStore("cache", { keyPath: "key" });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function cachePut(key, value) {
  try {
    const db = await openOfflineDB();
    await new Promise((resolve, reject) => {
      const tx = db.transaction("cache", "readwrite");
      tx.objectStore("cache").put({ key, value, updatedAt: Date.now() });
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  } catch (_) {}
}

async function clearLocalCache() {
  try {
    const db = await openOfflineDB();
    await new Promise((resolve) => {
      const tx = db.transaction("cache", "readwrite");
      tx.objectStore("cache").clear();
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    });
  } catch (_) {}
}

async function cacheGet(key) {
  try {
    const db = await openOfflineDB();
    return await new Promise((resolve) => {
      const tx = db.transaction("cache", "readonly");
      const req = tx.objectStore("cache").get(key);
      req.onsuccess = () => resolve(req.result ? req.result.value : null);
      req.onerror = () => resolve(null);
    });
  } catch (_) {
    return null;
  }
}

async function getQueuedItems() {
  try {
    const db = await openOfflineDB();
    return await new Promise((resolve) => {
      const tx = db.transaction("queue", "readonly");
      const req = tx.objectStore("queue").getAll();
      req.onsuccess = () => resolve(req.result || []);
      req.onerror = () => resolve([]);
    });
  } catch (_) {
    return [];
  }
}

async function enqueueOffline(item) {
  const db = await openOfflineDB();
  await new Promise((resolve, reject) => {
    const tx = db.transaction("queue", "readwrite");
    tx.objectStore("queue").add(Object.assign({ createdAt: Date.now() }, item));
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
  await refreshOfflineBanner();
}

async function deleteQueuedItem(id) {
  const db = await openOfflineDB();
  return new Promise((resolve, reject) => {
    const tx = db.transaction("queue", "readwrite");
    tx.objectStore("queue").delete(id);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

async function refreshOfflineBanner() {
  const banner = $("offline-banner");
  const txt = $("offline-banner-text");
  const btn = $("btn-sync-now");
  if (!banner || !txt || !btn) return;
  const items = await getQueuedItems();
  const count = items.length;
  const online = navigator.onLine;
  if (online && count === 0) {
    banner.classList.add("hidden");
    return;
  }
  banner.classList.remove("hidden");
  banner.classList.toggle("online-pending", online && count > 0);
  if (!online) {
    txt.textContent = count > 0
      ? `🔴 Hors-ligne · ${count} action(s) en attente de synchro`
      : "🔴 Hors-ligne · Consultation cache local & mise en file auto";
    btn.classList.add("hidden");
  } else {
    txt.textContent = state.syncing
      ? `🔄 Synchronisation en cours (${count})...`
      : `🟡 ${count} action(s) en attente de synchro`;
    btn.classList.remove("hidden");
    btn.disabled = state.syncing;
  }
}

async function flushOfflineQueue() {
  if (!navigator.onLine || !state.token || state.syncing) return;
  const items = await getQueuedItems();
  if (!items.length) {
    await refreshOfflineBanner();
    return;
  }
  state.syncing = true;
  await refreshOfflineBanner();

  const updatedVersions = new Map();
  let syncedCount = 0;

  for (const item of items) {
    try {
      if (item.kind === "photo") {
        const fd = new FormData();
        fd.append("photo", item.fileBlob, item.fileName || "photo.jpg");
        fd.append("type_piece", item.typePiece || "PHOTO_DEFAUT");
        await apiFetch(item.path, { method: "POST", body: fd });
        await deleteQueuedItem(item.id);
        syncedCount += 1;
      } else {
        const bodyObj = Object.assign({}, item.body || {});
        if (item.id_reclamation && updatedVersions.has(item.id_reclamation) && "row_version" in bodyObj) {
          bodyObj.row_version = updatedVersions.get(item.id_reclamation);
        }
        const res = await apiFetch(item.path, {
          method: item.method || "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(bodyObj),
        });
        if (item.id_reclamation && res && typeof res.row_version === "number") {
          updatedVersions.set(item.id_reclamation, res.row_version);
        }
        await deleteQueuedItem(item.id);
        syncedCount += 1;
      }
    } catch (err) {
      if (err && err.isNetworkError) {
        break;
      }
      // Erreur métier (ex: 400/409) : ne pas bloquer la suite de la file
      continue;
    }
  }

  state.syncing = false;
  await refreshOfflineBanner();
  if (syncedCount > 0 && !$("screen-list").classList.contains("hidden")) {
    loadVisites().catch(() => {});
  }
}

window.addEventListener("online", () => {
  refreshOfflineBanner().then(() => flushOfflineQueue()).catch(() => {});
});
window.addEventListener("offline", () => {
  refreshOfflineBanner().catch(() => {});
});
$("btn-sync-now").addEventListener("click", () => {
  flushOfflineQueue().catch(() => {});
});

/* =========================================================================
   UTILITAIRES UI & API
   ========================================================================= */
function toLocalDateTimeInputValue(d) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function defaultSlot(daysAhead, hourStart, durationHours) {
  const d1 = new Date();
  d1.setDate(d1.getDate() + daysAhead);
  d1.setHours(hourStart, 0, 0, 0);
  const d2 = new Date(d1.getTime() + durationHours * 3600 * 1000);
  return [toLocalDateTimeInputValue(d1), toLocalDateTimeInputValue(d2)];
}

function setStatus(elId, msg, kind = "") {
  const el = $(elId);
  if (!el) return;
  el.textContent = msg;
  el.classList.remove("hidden", "err", "ok", "warn");
  if (kind) el.classList.add(kind);
}

function showScreen(name) {
  if (name !== "screen-qr") stopQrCamera();
  ["screen-login", "screen-list", "screen-qr", "screen-constat", "screen-sortie", "screen-mission"].forEach((id) => {
    $(id).classList.toggle("hidden", id !== name);
  });
}

async function apiFetch(path, options = {}) {
  const headers = Object.assign({}, options.headers || {});
  if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
  let resp;
  try {
    resp = await fetch(path, Object.assign({}, options, { headers }));
  } catch (netErr) {
    const err = new Error("Réseau indisponible.");
    err.isNetworkError = true;
    throw err;
  }
  if (resp.status === 401) {
    state.token = "";
    localStorage.removeItem("sav_jwt");
    showScreen("screen-login");
    throw new Error("Session expirée, veuillez vous reconnecter.");
  }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Erreur HTTP ${resp.status}`);
  return data;
}

async function postJsonOrQueue(path, bodyObj, meta = {}) {
  if (!navigator.onLine) {
    await enqueueOffline({ kind: "json", path, method: "POST", body: bodyObj, id_reclamation: meta.id_reclamation, label: meta.label || path });
    return { queued: true };
  }
  try {
    const data = await apiFetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(bodyObj),
    });
    return { queued: false, data };
  } catch (err) {
    if (err && err.isNetworkError) {
      await enqueueOffline({ kind: "json", path, method: "POST", body: bodyObj, id_reclamation: meta.id_reclamation, label: meta.label || path });
      return { queued: true };
    }
    throw err;
  }
}

async function downloadAuthPdf(pdfUrl, numeroDoc) {
  if (!pdfUrl) return;
  const resp = await fetch(pdfUrl, {
    headers: state.token ? { Authorization: `Bearer ${state.token}` } : {},
  });
  if (!resp.ok) throw new Error(`Erreur HTTP ${resp.status}`);
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${numeroDoc || "DOCUMENT-SAV"}.pdf`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

function populateTransportSelects(transport) {
  state.transportRef = transport || { chauffeurs: [], camions: [], chauffeur_defaut: "" };
  const chOpts = '<option value="">Chauffeur (par défaut : technicien domicile)</option>' +
    (state.transportRef.chauffeurs || []).map((c) => `<option value="${c}">${c}</option>`).join("");
  const camOpts = '<option value="">Camion (optionnel)</option>' +
    (state.transportRef.camions || []).map((c) => `<option value="${c}">${c}</option>`).join("");

  ["sel-chauffeur", "sel-mission-chauffeur"].forEach((id) => {
    const el = $(id);
    if (!el) return;
    el.innerHTML = chOpts;
    if (state.transportRef.chauffeur_defaut) el.value = state.transportRef.chauffeur_defaut;
  });
  ["sel-camion", "sel-mission-camion"].forEach((id) => {
    const el = $(id);
    if (el) el.innerHTML = camOpts;
  });
}

function renderFinanceBox(boxId, finances) {
  const box = $(boxId);
  if (!box) return;
  if (!finances) {
    box.classList.add("hidden");
    return;
  }
  box.classList.remove("hidden", "ok", "blocked");
  if (!finances.est_payant) {
    box.classList.add("ok");
    box.innerHTML = "✅ Dossier 100 % sous garantie (gratuit) — remise autorisée.";
    return;
  }
  const dev = finances.devis_actif;
  const devTxt = dev
    ? `Devis ${dev.numero_document} (${dev.statut_document}) : TTC ${dev.montant_ttc_affiche} · Encaissé ${dev.total_regle_affiche} · Reste ${dev.reste_a_payer_affiche}`
    : "Aucun devis valorisé émis";
  if (finances.peut_remettre) {
    box.classList.add("ok");
    box.innerHTML = `✅ Soldé (RG-30 OK)<br/><span style="font-weight:500; font-size:13px;">${devTxt}</span>`;
  } else {
    box.classList.add("blocked");
    box.innerHTML = `⛔ RG-30 : ${finances.message_rg30}<br/><span style="font-weight:500; font-size:13px;">${devTxt}</span>`;
  }
}

/* =========================================================================
   LOGIN & LOGOUT
   ========================================================================= */
$("form-login").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("login-err").classList.add("hidden");
  try {
    const data = await apiFetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ login: $("login-user").value.trim(), password: $("login-pass").value }),
    });
    state.token = data.access_token;
    state.userRole = (data.user && data.user.role) || "";
    localStorage.setItem("sav_jwt", state.token);
    localStorage.setItem("sav_role", state.userRole);
    $("login-pass").value = "";
    await loadVisites();
  } catch (err) {
    setStatus("login-err", err.message, "err");
  }
});

$("btn-logout").addEventListener("click", () => {
  state.token = "";
  state.userRole = "";
  state.allMissions = [];
  localStorage.removeItem("sav_jwt");
  localStorage.removeItem("sav_role");
  clearLocalCache().catch(() => {});
  showScreen("screen-login");
});

/* =========================================================================
   ÉCRAN 1 : MES MISSIONS DU JOUR (VISITES / ENLÈVEMENTS / LIVRAISONS)
   ========================================================================= */
$("mission-filters").querySelectorAll("button[data-filter]").forEach((btn) => {
  btn.addEventListener("click", async () => {
    state.missionFilter = btn.dataset.filter || "TOUTES";
    $("mission-filters").querySelectorAll("button").forEach((b) => b.classList.toggle("active", b === btn));
    if (state.missionFilter === "HISTORIQUE") {
      await loadHistorique();
    } else {
      renderMissionsList();
    }
  });
});

async function loadHistorique() {
  const container = $("visites-container");
  container.innerHTML = '<div class="card">Chargement des anciennes opérations...</div>';
  try {
    const data = await apiFetch("/api/visites/historique");
    state.historiqueOps = data.operations || [];
    await cachePut("historique-ops", state.historiqueOps);
  } catch (err) {
    if (!err.isNetworkError) {
      container.innerHTML = `<div class="status-msg err">${err.message}</div>`;
      return;
    }
    state.historiqueOps = (await cacheGet("historique-ops")) || [];
  }
  renderHistoriqueList();
}

function renderHistoriqueList() {
  const container = $("visites-container");
  container.innerHTML = "";
  const ops = state.historiqueOps || [];
  if (!ops.length) {
    container.innerHTML = '<div class="card">Aucune ancienne opération enregistrée pour le moment.</div>';
    return;
  }
  ops.forEach((op) => {
    const card = document.createElement("div");
    card.className = "card";
    const st = op.statut_global || "";
    const stCls = st === "CLOTURE_LIVRE" ? "ok" : (st === "ANNULE" ? "danger" : "blue");
    const dtTxt = (op.date_cloture || op.date_creation || "").replace("T", " ").slice(0, 16);
    const tel = op.telephone || "";
    const docs = op.documents || [];
    const docsHtml = docs.length
      ? `<div class="doc-links">${docs
          .map(
            (d) =>
              `<button type="button" class="btn secondary btn-hist-pdf" data-doc-id="${d.id_document}" data-doc-num="${d.numero_document}">📄 ${d.numero_document}</button>`
          )
          .join("")}</div>`
      : "";

    card.innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:center; gap:6px; flex-wrap:wrap;">
        <strong>${op.numero_dossier}</strong>
        <span class="badge ${stCls}">${st}</span>
      </div>
      <div style="margin:6px 0 2px 0; font-size:17px;">${op.nom_raison_sociale || ""}</div>
      <div style="color:var(--muted); font-size:13px; margin-bottom:6px;">${op.adresse_intervention || ""} ${dtTxt ? "· " + dtTxt : ""}</div>
      ${docsHtml}
      <div class="row" style="margin-top:8px;">
        ${tel ? `<a class="btn secondary" href="tel:${tel}">📞 Appeler</a>` : ""}
        <button type="button" class="btn secondary btn-hist-open">👁 Voir le détail</button>
      </div>
    `;
    card.querySelector(".btn-hist-open").addEventListener("click", () => openDossierMission(op.id_reclamation));
    card.querySelectorAll(".btn-hist-pdf").forEach((b) => {
      b.addEventListener("click", () =>
        downloadAuthPdf(`/api/documents/${b.dataset.docId}/pdf`, b.dataset.docNum || "document")
      );
    });
    container.appendChild(card);
  });
}

function renderMissionsList() {
  const container = $("visites-container");
  container.innerHTML = "";
  const filtered = (state.allMissions || []).filter(
    (v) => state.missionFilter === "TOUTES" || (v.type_mission || "VISITE") === state.missionFilter
  );
  if (!filtered.length) {
    container.innerHTML = '<div class="card">Aucune mission dans cette catégorie pour le moment.</div>';
    return;
  }
  const missionMeta = {
    VISITE: { badge: "🏠 VISITE", cls: "blue", btn: "Ouvrir la visite", btnCls: "ok" },
    ENLEVEMENT: { badge: "🚚 ENLÈVEMENT BE-", cls: "warn", btn: "Confirmer enlèvement", btnCls: "warn" },
    LIVRAISON: { badge: "📦 LIVRAISON BL-", cls: "ok", btn: "Livrer & Faire signer", btnCls: "ok" },
  };
  filtered.forEach((v) => {
    const tMission = v.type_mission || "VISITE";
    const meta = missionMeta[tMission] || missionMeta.VISITE;
    const card = document.createElement("div");
    card.className = "card";
    const tel = v.telephone || "";
    const waTel = tel.replace(/\D/g, "");
    const waUrl = waTel
      ? `https://wa.me/${waTel.length === 8 ? "216" + waTel : waTel}?text=${encodeURIComponent("Bonjour, service SAV Meubles Cinq Etoiles — dossier " + v.numero_dossier)}`
      : "#";
    const rg30Badge = v.est_payant
      ? (v.peut_remettre
          ? '<span class="badge ok">Soldé</span>'
          : `<span class="badge danger">⛔ Reste ${v.reste_a_payer_affiche || v.reste_a_payer || "à payer"}</span>`)
      : '<span class="badge ok">Garantie</span>';

    card.innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:center; gap:6px; flex-wrap:wrap;">
        <strong>${v.numero_dossier}</strong>
        <div style="display:flex; gap:6px; flex-wrap:wrap;">
          <span class="badge ${meta.cls}">${meta.badge}</span>
          ${rg30Badge}
        </div>
      </div>
      <div style="margin:6px 0 2px 0; font-size:17px;">${v.nom_raison_sociale}</div>
      <div style="color:var(--muted); font-size:13px; margin-bottom:6px;">${v.adresse_intervention || ""} · ${v.statut_global}</div>
      <div class="row">
        <a class="btn secondary" href="tel:${tel}">📞 Appeler</a>
        <a class="btn secondary" target="_blank" rel="noopener noreferrer" href="${waUrl}">💬 WhatsApp</a>
        <a class="btn secondary" target="_blank" rel="noopener noreferrer" href="https://maps.google.com/?q=${encodeURIComponent(v.adresse_intervention || v.nom_raison_sociale)}">🗺 GPS</a>
      </div>
      <div class="row">
        <button class="btn ${meta.btnCls} btn-open">${meta.btn}</button>
        <button class="btn danger btn-absent">Client absent</button>
      </div>
    `;
    card.querySelector(".btn-open").addEventListener("click", () => openDossierMission(v.id_reclamation));
    card.querySelector(".btn-absent").addEventListener("click", async () => {
      try {
        const res = await postJsonOrQueue(
          `/api/visites/${v.id_reclamation}/statut-rdv`,
          { statut_rdv: "CLIENT_ABSENT", type_rdv: tMission === "ENLEVEMENT" ? "ENLEVEMENT" : (tMission === "LIVRAISON" ? "LIVRAISON" : "VISITE") },
          { id_reclamation: v.id_reclamation, label: `Absent ${v.numero_dossier}` }
        );
        if (!res.queued) await loadVisites();
      } catch (err) {
        alert(err.message);
      }
    });
    container.appendChild(card);
  });
}

async function loadVisites() {
  showScreen("screen-list");
  await refreshOfflineBanner();
  try {
    const [listData, constats, transport] = await Promise.all([
      apiFetch("/api/visites/mes-visites"),
      apiFetch("/api/visites/constats-rapides"),
      apiFetch("/api/visites/transport").catch(() => ({ chauffeurs: [], camions: [] })),
    ]);
    state.allMissions = listData.visites || [];
    state.constatsRef = constats || [];
    if (listData.warning) {
      setStatus("list-warning", `⚠ ${listData.warning}`, "warn");
    } else if ($("list-warning")) {
      $("list-warning").classList.add("hidden");
    }
    populateTransportSelects(transport);
    await Promise.all([
      cachePut("mes-visites", state.allMissions),
      cachePut("constats-rapides", state.constatsRef),
      cachePut("transport", transport),
    ]);
  } catch (err) {
    if (!err.isNetworkError) throw err;
    state.allMissions = (await cacheGet("mes-visites")) || [];
    state.constatsRef = (await cacheGet("constats-rapides")) || [];
    populateTransportSelects((await cacheGet("transport")) || { chauffeurs: [], camions: [] });
  }
  if (state.missionFilter === "HISTORIQUE") {
    await loadHistorique();
  } else {
    renderMissionsList();
  }
  flushOfflineQueue().catch(() => {});
}

$("btn-refresh").addEventListener("click", loadVisites);

/* =========================================================================
   ROUTAGE OUVERTURE DOSSIER (VISITE vs ENLÈVEMENT vs LIVRAISON)
   ========================================================================= */
async function fetchDossierDetail(idRec) {
  try {
    const detail = await apiFetch(`/api/visites/${idRec}`);
    await cachePut(`detail:${idRec}`, detail);
    return detail;
  } catch (err) {
    if (err.isNetworkError) {
      const cached = await cacheGet(`detail:${idRec}`);
      if (cached) return cached;
    }
    throw err;
  }
}

async function openDossierMission(idRec) {
  try {
    const detail = await fetchDossierDetail(idRec);
    openDossierDetailObj(detail);
  } catch (err) {
    alert(err.message);
  }
}

function openDossierDetailObj(detail) {
  state.currentDetail = detail;
  const tMission = detail.type_mission || "VISITE";
  if (tMission === "ENLEVEMENT" || tMission === "LIVRAISON") {
    openChauffeurMissionScreen(detail);
  } else {
    openVisiteScreen(detail);
  }
}

/* =========================================================================
   ÉCRAN 2 : CONSTAT VISITE, AUDIO LOCAL & PHOTOS
   ========================================================================= */
function updateChipVisual(btn, libelle, active) {
  btn.classList.toggle("active", active);
  const colorCls = CHIP_COLOR_CLASSES[libelle];
  if (colorCls) btn.classList.toggle(colorCls, active);
  btn.textContent = active ? `✓ ${libelle}` : libelle;
}

function openVisiteScreen(detail) {
  state.currentDetail = detail;
  state.selectedConstats = new Set(detail.constats_rapides || []);
  state.rawTranscription = "";
  state.lastPdfUrl = "";
  state.lastPdfNumero = "";
  clearSignature();
  $("txt-cr").value = detail.compte_rendu || "";
  $("stt-status").classList.add("hidden");
  $("photo-status").classList.add("hidden");
  $("constat-err").classList.add("hidden");
  $("sortie-status").classList.add("hidden");
  $("link-br-pdf").classList.add("hidden");

  $("dt-passage-reel").value = detail.date_passage_reelle
    ? detail.date_passage_reelle.slice(0, 16)
    : toLocalDateTimeInputValue(new Date());

  const [nvDeb, nvFin] = defaultSlot(2, 9, 2);
  $("dt-next-visite-debut").value = nvDeb;
  $("dt-next-visite-fin").value = nvFin;
  const [enDeb, enFin] = defaultSlot(1, 9, 2);
  $("dt-enlev-debut").value = enDeb;
  $("dt-enlev-fin").value = enFin;

  const lignesHtml = (detail.lignes || [])
    .map((l) => `<li>${l.designation}${l.est_partie_libre ? ` [${l.libelle_partie}]` : ""} — <b>${l.type_garantie_retenu}</b></li>`)
    .join("");
  const rdvInfo = detail.date_rdv_prevue
    ? `<div style="margin-top:4px; font-size:13px; color:#93C5FD;">RDV prévu : ${detail.date_rdv_prevue.replace("T", " à ")}</div>`
    : "";
  const passageInfo = detail.date_passage_reelle
    ? `<div style="margin-top:2px; font-size:13px; color:#86EFAC;">Passage réel enregistré : ${detail.date_passage_reelle.replace("T", " à ")}</div>`
    : "";

  const headerEl = $("detail-header");
  headerEl.innerHTML = `
    <div style="display:flex; justify-content:space-between; align-items:center;">
      <strong>${detail.numero_dossier}</strong>
      <span class="badge ${detail.contient_lignes_payantes ? "warn" : "ok"}">${detail.contient_lignes_payantes ? "PAYANT" : "SOUS GARANTIE"}</span>
    </div>
    <div style="margin-top:4px;">${detail.client.nom_raison_sociale}</div>
    <span style="color:var(--muted); font-size:14px;">${detail.adresse_intervention || ""}</span>
    ${rdvInfo}
    ${passageInfo}
    <ul style="padding-left:18px; margin:8px 0 0 0;">${lignesHtml}</ul>
    <div id="existing-docs-bar" class="doc-links"></div>
  `;

  renderFinanceBox("detail-finance-box", detail.finances);
  renderPhotosGallery(detail.pieces_jointes || []).catch(() => {});

  const docsBar = headerEl.querySelector("#existing-docs-bar");
  (detail.documents || [])
    .filter((d) => d.pdf_url && d.statut_document !== "ANNULE")
    .forEach((d) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "btn secondary";
      b.textContent = `🖨️ ${d.numero_document}`;
      b.addEventListener("click", () => {
        downloadAuthPdf(d.pdf_url, d.numero_document).catch((err) => setStatus("constat-err", err.message, "err"));
      });
      docsBar.appendChild(b);
    });

  const chipsEl = $("constats-chips");
  chipsEl.innerHTML = "";
  const chipButtons = new Map();
  state.constatsRef.forEach((c) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "chip";
    chipButtons.set(c.libelle, b);
    updateChipVisual(b, c.libelle, state.selectedConstats.has(c.libelle));
    b.addEventListener("click", () => {
      if (state.selectedConstats.has(c.libelle)) {
        state.selectedConstats.delete(c.libelle);
        updateChipVisual(b, c.libelle, false);
      } else {
        const opps = EXCLUSIFS[c.libelle] || [];
        opps.forEach((opp) => {
          if (state.selectedConstats.has(opp)) {
            state.selectedConstats.delete(opp);
            const oppBtn = chipButtons.get(opp);
            if (oppBtn) updateChipVisual(oppBtn, opp, false);
          }
        });
        state.selectedConstats.add(c.libelle);
        updateChipVisual(b, c.libelle, true);
      }
      $("constat-err").classList.add("hidden");
    });
    chipsEl.appendChild(b);
  });
  showScreen("screen-constat");
}

$("btn-back-list").addEventListener("click", loadVisites);

$("btn-goto-sortie").addEventListener("click", () => {
  const sel = state.selectedConstats;
  const isReglage = sel.has(CONSTAT_REGLAGE);
  const isPiece = sel.has(CONSTAT_PIECE_CMD);
  const isHG = sel.has(CONSTAT_HORS_GARANTIE);
  const isRetour = sel.has(CONSTAT_RETOUR_ATELIER);

  if (!isReglage && !isPiece && !isHG && !isRetour) {
    setStatus(
      "constat-err",
      "Obligatoire : sélectionnez au moins une issue (Réglage sur place, Pièce à commander, Dommage client / hors garantie ou Retour atelier).",
      "err"
    );
    return;
  }
  $("constat-err").classList.add("hidden");

  const estPayant = isHG || Boolean(state.currentDetail && state.currentDetail.contient_lignes_payantes);
  const showRepare = isReglage && !estPayant;
  const showVisite = isPiece && !isRetour;
  const showDevis = isHG || (isReglage && estPayant) || (estPayant && !isRetour && !isPiece);
  const showRetour = isRetour;

  $("card-issue-repare").classList.toggle("hidden", !showRepare);
  $("card-issue-visite").classList.toggle("hidden", !showVisite);
  $("card-issue-devis").classList.toggle("hidden", !showDevis);
  $("card-issue-retour").classList.toggle("hidden", !showRetour);

  const dtVal = $("dt-passage-reel").value || toLocalDateTimeInputValue(new Date());
  $("sortie-summary").innerHTML = `
    <strong>${state.currentDetail.numero_dossier}</strong> — ${state.currentDetail.client.nom_raison_sociale}<br/>
    <span style="color:#86EFAC;">Passage réel : ${dtVal.replace("T", " à ")}</span><br/>
    <span style="color:var(--muted);">Constats : ${Array.from(sel).join(" · ")}</span>
  `;
  $("sortie-status").classList.add("hidden");
  $("link-br-pdf").classList.add("hidden");
  showScreen("screen-sortie");
});

$("btn-back-constat").addEventListener("click", () => showScreen("screen-constat"));

/* Dictée vocale -> MediaRecorder -> /audio-cr (faster-whisper local) */
$("btn-record").addEventListener("click", async () => {
  if (!state.recording) {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      setStatus("stt-status", "Micro indisponible : ouvrez l'application en HTTPS (Tailscale) et autorisez le microphone.", "err");
      return;
    }
    if (typeof MediaRecorder === "undefined") {
      setStatus("stt-status", "Enregistrement audio non supporté par ce navigateur.", "err");
      return;
    }
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      setStatus("stt-status", `Accès microphone refusé : ${err.message || err}`, "err");
      return;
    }

    const candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];
    const chosenMime = candidates.find((m) => {
      try {
        return MediaRecorder.isTypeSupported(m);
      } catch (_) {
        return false;
      }
    }) || "";

    try {
      state.mediaRecorder = chosenMime ? new MediaRecorder(stream, { mimeType: chosenMime }) : new MediaRecorder(stream);
    } catch (err) {
      stream.getTracks().forEach((t) => t.stop());
      setStatus("stt-status", `Initialisation enregistreur impossible : ${err.message || err}`, "err");
      return;
    }

    state.audioChunks = [];
    state.mediaRecorder.ondataavailable = (e) => {
      if (e.data && e.data.size > 0) state.audioChunks.push(e.data);
    };
    state.mediaRecorder.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      const actualMime = (state.mediaRecorder && state.mediaRecorder.mimeType) || chosenMime || "audio/webm";
      const ext = actualMime.includes("mp4") ? "mp4" : (actualMime.includes("ogg") ? "ogg" : "webm");
      const blob = new Blob(state.audioChunks, { type: actualMime });
      if (!blob.size) {
        setStatus("stt-status", "Enregistrement trop court (audio vide). Maintenez au moins 1 seconde.", "warn");
        return;
      }
      const fd = new FormData();
      fd.append("audio", blob, `memo.${ext}`);
      const sttLangEl = $("sel-stt-lang");
      if (sttLangEl && sttLangEl.value) {
        fd.append("langue", sttLangEl.value);
      }
      $("btn-record").disabled = true;
      setStatus("stt-status", "Transcription locale (faster-whisper) en cours...");
      try {
        const res = await apiFetch(`/api/visites/${state.currentDetail.id_reclamation}/audio-cr`, {
          method: "POST",
          body: fd,
        });
        state.rawTranscription = res.transcription_brute || "";
        const added = (res.compte_rendu_propose || state.rawTranscription || "").trim();
        if (added) {
          const prev = ($("txt-cr").value || "").trim();
          $("txt-cr").value = prev ? `${prev}\n${added}` : added;
          setStatus("stt-status", `Transcrit (${res.langue_detectee}, ${res.duration_sec}s) — audio archivé.`, "ok");
        } else {
          setStatus("stt-status", `Audio archivé (${res.duration_sec}s), aucune parole détectée.`, "warn");
        }
      } catch (err) {
        setStatus("stt-status", `Erreur transcription : ${err.message}`, "err");
      } finally {
        $("btn-record").disabled = false;
      }
    };
    state.mediaRecorder.start(250);
    state.recording = true;
    const _t = (k, fb) => (window.SAV_I18N && window.SAV_I18N.t ? window.SAV_I18N.t(k) : fb);
    setStatus("stt-status", _t("rec_start", "🎙 Enregistrement en cours... parlez puis cliquez sur Arrêter."), "warn");
    $("btn-record").textContent = _t("rec_stop_btn", "⏹ Arrêter & transcrire");
    $("btn-record").classList.replace("warn", "danger");
  } else {
    try {
      state.mediaRecorder.stop();
    } catch (_) {}
    state.recording = false;
    const _t = (k, fb) => (window.SAV_I18N && window.SAV_I18N.t ? window.SAV_I18N.t(k) : fb);
    $("btn-record").textContent = _t("rec_start_btn", "🎙 Maintenir / Cliquer pour dicter");
    $("btn-record").classList.replace("danger", "warn");
  }
});

async function compressPhotoClientSide(file, maxDim = 1600, quality = 0.82) {
  // Compression côté téléphone avant envoi (8 Mo -> ~200 Ko = upload 30x plus rapide en 4G)
  if (!file || !file.type || !file.type.startsWith("image/") || file.size < 250 * 1024) {
    return file;
  }
  try {
    const bmp = await createImageBitmap(file);
    let w = bmp.width;
    let h = bmp.height;
    if (w > maxDim || h > maxDim) {
      const ratio = Math.min(maxDim / w, maxDim / h);
      w = Math.max(1, Math.round(w * ratio));
      h = Math.max(1, Math.round(h * ratio));
    }
    const canvas = document.createElement("canvas");
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(bmp, 0, 0, w, h);
    if (typeof bmp.close === "function") bmp.close();
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
    if (blob && blob.size > 0 && blob.size < file.size) {
      const base = (file.name || "photo").replace(/\.[^.]+$/, "");
      return new File([blob], `${base}.jpg`, { type: "image/jpeg" });
    }
  } catch (_) {}
  return file;
}

async function renderPhotosGallery(pieces) {
  const gal = $("photos-gallery");
  if (!gal) return;
  gal.innerHTML = "";
  const imgs = (pieces || []).filter((p) => p && (p.url || p.localObjUrl));
  const resolved = await Promise.all(
    imgs.map(async (p) => {
      try {
        let objUrl = p.localObjUrl || "";
        if (!objUrl && p.url) {
          const resp = await fetch(p.url, {
            headers: state.token ? { Authorization: `Bearer ${state.token}` } : {},
          });
          if (!resp.ok) return null;
          const blob = await resp.blob();
          objUrl = URL.createObjectURL(blob);
        }
        return objUrl ? { p, objUrl } : null;
      } catch (_) {
        return null;
      }
    })
  );
  for (const item of resolved) {
    if (!item) continue;
    const { p, objUrl } = item;
    const img = document.createElement("img");
    img.className = "photo-thumb";
    img.loading = "lazy";
    img.src = objUrl;
    img.alt = p.nom_original || p.type || "Photo SAV";
    img.title = `[${p.type}] ${p.nom_original || ""}`;
    img.addEventListener("click", () => window.open(objUrl, "_blank", "noopener"));
    gal.appendChild(img);
  }
}

async function uploadPhoto(inputEl, typePiece) {
  const rawFile = inputEl.files && inputEl.files[0];
  if (!rawFile || !state.currentDetail) return;
  const _t = (k, fb) => (window.SAV_I18N && window.SAV_I18N.t ? window.SAV_I18N.t(k) : fb);
  const path = `/api/visites/${state.currentDetail.id_reclamation}/photos`;
  setStatus("photo-status", _t("photo_compress", "Compression et envoi de la photo..."));
  const file = await compressPhotoClientSide(rawFile);
  const queuePhoto = async () => {
    await enqueueOffline({
      kind: "photo",
      path,
      id_reclamation: state.currentDetail.id_reclamation,
      fileBlob: file,
      fileName: file.name,
      typePiece,
      label: `Photo ${typePiece}`,
    });
    const localObjUrl = URL.createObjectURL(file);
    state.currentDetail.pieces_jointes = state.currentDetail.pieces_jointes || [];
    state.currentDetail.pieces_jointes.push({ type: typePiece, nom_original: `${file.name} (en attente)`, localObjUrl });
    await renderPhotosGallery(state.currentDetail.pieces_jointes);
    setStatus("photo-status", `Hors-ligne : photo (${typePiece}) enregistrée en file d'attente.`, "warn");
  };

  if (!navigator.onLine) {
    await queuePhoto();
    return;
  }
  const fd = new FormData();
  fd.append("photo", file, file.name);
  fd.append("type_piece", typePiece);
  try {
    const res = await apiFetch(path, { method: "POST", body: fd });
    setStatus("photo-status", `Photo (${typePiece}) enregistrée.`, "ok");
    if (res.url) {
      state.currentDetail.pieces_jointes = state.currentDetail.pieces_jointes || [];
      state.currentDetail.pieces_jointes.push({
        id_piece_jointe: res.id_piece_jointe,
        type: typePiece,
        nom_original: res.nom_fichier || file.name,
        url: res.url,
      });
      await renderPhotosGallery(state.currentDetail.pieces_jointes);
    }
  } catch (err) {
    if (err && err.isNetworkError) {
      await queuePhoto();
    } else {
      setStatus("photo-status", `Erreur photo : ${err.message}`, "err");
    }
  }
}

$("input-photo-defaut").addEventListener("change", (e) => uploadPhoto(e.target, "PHOTO_DEFAUT"));
$("input-photo-apres").addEventListener("change", (e) => uploadPhoto(e.target, "PHOTO_APRES"));

/* =========================================================================
   SIGNATURES TACTILES (VISITE & CHAUFFEUR)
   ========================================================================= */
function setupSignaturePad(canvasId) {
  const canvas = $(canvasId);
  const ctx = canvas.getContext("2d");
  ctx.lineWidth = 3;
  ctx.lineCap = "round";
  ctx.strokeStyle = "#0F172A";
  let drawing = false;
  let signed = false;

  const getPos = (e) => {
    const rect = canvas.getBoundingClientRect();
    const pt = e.touches ? e.touches[0] : e;
    return {
      x: ((pt.clientX - rect.left) * canvas.width) / rect.width,
      y: ((pt.clientY - rect.top) * canvas.height) / rect.height,
    };
  };
  canvas.addEventListener("pointerdown", (e) => { drawing = true; signed = true; const p = getPos(e); ctx.beginPath(); ctx.moveTo(p.x, p.y); });
  canvas.addEventListener("pointermove", (e) => { if (!drawing) return; const p = getPos(e); ctx.lineTo(p.x, p.y); ctx.stroke(); });
  window.addEventListener("pointerup", () => { drawing = false; });

  return {
    clear: () => { ctx.clearRect(0, 0, canvas.width, canvas.height); signed = false; },
    toDataUrlOrNull: () => (signed ? canvas.toDataURL("image/png") : null),
  };
}

const visiteSig = setupSignaturePad("sig-canvas");
const missionSig = setupSignaturePad("sig-mission-canvas");
function clearSignature() { visiteSig.clear(); }
$("btn-clear-sig").addEventListener("click", () => visiteSig.clear());
$("btn-clear-mission-sig").addEventListener("click", () => missionSig.clear());

/* =========================================================================
   ÉCRAN 3 : SOUMISSION VISITE (AVEC FILE HORS-LIGNE)
   ========================================================================= */
async function submitCR(statutCible, extraBody = {}) {
  setStatus("sortie-status", "Enregistrement en cours...");
  $("link-br-pdf").classList.add("hidden");
  const payload = Object.assign(
    {
      row_version: state.currentDetail.row_version,
      constats_rapides: Array.from(state.selectedConstats),
      compte_rendu: $("txt-cr").value,
      compte_rendu_transcription_brute: state.rawTranscription,
      date_passage_reelle: $("dt-passage-reel").value || null,
      signature_base64: visiteSig.toDataUrlOrNull(),
      statut_cible: statutCible,
    },
    extraBody
  );
  try {
    const outcome = await postJsonOrQueue(
      `/api/visites/${state.currentDetail.id_reclamation}/compte-rendu`,
      payload,
      { id_reclamation: state.currentDetail.id_reclamation, label: `CR ${state.currentDetail.numero_dossier}` }
    );
    if (outcome.queued) {
      setStatus("sortie-status", "🟡 Hors-ligne : compte-rendu mis en file d'attente (synchro auto au retour du réseau).", "warn");
      return;
    }
    const res = outcome.data;
    state.currentDetail.row_version = res.row_version;
    if (res.pdf_url) {
      state.lastPdfUrl = res.pdf_url;
      state.lastPdfNumero = res.numero_document || "BL-SAV";
      setStatus("sortie-status", `Dossier clôturé — Bon de Livraison ${res.numero_document} généré.`, "ok");
      $("link-br-pdf").textContent = `📥 Télécharger / Partager PDF ${res.numero_document}`;
      $("link-br-pdf").classList.remove("hidden");
    } else if (res.message) {
      setStatus("sortie-status", res.message, "ok");
    } else {
      setStatus("sortie-status", `Dossier mis à jour : ${res.statut_global}`, "ok");
    }
  } catch (err) {
    setStatus("sortie-status", `Refusé : ${err.message}`, "err");
  }
}

async function submitRetour(typeDoc) {
  setStatus("sortie-status", "Émission du document en cours...");
  $("link-br-pdf").classList.add("hidden");
  const isBE = typeDoc === "BON_ENLEVEMENT";
  const body = {
    row_version: state.currentDetail.row_version,
    constats_rapides: Array.from(state.selectedConstats),
    compte_rendu: $("txt-cr").value,
    date_passage_reelle: $("dt-passage-reel").value || null,
    chauffeur: $("sel-chauffeur") ? $("sel-chauffeur").value : "",
    camion: $("sel-camion") ? $("sel-camion").value : "",
    emporte_immediatement: !isBE,
    type_document: typeDoc,
    signature_base64: visiteSig.toDataUrlOrNull(),
  };
  if (isBE) {
    body.date_enlevement_debut = $("dt-enlev-debut").value || null;
    body.date_enlevement_fin = $("dt-enlev-fin").value || null;
  }
  try {
    const outcome = await postJsonOrQueue(
      `/api/visites/${state.currentDetail.id_reclamation}/bon-retour`,
      body,
      { id_reclamation: state.currentDetail.id_reclamation, label: `${typeDoc} ${state.currentDetail.numero_dossier}` }
    );
    if (outcome.queued) {
      setStatus("sortie-status", `🟡 Hors-ligne : émission ${typeDoc} mise en file d'attente.`, "warn");
      return;
    }
    const res = outcome.data;
    state.currentDetail.row_version = res.row_version;
    state.lastPdfUrl = res.pdf_url;
    state.lastPdfNumero = res.numero_document;
    const label = isBE
      ? `Bon d'Enlèvement ${res.numero_document} créé (enlèvement prévu : ${(res.date_enlevement_prevue || "").replace("T", " à ")}).`
      : `Bon de Retour ${res.numero_document} créé.`;
    setStatus("sortie-status", label, "ok");
    $("link-br-pdf").textContent = `📥 Télécharger / Partager PDF ${res.numero_document}`;
    $("link-br-pdf").classList.remove("hidden");
  } catch (err) {
    setStatus("sortie-status", `Erreur : ${err.message}`, "err");
  }
}

$("link-br-pdf").addEventListener("click", async () => {
  if (!state.lastPdfUrl) return;
  try {
    await downloadAuthPdf(state.lastPdfUrl, state.lastPdfNumero);
  } catch (err) {
    setStatus("sortie-status", `Erreur téléchargement PDF : ${err.message}`, "err");
  }
});

$("btn-repare").addEventListener("click", () => submitCR("CLOTURE_LIVRE"));
$("btn-planifier-visite").addEventListener("click", () =>
  submitCR("RDV_VISITE_PLANIFIE", {
    date_nouvelle_visite_debut: $("dt-next-visite-debut").value || null,
    date_nouvelle_visite_fin: $("dt-next-visite-fin").value || null,
  })
);
$("btn-devis").addEventListener("click", () => submitCR("ATTENTE_ACCORD_DEVIS"));
$("btn-br-emporte").addEventListener("click", () => submitRetour("BON_RETOUR"));
$("btn-br-camion").addEventListener("click", () => submitRetour("BON_ENLEVEMENT"));

/* =========================================================================
   ÉCRAN 4 : MISSION CHAUFFEUR (ENLÈVEMENT BE- / LIVRAISON BL-SAV- + RG-30)
   ========================================================================= */
function openChauffeurMissionScreen(detail) {
  state.currentDetail = detail;
  state.lastMissionPdfUrl = "";
  state.lastMissionPdfNumero = "";
  missionSig.clear();
  $("txt-mission-note").value = "";
  $("mission-status").classList.add("hidden");
  $("link-mission-pdf").classList.add("hidden");
  $("chk-mission-derog").checked = false;

  const isEnlev = detail.type_mission === "ENLEVEMENT";
  const isLiv = detail.type_mission === "LIVRAISON";
  const lignesHtml = (detail.lignes || [])
    .map((l) => `<li>${l.designation}${l.est_partie_libre ? ` [${l.libelle_partie}]` : ""} — <b>${l.type_garantie_retenu}</b></li>`)
    .join("");
  const slotTxt = isEnlev && detail.date_enlevement_prevue
    ? `<div style="margin-top:4px; font-size:13px; color:#FDE68A;">Enlèvement prévu : ${detail.date_enlevement_prevue.replace("T", " à ")}</div>`
    : (isLiv && detail.date_livraison_prevue
        ? `<div style="margin-top:4px; font-size:13px; color:#86EFAC;">Livraison prévue : ${detail.date_livraison_prevue.replace("T", " à ")}</div>`
        : "");

  $("mission-header").innerHTML = `
    <div style="display:flex; justify-content:space-between; align-items:center;">
      <strong>${detail.numero_dossier}</strong>
      <span class="badge ${isEnlev ? "warn" : "ok"}">${isEnlev ? "🚚 ENLÈVEMENT" : "📦 LIVRAISON"}</span>
    </div>
    <div style="margin-top:4px; font-size:17px;">${detail.client.nom_raison_sociale}</div>
    <div style="color:var(--muted); font-size:14px;">${detail.adresse_intervention || ""} · Tél : ${detail.client.telephone || "-"}</div>
    ${slotTxt}
    <ul style="padding-left:18px; margin:8px 0 0 0;">${lignesHtml}</ul>
  `;

  renderFinanceBox("mission-finance-box", detail.finances);

  $("btn-confirm-enlevement").classList.toggle("hidden", !isEnlev);
  $("btn-confirm-livraison").classList.toggle("hidden", !isLiv);

  const canDerog = state.userRole === "ADMIN" || state.userRole === "RESPONSABLE_SAV";
  const blockedRG30 = isLiv && detail.finances && !detail.finances.peut_remettre;
  $("mission-derog-wrap").classList.toggle("hidden", !(blockedRG30 && canDerog));
  $("btn-confirm-livraison").disabled = Boolean(blockedRG30 && !canDerog);

  showScreen("screen-mission");
}

$("chk-mission-derog").addEventListener("change", () => {
  const blocked = state.currentDetail && state.currentDetail.finances && !state.currentDetail.finances.peut_remettre;
  if (blocked) {
    $("btn-confirm-livraison").disabled = !$("chk-mission-derog").checked;
  }
});

$("btn-mission-back").addEventListener("click", loadVisites);

$("btn-confirm-enlevement").addEventListener("click", async () => {
  setStatus("mission-status", "Enregistrement de l'enlèvement...");
  $("link-mission-pdf").classList.add("hidden");
  const body = {
    row_version: state.currentDetail.row_version,
    chauffeur: $("sel-mission-chauffeur").value || "",
    camion: $("sel-mission-camion").value || "",
    commentaire: $("txt-mission-note").value.trim(),
    signature_base64: missionSig.toDataUrlOrNull(),
    generer_br: true,
  };
  try {
    const outcome = await postJsonOrQueue(
      `/api/visites/${state.currentDetail.id_reclamation}/enlevement`,
      body,
      { id_reclamation: state.currentDetail.id_reclamation, label: `Enlèvement ${state.currentDetail.numero_dossier}` }
    );
    if (outcome.queued) {
      setStatus("mission-status", "🟡 Hors-ligne : enlèvement signé mis en file d'attente.", "warn");
      return;
    }
    const res = outcome.data;
    state.currentDetail.row_version = res.row_version;
    state.lastMissionPdfUrl = res.pdf_url || "";
    state.lastMissionPdfNumero = res.numero_document || "BR-SAV";
    setStatus("mission-status", `✅ Enlèvement confirmé (${res.statut_global}) — ${res.numero_document || "OK"}.`, "ok");
    if (state.lastMissionPdfUrl) {
      $("link-mission-pdf").textContent = `📥 Télécharger / Partager PDF ${state.lastMissionPdfNumero}`;
      $("link-mission-pdf").classList.remove("hidden");
    }
  } catch (err) {
    setStatus("mission-status", `Refusé : ${err.message}`, "err");
  }
});

$("btn-confirm-livraison").addEventListener("click", async () => {
  setStatus("mission-status", "Enregistrement de la livraison...");
  $("link-mission-pdf").classList.add("hidden");
  const body = {
    row_version: state.currentDetail.row_version,
    chauffeur: $("sel-mission-chauffeur").value || "",
    camion: $("sel-mission-camion").value || "",
    commentaire: $("txt-mission-note").value.trim(),
    signature_base64: missionSig.toDataUrlOrNull(),
    derogation_remise: $("chk-mission-derog").checked,
  };
  try {
    const outcome = await postJsonOrQueue(
      `/api/visites/${state.currentDetail.id_reclamation}/livraison`,
      body,
      { id_reclamation: state.currentDetail.id_reclamation, label: `Livraison ${state.currentDetail.numero_dossier}` }
    );
    if (outcome.queued) {
      setStatus("mission-status", "🟡 Hors-ligne : livraison signée mise en file d'attente.", "warn");
      return;
    }
    const res = outcome.data;
    state.currentDetail.row_version = res.row_version;
    state.lastMissionPdfUrl = res.pdf_url || "";
    state.lastMissionPdfNumero = res.numero_document || "BL-SAV";
    setStatus("mission-status", `✅ Livraison confirmée & clôturée — ${res.numero_document}.`, "ok");
    if (state.lastMissionPdfUrl) {
      $("link-mission-pdf").textContent = `📥 Télécharger / Partager PDF ${state.lastMissionPdfNumero}`;
      $("link-mission-pdf").classList.remove("hidden");
    }
  } catch (err) {
    setStatus("mission-status", `Refusé : ${err.message}`, "err");
  }
});

$("link-mission-pdf").addEventListener("click", async () => {
  if (!state.lastMissionPdfUrl) return;
  try {
    await downloadAuthPdf(state.lastMissionPdfUrl, state.lastMissionPdfNumero);
  } catch (err) {
    setStatus("mission-status", `Erreur téléchargement PDF : ${err.message}`, "err");
  }
});

/* =========================================================================
   ÉCRAN SCAN QR CAMÉRA & POINTAGE ATELIER 1-CLIC
   ========================================================================= */
function stopQrCamera() {
  if (state.qrRafId) {
    cancelAnimationFrame(state.qrRafId);
    state.qrRafId = null;
  }
  if (state.qrStream) {
    state.qrStream.getTracks().forEach((t) => t.stop());
    state.qrStream = null;
  }
  const video = $("qr-video");
  if (video) {
    video.srcObject = null;
    video.classList.add("hidden");
  }
  if ($("btn-qr-stop")) $("btn-qr-stop").classList.add("hidden");
  if ($("btn-qr-start")) $("btn-qr-start").classList.remove("hidden");
}

async function startQrCamera() {
  if (!("BarcodeDetector" in window)) {
    setStatus("qr-cam-status", "Scan caméra natif non supporté sur ce navigateur : utilisez la saisie manuelle / douchette ci-dessous.", "warn");
    return;
  }
  try {
    const detector = new BarcodeDetector({ formats: ["qr_code"] });
    const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
    state.qrStream = stream;
    const video = $("qr-video");
    video.srcObject = stream;
    video.classList.remove("hidden");
    await video.play();
    $("btn-qr-start").classList.add("hidden");
    $("btn-qr-stop").classList.remove("hidden");
    setStatus("qr-cam-status", "Visez le QR code de l'étiquette SAV...");

    const tick = async () => {
      if (!state.qrStream) return;
      try {
        const codes = await detector.detect(video);
        if (codes && codes.length > 0 && codes[0].rawValue) {
          const val = codes[0].rawValue.trim();
          stopQrCamera();
          $("txt-qr-manual").value = val;
          await lookupByQrCode(val);
          return;
        }
      } catch (_) {}
      state.qrRafId = requestAnimationFrame(tick);
    };
    state.qrRafId = requestAnimationFrame(tick);
  } catch (err) {
    setStatus("qr-cam-status", `Caméra inaccessible : ${err.message}`, "err");
  }
}

function renderAtelierPointageCard(detail) {
  const card = $("qr-atelier-card");
  card.classList.remove("hidden");
  $("qr-atelier-status").classList.add("hidden");
  const lignesHtml = (detail.lignes || [])
    .map((l) => `<li>${l.designation} — <b>${l.type_garantie_retenu}</b></li>`)
    .join("");
  $("qr-atelier-header").innerHTML = `
    <div style="display:flex; justify-content:space-between; align-items:center;">
      <strong>${detail.numero_dossier}</strong>
      <span class="badge blue">${detail.statut_global}</span>
    </div>
    <div style="margin-top:4px;">${detail.client.nom_raison_sociale}</div>
    <ul style="padding-left:18px; margin:6px 0 0 0;">${lignesHtml}</ul>
  `;

  const actDiv = $("qr-atelier-actions");
  actDiv.innerHTML = "";
  const transitions = detail.transitions_rapides_atelier || [];
  if (!transitions.length) {
    actDiv.innerHTML = `<div class="status-msg">Aucune action atelier directe disponible depuis <b>${detail.statut_global}</b>.</div>`;
    return;
  }
  transitions.forEach((tr) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = tr.statut_cible === "REPARE" ? "btn ok" : (tr.statut_cible === "ATTENTE_PIECES" ? "btn warn" : "btn");
    b.textContent = tr.libelle;
    b.addEventListener("click", async () => {
      setStatus("qr-atelier-status", "Pointage en cours...");
      try {
        const outcome = await postJsonOrQueue(
          `/api/dossiers/${detail.id_reclamation}/pointage-atelier`,
          { statut_cible: tr.statut_cible, row_version: detail.row_version },
          { id_reclamation: detail.id_reclamation, label: `Atelier ${detail.numero_dossier} -> ${tr.statut_cible}` }
        );
        if (outcome.queued) {
          setStatus("qr-atelier-status", `🟡 Hors-ligne : pointage ${tr.statut_cible} mis en file d'attente.`, "warn");
          return;
        }
        renderAtelierPointageCard(outcome.data);
        setStatus("qr-atelier-status", `✅ Dossier ${outcome.data.numero_dossier} passé à ${outcome.data.statut_global}.`, "ok");
      } catch (err) {
        setStatus("qr-atelier-status", `Refusé : ${err.message}`, "err");
      }
    });
    actDiv.appendChild(b);
  });
}

async function lookupByQrCode(rawCode) {
  const code = (rawCode || "").trim().toUpperCase();
  if (!code) return;
  $("qr-atelier-card").classList.add("hidden");
  setStatus("qr-cam-status", `Recherche du dossier ${code}...`);
  try {
    const detail = await apiFetch(`/api/dossiers/par-numero/${encodeURIComponent(code)}`);
    await cachePut(`detail:${detail.id_reclamation}`, detail);
    $("qr-cam-status").classList.add("hidden");
    const tMission = detail.type_mission || "AUTRE";
    if (tMission === "VISITE" || tMission === "ENLEVEMENT" || tMission === "LIVRAISON") {
      openDossierDetailObj(detail);
    } else {
      renderAtelierPointageCard(detail);
    }
  } catch (err) {
    setStatus("qr-cam-status", err.message, "err");
  }
}

$("btn-open-qr").addEventListener("click", () => {
  $("qr-cam-status").classList.add("hidden");
  $("qr-atelier-card").classList.add("hidden");
  $("txt-qr-manual").value = "";
  showScreen("screen-qr");
});
$("btn-qr-back").addEventListener("click", loadVisites);
$("btn-qr-start").addEventListener("click", startQrCamera);
$("btn-qr-stop").addEventListener("click", stopQrCamera);
$("btn-qr-lookup").addEventListener("click", () => lookupByQrCode($("txt-qr-manual").value));
$("txt-qr-manual").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    lookupByQrCode($("txt-qr-manual").value);
  }
});

/* =========================================================================
   INSTALLATION PWA (beforeinstallprompt)
   ========================================================================= */
let deferredInstallPrompt = null;
window.addEventListener("beforeinstallprompt", (e) => {
  e.preventDefault();
  deferredInstallPrompt = e;
  const bar = $("pwa-install-bar");
  if (bar) bar.classList.remove("hidden");
});
window.addEventListener("appinstalled", () => {
  deferredInstallPrompt = null;
  const bar = $("pwa-install-bar");
  if (bar) bar.classList.add("hidden");
});
if ($("btn-install-pwa")) {
  $("btn-install-pwa").addEventListener("click", async () => {
    if (!deferredInstallPrompt) return;
    deferredInstallPrompt.prompt();
    try {
      await deferredInstallPrompt.userChoice;
    } catch (_) {}
    deferredInstallPrompt = null;
    const bar = $("pwa-install-bar");
    if (bar) bar.classList.add("hidden");
  });
}

/* =========================================================================
   DÉMARRAGE
   ========================================================================= */
refreshOfflineBanner().catch(() => {});
if (state.token) {
  loadVisites().catch(() => showScreen("screen-login"));
} else {
  showScreen("screen-login");
}
