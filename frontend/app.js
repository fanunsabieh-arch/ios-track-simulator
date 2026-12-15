/* iOS Realistic Track Simulator - Single-Page Frontend */

(() => {
  "use strict";

  // ===== State =====
  const state = {
    controlPoints: [],        // [[lat, lon], ...] in GCJ-02
    controlMarkers: [],       // L.Marker[]
    splinePoints: [],         // [[lat, lon], ...]
    lapLengthM: 0,
    polygonLengthM: 0,
    direction: "ccw",
    reverse: false,
    drawMode: true,
    dryRun: true,
    targetMode: "distance",   // "distance" | "laps"
    speedMultiplier: 1,
    followDot: true,
    simState: "idle",
    presets: [],
    lastLapIdx: -1,
    trailLayers: [],          // Per-lap polylines so multi-lap drift is visually distinct
    currentTrailCoords: [],
    chartHistory: [],         // { t, paceMin, driftM, basePaceMin }
    ws: null,
    wsRetryMs: 1200,
    previewTimer: null,
  };

  // Distinct translucent colors per lap so users clearly see natural lap-to-lap GPS drift
  const LAP_COLORS = ["#38bdf8", "#34d399", "#a78bfa", "#fbbf24", "#f472b6", "#2dd4bf"];

  // ===== DOM References =====
  const $ = (id) => document.getElementById(id);
  const els = {
    wsDot: $("wsDot"),
    wsBadge: $("wsBadge"),
    modeDryRun: $("modeDryRun"),
    modeRealIOS: $("modeRealIOS"),
    btnRefreshDevices: $("btnRefreshDevices"),
    tunneldBadge: $("tunneldBadge"),
    deviceSelect: $("deviceSelect"),
    btnStartTunneld: $("btnStartTunneld"),
    btnClearLocation: $("btnClearLocation"),
    deviceGuidance: $("deviceGuidance"),
    tunneldCmdWrap: $("tunneldCmdWrap"),
    tunneldCmdText: $("tunneldCmdText"),
    btnCopyCmd: $("btnCopyCmd"),

    lapLengthBadge: $("lapLengthBadge"),
    btnToggleDraw: $("btnToggleDraw"),
    btnUndoPoint: $("btnUndoPoint"),
    btnReverseTrack: $("btnReverseTrack"),
    btnClearPoints: $("btnClearPoints"),
    pointCount: $("pointCount"),
    polyLength: $("polyLength"),
    jumpCoordInput: $("jumpCoordInput"),
    btnJumpCoord: $("btnJumpCoord"),
    presetNameInput: $("presetNameInput"),
    btnSavePreset: $("btnSavePreset"),
    presetList: $("presetList"),

    speedEquivBadge: $("speedEquivBadge"),
    targetModeDistance: $("targetModeDistance"),
    targetModeLaps: $("targetModeLaps"),
    targetDistanceRow: $("targetDistanceRow"),
    targetLapsRow: $("targetLapsRow"),
    targetDistanceInput: $("targetDistanceInput"),
    targetLapsInput: $("targetLapsInput"),
    paceMinInput: $("paceMinInput"),
    paceSecInput: $("paceSecInput"),
    paceVarRange: $("paceVarRange"),
    paceVarVal: $("paceVarVal"),
    driftRadiusRange: $("driftRadiusRange"),
    driftRadiusVal: $("driftRadiusVal"),
    tickHzInput: $("tickHzInput"),
    jitterSecInput: $("jitterSecInput"),
    dryRunSpeedRow: $("dryRunSpeedRow"),

    simStatePill: $("simStatePill"),
    simMessage: $("simMessage"),
    btnStart: $("btnStart"),
    btnPauseResume: $("btnPauseResume"),
    btnStop: $("btnStop"),

    layerSwitcher: $("layerSwitcher"),
    btnFollowDot: $("btnFollowDot"),
    btnFitTrack: $("btnFitTrack"),
    btnClearTrail: $("btnClearTrail"),

    mLaps: $("mLaps"),
    progressFill: $("progressFill"),
    mDistance: $("mDistance"),
    mDistanceSub: $("mDistanceSub"),
    mInstantPace: $("mInstantPace"),
    mPhaseSub: $("mPhaseSub"),
    mAvgPace: $("mAvgPace"),
    mSpeedSub: $("mSpeedSub"),
    mTime: $("mTime"),
    mDriftSub: $("mDriftSub"),
    mGcj: $("mGcj"),
    mWgs: $("mWgs"),
    telemetryChart: $("telemetryChart"),
    toastStack: $("toastStack"),
  };

  // ===== Utilities =====
  function toast(message, type = "info", durationMs = 3600) {
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    els.toastStack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.25s ease";
      setTimeout(() => el.remove(), 260);
    }, durationMs);
  }

  function formatPace(secPerKm) {
    if (!secPerKm || !Number.isFinite(secPerKm) || secPerKm <= 0 || secPerKm > 3600) {
      return "--'--\"";
    }
    const total = Math.round(secPerKm);
    const min = Math.floor(total / 60);
    const sec = total % 60;
    return `${min}'${String(sec).padStart(2, "0")}"`;
  }

  function formatDuration(seconds) {
    if (!Number.isFinite(seconds) || seconds < 0) return "--:--";
    const total = Math.round(seconds);
    const hrs = Math.floor(total / 3600);
    const mins = Math.floor((total % 3600) / 60);
    const secs = total % 60;
    if (hrs > 0) {
      return `${hrs}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
    }
    return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }

  async function apiJSON(url, options = {}) {
    const resp = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const body = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const detail = body.detail || `请求失败 (${resp.status})`;
      throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return body;
  }

  function getBasePaceSec() {
    const mins = Math.max(2, Math.min(15, Number(els.paceMinInput.value) || 5));
    const secs = Math.max(0, Math.min(59, Number(els.paceSecInput.value) || 0));
    return mins * 60 + secs;
  }

  function updateSpeedEquiv() {
    const paceSec = getBasePaceSec();
    const mps = 1000 / paceSec;
    const kmh = mps * 3.6;
    els.speedEquivBadge.textContent = `${mps.toFixed(2)} m/s · ${kmh.toFixed(1)} km/h`;
  }

  // ===== Leaflet Map Setup (Gaode Satellite + Standard Tiles) =====
  const map = L.map("map", {
    center: [40.00292, 116.33245],
    zoom: 17,
    maxZoom: 20,
    zoomControl: true,
    doubleClickZoom: false,
  });

  const gaodeSatBase = L.tileLayer(
    "https://webst0{s}.is.autonavi.com/appmaptile?style=6&x={x}&y={y}&z={z}",
    { subdomains: "1234", maxZoom: 20, maxNativeZoom: 18, attribution: "高德卫星图 (GCJ-02)" }
  );
  const gaodeRoadLabels = L.tileLayer(
    "https://webst0{s}.is.autonavi.com/appmaptile?style=8&x={x}&y={y}&z={z}",
    { subdomains: "1234", maxZoom: 20, maxNativeZoom: 18, opacity: 0.9 }
  );
  const gaodeStd = L.tileLayer(
    "https://webrd0{s}.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x={x}&y={y}&z={z}",
    { subdomains: "1234", maxZoom: 20, maxNativeZoom: 18, attribution: "高德标准地图 (GCJ-02)" }
  );
  const osmLayer = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 20,
    maxNativeZoom: 19,
    attribution: "OpenStreetMap",
  });

  const layerGroups = {
    gaode_sat_label: L.layerGroup([gaodeSatBase, gaodeRoadLabels]),
    gaode_sat: L.layerGroup([
      L.tileLayer("https://webst0{s}.is.autonavi.com/appmaptile?style=6&x={x}&y={y}&z={z}", {
        subdomains: "1234",
        maxZoom: 20,
        maxNativeZoom: 18,
      }),
    ]),
    gaode_std: L.layerGroup([gaodeStd]),
    osm: L.layerGroup([osmLayer]),
  };

  let activeLayerKey = "gaode_sat_label";
  layerGroups[activeLayerKey].addTo(map);

  function switchMapLayer(key) {
    if (!layerGroups[key] || key === activeLayerKey) return;
    map.removeLayer(layerGroups[activeLayerKey]);
    activeLayerKey = key;
    layerGroups[key].addTo(map);
    els.layerSwitcher.querySelectorAll(".layer-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.layer === key);
    });
  }

  // Track visual overlays
  const rawPolyLayer = L.polyline([], {
    color: "#94a3b8",
    weight: 1.5,
    dashArray: "4 6",
    opacity: 0.45,
  }).addTo(map);

  const splineLayer = L.polyline([], {
    color: "#38bdf8",
    weight: 3,
    dashArray: "8 6",
    opacity: 0.85,
  }).addTo(map);

  const trailGroup = L.layerGroup().addTo(map);

  const runnerIcon = L.divIcon({
    className: "",
    html: '<div class="runner-dot"></div>',
    iconSize: [18, 18],
    iconAnchor: [9, 9],
  });
  let runnerMarker = null;

  // ===== Track Drawing & Spline Preview =====
  function makeControlIcon(idx) {
    const cls = idx === 0 ? "ctrl-marker start-point" : "ctrl-marker";
    const label = idx === 0 ? "起" : String(idx + 1);
    return L.divIcon({
      className: "",
      html: `<div class="${cls}">${label}</div>`,
      iconSize: [22, 22],
      iconAnchor: [11, 11],
    });
  }

  function rebuildControlMarkers() {
    state.controlMarkers.forEach((m) => map.removeLayer(m));
    state.controlMarkers = [];

    state.controlPoints.forEach((pt, idx) => {
      const marker = L.marker(pt, {
        draggable: true,
        icon: makeControlIcon(idx),
        title: `控制点 #${idx + 1}（拖动微调，右键删除）`,
      }).addTo(map);

      marker.on("drag", (e) => {
        const ll = e.target.getLatLng();
        state.controlPoints[idx] = [Number(ll.lat.toFixed(7)), Number(ll.lng.toFixed(7))];
        updateRawPolyline();
        scheduleSplinePreview();
      });

      marker.on("contextmenu", () => {
        state.controlPoints.splice(idx, 1);
        rebuildControlMarkers();
        scheduleSplinePreview(true);
      });

      state.controlMarkers.push(marker);
    });

    els.pointCount.textContent = String(state.controlPoints.length);
    updateRawPolyline();
  }

  function updateRawPolyline() {
    if (state.controlPoints.length >= 2) {
      const closed =
        state.controlPoints.length >= 3
          ? [...state.controlPoints, state.controlPoints[0]]
          : state.controlPoints;
      rawPolyLayer.setLatLngs(closed);
    } else {
      rawPolyLayer.setLatLngs([]);
    }
  }

  function scheduleSplinePreview(immediate = false) {
    if (state.previewTimer) clearTimeout(state.previewTimer);
    if (state.controlPoints.length < 3) {
      state.splinePoints = [];
      state.lapLengthM = 0;
      state.polygonLengthM = 0;
      splineLayer.setLatLngs([]);
      els.lapLengthBadge.textContent = "单圈 -- m";
      els.polyLength.textContent = "--";
      return;
    }
    state.previewTimer = setTimeout(fetchSplinePreview, immediate ? 10 : 120);
  }

  async function fetchSplinePreview() {
    if (state.controlPoints.length < 3) return;
    try {
      const res = await apiJSON("/api/track/preview", {
        method: "POST",
        body: JSON.stringify({
          points: state.controlPoints,
          reverse: state.reverse,
        }),
      });
      state.splinePoints = res.spline_points;
      state.lapLengthM = res.lap_length_m;
      state.polygonLengthM = res.polygon_length_m;
      state.direction = res.direction;

      splineLayer.setLatLngs(res.spline_points);
      els.lapLengthBadge.textContent = `单圈 ${res.lap_length_m.toFixed(1)} m`;
      els.polyLength.textContent = res.polygon_length_m.toFixed(1);
      els.btnReverseTrack.textContent =
        res.direction === "ccw" ? "方向：逆时针" : "方向：顺时针";
    } catch (err) {
      toast(err.message, "warn");
    }
  }

  function fitTrackBounds() {
    const pts = state.splinePoints.length >= 3 ? state.splinePoints : state.controlPoints;
    if (pts.length >= 2) {
      map.fitBounds(L.latLngBounds(pts), { padding: [46, 46], maxZoom: 18 });
    } else if (pts.length === 1) {
      map.setView(pts[0], 17);
    }
  }

  function clearTrail() {
    trailGroup.clearLayers();
    state.trailLayers = [];
    state.currentTrailCoords = [];
    state.lastLapIdx = -1;
    state.chartHistory = [];
    drawTelemetryChart();
  }

  function appendTrailPoint(gcjCoord, lapIdx) {
    if (!gcjCoord || gcjCoord.length !== 2) return;
    if (lapIdx !== state.lastLapIdx || state.trailLayers.length === 0) {
      const color = LAP_COLORS[Math.max(0, lapIdx) % LAP_COLORS.length];
      // Connect smoothly from last point of prior lap
      const seedCoords =
        state.currentTrailCoords.length > 0
          ? [state.currentTrailCoords[state.currentTrailCoords.length - 1], gcjCoord]
          : [gcjCoord];
      const poly = L.polyline(seedCoords, {
        color,
        weight: 3.2,
        opacity: 0.88,
      }).addTo(trailGroup);
      state.trailLayers.push(poly);
      state.currentTrailCoords = seedCoords;
      state.lastLapIdx = lapIdx;
    } else {
      state.currentTrailCoords.push(gcjCoord);
      const activePoly = state.trailLayers[state.trailLayers.length - 1];
      activePoly.addLatLng(gcjCoord);
    }
  }

  map.on("click", (e) => {
    if (!state.drawMode) return;
    if (state.simState === "running" || state.simState === "paused") {
      toast("模拟运行中请先停止再修改跑道控制点", "warn");
      return;
    }
    const pt = [Number(e.latlng.lat.toFixed(7)), Number(e.latlng.lng.toFixed(7))];
    state.controlPoints.push(pt);
    rebuildControlMarkers();
    scheduleSplinePreview(true);
  });

  // ===== Presets Management =====
  async function loadPresets(autoLoadFirst = false) {
    try {
      state.presets = await apiJSON("/api/presets");
      renderPresetList();
      if (autoLoadFirst && state.controlPoints.length === 0 && state.presets.length > 0) {
        applyPreset(state.presets[0], false);
      }
    } catch (err) {
      toast(`读取预设失败：${err.message}`, "err");
    }
  }

  function renderPresetList() {
    els.presetList.innerHTML = "";
    if (!state.presets.length) {
      els.presetList.innerHTML = '<div class="muted-tip">暂无保存的路线预设</div>';
      return;
    }
    state.presets.forEach((p) => {
      const row = document.createElement("div");
      row.className = "preset-item";
      row.innerHTML = `
        <div class="preset-info">
          <div class="preset-name" title="${escapeHtml(p.name)}">${escapeHtml(p.name)}</div>
          <div class="preset-sub">${p.points.length} 点 · 单圈 ${Number(p.lap_length_m).toFixed(1)} m</div>
        </div>
        <div class="preset-btns">
          <button class="btn btn-xs btn-secondary" data-action="load">读取</button>
          <button class="btn btn-xs btn-ghost" data-action="delete">删除</button>
        </div>
      `;
      row.querySelector('[data-action="load"]').addEventListener("click", () => applyPreset(p, true));
      row.querySelector('[data-action="delete"]').addEventListener("click", () => deletePreset(p));
      els.presetList.appendChild(row);
    });
  }

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, (m) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[m]));
  }

  async function applyPreset(preset, notify = true) {
    if (state.simState === "running" || state.simState === "paused") {
      toast("请先结束当前模拟再切换跑道预设", "warn");
      return;
    }
    state.controlPoints = preset.points.map((p) => [p[0], p[1]]);
    state.reverse = false;
    rebuildControlMarkers();
    clearTrail();
    await fetchSplinePreview();
    fitTrackBounds();
    if (notify) toast(`已加载预设：${preset.name}`, "ok");
  }

  async function saveCurrentPreset() {
    if (state.controlPoints.length < 3) {
      toast("请至少在地图上点击 3 个跑道控制点后再保存", "warn");
      return;
    }
    const name = els.presetNameInput.value.trim();
    if (!name) {
      toast("请先填写路线预设名称", "warn");
      els.presetNameInput.focus();
      return;
    }
    try {
      const saved = await apiJSON("/api/presets", {
        method: "POST",
        body: JSON.stringify({
          name,
          description: `单圈约 ${state.lapLengthM.toFixed(1)} m`,
          points: state.controlPoints,
        }),
      });
      els.presetNameInput.value = "";
      toast(`已保存预设「${saved.name}」到本地 JSON`, "ok");
      await loadPresets(false);
    } catch (err) {
      toast(`保存失败：${err.message}`, "err");
    }
  }

  async function deletePreset(preset) {
    try {
      await apiJSON(`/api/presets/${encodeURIComponent(preset.id)}`, { method: "DELETE" });
      toast(`已删除预设「${preset.name}」`, "info");
      await loadPresets(false);
    } catch (err) {
      toast(`删除失败：${err.message}`, "err");
    }
  }

  // ===== Device & tunneld Status =====
  async function refreshDevices(silent = false) {
    els.btnRefreshDevices.disabled = true;
    try {
      const status = await apiJSON("/api/devices/status");

      if (status.tunneld_running) {
        els.tunneldBadge.className = "badge badge-ok";
        els.tunneldBadge.textContent = `运行中 (${status.tunneld_address})`;
        els.tunneldCmdWrap.hidden = true;
      } else {
        els.tunneldBadge.className = "badge badge-warn";
        els.tunneldBadge.textContent = "未运行";
        els.tunneldCmdText.textContent = status.tunneld_command || "";
        els.tunneldCmdWrap.hidden = false;
      }

      const prevSel = els.deviceSelect.value;
      els.deviceSelect.innerHTML = '<option value="">自动选择可用设备</option>';
      (status.devices || []).forEach((dev) => {
        const opt = document.createElement("option");
        opt.value = dev.udid;
        const ver = dev.product_version ? ` iOS ${dev.product_version}` : "";
        const readyTag = dev.tunnel_ready ? "✓" : "!";
        opt.textContent = `[${readyTag}] ${dev.name}${ver} (${dev.connection})`;
        els.deviceSelect.appendChild(opt);
      });
      if (prevSel) els.deviceSelect.value = prevSel;

      if (status.guidance && status.guidance.length > 0) {
        els.deviceGuidance.textContent = status.guidance.join(" ");
      } else if (status.devices && status.devices.length > 0) {
        const d0 = status.devices[0];
        els.deviceGuidance.textContent = `已检测到 ${d0.name}（${d0.note}）。可切换到「连接 iPhone 推送」开始真机模拟。`;
      } else {
        els.deviceGuidance.textContent = "未检测到已连接的 iOS 设备，您可随时使用「仅网页演练 (Dry-Run)」预览效果。";
      }

      if (!silent) toast("设备与 tunneld 状态已刷新", "info", 2000);
    } catch (err) {
      els.tunneldBadge.className = "badge badge-err";
      els.tunneldBadge.textContent = "检测失败";
      if (!silent) toast(`检测设备失败：${err.message}`, "err");
    } finally {
      els.btnRefreshDevices.disabled = false;
    }
  }

  async function startTunneld() {
    try {
      const res = await apiJSON("/api/devices/start-tunneld", { method: "POST" });
      toast(res.message, res.ok ? "ok" : "warn", 5500);
      if (res.command) {
        els.tunneldCmdText.textContent = res.command;
        els.tunneldCmdWrap.hidden = false;
      }
      if (res.ok) {
        setTimeout(() => refreshDevices(true), 4000);
      }
    } catch (err) {
      toast(`启动 tunneld 失败：${err.message}`, "err");
    }
  }

  async function clearRealLocation() {
    try {
      const udid = els.deviceSelect.value || "";
      const q = udid ? `?udid=${encodeURIComponent(udid)}` : "";
      const res = await apiJSON(`/api/devices/clear-location${q}`, { method: "POST" });
      toast(res.message || "已恢复真实定位", "ok");
    } catch (err) {
      toast(err.message, "err", 5000);
    }
  }

  // ===== Simulation Controls =====
  function buildConfigPayload() {
    return {
      points: state.controlPoints,
      target_mode: state.targetMode,
      target_distance_km: Number(els.targetDistanceInput.value) || 2.0,
      target_laps: Number(els.targetLapsInput.value) || 5.0,
      base_pace_sec_per_km: getBasePaceSec(),
      pace_variation_pct: Number(els.paceVarRange.value) || 0,
      drift_radius_m: Number(els.driftRadiusRange.value) || 0,
      tick_hz: Number(els.tickHzInput.value) || 1.0,
      jitter_sec: Number(els.jitterSecInput.value) || 0.08,
      reverse: state.reverse,
      dry_run: state.dryRun,
      device_udid: els.deviceSelect.value || null,
      speed_multiplier: state.dryRun ? state.speedMultiplier : 1.0,
    };
  }

  async function startSimulation() {
    if (state.controlPoints.length < 3) {
      toast("请先在地图上绘制至少 3 个操场跑道点，或加载路线预设", "warn");
      return;
    }
    clearTrail();
    try {
      const payload = buildConfigPayload();
      const frame = await apiJSON("/api/simulation/start", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      applyTelemetry(frame);
      toast(
        payload.dry_run
          ? `已启动网页演练模式（${payload.speed_multiplier}x）`
          : "已连接 iPhone 并开始实时定位推送",
        "ok"
      );
    } catch (err) {
      toast(err.message, "err", 5500);
    }
  }

  async function togglePauseResume() {
    try {
      if (state.simState === "running") {
        const frame = await apiJSON("/api/simulation/pause", { method: "POST" });
        applyTelemetry(frame);
      } else if (state.simState === "paused") {
        const frame = await apiJSON("/api/simulation/resume", { method: "POST" });
        applyTelemetry(frame);
      }
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function stopSimulation() {
    try {
      const frame = await apiJSON("/api/simulation/stop", { method: "POST" });
      applyTelemetry(frame);
      toast(frame.message || "已结束模拟", "info");
    } catch (err) {
      toast(err.message, "err");
    }
  }

  // ===== Telemetry & Chart Rendering =====
  const STATE_LABELS = {
    idle: "待机",
    running: "运行中",
    paused: "已暂停",
    completed: "已完成",
    stopped: "已停止",
    error: "异常中断",
  };

  function updateControlButtonStates(simState) {
    state.simState = simState;
    const isRunning = simState === "running";
    const isPaused = simState === "paused";
    const isActive = isRunning || isPaused;

    els.simStatePill.className = `status-pill state-${simState}`;
    els.simStatePill.textContent = STATE_LABELS[simState] || simState;

    els.btnStart.disabled = isActive;
    els.btnPauseResume.disabled = !isActive;
    els.btnPauseResume.textContent = isPaused ? "继续" : "暂停";
    els.btnStop.disabled = !isActive;
  }

  function applyTelemetry(frame) {
    if (!frame) return;
    updateControlButtonStates(frame.state || "idle");
    if (frame.message) {
      els.simMessage.textContent = frame.message;
      els.simMessage.title = frame.message;
    }

    const curLap = Number(frame.current_lap || 0);
    const tgtLaps = Number(frame.target_laps || 0);
    els.mLaps.innerHTML = `${curLap.toFixed(2)} <small>/ ${tgtLaps > 0 ? tgtLaps.toFixed(2) : "--"} 圈</small>`;
    els.progressFill.style.width = `${Math.min(100, Math.max(0, Number(frame.progress_pct || 0)))}%`;

    const distKm = Number(frame.distance_m || 0) / 1000;
    const tgtKm = Number(frame.target_distance_m || 0) / 1000;
    els.mDistance.innerHTML = `${distKm.toFixed(3)} <small>km</small>`;
    els.mDistanceSub.textContent = `目标 ${tgtKm.toFixed(2)} km (${Number(frame.progress_pct || 0).toFixed(1)}%)`;

    els.mInstantPace.innerHTML = `${formatPace(frame.instant_pace_sec_per_km)}<small>/km</small>`;
    els.mPhaseSub.textContent = frame.in_bend
      ? "弯道区间 · 轻微降速"
      : frame.elapsed_sec > 0 && frame.elapsed_sec < 10
      ? "起步加速阶段"
      : frame.state === "running"
      ? "直道巡航"
      : STATE_LABELS[frame.state] || "待机";

    els.mAvgPace.innerHTML = `${formatPace(frame.avg_pace_sec_per_km)}<small>/km</small>`;
    els.mSpeedSub.textContent = `${Number(frame.speed_mps || 0).toFixed(2)} m/s · 间隔 ${Number(
      frame.interval_sec || 0
    ).toFixed(2)}s`;

    els.mTime.innerHTML = `${formatDuration(frame.elapsed_sec)} <small>/ ${formatDuration(frame.eta_sec)}</small>`;
    const drift = Number(frame.normal_drift_m || 0);
    els.mDriftSub.textContent = `漂移 ${drift >= 0 ? "+" : ""}${drift.toFixed(2)}m · 曲率 ${Math.abs(
      Number(frame.curvature || 0)
    ).toFixed(3)}`;

    if (frame.gcj02 && frame.gcj02.length === 2) {
      els.mGcj.textContent = `${frame.gcj02[0].toFixed(5)}, ${frame.gcj02[1].toFixed(5)}`;
      if (!runnerMarker) {
        runnerMarker = L.marker(frame.gcj02, { icon: runnerIcon, zIndexOffset: 1000 }).addTo(map);
      } else {
        runnerMarker.setLatLng(frame.gcj02);
      }
      if (frame.state === "running" || frame.state === "completed") {
        appendTrailPoint(frame.gcj02, Number(frame.completed_laps || 0));
      }
      if (state.followDot && frame.state === "running") {
        map.panTo(frame.gcj02, { animate: true, duration: 0.35 });
      }
    }

    if (frame.wgs84 && frame.wgs84.length === 2) {
      els.mWgs.textContent = `${frame.wgs84[0].toFixed(5)}, ${frame.wgs84[1].toFixed(5)}`;
    }

    // Record chart sample
    if ((frame.state === "running" || frame.state === "completed") && frame.tick >= 0) {
      const paceMin = Number(frame.instant_pace_sec_per_km || 0) / 60;
      const basePaceMin = getBasePaceSec() / 60;
      if (paceMin > 1 && paceMin < 25) {
        state.chartHistory.push({
          t: Number(frame.elapsed_sec || 0),
          paceMin,
          driftM: drift,
          basePaceMin,
        });
        if (state.chartHistory.length > 180) {
          state.chartHistory.shift();
        }
        drawTelemetryChart();
      }
    }
  }

  function drawTelemetryChart() {
    const canvas = els.telemetryChart;
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(200, Math.floor(rect.width));
    const h = Math.max(100, Math.floor(rect.height));
    if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
    }

    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    // Background subtle grid
    const padL = 42;
    const padR = 34;
    const padT = 10;
    const padB = 18;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;

    ctx.strokeStyle = "rgba(148, 163, 184, 0.14)";
    ctx.lineWidth = 1;
    for (let i = 0; i <= 3; i++) {
      const y = padT + (plotH * i) / 3;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(w - padR, y);
      ctx.stroke();
    }

    const data = state.chartHistory;
    if (data.length < 2) {
      ctx.fillStyle = "#64748b";
      ctx.font = "11px sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("开始模拟后实时绘制配速波动与 GPS 法线漂移曲线", w / 2, h / 2 + 4);
      return;
    }

    const baseMin = data[data.length - 1].basePaceMin;
    const paces = data.map((d) => d.paceMin);
    const minP = Math.min(baseMin - 0.6, ...paces) - 0.15;
    const maxP = Math.max(baseMin + 0.8, ...paces) + 0.15;
    const spanP = Math.max(0.5, maxP - minP);

    const xOf = (i) => padL + (i / (data.length - 1)) * plotW;
    // Lower pace number = faster => higher on chart (optional) or intuitive numeric axis (higher = slower)
    const yPace = (p) => padT + ((p - minP) / spanP) * plotH;

    // Drift axis centered around middle: [-3m, +3m]
    const driftRange = Math.max(2.5, Number(els.driftRadiusRange.value || 1.6) * 1.4);
    const yDrift = (d) => padT + plotH * 0.5 - (d / driftRange) * (plotH * 0.42);

    // Y-axis labels (Left: pace, Right: drift m)
    ctx.fillStyle = "#94a3b8";
    ctx.font = "10px monospace";
    ctx.textAlign = "right";
    ctx.fillText(`${minP.toFixed(1)}'`, padL - 5, padT + 8);
    ctx.fillText(`${((minP + maxP) / 2).toFixed(1)}'`, padL - 5, padT + plotH / 2 + 3);
    ctx.fillText(`${maxP.toFixed(1)}'`, padL - 5, padT + plotH + 2);

    ctx.textAlign = "left";
    ctx.fillStyle = "#34d399";
    ctx.fillText(`+${driftRange.toFixed(1)}m`, w - padR + 4, padT + 10);
    ctx.fillText(`0m`, w - padR + 4, padT + plotH / 2 + 3);
    ctx.fillText(`-${driftRange.toFixed(1)}m`, w - padR + 4, padT + plotH + 2);

    // Reference base pace dashed line
    const yBase = yPace(baseMin);
    ctx.save();
    ctx.strokeStyle = "rgba(251, 191, 36, 0.72)";
    ctx.setLineDash([4, 4]);
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(padL, yBase);
    ctx.lineTo(w - padR, yBase);
    ctx.stroke();
    ctx.restore();

    // Normal drift trace (emerald)
    ctx.strokeStyle = "rgba(52, 211, 153, 0.78)";
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    data.forEach((pt, idx) => {
      const x = xOf(idx);
      const y = yDrift(pt.driftM);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    // Instant pace trace (cyan)
    ctx.strokeStyle = "#38bdf8";
    ctx.lineWidth = 2.1;
    ctx.beginPath();
    data.forEach((pt, idx) => {
      const x = xOf(idx);
      const y = yPace(pt.paceMin);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
  }

  // ===== WebSocket Live Telemetry =====
  function connectWebSocket() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${location.host}/ws/telemetry`;
    const ws = new WebSocket(url);
    state.ws = ws;

    ws.onopen = () => {
      state.wsRetryMs = 1200;
      els.wsDot.className = "pulse-dot online";
      els.wsBadge.className = "badge badge-ok";
      els.wsBadge.textContent = "实时通道已连";
    };

    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        if (msg.type === "telemetry" && msg.data) {
          applyTelemetry(msg.data);
        }
      } catch (_) {}
    };

    ws.onclose = () => {
      els.wsDot.className = "pulse-dot offline";
      els.wsBadge.className = "badge badge-warn";
      els.wsBadge.textContent = "重连中…";
      setTimeout(connectWebSocket, state.wsRetryMs);
      state.wsRetryMs = Math.min(5000, state.wsRetryMs * 1.4);
    };

    ws.onerror = () => {
      ws.close();
    };
  }

  // ===== UI Event Bindings =====
  function setRunMode(dry) {
    state.dryRun = dry;
    els.modeDryRun.classList.toggle("active", dry);
    els.modeRealIOS.classList.toggle("active", !dry);
    els.dryRunSpeedRow.hidden = !dry;
    els.btnStart.textContent = dry ? "开始演练 (Dry-Run)" : "开始真机推送";
  }

  els.modeDryRun.addEventListener("click", () => setRunMode(true));
  els.modeRealIOS.addEventListener("click", () => {
    setRunMode(false);
    refreshDevices(true);
  });

  els.btnRefreshDevices.addEventListener("click", () => refreshDevices(false));
  els.btnStartTunneld.addEventListener("click", startTunneld);
  els.btnClearLocation.addEventListener("click", clearRealLocation);
  els.btnCopyCmd.addEventListener("click", async () => {
    const txt = els.tunneldCmdText.textContent || "";
    try {
      await navigator.clipboard.writeText(txt);
      toast("已复制 tunneld 启动命令", "ok", 2000);
    } catch {
      toast("请手动选中复制命令", "warn");
    }
  });

  els.btnToggleDraw.addEventListener("click", () => {
    state.drawMode = !state.drawMode;
    els.btnToggleDraw.classList.toggle("active", state.drawMode);
    els.btnToggleDraw.textContent = state.drawMode ? "描点模式：开" : "描点模式：关";
    map.getContainer().style.cursor = state.drawMode ? "crosshair" : "";
  });

  els.btnUndoPoint.addEventListener("click", () => {
    if (!state.controlPoints.length) return;
    state.controlPoints.pop();
    rebuildControlMarkers();
    scheduleSplinePreview(true);
  });

  els.btnReverseTrack.addEventListener("click", () => {
    state.reverse = !state.reverse;
    scheduleSplinePreview(true);
  });

  els.btnClearPoints.addEventListener("click", () => {
    if (state.simState === "running" || state.simState === "paused") {
      toast("请先停止模拟再清空描点", "warn");
      return;
    }
    state.controlPoints = [];
    rebuildControlMarkers();
    clearTrail();
    scheduleSplinePreview(true);
  });

  els.btnJumpCoord.addEventListener("click", () => {
    const raw = els.jumpCoordInput.value.trim();
    const parts = raw.split(/[,，\s]+/).map(Number);
    if (parts.length !== 2 || parts.some((n) => !Number.isFinite(n))) {
      toast("请输入正确格式，例如：40.0029, 116.3324", "warn");
      return;
    }
    const [lat, lon] = parts;
    if (lat < -90 || lat > 90 || lon < -180 || lon > 180) {
      toast("经纬度范围无效（纬度 -90~90，经度 -180~180）", "warn");
      return;
    }
    map.setView([lat, lon], 17);
    toast(`已定位至 ${lat.toFixed(5)}, ${lon.toFixed(5)}`, "info", 2000);
  });

  els.btnSavePreset.addEventListener("click", saveCurrentPreset);

  els.targetModeDistance.addEventListener("click", () => {
    state.targetMode = "distance";
    els.targetModeDistance.classList.add("active");
    els.targetModeLaps.classList.remove("active");
    els.targetDistanceRow.hidden = false;
    els.targetLapsRow.hidden = true;
  });

  els.targetModeLaps.addEventListener("click", () => {
    state.targetMode = "laps";
    els.targetModeLaps.classList.add("active");
    els.targetModeDistance.classList.remove("active");
    els.targetDistanceRow.hidden = true;
    els.targetLapsRow.hidden = false;
  });

  els.paceMinInput.addEventListener("input", updateSpeedEquiv);
  els.paceSecInput.addEventListener("input", updateSpeedEquiv);

  els.paceVarRange.addEventListener("input", () => {
    els.paceVarVal.textContent = `±${Number(els.paceVarRange.value).toFixed(1)}%`;
  });

  els.driftRadiusRange.addEventListener("input", () => {
    els.driftRadiusVal.textContent = `${Number(els.driftRadiusRange.value).toFixed(1)} m`;
  });

  document.querySelectorAll(".speed-pills .pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.speedMultiplier = Number(btn.dataset.speed) || 1;
      document.querySelectorAll(".speed-pills .pill").forEach((b) =>
        b.classList.toggle("active", b === btn)
      );
    });
  });

  els.layerSwitcher.querySelectorAll(".layer-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchMapLayer(btn.dataset.layer));
  });

  els.btnFollowDot.addEventListener("click", () => {
    state.followDot = !state.followDot;
    els.btnFollowDot.classList.toggle("active", state.followDot);
    els.btnFollowDot.textContent = state.followDot ? "跟随蓝点：开" : "跟随蓝点：关";
  });

  els.btnFitTrack.addEventListener("click", fitTrackBounds);
  els.btnClearTrail.addEventListener("click", clearTrail);

  els.btnStart.addEventListener("click", startSimulation);
  els.btnPauseResume.addEventListener("click", togglePauseResume);
  els.btnStop.addEventListener("click", stopSimulation);

  window.addEventListener("resize", drawTelemetryChart);

  // ===== Initialization =====
  map.getContainer().style.cursor = "crosshair";
  setRunMode(true);
  updateSpeedEquiv();
  drawTelemetryChart();
  connectWebSocket();
  loadPresets(true);
  refreshDevices(true);
})();
