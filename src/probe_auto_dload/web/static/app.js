/* ProbeAutoDLoad Frontend Controller — Schema-Driven Driver UI & Live WebSocket Telemetry */
(() => {
  "use strict";

  const state = {
    drivers: [],
    detectedTools: {},
    selectedDriverId: "jlink",
    driverValues: {}, // per driver_id -> { key: value }
    firmwares: [
      { enabled: true, label: "Bootloader", path: "", address: "0x08000000" },
    ],
    profiles: [],
    running: false,
    phase: "idle",
    simulationEnabled: false,
    simStatus: { target_connected: false, inject_next_fault: false },
    fsCallback: null,
    fsParentPath: "",
  };

  const el = (id) => document.getElementById(id);

  // ---------------------------------------------------------------------------
  // Alert & Error Highlighting
  // ---------------------------------------------------------------------------
  function clearErrors() {
    document.querySelectorAll(".has-error").forEach((node) => node.classList.remove("has-error"));
    el("global-alert").hidden = true;
  }

  function showBanner(message, kind = "error", fieldName = "") {
    const banner = el("global-alert");
    banner.classList.toggle("is-info", kind === "info");
    el("global-alert-text").textContent = message;
    banner.hidden = false;
    if (fieldName) {
      const target = document.querySelector(`[data-field="${CSS.escape(fieldName)}"]`);
      if (target) {
        target.classList.add("has-error");
        target.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    }
  }

  // ---------------------------------------------------------------------------
  // Driver Tabs & Schema-Driven Dynamic Form Renderer
  // ---------------------------------------------------------------------------
  function currentDriver() {
    return state.drivers.find((d) => d.driver_id === state.selectedDriverId) || state.drivers[0];
  }

  function ensureDriverDefaults(driver) {
    if (!driver) return;
    if (!state.driverValues[driver.driver_id]) {
      state.driverValues[driver.driver_id] = {};
    }
    const bag = state.driverValues[driver.driver_id];
    for (const spec of driver.config_schema) {
      if (!(spec.key in bag)) {
        bag[spec.key] = spec.default !== null && spec.default !== undefined ? spec.default : "";
      }
    }
  }

  function renderToolchainHint() {
    const t = state.detectedTools;
    const hints = [];
    const tooltips = [];
    if (state.selectedDriverId === "jlink") {
      if (t.pylink_sdk) hints.push("pylink SDK 已就绪");
      if (t.jlink_exe) {
        hints.push("JLink.exe 已检出");
        tooltips.push(`JLink.exe: ${t.jlink_exe}`);
      }
      if (!hints.length) hints.push("未检出默认 J-Link，可在下方指定路径或启用靶机仿真");
    } else if (state.selectedDriverId === "pyocd") {
      if (t.pyocd_sdk) hints.push("pyOCD SDK 已就绪");
      if (t.pyocd_exe) {
        hints.push("pyocd CLI 已检出");
        tooltips.push(`pyocd: ${t.pyocd_exe}`);
      }
      if (!hints.length) hints.push("未检出默认 pyOCD，可在下方指定路径或启用靶机仿真");
    } else if (state.selectedDriverId === "openocd") {
      if (t.openocd_exe) {
        hints.push(`已检出 ${t.openocd_exe}`);
        tooltips.push(`openocd: ${t.openocd_exe}`);
      } else {
        hints.push("系统 PATH 未检出 openocd，请在下方配置路径或启用靶机仿真");
      }
    }
    const hintNode = el("toolchain-probe-hint");
    hintNode.textContent = hints.join(" | ");
    hintNode.title = tooltips.join("\n");
  }

  function syncProtocolAndEraseSupport(driver) {
    if (!driver) return;
    const protoSel = el("sel-protocol");
    Array.from(protoSel.options).forEach((opt) => {
      opt.disabled = !driver.supported_protocols.includes(opt.value);
    });
    if (!driver.supported_protocols.includes(protoSel.value)) {
      protoSel.value = driver.supported_protocols[0] || "swd";
    }

    const eraseSel = el("sel-erase-mode");
    Array.from(eraseSel.options).forEach((opt) => {
      opt.disabled = !driver.supported_erase_modes.includes(opt.value);
    });
    if (!driver.supported_erase_modes.includes(eraseSel.value)) {
      eraseSel.value = driver.supported_erase_modes[0] || "sector";
    }
  }

  function renderDriverTabs() {
    const nav = el("driver-tabs");
    nav.innerHTML = "";
    for (const drv of state.drivers) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `driver-tab${drv.driver_id === state.selectedDriverId ? " is-active" : ""}`;
      btn.textContent = drv.display_name;
      btn.disabled = state.running;
      btn.addEventListener("click", () => {
        if (state.running) return;
        state.selectedDriverId = drv.driver_id;
        clearErrors();
        renderDriverTabs();
        renderDriverForm();
        renderToolchainHint();
      });
      nav.appendChild(btn);
    }
  }

  function renderDriverForm() {
    const drv = currentDriver();
    if (!drv) return;
    ensureDriverDefaults(drv);
    syncProtocolAndEraseSupport(drv);

    el("driver-bay-title").textContent = `${drv.display_name} 驱动专属配置`;
    el("driver-bay-desc").textContent = drv.description || "";

    const container = el("driver-schema-form");
    container.innerHTML = "";
    const bag = state.driverValues[drv.driver_id];

    for (const spec of drv.config_schema) {
      const group = document.createElement("div");
      group.className = "field-group";
      if (spec.field_type === "textarea" || spec.field_type === "path") {
        group.classList.add("span-full");
      }
      group.dataset.field = spec.key;

      const inputId = `drv-field-${spec.key}`;

      if (spec.field_type === "boolean") {
        const row = document.createElement("label");
        row.className = "checkbox-row";
        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.id = inputId;
        chk.checked = Boolean(bag[spec.key]);
        chk.disabled = state.running;
        chk.addEventListener("change", () => {
          bag[spec.key] = chk.checked;
        });
        const txt = document.createElement("span");
        txt.textContent = spec.label;
        row.appendChild(chk);
        row.appendChild(txt);
        group.appendChild(row);
      } else {
        const lbl = document.createElement("label");
        lbl.setAttribute("for", inputId);
        lbl.textContent = spec.label;
        if (spec.required) {
          const req = document.createElement("span");
          req.className = "req-mark";
          req.textContent = " *";
          lbl.appendChild(req);
        }
        group.appendChild(lbl);

        if (spec.field_type === "select") {
          const sel = document.createElement("select");
          sel.id = inputId;
          sel.className = "control-input";
          sel.disabled = state.running;
          for (const opt of spec.options || []) {
            const o = document.createElement("option");
            o.value = opt.value;
            o.textContent = opt.label;
            sel.appendChild(o);
          }
          sel.value = String(bag[spec.key] ?? "");
          sel.addEventListener("change", () => {
            bag[spec.key] = sel.value;
          });
          group.appendChild(sel);
        } else if (spec.field_type === "textarea") {
          const area = document.createElement("textarea");
          area.id = inputId;
          area.className = "control-input";
          area.placeholder = spec.placeholder || "";
          area.value = String(bag[spec.key] ?? "");
          area.disabled = state.running;
          area.addEventListener("input", () => {
            bag[spec.key] = area.value;
          });
          group.appendChild(area);
        } else if (spec.field_type === "path") {
          const row = document.createElement("div");
          row.className = "path-input-row";
          const inp = document.createElement("input");
          inp.type = "text";
          inp.id = inputId;
          inp.className = "control-input mono-input";
          inp.placeholder = spec.placeholder || "";
          inp.value = String(bag[spec.key] ?? "");
          inp.disabled = state.running;
          inp.addEventListener("input", () => {
            bag[spec.key] = inp.value;
          });
          const browseBtn = document.createElement("button");
          browseBtn.type = "button";
          browseBtn.className = "btn btn-secondary";
          browseBtn.textContent = "浏览...";
          browseBtn.disabled = state.running;
          browseBtn.addEventListener("click", () => {
            openFsBrowser(inp.value, (pickedPath) => {
              inp.value = pickedPath;
              bag[spec.key] = pickedPath;
            });
          });
          row.appendChild(inp);
          row.appendChild(browseBtn);
          group.appendChild(row);
        } else {
          const inp = document.createElement("input");
          inp.type = spec.field_type === "number" ? "number" : "text";
          inp.id = inputId;
          inp.className = "control-input mono-input";
          inp.placeholder = spec.placeholder || "";
          if (spec.min_value !== null && spec.min_value !== undefined) inp.min = String(spec.min_value);
          if (spec.max_value !== null && spec.max_value !== undefined) inp.max = String(spec.max_value);
          inp.value = bag[spec.key] ?? "";
          inp.disabled = state.running;
          inp.addEventListener("input", () => {
            bag[spec.key] = spec.field_type === "number" ? inp.value : inp.value;
          });
          group.appendChild(inp);
        }
      }

      if (spec.help_text) {
        const help = document.createElement("p");
        help.className = "field-help";
        help.textContent = spec.help_text;
        group.appendChild(help);
      }

      container.appendChild(group);
    }
  }

  // ---------------------------------------------------------------------------
  // Multi-Firmware Table
  // ---------------------------------------------------------------------------
  function inferNeedsAddress(filePath) {
    const clean = (filePath || "").trim().toLowerCase();
    if (!clean) return true;
    const dotIdx = clean.lastIndexOf(".");
    if (dotIdx < 0) return true;
    const ext = clean.slice(dotIdx + 1);
    return ext === "bin";
  }

  function renderFirmwareTable() {
    const tbody = el("fw-table-body");
    tbody.innerHTML = "";

    state.firmwares.forEach((fw, index) => {
      const tr = document.createElement("tr");
      if (!fw.enabled) tr.classList.add("is-disabled-row");

      // Enabled checkbox
      const tdCheck = document.createElement("td");
      tdCheck.className = "col-check";
      const chk = document.createElement("input");
      chk.type = "checkbox";
      chk.checked = Boolean(fw.enabled);
      chk.disabled = state.running;
      chk.setAttribute("aria-label", `启用第 ${index + 1} 项固件`);
      chk.addEventListener("change", () => {
        fw.enabled = chk.checked;
        renderFirmwareTable();
      });
      tdCheck.appendChild(chk);

      // Label
      const tdLabel = document.createElement("td");
      const inpLabel = document.createElement("input");
      inpLabel.type = "text";
      inpLabel.className = "control-input";
      inpLabel.placeholder = `固件 #${index + 1}`;
      inpLabel.value = fw.label || "";
      inpLabel.disabled = state.running;
      inpLabel.addEventListener("input", () => {
        fw.label = inpLabel.value;
      });
      tdLabel.appendChild(inpLabel);

      // Path
      const tdPath = document.createElement("td");
      const inpPath = document.createElement("input");
      inpPath.type = "text";
      inpPath.className = "control-input mono-input";
      inpPath.placeholder = "输入路径，或点右侧浏览 / 上方上传";
      inpPath.value = fw.path || "";
      inpPath.title = fw.path || "";
      inpPath.disabled = state.running;
      inpPath.addEventListener("input", () => {
        fw.path = inpPath.value;
        inpPath.title = fw.path;
        const needsAddr = inferNeedsAddress(fw.path);
        if (!needsAddr) {
          fw.address = "";
          inpAddr.value = "";
        }
        inpAddr.disabled = state.running || !needsAddr;
        inpAddr.placeholder = needsAddr ? "0x08000000" : "使用内嵌地址";
      });
      tdPath.appendChild(inpPath);

      // Start address
      const tdAddr = document.createElement("td");
      const inpAddr = document.createElement("input");
      inpAddr.type = "text";
      inpAddr.className = "control-input mono-input";
      const needsAddr = inferNeedsAddress(fw.path);
      if (!needsAddr && fw.address) {
        fw.address = "";
      }
      inpAddr.placeholder = needsAddr ? "0x08000000" : "使用内嵌地址";
      inpAddr.value = needsAddr ? (fw.address || "") : "";
      inpAddr.disabled = state.running || !needsAddr;
      inpAddr.addEventListener("input", () => {
        fw.address = inpAddr.value;
      });
      tdAddr.appendChild(inpAddr);

      // Row actions (Browse local file / Move up / Remove)
      const tdOps = document.createElement("td");
      tdOps.className = "col-ops";
      const opsWrap = document.createElement("div");
      opsWrap.className = "fw-row-ops";

      const btnBrowse = document.createElement("button");
      btnBrowse.type = "button";
      btnBrowse.className = "btn btn-secondary btn-icon-sm";
      btnBrowse.textContent = "浏览";
      btnBrowse.disabled = state.running;
      btnBrowse.addEventListener("click", () => {
        openFsBrowser(fw.path, (picked) => {
          fw.path = picked;
          if (!inferNeedsAddress(picked)) {
            fw.address = "";
          } else if (!fw.address) {
            fw.address = "0x08000000";
          }
          renderFirmwareTable();
        });
      });

      const btnDel = document.createElement("button");
      btnDel.type = "button";
      btnDel.className = "btn btn-quiet btn-icon-sm";
      btnDel.textContent = "移除";
      btnDel.disabled = state.running || state.firmwares.length <= 1;
      btnDel.addEventListener("click", () => {
        state.firmwares.splice(index, 1);
        renderFirmwareTable();
      });

      opsWrap.appendChild(btnBrowse);
      opsWrap.appendChild(btnDel);
      tdOps.appendChild(opsWrap);

      tr.appendChild(tdCheck);
      tr.appendChild(tdLabel);
      tr.appendChild(tdPath);
      tr.appendChild(tdAddr);
      tr.appendChild(tdOps);
      tbody.appendChild(tr);
    });
  }

  // ---------------------------------------------------------------------------
  // Collect & Apply Job Config
  // ---------------------------------------------------------------------------
  function collectJobPayload() {
    const drv = currentDriver();
    const rawDriverCfg = drv ? { ...(state.driverValues[drv.driver_id] || {}) } : {};
    return {
      driver_id: state.selectedDriverId,
      common: {
        mcu_model: el("inp-mcu-model").value.trim(),
        protocol: el("sel-protocol").value,
        speed_khz: Number(el("inp-speed-khz").value),
        erase_mode: el("sel-erase-mode").value,
        firmwares: state.firmwares.map((fw) => ({
          path: (fw.path || "").trim(),
          address: (fw.address || "").trim() || null,
          enabled: Boolean(fw.enabled),
          label: (fw.label || "").trim(),
        })),
      },
      driver_config: rawDriverCfg,
      poll_interval_sec: Number(el("inp-poll-sec").value || 0.25),
      connect_debounce_count: Number(el("inp-conn-debounce").value || 2),
      disconnect_debounce_count: Number(el("inp-disc-debounce").value || 2),
    };
  }

  function applyJobPayload(job) {
    if (!job || typeof job !== "object") return;
    if (job.driver_id && state.drivers.some((d) => d.driver_id === job.driver_id)) {
      state.selectedDriverId = job.driver_id;
    }
    const common = job.common || {};
    if (common.mcu_model) el("inp-mcu-model").value = common.mcu_model;
    if (common.protocol) el("sel-protocol").value = common.protocol;
    if (common.speed_khz) {
      el("inp-speed-khz").value = common.speed_khz;
      syncSpeedChips(Number(common.speed_khz));
    }
    if (common.erase_mode) el("sel-erase-mode").value = common.erase_mode;
    if (Array.isArray(common.firmwares) && common.firmwares.length > 0) {
      state.firmwares = common.firmwares.map((fw) => ({
        enabled: fw.enabled !== false,
        label: fw.label || "",
        path: fw.path || "",
        address: fw.address || "",
      }));
    }
    if (job.poll_interval_sec) el("inp-poll-sec").value = job.poll_interval_sec;
    if (job.connect_debounce_count) el("inp-conn-debounce").value = job.connect_debounce_count;
    if (job.disconnect_debounce_count) el("inp-disc-debounce").value = job.disconnect_debounce_count;

    if (job.driver_config && typeof job.driver_config === "object") {
      state.driverValues[state.selectedDriverId] = {
        ...(state.driverValues[state.selectedDriverId] || {}),
        ...job.driver_config,
      };
    }

    renderDriverTabs();
    renderDriverForm();
    renderFirmwareTable();
    renderToolchainHint();
  }

  function setConfigLocked(locked) {
    el("config-rack").classList.toggle("is-locked", locked);
    const staticInputs = [
      "inp-mcu-model",
      "sel-protocol",
      "inp-speed-khz",
      "sel-erase-mode",
      "inp-poll-sec",
      "inp-conn-debounce",
      "inp-disc-debounce",
      "btn-upload-fw",
      "btn-add-fw-row",
      "chk-simulation-mode",
      "preset-select",
    ];
    for (const id of staticInputs) {
      const node = el(id);
      if (node) node.disabled = locked;
    }
    document.querySelectorAll(".chip-btn").forEach((b) => {
      b.disabled = locked;
    });
    renderDriverTabs();
    renderDriverForm();
    renderFirmwareTable();
  }

  // ---------------------------------------------------------------------------
  // Live Fixture Beacon, Pipeline, History, and Log Console Rendering
  // ---------------------------------------------------------------------------
  function applySnapshot(snap) {
    if (!snap) return;
    const wasRunning = state.running;
    state.running = Boolean(snap.running);
    state.phase = snap.phase || "idle";

    if (wasRunning !== state.running) {
      setConfigLocked(state.running);
    }

    el("btn-start-session").disabled = state.running;
    el("btn-stop-session").disabled = !state.running && state.phase !== "error";

    // Beacon Visual Phase Mapping
    const beacon = el("operator-beacon");
    beacon.className = "operator-beacon";
    let phaseTag = "空闲待命";
    if (state.phase === "waiting_connect") {
      beacon.classList.add("phase-waiting-connect");
      phaseTag = snap.simulation_mode ? "仿真监听中 · 等待靶机接入" : "自动监听中 · 等待 MCU 接入";
    } else if (state.phase === "flashing") {
      beacon.classList.add("phase-flashing");
      phaseTag = "正在执行擦除与多固件烧录 · 请保持接触稳定";
    } else if (state.phase === "waiting_disconnect") {
      if (snap.last_cycle_outcome === "fail") {
        beacon.classList.add("phase-fail-disconnect");
        phaseTag = "本片烧录失败 · 等待当前 MCU 断开";
      } else {
        beacon.classList.add("phase-pass-disconnect");
        phaseTag = "本片烧录完成 · 等待当前 MCU 断开";
      }
    } else if (state.phase === "error") {
      beacon.classList.add("phase-error");
      phaseTag = "驱动配置或工具链错误";
    } else {
      beacon.classList.add("phase-idle");
    }

    el("beacon-phase-label").textContent = phaseTag;
    el("beacon-headline").textContent = snap.status_message || "";
    el("beacon-probe-detail").textContent =
      snap.last_probe_detail ||
      "启动后系统将持续监测探针总线：识别 MCU 接入 → 自动执行擦除与多固件烧录 → 等待当前 MCU 断开 → 自动归位等待下一片。";

    const badge = el("beacon-target-badge");
    if (snap.current_target_id) {
      badge.textContent = `目标: ${snap.current_target_id}`;
      badge.hidden = false;
    } else {
      badge.hidden = true;
    }

    // 4-Step Pipeline Highlighting
    updatePipelineSteps(state.phase, snap.last_cycle_outcome);

    // Yield Metrics
    el("stat-total").textContent = String(snap.total_cycles ?? 0);
    el("stat-pass").textContent = String(snap.succeeded_count ?? 0);
    el("stat-fail").textContent = String(snap.failed_count ?? 0);
    el("stat-yield").textContent =
      (snap.total_cycles ?? 0) > 0 ? `${snap.yield_rate.toFixed(1)}%` : "--";

    // Cycle History Table
    renderHistory(snap.history || []);

    // Sync logs on initial snapshot or clear
    if (Array.isArray(snap.recent_logs) && el("log-terminal").dataset.initialized !== "1") {
      el("log-terminal").innerHTML = "";
      snap.recent_logs.forEach((entry) => appendLogEntry(entry));
      el("log-terminal").dataset.initialized = "1";
    }
  }

  function updatePipelineSteps(phase, lastOutcome) {
    const steps = document.querySelectorAll("#cycle-pipeline .pipe-step");
    steps.forEach((li) => {
      li.classList.remove("is-current", "is-done", "is-fault");
      const key = li.dataset.step;
      if (phase === "waiting_connect") {
        if (key === "connect") li.classList.add("is-current");
      } else if (phase === "flashing") {
        if (key === "connect") li.classList.add("is-done");
        if (key === "erase" || key === "flash") li.classList.add("is-current");
      } else if (phase === "waiting_disconnect") {
        if (key === "connect") li.classList.add("is-done");
        if (key === "erase" || key === "flash") {
          li.classList.add(lastOutcome === "fail" ? "is-fault" : "is-done");
        }
        if (key === "disconnect") li.classList.add("is-current");
      }
    });
  }

  function renderHistory(records) {
    const tbody = el("history-table-body");
    el("history-count-note").textContent = `共 ${records.length} 条记录`;
    if (!records.length) {
      tbody.innerHTML =
        '<tr class="empty-row"><td colspan="6">尚未烧录板卡。配置左侧参数并点击“开始自动烧录”后，每片 MCU 的烧录结果与耗时将在此逐条记录。</td></tr>';
      return;
    }

    tbody.innerHTML = "";
    const reversed = [...records].reverse();
    for (const rec of reversed) {
      const tr = document.createElement("tr");
      const tsShort = (rec.timestamp || "").split("T")[1]?.slice(0, 8) || rec.timestamp || "";
      const badgeClass = rec.success ? "badge-pass" : "badge-fail";
      const badgeText = rec.success ? "成功" : "失败";
      const targetNote = rec.target_id ? ` (${rec.target_id})` : "";
      tr.innerHTML = `
        <td class="mono-input">#${rec.cycle_id}</td>
        <td class="mono-input">${escapeHtml(tsShort)}</td>
        <td>${escapeHtml(rec.driver_id)} / ${escapeHtml(rec.mcu_model + targetNote)}</td>
        <td><span class="${badgeClass}">${badgeText}</span></td>
        <td class="num-col">${Number(rec.duration_sec).toFixed(2)}s</td>
        <td>${escapeHtml(rec.message || "")}</td>
      `;
      tbody.appendChild(tr);
    }
  }

  function appendLogEntry(entry) {
    if (!entry) return;
    const term = el("log-terminal");
    const row = document.createElement("div");
    row.className = `log-line log-lvl-${entry.level || "info"}`;
    const ts = document.createElement("span");
    ts.className = "log-ts";
    ts.textContent = entry.time || "";
    const msg = document.createElement("span");
    msg.textContent = entry.message || "";
    row.appendChild(ts);
    row.appendChild(msg);
    term.appendChild(row);
    term.scrollTop = term.scrollHeight;
  }

  function applySimulationStatus(sim) {
    if (!sim) return;
    state.simStatus = sim;
    const connected = Boolean(sim.target_connected);
    el("sim-status-label").textContent = connected
      ? `当前靶机状态：已接入 (${sim.target_id || "SIM-MCU"})`
      : "当前靶机状态：悬空未接入";
    el("btn-sim-connect").disabled = connected;
    el("btn-sim-disconnect").disabled = !connected;
    el("chk-sim-fault").checked = Boolean(sim.inject_next_fault);
  }

  // ---------------------------------------------------------------------------
  // Local Server Filesystem Browser Modal
  // ---------------------------------------------------------------------------
  async function openFsBrowser(initialPath, onPick) {
    state.fsCallback = onPick;
    el("fs-modal").hidden = false;
    await loadFsDirectory(initialPath || "");
  }

  async function loadFsDirectory(dirPath) {
    const listNode = el("fs-entry-list");
    listNode.textContent = "正在读取目录...";
    try {
      const resp = await fetch(`/api/fs/list?path=${encodeURIComponent(dirPath || "")}`);
      const data = await resp.json();
      if (!resp.ok) {
        if (dirPath) {
          await loadFsDirectory("");
          return;
        }
        listNode.textContent = data.detail || "无法读取目录";
        return;
      }
      el("inp-fs-current-path").value = data.current_path || "";
      state.fsParentPath = data.parent_path || "";
      listNode.innerHTML = "";

      for (const item of data.entries || []) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "fs-item";
        const nameSpan = document.createElement("span");
        nameSpan.textContent = item.is_dir ? `[目录] ${item.name}` : item.name;
        const kindSpan = document.createElement("span");
        kindSpan.className = "fs-item-kind";
        kindSpan.textContent = item.is_dir ? "打开" : formatBytes(item.size);
        btn.appendChild(nameSpan);
        btn.appendChild(kindSpan);
        btn.addEventListener("click", () => {
          if (item.is_dir) {
            loadFsDirectory(item.path);
          } else {
            el("fs-modal").hidden = true;
            if (state.fsCallback) state.fsCallback(item.path);
          }
        });
        listNode.appendChild(btn);
      }
      if (!(data.entries || []).length) {
        listNode.textContent = "当前目录为空";
      }
    } catch (err) {
      listNode.textContent = `目录读取失败: ${err}`;
    }
  }

  // ---------------------------------------------------------------------------
  // Presets Management
  // ---------------------------------------------------------------------------
  async function refreshProfiles(selectedName = "") {
    const resp = await fetch("/api/profiles");
    if (!resp.ok) return;
    const data = await resp.json();
    state.profiles = data.profiles || [];
    const sel = el("preset-select");
    sel.innerHTML = '<option value="">选择板卡预设...</option>';
    for (const p of state.profiles) {
      const opt = document.createElement("option");
      opt.value = p.name;
      opt.textContent = p.name;
      sel.appendChild(opt);
    }
    if (selectedName && state.profiles.some((p) => p.name === selectedName)) {
      sel.value = selectedName;
    }
    el("btn-delete-preset").hidden = !sel.value;
  }

  // ---------------------------------------------------------------------------
  // WebSocket Connection with Auto-Reconnect
  // ---------------------------------------------------------------------------
  function connectWebSocket() {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${window.location.host}/ws/events`);
    ws.addEventListener("open", () => {
      el("ws-indicator").classList.add("is-online");
    });
    ws.addEventListener("message", (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "init" || msg.type === "state_changed") {
          applySnapshot(msg.snapshot);
          if (msg.simulation) applySimulationStatus(msg.simulation);
        } else if (msg.type === "log") {
          appendLogEntry(msg.entry);
        } else if (msg.type === "simulation_changed") {
          applySimulationStatus(msg.simulation);
        }
      } catch (_err) {
        // ignore malformed frame
      }
    });
    ws.addEventListener("close", () => {
      el("ws-indicator").classList.remove("is-online");
      setTimeout(connectWebSocket, 1500);
    });
  }

  // ---------------------------------------------------------------------------
  // Helpers & Event Wiring
  // ---------------------------------------------------------------------------
  function syncSpeedChips(speedVal) {
    document.querySelectorAll(".chip-btn").forEach((btn) => {
      btn.classList.toggle("is-selected", Number(btn.dataset.speed) === speedVal);
    });
  }

  function formatBytes(bytes) {
    if (!bytes) return "0 B";
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1048576) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / 1048576).toFixed(2)} MB`;
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function bindEvents() {
    el("btn-dismiss-alert").addEventListener("click", () => {
      el("global-alert").hidden = true;
    });

    // Quick speed chips
    document.querySelectorAll(".chip-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (state.running) return;
        const val = Number(btn.dataset.speed);
        el("inp-speed-khz").value = String(val);
        syncSpeedChips(val);
      });
    });
    el("inp-speed-khz").addEventListener("input", () => {
      syncSpeedChips(Number(el("inp-speed-khz").value));
    });

    // Firmware rows & upload
    el("btn-add-fw-row").addEventListener("click", () => {
      state.firmwares.push({
        enabled: true,
        label: `固件 #${state.firmwares.length + 1}`,
        path: "",
        address: "",
      });
      renderFirmwareTable();
    });

    el("btn-upload-fw").addEventListener("click", () => {
      el("hidden-fw-upload").value = "";
      el("hidden-fw-upload").click();
    });

    el("hidden-fw-upload").addEventListener("change", async (ev) => {
      const files = Array.from(ev.target.files || []);
      if (!files.length) return;
      clearErrors();
      for (const file of files) {
        const fd = new FormData();
        fd.append("file", file);
        const resp = await fetch("/api/firmwares/upload", { method: "POST", body: fd });
        const data = await resp.json();
        if (!resp.ok) {
          showBanner(data.detail || "固件上传失败");
          return;
        }
        const emptySlot = state.firmwares.find((item) => !item.path.trim());
        const defaultAddr = data.requires_address ? "0x08000000" : "";
        if (emptySlot) {
          emptySlot.path = data.path;
          emptySlot.label = emptySlot.label || data.filename;
          if (!data.requires_address) emptySlot.address = "";
          else if (!emptySlot.address) emptySlot.address = defaultAddr;
        } else {
          state.firmwares.push({
            enabled: true,
            label: data.filename,
            path: data.path,
            address: defaultAddr,
          });
        }
      }
      renderFirmwareTable();
      showBanner(`已导入 ${files.length} 个固件文件至本地工作区`, "info");
    });

    // Simulation toggle & virtual bench buttons
    el("chk-simulation-mode").addEventListener("change", (ev) => {
      state.simulationEnabled = ev.target.checked;
      el("sim-bench-bar").hidden = !state.simulationEnabled;
    });

    el("btn-sim-connect").addEventListener("click", async () => {
      const resp = await fetch("/api/simulation/target", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "connect" }),
      });
      if (resp.ok) applySimulationStatus((await resp.json()).simulation);
    });

    el("btn-sim-disconnect").addEventListener("click", async () => {
      const resp = await fetch("/api/simulation/target", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "disconnect" }),
      });
      if (resp.ok) applySimulationStatus((await resp.json()).simulation);
    });

    el("chk-sim-fault").addEventListener("change", async (ev) => {
      const action = ev.target.checked ? "fault_on" : "fault_off";
      const resp = await fetch("/api/simulation/target", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action }),
      });
      if (resp.ok) applySimulationStatus((await resp.json()).simulation);
    });

    // Start / Stop / Reset Batch Session
    el("btn-start-session").addEventListener("click", async () => {
      clearErrors();
      const job = collectJobPayload();
      const resp = await fetch("/api/session/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job, simulation: state.simulationEnabled }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        showBanner(data.user_message || data.detail || "参数校验未通过", "error", data.field || "");
        return;
      }
      applySnapshot(data.snapshot);
      if (data.simulation) applySimulationStatus(data.simulation);
    });

    el("btn-stop-session").addEventListener("click", async () => {
      const resp = await fetch("/api/session/stop", { method: "POST" });
      if (resp.ok) {
        const data = await resp.json();
        applySnapshot(data.snapshot);
      }
    });

    el("btn-reset-stats").addEventListener("click", async () => {
      const resp = await fetch("/api/session/reset-stats", { method: "POST" });
      if (resp.ok) {
        el("log-terminal").innerHTML = "";
        const data = await resp.json();
        applySnapshot(data.snapshot);
      }
    });

    el("btn-clear-log-view").addEventListener("click", () => {
      el("log-terminal").innerHTML = "";
    });

    // Filesystem Modal
    el("btn-close-fs-modal").addEventListener("click", () => {
      el("fs-modal").hidden = true;
    });
    el("btn-fs-up").addEventListener("click", () => {
      loadFsDirectory(state.fsParentPath || "");
    });
    el("btn-fs-go").addEventListener("click", () => {
      loadFsDirectory(el("inp-fs-current-path").value.trim());
    });
    el("inp-fs-current-path").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") loadFsDirectory(el("inp-fs-current-path").value.trim());
    });

    // Presets
    el("preset-select").addEventListener("change", () => {
      const name = el("preset-select").value;
      el("btn-delete-preset").hidden = !name;
      const found = state.profiles.find((p) => p.name === name);
      if (found && found.job) {
        clearErrors();
        applyJobPayload(found.job);
        showBanner(`已加载预设方案 "${name}"`, "info");
      }
    });

    el("btn-save-preset").addEventListener("click", () => {
      el("inp-preset-name").value = el("preset-select").value || `${el("inp-mcu-model").value.trim()}-${state.selectedDriverId}`;
      el("preset-modal").hidden = false;
      el("inp-preset-name").focus();
    });

    el("btn-close-preset-modal").addEventListener("click", () => {
      el("preset-modal").hidden = true;
    });

    el("btn-confirm-save-preset").addEventListener("click", async () => {
      const name = el("inp-preset-name").value.trim();
      const job = collectJobPayload();
      const resp = await fetch("/api/profiles", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, job }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        showBanner(data.user_message || data.detail || "预设保存失败", "error", data.field || "");
        return;
      }
      el("preset-modal").hidden = true;
      await refreshProfiles(name);
      showBanner(`已保存预设方案 "${name}"`, "info");
    });

    el("btn-delete-preset").addEventListener("click", async () => {
      const name = el("preset-select").value;
      if (!name) return;
      await fetch(`/api/profiles/${encodeURIComponent(name)}`, { method: "DELETE" });
      await refreshProfiles("");
      showBanner(`已删除预设方案 "${name}"`, "info");
    });
  }

  async function init() {
    await bindEvents();
    const resp = await fetch("/api/drivers");
    const data = await resp.json();
    state.drivers = data.drivers || [];
    state.detectedTools = data.detected_tools || {};

    for (const drv of state.drivers) {
      ensureDriverDefaults(drv);
    }

    if (data.last_draft) {
      applyJobPayload(data.last_draft);
    } else {
      renderDriverTabs();
      renderDriverForm();
      renderFirmwareTable();
      renderToolchainHint();
    }

    await refreshProfiles();

    const sessResp = await fetch("/api/session");
    if (sessResp.ok) {
      const sess = await sessResp.json();
      if (sess.snapshot?.simulation_mode) {
        state.simulationEnabled = true;
        el("chk-simulation-mode").checked = true;
        el("sim-bench-bar").hidden = false;
      }
      applySnapshot(sess.snapshot);
      applySimulationStatus(sess.simulation);
    }

    connectWebSocket();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
