const state = {
  store: null,
  universes: [],
  defaults: null,
  strategy: "weekly_bo_52w",
  screenerResults: [],
  screenerStrategy: "weekly_bo_52w",
  screenerPrevDate: null,
  screenerNextDate: null,
  screenerSort: { col: "growth_pct", dir: -1 },
  backtestResult: null,
  tradesSort: { col: "entry_date", dir: -1 },
  modalCtx: null,
  modalTf: "daily",
  modalAllHistory: false,
  equityLogScale: false,
  dlPollTimer: null,
  hoverTimer: null,
  hoverHideTimer: null,
  hoverChartCache: new Map(),
  paperState: null,
  paperSubTab: "ptOverviewPanel",
  paperYearBasis: "fy",
  paperAutoPlayTimer: null,
  paperOrderCtx: null,
};

const fmtNum = (n, d = 2) =>
  n === null || n === undefined || Number.isNaN(n)
    ? "-"
    : Number(n).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });

const fmtInt = (n) =>
  n === null || n === undefined || Number.isNaN(n)
    ? "-"
    : Number(n).toLocaleString("en-IN");

async function apiGet(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

async function apiPost(url, body = {}) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

function getTheme() {
  return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
}

function getPlotlyThemeColors() {
  const isLight = getTheme() === "light";
  return {
    paperBg: isLight ? "#ffffff" : "#121826",
    plotBg: isLight ? "#ffffff" : "#121826",
    textCol: isLight ? "#0f172a" : "#e6edf7",
    gridCol: isLight ? "#e2e8f0" : "#1e293b",
    sliderBg: isLight ? "#f1f5f9" : "#0b0f17",
    sliderBorder: isLight ? "#cbd5e1" : "#263248",
  };
}

function applyTheme(theme) {
  const norm = theme === "light" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", norm);
  const btn = document.getElementById("btnThemeToggle");
  if (btn) btn.textContent = norm === "light" ? "🌙 Dark Mode" : "☀️ Light Mode";
  try {
    localStorage.setItem("swingbo_theme", norm);
  } catch (_) {}
  if (state.backtestResult) renderEquityCurve(state.backtestResult);
  if (state.paperState) {
    renderPaperEquityCharts();
    renderPaperMonthly();
    renderPaperYearly();
  }
  const modal = document.getElementById("chartModal");
  if (modal && !modal.classList.contains("hidden") && state.modalCtx) {
    renderModalChart();
  }
}

function initTabs() {
  const btns = document.querySelectorAll(".tab-btn");
  const sections = ["screenerTab", "backtestTab", "paperTab", "dhanProdTab", "dataTab"];
  btns.forEach((btn) => {
    btn.addEventListener("click", () => {
      btns.forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const target = btn.dataset.tab;
      sections.forEach((id) => {
        document.getElementById(id).classList.toggle("hidden", id !== target);
      });
      if (target === "backtestTab" && state.backtestResult) {
        Plotly.Plots.resize("equityChart");
      }
      if (target === "paperTab") {
        loadPaperState();
      } else {
        stopPaperAutoPlay();
      }
      if (target === "dhanProdTab") {
        loadDhanState();
      }
    });
  });
}

function applyStrategyDefaults(strat) {
  const map = state.defaults?.strategy_backtest_defaults;
  const d = map?.[strat];
  if (!d) return;
  const defPreset = d.preset || "opt2_dyn5_comp";
  document.getElementById("btPreset").value = defPreset;
  document.getElementById("scrPreset").value = defPreset;

  const uniSel = document.getElementById("globalUniverse");
  if (d.universe && Array.from(uniSel.options).some((o) => o.value === d.universe)) {
    uniSel.value = d.universe;
  }
  if (d.layer2_filter) {
    const sL2 = document.getElementById("scrLayer2");
    const bL2 = document.getElementById("btLayer2");
    if (sL2) sL2.value = d.layer2_filter;
    if (bL2) bL2.value = d.layer2_filter;
  }
  document.getElementById("btMaxCapital").value = d.max_capital;
  document.getElementById("btPerStock").value = d.per_stock_capital;
  document.getElementById("btSizingMode").value = d.sizing_mode || "equity_pct";
  document.getElementById("btEquityPct").value = d.equity_pct_per_stock ?? 2.0;
  toggleEquityPctVisibility();
  document.getElementById("btMaxPositions").value = d.max_open_positions;
  document.getElementById("btReinvest").checked = !!d.reinvest_profits;
  document.getElementById("btSlippage").value = d.slippage_pct;
  document.getElementById("btRankBy").value = d.rank_by;
  document.getElementById("btSlPct").value = d.stop_loss_pct;
  document.getElementById("btTpPct").value = d.take_profit_pct;
  document.getElementById("btEnableTsl").checked = !!d.enable_trailing_sl;
  document.getElementById("btTslPct").value = d.trailing_sl_pct;
  document.getElementById("btTslAct").value = d.trailing_activation_pct;
  document.getElementById("btTrailRef").value = d.trail_reference;
  document.getElementById("btBreakeven").value = d.breakeven_trigger_pct;
  document.getElementById("btSignalTiming").value = d.signal_timing;
  document.getElementById("btEntryMode").value = d.entry_price_mode;
  document.getElementById("btExitExec").value = d.exit_execution;
  document.getElementById("btFreshOnly").checked = !!d.fresh_breakout_only;
  document.getElementById("btApplyMcap").checked = !!d.apply_market_cap_filter;
  document.getElementById("btMinBreadth").value = d.min_market_breadth_pct ?? 0;

  if (state.store?.loaded && state.store.max_date) {
    setQuickBacktestRange(d.date_range_years);
    const sStart = document.getElementById("scrStartDate");
    const sEnd = document.getElementById("scrEndDate");
    if (!sStart.value) sStart.value = state.store.max_date;
    if (!sEnd.value) sEnd.value = state.store.max_date;
  }
  updateActiveOptionUI();
}

const BT_PRESETS = {
  opt1_fixed_1y: {
    sizing_mode: "fixed",
    per_stock_capital: 10000,
    max_open_positions: 30,
    reinvest_profits: true,
    stop_loss_pct: 14,
    take_profit_pct: 15000,
    enable_trailing_sl: true,
    trailing_sl_pct: 6,
    trailing_activation_pct: 8,
    trail_reference: "high",
    breakeven_trigger_pct: 0,
    exit_execution: "intraday",
  },
  opt2_dyn5_comp: {
    sizing_mode: "equity_pct",
    equity_pct_per_stock: 2.0,
    per_stock_capital: 10000,
    max_open_positions: 25,
    reinvest_profits: true,
    stop_loss_pct: 16,
    take_profit_pct: 15000,
    enable_trailing_sl: true,
    trailing_sl_pct: 10,
    trailing_activation_pct: 12,
    trail_reference: "high",
    breakeven_trigger_pct: 0,
    exit_execution: "intraday",
    layer2_filter: "inst_trend_obv",
  },
  opt2b_dyn3_pf: {
    sizing_mode: "equity_pct",
    equity_pct_per_stock: 3.33,
    per_stock_capital: 10000,
    max_open_positions: 30,
    reinvest_profits: true,
    stop_loss_pct: 16,
    take_profit_pct: 15000,
    enable_trailing_sl: true,
    trailing_sl_pct: 10,
    trailing_activation_pct: 12,
    trail_reference: "close",
    breakeven_trigger_pct: 0,
    exit_execution: "intraday",
  },
  opt_cons_1y: {
    sizing_mode: "fixed",
    per_stock_capital: 10000,
    max_open_positions: 30,
    reinvest_profits: true,
    stop_loss_pct: 8,
    take_profit_pct: 15000,
    enable_trailing_sl: true,
    trailing_sl_pct: 10,
    trailing_activation_pct: 15,
    trail_reference: "high",
    breakeven_trigger_pct: 10,
    exit_execution: "intraday",
  },
};

const PRESET_LABELS = {
  opt_cons_1y: "Conservative 1Y",
  opt1_fixed_1y: "Option #1 (Fixed ₹10k)",
  opt2_dyn5_comp: "Option #2 (Dynamic 2% + Inst Trend OBV)",
  opt2b_dyn3_pf: "Option #2b (Dynamic 3.33%)",
  default: "Strategy Default",
};

function updateActiveOptionUI() {
  const btSel = document.getElementById("btPreset");
  const scrSel = document.getElementById("scrPreset");
  const key = btSel.value || "opt2_dyn5_comp";
  if (scrSel.value !== key) scrSel.value = key;

  const sl = document.getElementById("btSlPct").value;
  const tp = document.getElementById("btTpPct").value;
  const tslOn = document.getElementById("btEnableTsl").checked;
  const tsl = document.getElementById("btTslPct").value;
  const act = document.getElementById("btTslAct").value;
  const be = document.getElementById("btBreakeven").value;
  const mp = document.getElementById("btMaxPositions").value || "30";
  const ex = document.getElementById("btExitExec").value === "intraday" ? "Intraday" : "Close";
  const l2Sel = document.getElementById("scrLayer2");
  const l2Val = l2Sel ? l2Sel.value : "none";
  const l2Label = l2Val !== "none" && l2Sel ? ` | L2: ${l2Sel.options[l2Sel.selectedIndex].text}` : "";
  const lbl = PRESET_LABELS[key] || "Custom";
  const tslTxt = tslOn ? `TSL ${tsl}%@${act}%` : "TSL Off";
  document.getElementById("scrActiveOptionPill").textContent =
    `${lbl} · SL ${sl}% | TP ${tp}% | ${tslTxt} | BE ${be}% | MP ${mp} | ${ex}${l2Label}`;
  const mpEl = document.getElementById("scrMaxOpenVal");
  if (mpEl) mpEl.textContent = mp;
}

function syncLayer2Filter(val) {
  const s = document.getElementById("scrLayer2");
  const b = document.getElementById("btLayer2");
  if (s && s.value !== val) s.value = val;
  if (b && b.value !== val) b.value = val;
  updateActiveOptionUI();
}

function applyBtPreset(key) {
  document.getElementById("btPreset").value = key;
  document.getElementById("scrPreset").value = key;
  if (key === "default") {
    applyStrategyDefaults(document.getElementById("globalStrategy").value);
    return;
  }
  const p = BT_PRESETS[key];
  if (!p) return;
  document.getElementById("btSizingMode").value = p.sizing_mode;
  if (p.equity_pct_per_stock !== undefined) {
    document.getElementById("btEquityPct").value = p.equity_pct_per_stock;
  }
  toggleEquityPctVisibility();
  document.getElementById("btPerStock").value = p.per_stock_capital;
  document.getElementById("btMaxPositions").value = p.max_open_positions;
  document.getElementById("btReinvest").checked = !!p.reinvest_profits;
  document.getElementById("btSlPct").value = p.stop_loss_pct;
  document.getElementById("btTpPct").value = p.take_profit_pct;
  document.getElementById("btEnableTsl").checked = !!p.enable_trailing_sl;
  document.getElementById("btTslPct").value = p.trailing_sl_pct;
  document.getElementById("btTslAct").value = p.trailing_activation_pct;
  document.getElementById("btTrailRef").value = p.trail_reference;
  document.getElementById("btBreakeven").value = p.breakeven_trigger_pct;
  document.getElementById("btExitExec").value = p.exit_execution;
  if (p.layer2_filter) {
    syncLayer2Filter(p.layer2_filter);
  }
  updateActiveOptionUI();
}

function toggleEquityPctVisibility() {
  const mode = document.getElementById("btSizingMode").value;
  document.getElementById("btEquityPctField").classList.toggle("hidden", mode !== "equity_pct");
}

function applyStrategyVisibility(applyDefaults = false) {
  const strat = document.getElementById("globalStrategy").value;
  state.strategy = strat;
  const isS1 = strat === "weekly_bo_52w";

  // Toggle Screener chips and dependent parameter inputs
  document.getElementById("chipsStrat1").classList.toggle("hidden", !isS1);
  document.getElementById("chipsStrat2").classList.toggle("hidden", isS1);
  document.querySelectorAll(".s1-param").forEach((el) => el.classList.toggle("hidden", !isS1));
  document.querySelectorAll(".s2-param").forEach((el) => el.classList.toggle("hidden", isS1));
  document.querySelectorAll(".s1-bt-only").forEach((el) => el.classList.toggle("hidden", !isS1));

  document.getElementById("screenerCardTitle").textContent = isS1
    ? "Cash Segment Filter Conditions (Strategy 1: 52W Weekly Breakout — All Must Pass)"
    : "Cash Segment Filter Conditions (Strategy 2: MTF 9-SMA(High) Crossover — All Must Pass)";

  document.getElementById("btConfigTitle").textContent = isS1
    ? "Backtest Configuration — Strategy 1: 52W Weekly Breakout"
    : "Backtest Configuration — Strategy 2: MTF 9-SMA(High) Crossover (Daily)";

  if (applyDefaults) {
    applyStrategyDefaults(strat);
  }

  // Reset screener table headers cleanly when strategy switches
  renderScreenerHeaders();
}

async function loadStatus() {
  const data = await apiGet("/api/status");
  state.store = data.store;
  state.universes = data.universes || [];
  state.defaults = data.defaults;

  renderUniverseSelect(data.universe_defs, data.universes);
  renderStoreStatus(data.store);
  renderDataTab(data.store, data.universes);

  const stratSel = document.getElementById("globalStrategy");
  try {
    const defVer = "20261223_prod_rec_v1";
    const curVer = localStorage.getItem("swingbo_defaults_v");
    if (curVer !== defVer) {
      localStorage.setItem("swingbo_defaults_v", defVer);
      localStorage.setItem("swingbo_strategy_v2", data.defaults?.strategy || "weekly_bo_52w");
    }
    const savedStrat = localStorage.getItem("swingbo_strategy_v2");
    if (savedStrat && Array.from(stratSel.options).some((o) => o.value === savedStrat)) {
      stratSel.value = savedStrat;
    } else if (data.defaults?.strategy) {
      stratSel.value = data.defaults.strategy;
    }
  } catch (_) {}

  applyStrategyVisibility(true);

  if (data.download && data.download.running) {
    showDownloadBanner(data.download);
    startDownloadPolling();
  }
}

function renderUniverseSelect(defs, universes) {
  const sel = document.getElementById("globalUniverse");
  const defUni = state.defaults?.universe || "ALL_NSE";
  const prev = sel.value || defUni;
  const countMap = {};
  (universes || []).forEach((u) => (countMap[u.key] = u.count));

  sel.innerHTML = "";
  Object.entries(defs || {}).forEach(([key, info]) => {
    const opt = document.createElement("option");
    opt.value = key;
    const cnt = countMap[key] ? ` (${countMap[key]})` : "";
    opt.textContent = `${info.label}${cnt}`;
    sel.appendChild(opt);
  });
  const optAll = document.createElement("option");
  optAll.value = "ALL_DOWNLOADED";
  optAll.textContent = `All Downloaded (${state.store?.symbols_count || 0})`;
  sel.appendChild(optAll);

  sel.value = Array.from(sel.options).some((o) => o.value === prev) ? prev : defUni;
}

async function resetAllScreensToDefaults() {
  const defStrat = state.defaults?.strategy || "weekly_bo_52w";
  const defUni = state.defaults?.universe || "ALL_NSE";
  const defYears = String(state.defaults?.history_years || 15);
  try {
    localStorage.setItem("swingbo_defaults_v", "20261223_prod_rec_v1");
    localStorage.setItem("swingbo_strategy_v2", defStrat);
  } catch (_) {}

  const stratSel = document.getElementById("globalStrategy");
  const uniSel = document.getElementById("globalUniverse");
  const histSel = document.getElementById("historyYears");
  if (stratSel) stratSel.value = defStrat;
  if (uniSel && Array.from(uniSel.options).some((o) => o.value === defUni)) uniSel.value = defUni;
  if (histSel) histSel.value = defYears;

  applyStrategyVisibility(true);
  applyBtPreset("opt2_dyn5_comp");
  syncLayer2Filter("inst_trend_obv");

  // Reset Screener controls to defaults
  const s1Def = state.defaults?.screener || {};
  const setVal = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
  const setChk = (id, v) => { const el = document.getElementById(id); if (el) el.checked = !!v; };
  setVal("scrBreakoutWeeks", s1Def.breakout_weeks ?? 52);
  setVal("scrMinMcap", s1Def.min_market_cap_cr ?? 500);
  setVal("scrDailyFast", s1Def.daily_sma_fast ?? 200);
  setVal("scrDailySlow", s1Def.daily_sma_slow ?? 400);
  setVal("scrWeeklyFast", s1Def.weekly_sma_fast ?? 200);
  setVal("scrWeeklySlow", s1Def.weekly_sma_slow ?? 400);
  setChk("scrWeekEndOnly", false);
  setChk("scrApplyExits", true);
  setChk("scrCapMaxOpen", true);
  setChk("scrIncludeMissingMcap", false);
  if (state.store?.max_date) {
    setVal("scrStartDate", state.store.max_date);
    setVal("scrEndDate", state.store.max_date);
  }
  updateActiveOptionUI();

  // Sync Paper Trading rules automatically to match Screener & Backtester defaults
  try {
    const activeRules = collectActiveRulesForPaper();
    const res = await apiPost("/api/paper/config", { config: activeRules });
    if (res?.ok) {
      state.paperState = res;
      renderPaperDashboard();
      populatePaperSettingsForm(res.config);
    }
    if (!state.dhanState?.live_armed) {
      const dRes = await apiPost("/api/dhan/strategy/lock", { strategy_config: activeRules });
      if (dRes?.ok) {
        state.dhanState = dRes;
        renderDhanDashboard();
      }
    }
  } catch (err) {
    console.warn("Paper/Dhan config reset sync warning:", err);
  }

  showToast("Reset Screener, Backtester & Paper Trading to defaults (Strat 1 · All NSE · Option #2 · Inst. Trend + OBV).");
}

function renderStoreStatus(st) {
  const dot = document.getElementById("storeDot");
  const txt = document.getElementById("storeStatusText");
  if (st.loaded) {
    dot.classList.add("ok");
    const san = st.sanitized && st.sanitized.symbols > 0 ? ` | Sanitized: ${st.sanitized.symbols} splits/ticks` : "";
    txt.textContent = `Local DB: ${st.symbols_count} stocks | ${st.min_date} to ${st.max_date}${san} (${st.load_time_ms} ms)`;
  } else {
    dot.classList.remove("ok");
    txt.textContent = "No local data — click Download All Data";
  }
}

function renderDataTab(st, universes) {
  const kpi = document.getElementById("dataKpiGrid");
  const meta = st.cache_meta || {};
  const san = st.sanitized || {};
  const sanSub = san.symbols > 0 ? `Auto-cleaned ${san.events} splits/ticks (${san.symbols} stocks)` : "Stored in Parquet";
  kpi.innerHTML = `
    <div class="kpi-card"><div class="kpi-label">Stocks Persisted</div><div class="kpi-value">${fmtInt(st.symbols_count)}</div><div class="kpi-sub">MCap available: ${fmtInt(st.mcap_available_count)}</div></div>
    <div class="kpi-card"><div class="kpi-label">Trading Days</div><div class="kpi-value">${fmtInt(st.dates_count)}</div><div class="kpi-sub">${st.min_date || "-"} → ${st.max_date || "-"}</div></div>
    <div class="kpi-card"><div class="kpi-label">Total OHLCV Rows</div><div class="kpi-value">${fmtInt(meta.total_ohlcv_rows || 0)}</div><div class="kpi-sub">${sanSub}</div></div>
    <div class="kpi-card"><div class="kpi-label">RAM Index Speed</div><div class="kpi-value">${st.load_time_ms} ms</div><div class="kpi-sub">Last Download: ${meta.last_download_at || "-"}</div></div>
  `;

  const body = document.getElementById("universesBody");
  body.innerHTML = (universes || [])
    .map(
      (u) => `
      <tr>
        <td><code>${u.key}</code></td>
        <td><strong>${u.label}</strong></td>
        <td>${fmtInt(u.count)}</td>
        <td>${u.source || "-"}</td>
        <td><button class="btn btn-sm btn-success" onclick="triggerDownload('${u.key}', 'full')">⬇ Download This Universe</button></td>
      </tr>`
    )
    .join("");
}

async function triggerDownload(universeOverride = null, mode = "full") {
  let uni = universeOverride || document.getElementById("globalUniverse").value;
  if (uni === "ALL_DOWNLOADED") uni = "NIFTY_500";
  const years = Number(document.getElementById("historyYears").value || 15);
  const res = await apiPost("/api/download/start", {
    universe: uni,
    history_years: years,
    mode,
  });
  if (!res.ok) {
    alert(res.message || "Download already running.");
    return;
  }
  showDownloadBanner(res.status);
  startDownloadPolling();
}

function showDownloadBanner(dl) {
  const banner = document.getElementById("downloadBanner");
  banner.classList.remove("hidden");
  document.getElementById("dlPhaseLabel").textContent = `[${(dl.phase || "").toUpperCase()}]`;
  document.getElementById("dlMessage").textContent = dl.message || "";
  const pct = Math.min(100, Math.max(0, dl.progress_pct || 0));
  document.getElementById("dlPctLabel").textContent = `${pct.toFixed(1)}% (${dl.elapsed_sec || 0}s)`;
  document.getElementById("dlProgressFill").style.width = `${pct}%`;
}

function startDownloadPolling() {
  if (state.dlPollTimer) clearInterval(state.dlPollTimer);
  state.dlPollTimer = setInterval(async () => {
    try {
      const res = await apiGet("/api/download/status");
      const dl = res.download;
      showDownloadBanner(dl);
      if (!dl.running) {
        clearInterval(state.dlPollTimer);
        state.dlPollTimer = null;
        await loadStatus();
        if (dl.phase === "done") {
          setTimeout(() => document.getElementById("downloadBanner").classList.add("hidden"), 4500);
        }
      }
    } catch (err) {
      console.error(err);
    }
  }, 900);
}

// ---------------- SCREENER ----------------
function setQuickScreenerRange(days) {
  if (!state.store || !state.store.max_date) return;
  const maxD = state.store.max_date;
  const minD = state.store.min_date;
  document.getElementById("scrEndDate").value = maxD;
  if (!days || days <= 0) {
    document.getElementById("scrStartDate").value = maxD;
    return;
  }
  const dt = new Date(maxD + "T00:00:00");
  dt.setDate(dt.getDate() - days);
  const s = dt.toISOString().slice(0, 10);
  document.getElementById("scrStartDate").value = s < minD ? minD : s;
}

function renderScreenerHeaders() {
  const head = document.getElementById("screenerHead");
  const cols = [
    ["symbol", "Symbol"],
    ["name", "Company"],
    ["status", "Status"],
    ["date", "Signal Date"],
    ["entry_date", "Entered Date"],
    ["entry_price", "Entry ₹ (Open)"],
    ["exit_date", "Exit / Latest Date"],
    ["exit_price", "Exit / Latest ₹"],
    ["holding_days", "Days"],
    ["growth_pct", "Gain %"],
    ["max_gain_pct", "Max Gain %"],
    ["exit_reason", "Exit Reason"],
    ["market_cap_cr", "MCap (₹ Cr)"],
  ];

  head.innerHTML =
    `<tr>` +
    cols.map(([k, label]) => `<th data-col="${k}">${label}</th>`).join("") +
    `<th>Chart</th><th>Paper</th></tr>`;

  head.querySelectorAll("th[data-col]").forEach((th) => {
    th.onclick = () => {
      const col = th.dataset.col;
      if (state.screenerSort.col === col) state.screenerSort.dir *= -1;
      else state.screenerSort = { col, dir: -1 };
      renderScreenerTable();
    };
  });
}

async function runScreener() {
  const btn = document.getElementById("btnRunScreener");
  btn.disabled = true;
  const strat = document.getElementById("globalStrategy").value;
  try {
    const startD = document.getElementById("scrStartDate").value || null;
    const endD = document.getElementById("scrEndDate").value || startD;
    const payload = {
      universe: document.getElementById("globalUniverse").value,
      strategy: strat,
      start_date: startD,
      end_date: endD,
      breakout_weeks: Number(document.getElementById("scrBreakoutWeeks").value || 52),
      min_market_cap_cr:
        strat === "mtf_sma9_high_cross"
          ? Number(document.getElementById("scrS2MinMcap").value || 500)
          : Number(document.getElementById("scrMinMcap").value || 300),
      daily_sma_fast: Number(document.getElementById("scrDailyFast").value || 200),
      daily_sma_slow: Number(document.getElementById("scrDailySlow").value || 400),
      weekly_sma_fast: Number(document.getElementById("scrWeeklyFast").value || 200),
      weekly_sma_slow: Number(document.getElementById("scrWeeklySlow").value || 400),
      require_week_end: document.getElementById("scrWeekEndOnly").checked,
      include_missing_mcap: document.getElementById("scrIncludeMissingMcap").checked,
      daily_sma_high_period: Number(document.getElementById("scrS2DailyP").value || 9),
      weekly_sma_high_period: Number(document.getElementById("scrS2WeeklyP").value || 9),
      monthly_sma_high_period: Number(document.getElementById("scrS2MonthlyP").value || 9),
      max_close_price: Number(document.getElementById("scrS2MaxPrice").value || 1000),
      apply_exits: document.getElementById("scrApplyExits").checked,
      stop_loss_pct: Number(document.getElementById("btSlPct").value || 14),
      take_profit_pct: Number(document.getElementById("btTpPct").value || 15000),
      enable_trailing_sl: document.getElementById("btEnableTsl").checked,
      trailing_sl_pct: Number(document.getElementById("btTslPct").value || 6),
      trailing_activation_pct: Number(document.getElementById("btTslAct").value || 8),
      trail_reference: document.getElementById("btTrailRef").value || "high",
      exit_execution: document.getElementById("btExitExec").value || "intraday",
      breakeven_trigger_pct: Number(document.getElementById("btBreakeven").value || 0),
      max_open_positions: document.getElementById("scrCapMaxOpen").checked
        ? Number(document.getElementById("btMaxPositions").value || 30)
        : 0,
      layer2_filter: document.getElementById("scrLayer2")?.value || "inst_trend_obv",
      max_capital: Number(document.getElementById("btMaxCapital").value || 100000),
      per_stock_capital: Number(document.getElementById("btPerStock").value || 10000),
    };
    const res = await apiPost("/api/screen", payload);
    if (!res.ok) {
      alert(res.error || "Screener failed");
      return;
    }
    state.screenerResults = res.results || [];
    state.screenerStrategy = res.strategy || strat;
    state.screenerPrevDate = res.prev_date || null;
    state.screenerNextDate = res.next_date || null;

    const btnPrev = document.getElementById("btnScrPrevDay");
    const btnNext = document.getElementById("btnScrNextDay");
    btnPrev.disabled = !state.screenerPrevDate;
    btnNext.disabled = !state.screenerNextDate;
    btnPrev.title = state.screenerPrevDate ? `Step back to ${state.screenerPrevDate}` : "At earliest trading day";
    btnNext.title = state.screenerNextDate ? `Step forward to ${state.screenerNextDate}` : "At latest trading day";

    const badge = document.getElementById("screenerSpeedBadge");
    badge.textContent = `Scanned ${res.evaluated_count} stocks in ${res.elapsed_ms} ms`;
    badge.classList.remove("hidden");

    const rangeTxt = res.start_date === res.end_date ? res.end_date : `${res.start_date} → ${res.end_date}`;
    const capTxt =
      res.max_open_positions > 0
        ? ` (${res.passed_count} taken, ${res.skipped_cap_count || 0} skipped by MP ${res.max_open_positions})`
        : "";
    const openSuffix = res.max_open_positions > 0 ? `/${res.max_open_positions}` : "";
    const sigCnt = res.max_open_positions > 0 ? (res.raw_signals_count ?? res.passed_count) : res.passed_count;
    document.getElementById("scrSummaryText").innerHTML =
      `${sigCnt} signals${capTxt} on ${rangeTxt} (Evaluated: ${res.evaluated_count}) &nbsp;·&nbsp; ` +
      `Trades: <strong>${res.total_trades}</strong> | ` +
      `<span class="pos">Pass: <strong>${res.passed_trades}</strong></span> | ` +
      `<span class="neg">Fail: <strong>${res.failed_trades}</strong></span> | ` +
      `Open: <strong>${res.open_count}${openSuffix}</strong>`;

    renderScreenerSummaryCards(res);
    renderScreenerHeaders();
    renderScreenerTable();
  } finally {
    btn.disabled = false;
  }
}

function renderScreenerSummaryCards(res) {
  const grid = document.getElementById("scrKpiGrid");
  const rows = res.results || [];
  if (!rows.length) {
    grid.classList.add("hidden");
    grid.innerHTML = "";
    return;
  }
  grid.classList.remove("hidden");

  const initCap = Number(document.getElementById("btMaxCapital").value || 100000);
  const perStock = Number(document.getElementById("btPerStock").value || 10000);
  const openSuffix = res.max_open_positions > 0 ? `/${res.max_open_positions}` : "";

  const closedRows = rows.filter((r) => r.status === "CLOSED" && r.growth_pct !== null && r.growth_pct !== undefined);
  const closedWins = closedRows.filter((r) => r.growth_pct > 0);
  const closedLosses = closedRows.filter((r) => r.growth_pct <= 0);

  const estPnl = rows.reduce((acc, r) => acc + ((r.growth_pct ?? 0) / 100.0) * perStock, 0);
  const estFinal = initCap + estPnl;
  const estRetPct = initCap > 0 ? (estPnl / initCap) * 100.0 : 0;
  const pnlCls = estPnl >= 0 ? "pos" : "neg";

  let rateLabel = "Avg Trade Ret";
  let rateVal = rows.length ? rows.reduce((a, r) => a + (r.growth_pct ?? 0), 0) / rows.length : 0;
  let rateSub = "Per taken trade";
  if (res.start_date && res.end_date && res.start_date < res.end_date) {
    const days = Math.max(1, (new Date(res.end_date) - new Date(res.start_date)) / 86400000);
    const yrs = days / 365.25;
    if (yrs >= 0.05 && estFinal > 0 && initCap > 0) {
      rateLabel = "Est. CAGR";
      rateVal = (Math.pow(estFinal / initCap, 1.0 / yrs) - 1.0) * 100.0;
      rateSub = `${Math.round(days)}d window`;
    }
  }
  const rateCls = rateVal >= 0 ? "pos" : "neg";

  const growths = rows.map((r) => r.growth_pct ?? 0);
  const worstRet = growths.length ? Math.min(...growths) : 0;
  const maxDdPct = res.max_drawdown_pct ?? 0;
  const maxDdAmt = res.max_drawdown ?? 0;

  const winRate = closedRows.length ? (closedWins.length / closedRows.length) * 100.0 : 0;
  const grossWinPct = closedWins.reduce((a, r) => a + r.growth_pct, 0);
  const grossLossPct = Math.abs(closedLosses.reduce((a, r) => a + r.growth_pct, 0));
  const profitFactor = grossLossPct > 0 ? grossWinPct / grossLossPct : grossWinPct > 0 ? 99.9 : 0;
  const avgWin = closedWins.length ? grossWinPct / closedWins.length : 0;
  const avgLoss = closedLosses.length ? closedLosses.reduce((a, r) => a + r.growth_pct, 0) / closedLosses.length : 0;
  const avgHold = closedRows.length
    ? closedRows.reduce((a, r) => a + (r.holding_days ?? 0), 0) / closedRows.length
    : 0;

  grid.innerHTML = `
    <div class="kpi-card"><div class="kpi-label">Est. Final Equity</div><div class="kpi-value ${pnlCls}">₹${fmtNum(estFinal)}</div><div class="kpi-sub">Initial: ₹${fmtInt(initCap)} (₹${fmtInt(perStock)}/slot)</div></div>
    <div class="kpi-card"><div class="kpi-label">Est. Net P&amp;L</div><div class="kpi-value ${pnlCls}">${estPnl >= 0 ? "+" : ""}₹${fmtNum(estPnl)}</div><div class="kpi-sub">Return: ${estRetPct >= 0 ? "+" : ""}${fmtNum(estRetPct)}%</div></div>
    <div class="kpi-card"><div class="kpi-label">${rateLabel}</div><div class="kpi-value ${rateCls}">${rateVal >= 0 ? "+" : ""}${fmtNum(rateVal)}%</div><div class="kpi-sub">${rateSub}</div></div>
    <div class="kpi-card"><div class="kpi-label">Max Drawdown</div><div class="kpi-value neg">-${fmtNum(maxDdPct)}%</div><div class="kpi-sub">₹${fmtNum(maxDdAmt)} | Worst: ${fmtNum(worstRet)}%</div></div>
    <div class="kpi-card"><div class="kpi-label">Trades (Pass / Fail)</div><div class="kpi-value">${fmtInt(res.total_trades)} <span style="font-size:12px;">(<span class="pos">${fmtInt(res.passed_trades)}</span>/<span class="neg">${fmtInt(res.failed_trades)}</span>)</span></div><div class="kpi-sub">Closed: ${res.closed_count} | Open: ${res.open_count}${openSuffix}</div></div>
    <div class="kpi-card"><div class="kpi-label">Win Rate (Closed)</div><div class="kpi-value">${fmtNum(winRate)}%</div><div class="kpi-sub">Win: ${closedWins.length} | Loss: ${closedLosses.length}</div></div>
    <div class="kpi-card"><div class="kpi-label">Profit Factor</div><div class="kpi-value">${fmtNum(profitFactor)}</div><div class="kpi-sub">Avg Hold: ${avgHold.toFixed(1)} days</div></div>
    <div class="kpi-card"><div class="kpi-label">Avg Win / Loss</div><div class="kpi-value"><span class="pos">+${fmtNum(avgWin)}%</span> / <span class="neg">${fmtNum(avgLoss)}%</span></div><div class="kpi-sub">Per closed trade</div></div>
    <div class="kpi-card"><div class="kpi-label">Screener Speed</div><div class="kpi-value pos">${res.elapsed_ms} ms</div><div class="kpi-sub">${res.evaluated_count} stocks scanned</div></div>
  `;
}

function matchesTradeStatusAndQuery(row, filterStatus, query) {
  if (query) {
    const symMatch = (row.symbol || "").toLowerCase().includes(query);
    const nameMatch = (row.name || "").toLowerCase().includes(query);
    if (!symMatch && !nameMatch) return false;
  }
  if (filterStatus === "ALL") return true;
  if (filterStatus === "OPEN" || filterStatus === "CLOSED") return (row.status || "OPEN") === filterStatus;
  return (row.exit_reason || "Open") === filterStatus;
}

function getFilteredScreenerRows() {
  const q = document.getElementById("scrSearch").value.trim().toLowerCase();
  const filterStatus = document.getElementById("scrFilterStatus")?.value || "ALL";
  return state.screenerResults.filter((r) => matchesTradeStatusAndQuery(r, filterStatus, q));
}

function renderScreenerTable() {
  const colSpan = 15;
  const rows = getFilteredScreenerRows();
  const { col, dir } = state.screenerSort;
  rows.sort((a, b) => {
    const va = a[col] ?? -Infinity;
    const vb = b[col] ?? -Infinity;
    if (typeof va === "string") return va.localeCompare(String(vb)) * dir;
    return (va - vb) * dir;
  });

  const body = document.getElementById("screenerBody");
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="${colSpan}" style="text-align:center; color:var(--text-muted); padding:24px;">No stocks matched all filters in this date range.</td></tr>`;
    return;
  }

  body.innerHTML = rows
    .map((r) => {
      const gCls = r.growth_pct === null || r.growth_pct === undefined ? "" : r.growth_pct >= 0 ? "pos" : "neg";
      const gTxt =
        r.growth_pct === null || r.growth_pct === undefined
          ? "-"
          : `${r.growth_pct >= 0 ? "+" : ""}${fmtNum(r.growth_pct)}%`;
      const maxGTxt =
        r.max_gain_pct === null || r.max_gain_pct === undefined
          ? "-"
          : `+${fmtNum(r.max_gain_pct)}%`;
      const entryDateTxt = r.entry_date ? `${r.entry_date}${r.entry_time ? ` <span style="color:var(--text-muted); font-size:10.5px;">${r.entry_time}</span>` : ""}` : "Pending";
      const entryPxTxt = r.entry_price !== null && r.entry_price !== undefined ? `₹${fmtNum(r.entry_price)}` : "-";
      const rawExitDate = r.exit_date || r.latest_date;
      const exitNoteAttr = r.exit_eval_note ? ` title="${String(r.exit_eval_note).replace(/"/g, "&quot;")}"` : "";
      const exitTimeCol = r.exit_verified ? "var(--green)" : "var(--text-muted)";
      const exitTimeMark = r.exit_verified ? "✓ " : "";
      const exitDateTxt = rawExitDate ? `${rawExitDate}${r.exit_time ? ` <span style="color:${exitTimeCol}; font-size:10.5px; font-weight:${r.exit_verified ? "700" : "400"};"${exitNoteAttr}>${exitTimeMark}${r.exit_time}</span>` : ""}` : "-";
      const exitPxTxt = r.exit_price !== null && r.exit_price !== undefined ? `₹${fmtNum(r.exit_price)}` : `₹${fmtNum(r.latest_price)}`;

      let reasonBadge = "badge-open";
      if (r.exit_reason === "Take Profit") reasonBadge = "badge-tp";
      else if (r.exit_reason === "Trailing SL" || r.exit_reason === "Breakeven SL") reasonBadge = "badge-tsl";
      else if (r.exit_reason === "Stop Loss") reasonBadge = "badge-sl";
      const adjTag = r.data_note ? `<span class="badge badge-info" title="${r.data_note}">Adj</span>` : "";

      return `
      <tr onclick="openScreenerChart('${r.symbol}', '${r.date}')">
        <td class="sym-hover-cell" onmouseenter="onSymbolHover(event, 'screener', '${r.symbol}', '${r.date}')" onmouseleave="scheduleHideHoverCard()"><strong>${r.symbol}</strong></td>
        <td title="${r.name}">${(r.name || "").slice(0, 22)}</td>
        <td><span class="badge ${r.status === "OPEN" ? "badge-open" : ""}">${r.status || "OPEN"}</span></td>
        <td>${r.date}</td>
        <td>${entryDateTxt}</td>
        <td><strong>${entryPxTxt}</strong></td>
        <td>${exitDateTxt}</td>
        <td>${exitPxTxt}</td>
        <td>${r.holding_days ?? 0}</td>
        <td class="${gCls}"><strong>${gTxt}</strong></td>
        <td class="pos">${maxGTxt}</td>
        <td><span class="badge ${reasonBadge}">${r.exit_reason || "Open"}</span>${adjTag}</td>
        <td>${r.market_cap_cr !== null ? fmtNum(r.market_cap_cr, 1) : "-"}</td>
        <td><button class="btn btn-sm btn-primary" onclick="event.stopPropagation(); openScreenerChart('${r.symbol}', '${r.date}')">📈 Chart</button></td>
        <td>${renderPaperRowBtn(r.symbol, r.date, r.prev_52w_high || 0, r.breakout_pct || 0)}</td>
      </tr>`;
    })
    .join("");
}

function getActiveChartSettings() {
  return {
    breakout_weeks: Number(document.getElementById("scrBreakoutWeeks").value || 52),
    daily_sma_fast: Number(document.getElementById("scrDailyFast").value || 200),
    daily_sma_slow: Number(document.getElementById("scrDailySlow").value || 400),
    weekly_sma_fast: Number(document.getElementById("scrWeeklyFast").value || 200),
    weekly_sma_slow: Number(document.getElementById("scrWeeklySlow").value || 400),
    daily_sma_high_period: Number(document.getElementById("scrS2DailyP").value || 9),
    weekly_sma_high_period: Number(document.getElementById("scrS2WeeklyP").value || 9),
    monthly_sma_high_period: Number(document.getElementById("scrS2MonthlyP").value || 9),
    sl_pct: Number(document.getElementById("btSlPct").value || 8),
    tp_pct: Number(document.getElementById("btTpPct").value || 15000),
    enable_tsl: document.getElementById("btEnableTsl").checked,
    tsl_pct: Number(document.getElementById("btTslPct").value || 10),
    tsl_act_pct: Number(document.getElementById("btTslAct").value || 15),
    be_pct: Number(document.getElementById("btBreakeven").value || 10),
    trail_ref: document.getElementById("btTrailRef").value || "high",
  };
}

function buildScreenerChartCtx(row) {
  return {
    symbol: row.symbol,
    name: row.name,
    strategy: state.screenerStrategy,
    breakout_date: row.date,
    entry_date: row.entry_date,
    entry_time: row.entry_time || null,
    entry_price: row.entry_price,
    exit_date: row.status === "CLOSED" ? row.exit_date : null,
    exit_time: row.status === "CLOSED" ? (row.exit_time || null) : null,
    exit_verified: row.status === "CLOSED" ? !!row.exit_verified : false,
    exit_eval_note: row.status === "CLOSED" ? (row.exit_eval_note || "") : "",
    exit_price: row.status === "CLOSED" ? row.exit_price : null,
    exit_reason: row.status === "CLOSED" ? row.exit_reason : null,
    initial_sl: row.initial_sl,
    tp_price: row.tp_price,
    sl_trail: row.sl_trail,
    latest_price: row.latest_price,
    close: row.close,
    market_cap_cr: row.market_cap_cr,
    growth_pct: row.growth_pct,
    pnl: row.growth_pct,
    return_pct: row.growth_pct,
    prev_52w_high: row.prev_52w_high || null,
    data_note: row.data_note || null,
    ...getActiveChartSettings(),
  };
}

function openScreenerChart(symbol, sigDate = "") {
  hideHoverCardNow();
  const row = state.screenerResults.find((r) => r.symbol === symbol && (!sigDate || r.date === sigDate));
  if (!row) return;
  openChartModal(buildScreenerChartCtx(row));
}

// ---------------- BACKTESTER ----------------
function setQuickBacktestRange(years) {
  document.querySelectorAll(".range-btn").forEach((b) => {
    b.classList.toggle("btn-primary", Number(b.dataset.years) === Number(years || 0));
  });
  if (!state.store || !state.store.max_date) return;
  const maxD = state.store.max_date;
  const minD = state.store.min_date;
  document.getElementById("btEndDate").value = maxD;
  if (!years || years <= 0) {
    document.getElementById("btStartDate").value = minD;
    return;
  }
  const dt = new Date(maxD + "T00:00:00");
  dt.setFullYear(dt.getFullYear() - years);
  const s = dt.toISOString().slice(0, 10);
  document.getElementById("btStartDate").value = s < minD ? minD : s;
}

async function runBacktest() {
  const btn = document.getElementById("btnRunBacktest");
  btn.disabled = true;
  const strat = document.getElementById("globalStrategy").value;
  try {
    const payload = {
      universe: document.getElementById("globalUniverse").value,
      strategy: strat,
      start_date: document.getElementById("btStartDate").value || null,
      end_date: document.getElementById("btEndDate").value || null,
      max_capital: Number(document.getElementById("btMaxCapital").value || 100000),
      per_stock_capital: Number(document.getElementById("btPerStock").value || 10000),
      sizing_mode: document.getElementById("btSizingMode").value || "fixed",
      equity_pct_per_stock: Number(document.getElementById("btEquityPct").value || 2.0),
      max_open_positions: Number(document.getElementById("btMaxPositions").value || 20),
      reinvest_profits: document.getElementById("btReinvest").checked,
      slippage_pct: Number(document.getElementById("btSlippage").value || 0),
      rank_by: document.getElementById("btRankBy").value,
      stop_loss_pct: Number(document.getElementById("btSlPct").value || 0),
      take_profit_pct: Number(document.getElementById("btTpPct").value || 0),
      enable_trailing_sl: document.getElementById("btEnableTsl").checked,
      trailing_sl_pct: Number(document.getElementById("btTslPct").value || 0),
      trailing_activation_pct: Number(document.getElementById("btTslAct").value || 0),
      trail_reference: document.getElementById("btTrailRef").value,
      breakeven_trigger_pct: Number(document.getElementById("btBreakeven").value || 0),
      signal_timing: document.getElementById("btSignalTiming").value,
      entry_price_mode: document.getElementById("btEntryMode").value,
      exit_execution: document.getElementById("btExitExec").value,
      fresh_breakout_only: document.getElementById("btFreshOnly").checked,
      apply_market_cap_filter: document.getElementById("btApplyMcap").checked,
      include_missing_mcap: document.getElementById("scrIncludeMissingMcap").checked,
      min_market_breadth_pct: Number(document.getElementById("btMinBreadth").value || 0),
      breakout_weeks: Number(document.getElementById("scrBreakoutWeeks").value || 52),
      min_market_cap_cr:
        strat === "mtf_sma9_high_cross"
          ? Number(document.getElementById("scrS2MinMcap").value || 500)
          : Number(document.getElementById("scrMinMcap").value || 300),
      daily_sma_fast: Number(document.getElementById("scrDailyFast").value || 200),
      daily_sma_slow: Number(document.getElementById("scrDailySlow").value || 400),
      weekly_sma_fast: Number(document.getElementById("scrWeeklyFast").value || 200),
      weekly_sma_slow: Number(document.getElementById("scrWeeklySlow").value || 400),
      daily_sma_high_period: Number(document.getElementById("scrS2DailyP").value || 9),
      weekly_sma_high_period: Number(document.getElementById("scrS2WeeklyP").value || 9),
      monthly_sma_high_period: Number(document.getElementById("scrS2MonthlyP").value || 9),
      max_close_price: Number(document.getElementById("scrS2MaxPrice").value || 1000),
      layer2_filter: document.getElementById("btLayer2")?.value || "inst_trend_obv",
    };

    const res = await apiPost("/api/backtest", payload);
    if (!res.ok) {
      alert(res.error || "Backtest error");
      return;
    }

    state.backtestResult = res;
    const badge = document.getElementById("btSpeedBadge");
    badge.textContent = `Simulated ${res.stocks_evaluated} stocks in ${res.elapsed_ms} ms`;
    badge.classList.remove("hidden");

    document.getElementById("btResultsSection").classList.remove("hidden");
    renderBacktestSummary(res);
    renderEquityCurve(res);
    renderTradesTable();
  } finally {
    btn.disabled = false;
  }
}

function renderBacktestSummary(res) {
  const s = res.summary;
  const pnlCls = s.total_pnl >= 0 ? "pos" : "neg";
  const cagrCls = s.cagr_pct >= 0 ? "pos" : "neg";
  const reasons = Object.entries(s.exit_reasons || {})
    .map(([k, v]) => `${k}: ${v}`)
    .join(" · ");
  const l2Tag = res.layer2_filter && res.layer2_filter !== "none" ? ` · L2: ${res.layer2_filter}` : "";

  document.getElementById("btRangeLabel").textContent = `${res.start_date} to ${res.end_date}${l2Tag} | ${reasons}`;
  document.getElementById("btKpiGrid").innerHTML = `
    <div class="kpi-card"><div class="kpi-label">Final Equity</div><div class="kpi-value ${pnlCls}">₹${fmtNum(s.final_equity)}</div><div class="kpi-sub">Initial: ₹${fmtInt(s.initial_capital)}</div></div>
    <div class="kpi-card"><div class="kpi-label">Net P&amp;L</div><div class="kpi-value ${pnlCls}">${s.total_pnl >= 0 ? "+" : ""}₹${fmtNum(s.total_pnl)}</div><div class="kpi-sub">Return: ${s.total_return_pct >= 0 ? "+" : ""}${fmtNum(s.total_return_pct)}%</div></div>
    <div class="kpi-card"><div class="kpi-label">CAGR</div><div class="kpi-value ${cagrCls}">${fmtNum(s.cagr_pct)}%</div><div class="kpi-sub">Annualized</div></div>
    <div class="kpi-card"><div class="kpi-label">Max Drawdown</div><div class="kpi-value neg">-${fmtNum(s.max_drawdown_pct)}%</div><div class="kpi-sub">₹${fmtNum(s.max_drawdown)}</div></div>
    <div class="kpi-card"><div class="kpi-label">Trades (Pass / Fail)</div><div class="kpi-value">${fmtInt(s.total_trades)} <span style="font-size:13px;">(<span class="pos">${fmtInt(s.passed_trades)}</span> / <span class="neg">${fmtInt(s.failed_trades)}</span>)</span></div><div class="kpi-sub">Closed: ${s.total_closed_trades} | Open: ${s.open_positions}</div></div>
    <div class="kpi-card"><div class="kpi-label">Win Rate</div><div class="kpi-value">${fmtNum(s.win_rate_pct)}%</div><div class="kpi-sub">Pass: ${s.passed_trades} | Fail: ${s.failed_trades}</div></div>
    <div class="kpi-card"><div class="kpi-label">Profit Factor</div><div class="kpi-value">${fmtNum(s.profit_factor)}</div><div class="kpi-sub">Avg Hold: ${s.avg_holding_days} days</div></div>
    <div class="kpi-card"><div class="kpi-label">Avg Win / Loss</div><div class="kpi-value"><span class="pos">+${fmtNum(s.avg_win_pct)}%</span> / <span class="neg">${fmtNum(s.avg_loss_pct)}%</span></div><div class="kpi-sub">Per closed trade</div></div>
    <div class="kpi-card"><div class="kpi-label">Backtest Speed</div><div class="kpi-value pos">${res.elapsed_ms} ms</div><div class="kpi-sub">${res.stocks_evaluated} stocks scanned</div></div>
  `;
}

function renderEquityCurve(res) {
  const ec = res.equity_curve || [];
  const dates = ec.map((p) => p.date);
  const eq = ec.map((p) => p.equity);
  const dd = ec.map((p) => p.drawdown_pct);

  const traces = [
    {
      type: "scatter",
      mode: "lines",
      x: dates,
      y: eq,
      name: "Portfolio Equity (₹)",
      line: { color: "#10b981", width: 2 },
      fill: "tozeroy",
      fillcolor: "rgba(16,185,129,0.12)",
      yaxis: "y",
    },
    {
      type: "scatter",
      mode: "lines",
      x: dates,
      y: dd,
      name: "Drawdown (%)",
      line: { color: "#ef4444", width: 1.3 },
      fill: "tozeroy",
      fillcolor: "rgba(239,68,68,0.18)",
      yaxis: "y2",
    },
  ];

  const th = getPlotlyThemeColors();
  const layout = {
    paper_bgcolor: th.paperBg,
    plot_bgcolor: th.plotBg,
    font: { color: th.textCol, size: 12 },
    margin: { l: 65, r: 24, t: 16, b: 28 },
    dragmode: false,
    xaxis: {
      gridcolor: th.gridCol,
      rangeslider: { visible: true, thickness: 0.08, bgcolor: th.sliderBg, bordercolor: th.sliderBorder },
    },
    yaxis: {
      domain: [0.3, 1.0],
      gridcolor: th.gridCol,
      title: state.equityLogScale ? "Equity (₹, Log)" : "Equity (₹)",
      type: state.equityLogScale ? "log" : "linear",
      fixedrange: true,
    },
    yaxis2: { domain: [0.0, 0.24], gridcolor: th.gridCol, title: "DD %", fixedrange: true },
    legend: { orientation: "h", y: 1.06, x: 0 },
  };
  Plotly.newPlot("equityChart", traces, layout, {
    responsive: true,
    scrollZoom: false,
    doubleClick: false,
    modeBarButtonsToRemove: ["zoom2d", "pan2d", "select2d", "lasso2d", "zoomIn2d", "zoomOut2d", "autoScale2d", "resetScale2d"],
  });
}

function renderTradesTable() {
  if (!state.backtestResult) return;
  const filterStatus = document.getElementById("btFilterStatus").value;
  const q = document.getElementById("btSearch").value.trim().toLowerCase();

  let trades = (state.backtestResult.trades || []).filter((t) => matchesTradeStatusAndQuery(t, filterStatus, q));

  const { col, dir } = state.tradesSort;
  trades.sort((a, b) => {
    const va = a[col] ?? "";
    const vb = b[col] ?? "";
    if (typeof va === "string") return va.localeCompare(String(vb)) * dir;
    return (va - vb) * dir;
  });

  document.getElementById("btTradeCountLabel").textContent = `Showing ${trades.length} trades`;

  const body = document.getElementById("tradesBody");
  if (!trades.length) {
    body.innerHTML = `<tr><td colspan="17" style="text-align:center; color:var(--text-muted); padding:20px;">No trades match filter.</td></tr>`;
    return;
  }

  body.innerHTML = trades
    .map((t) => {
      const pnlCls = t.pnl >= 0 ? "pos" : "neg";
      let badgeCls = "badge-open";
      if (t.exit_reason === "Take Profit") badgeCls = "badge-tp";
      else if (t.exit_reason === "Trailing SL" || t.exit_reason === "Breakeven SL") badgeCls = "badge-tsl";
      else if (t.exit_reason === "Stop Loss") badgeCls = "badge-sl";

      const adjTag = t.data_note ? `<span class="badge badge-info" title="${t.data_note}">Adj</span>` : "";

      return `
      <tr onclick="openTradeChart('${t.symbol}', '${t.breakout_date}', '${t.entry_date}')">
        <td class="sym-hover-cell" onmouseenter="onSymbolHover(event, 'trade', '${t.symbol}', '${t.breakout_date}', '${t.entry_date}')" onmouseleave="scheduleHideHoverCard()"><strong>${t.symbol}</strong></td>
        <td><span class="badge ${t.status === "OPEN" ? "badge-open" : ""}">${t.status}</span></td>
        <td>${t.breakout_date}</td>
        <td>${t.prev_52w_high > 0 ? "₹" + fmtNum(t.prev_52w_high) : "-"}</td>
        <td>${t.entry_date}${t.entry_time ? ` <span style="color:var(--text-muted); font-size:10.5px;">${t.entry_time}</span>` : ""}</td>
        <td><strong>₹${fmtNum(t.entry_price)}</strong></td>
        <td>${t.exit_date}${t.exit_time ? ` <span style="color:var(--text-muted); font-size:10.5px;">${t.exit_time}</span>` : ""}</td>
        <td>₹${fmtNum(t.exit_price)}</td>
        <td>${t.shares}</td>
        <td>₹${fmtNum(t.invested, 0)}</td>
        <td class="${pnlCls}"><strong>${t.pnl >= 0 ? "+" : ""}₹${fmtNum(t.pnl)}</strong></td>
        <td class="${pnlCls}"><strong>${t.return_pct >= 0 ? "+" : ""}${fmtNum(t.return_pct)}%</strong></td>
        <td class="pos">+${fmtNum(t.max_gain_pct)}%</td>
        <td>${t.holding_days}</td>
        <td><span class="badge ${badgeCls}">${t.exit_reason}</span>${adjTag}</td>
        <td><button class="btn btn-sm btn-primary" onclick="event.stopPropagation(); openTradeChart('${t.symbol}', '${t.breakout_date}', '${t.entry_date}')">📈 Chart</button></td>
        <td>${renderPaperRowBtn(t.symbol, t.breakout_date, t.prev_52w_high || 0, t.breakout_pct || 0)}</td>
      </tr>`;
    })
    .join("");
}

function buildTradeChartCtx(t) {
  return {
    symbol: t.symbol,
    strategy: state.backtestResult?.strategy || state.strategy,
    breakout_date: t.breakout_date,
    entry_date: t.entry_date,
    entry_time: t.entry_time || null,
    entry_price: t.entry_price,
    exit_date: t.exit_date,
    exit_time: t.exit_time || null,
    exit_price: t.exit_price,
    initial_sl: t.initial_sl,
    tp_price: t.tp_price,
    prev_52w_high: t.prev_52w_high,
    exit_reason: t.exit_reason,
    pnl: t.pnl,
    return_pct: t.return_pct,
    sl_trail: t.sl_trail,
    data_note: t.data_note || null,
    ...getActiveChartSettings(),
  };
}

function openTradeChart(symbol, breakoutDate, entryDate) {
  hideHoverCardNow();
  const t = (state.backtestResult?.trades || []).find(
    (x) => x.symbol === symbol && x.breakout_date === breakoutDate && x.entry_date === entryDate
  );
  if (!t) return;
  openChartModal(buildTradeChartCtx(t));
}

// ---------------- CHART POPUP MODAL ----------------
function buildMaxChartUrl(ctx) {
  const qs = new URLSearchParams();
  if (ctx.strategy) qs.set("strategy", ctx.strategy);
  if (ctx.breakout_date) qs.set("breakout_date", ctx.breakout_date);
  if (ctx.entry_date) qs.set("entry_date", ctx.entry_date);
  if (ctx.entry_price !== undefined && ctx.entry_price !== null) qs.set("entry_price", String(ctx.entry_price));
  if (ctx.exit_date) qs.set("exit_date", ctx.exit_date);
  if (ctx.exit_price !== undefined && ctx.exit_price !== null) qs.set("exit_price", String(ctx.exit_price));
  if (ctx.initial_sl) qs.set("initial_sl", String(ctx.initial_sl));
  if (ctx.tp_price) qs.set("tp_price", String(ctx.tp_price));
  if (ctx.prev_52w_high) qs.set("prev_52w_high", String(ctx.prev_52w_high));
  if (ctx.exit_reason) qs.set("exit_reason", ctx.exit_reason);
  if (ctx.pnl !== undefined && ctx.pnl !== null) qs.set("pnl", String(ctx.pnl));
  if (ctx.return_pct !== undefined && ctx.return_pct !== null) qs.set("return_pct", String(ctx.return_pct));
  if (ctx.growth_pct !== undefined && ctx.growth_pct !== null) qs.set("growth_pct", String(ctx.growth_pct));
  qs.set("breakout_weeks", String(ctx.breakout_weeks || 52));
  qs.set("daily_sma_fast", String(ctx.daily_sma_fast || 200));
  qs.set("daily_sma_slow", String(ctx.daily_sma_slow || 400));
  qs.set("weekly_sma_fast", String(ctx.weekly_sma_fast || 200));
  qs.set("weekly_sma_slow", String(ctx.weekly_sma_slow || 400));
  qs.set("daily_sma_high_period", String(ctx.daily_sma_high_period || 9));
  qs.set("weekly_sma_high_period", String(ctx.weekly_sma_high_period || 9));
  qs.set("monthly_sma_high_period", String(ctx.monthly_sma_high_period || 9));
  if (ctx.sl_pct !== undefined) qs.set("sl_pct", String(ctx.sl_pct));
  if (ctx.tp_pct !== undefined) qs.set("tp_pct", String(ctx.tp_pct));
  if (ctx.enable_tsl !== undefined) qs.set("enable_tsl", ctx.enable_tsl ? "1" : "0");
  if (ctx.tsl_pct !== undefined) qs.set("tsl_pct", String(ctx.tsl_pct));
  if (ctx.tsl_act_pct !== undefined) qs.set("tsl_act_pct", String(ctx.tsl_act_pct));
  if (ctx.be_pct !== undefined) qs.set("be_pct", String(ctx.be_pct));
  if (ctx.trail_ref) qs.set("trail_ref", String(ctx.trail_ref));
  return `/chart/${encodeURIComponent(ctx.symbol)}?${qs.toString()}`;
}

function setModalTfButtons(tf) {
  document.getElementById("btnTfDaily").classList.toggle("btn-primary", tf === "daily");
  document.getElementById("btnTfWeekly").classList.toggle("btn-primary", tf === "weekly");
  document.getElementById("btnTfMonthly").classList.toggle("btn-primary", tf === "monthly");
}

async function openChartModal(ctx) {
  state.modalCtx = ctx;
  state.modalTf = "daily";
  state.modalAllHistory = false;

  if (ctx.sl_trail) {
    try {
      localStorage.setItem(`swingbo_trail_${ctx.symbol}_${ctx.breakout_date}`, JSON.stringify(ctx.sl_trail));
    } catch (_) {}
  }

  setModalTfButtons("daily");
  document.getElementById("btnAllHistory").classList.remove("btn-primary");
  document.getElementById("modalMaxLink").href = buildMaxChartUrl(ctx);
  document.getElementById("modalTvLink").href =
    `https://www.tradingview.com/chart/?symbol=NSE%3A${encodeURIComponent(ctx.symbol)}`;

  document.getElementById("chartModalBox").classList.remove("maximized");
  document.getElementById("chartModal").classList.remove("is-maximized");
  const maxBtn = document.getElementById("btnModalMaximize");
  if (maxBtn) maxBtn.textContent = "⛶ Maximize";
  document.getElementById("chartModal").classList.remove("hidden");
  await renderModalChart();
}

async function renderModalChart() {
  const ctx = state.modalCtx;
  if (!ctx) return;

  const params = new URLSearchParams({
    strategy: ctx.strategy || state.strategy,
    timeframe: state.modalTf,
    all_history: state.modalAllHistory ? "true" : "false",
    breakout_weeks: String(ctx.breakout_weeks || 52),
    daily_sma_fast: String(ctx.daily_sma_fast || 200),
    daily_sma_slow: String(ctx.daily_sma_slow || 400),
    weekly_sma_fast: String(ctx.weekly_sma_fast || 200),
    weekly_sma_slow: String(ctx.weekly_sma_slow || 400),
    daily_sma_high_period: String(ctx.daily_sma_high_period || 9),
    weekly_sma_high_period: String(ctx.weekly_sma_high_period || 9),
    monthly_sma_high_period: String(ctx.monthly_sma_high_period || 9),
  });
  if (ctx.breakout_date) params.set("breakout_date", ctx.breakout_date);
  if (ctx.exit_date) params.set("exit_date", ctx.exit_date);

  const data = await apiGet(`/api/chart-data/${encodeURIComponent(ctx.symbol)}?${params.toString()}`);

  document.getElementById("modalTitleText").textContent = `${data.symbol} — ${data.name || data.symbol}`;
  document.getElementById("modalBreakoutBadge").textContent = `Signal Day: ${ctx.breakout_date || "-"}`;

  const metaParts = [
    `<span>MCap: <strong>${data.market_cap_cr ? "₹" + fmtNum(data.market_cap_cr, 1) + " Cr" : "N/A"}</strong></span>`,
    `<span>Sector: <strong>${data.sector || "-"}</strong></span>`,
  ];
  if (ctx.prev_52w_high) metaParts.push(`<span>52W Level: <strong>₹${fmtNum(ctx.prev_52w_high)}</strong></span>`);
  if (ctx.entry_date && ctx.entry_price !== null && ctx.entry_price !== undefined) {
    const et = ctx.entry_time ? ` ${ctx.entry_time}` : "";
    metaParts.push(`<span>Entry: <strong>${ctx.entry_date}${et} @ ₹${fmtNum(ctx.entry_price)}</strong></span>`);
  }
  const { initialSl, tpPrice } = window.computeEntrySlTslLines(data, ctx);
  if (initialSl) metaParts.push(`<span>SL: <strong class="neg">₹${fmtNum(initialSl)}</strong></span>`);
  if (tpPrice) metaParts.push(`<span>Target: <strong style="color:var(--cyan);">₹${fmtNum(tpPrice)}</strong></span>`);
  if (ctx.growth_pct !== undefined && ctx.growth_pct !== null && !ctx.exit_date) {
    const cls = ctx.growth_pct >= 0 ? "pos" : "neg";
    metaParts.push(`<span>Growth from Entry: <strong class="${cls}">${ctx.growth_pct >= 0 ? "+" : ""}${fmtNum(ctx.growth_pct)}%</strong></span>`);
  }
  if (ctx.exit_date) {
    const xt = ctx.exit_time ? ` ${ctx.exit_time}` : "";
    const xtNote = ctx.exit_eval_note ? ` — ${ctx.exit_eval_note}` : "";
    metaParts.push(`<span title="${String(xtNote).replace(/"/g, "&quot;")}">Exit: <strong>${ctx.exit_date}${xt} @ ₹${fmtNum(ctx.exit_price)} (${ctx.exit_reason})</strong></span>`);
  }
  if (ctx.pnl !== undefined && ctx.pnl !== null) {
    const cls = ctx.pnl >= 0 ? "pos" : "neg";
    metaParts.push(`<span>P&amp;L: <strong class="${cls}">${ctx.pnl >= 0 ? "+" : ""}₹${fmtNum(ctx.pnl)} (${fmtNum(ctx.return_pct)}%)</strong></span>`);
  }
  const adjNote = ctx.data_note || (data.sanitized_events && data.sanitized_events.length ? data.sanitized_events.map((e) => e.note).join("; ") : "");
  if (adjNote) metaParts.push(`<span>Data Adj: <strong style="color:var(--cyan);">${adjNote}</strong></span>`);
  if (data.layer2 && window.formatLayer2MetaHtml) {
    const l2Html = window.formatLayer2MetaHtml(data.layer2);
    if (l2Html) metaParts.push(`<span style="flex-basis:100%; margin-top:2px;">${l2Html}</span>`);
  }
  document.getElementById("modalMetaBar").innerHTML = metaParts.join("");

  ctx.all_history = state.modalAllHistory;
  window.renderSwingChart("popupChartDiv", data, ctx);
}

// ---------------- SYMBOL HOVER MINI-CHART ----------------
function hideHoverCardNow() {
  if (state.hoverTimer) {
    clearTimeout(state.hoverTimer);
    state.hoverTimer = null;
  }
  if (state.hoverHideTimer) {
    clearTimeout(state.hoverHideTimer);
    state.hoverHideTimer = null;
  }
  document.getElementById("symbolHoverCard").classList.add("hidden");
}

function scheduleHideHoverCard() {
  if (state.hoverTimer) {
    clearTimeout(state.hoverTimer);
    state.hoverTimer = null;
  }
  if (state.hoverHideTimer) clearTimeout(state.hoverHideTimer);
  state.hoverHideTimer = setTimeout(() => {
    document.getElementById("symbolHoverCard").classList.add("hidden");
  }, 160);
}

function onSymbolHover(ev, kind, symbol, breakoutDate = "", entryDate = "") {
  if (state.hoverHideTimer) {
    clearTimeout(state.hoverHideTimer);
    state.hoverHideTimer = null;
  }
  if (state.hoverTimer) clearTimeout(state.hoverTimer);

  const cell = ev.currentTarget;
  const rect = cell.getBoundingClientRect();

  state.hoverTimer = setTimeout(async () => {
    let ctx = null;
    if (kind === "screener") {
      const row = state.screenerResults.find((r) => r.symbol === symbol && (!breakoutDate || r.date === breakoutDate));
      if (row) ctx = buildScreenerChartCtx(row);
    } else if (kind === "paper_open" || kind === "paper_closed" || kind === "paper_order") {
      const pKind = kind === "paper_open" ? "open" : kind === "paper_closed" ? "closed" : "order";
      ctx = buildPaperChartCtx(pKind, symbol, breakoutDate);
    } else {
      const t = (state.backtestResult?.trades || []).find(
        (x) => x.symbol === symbol && x.breakout_date === breakoutDate && x.entry_date === entryDate
      );
      if (t) ctx = buildTradeChartCtx(t);
    }
    if (!ctx) return;
    await showSymbolHoverCard(rect, ctx);
  }, 160);
}

async function showSymbolHoverCard(anchorRect, ctx) {
  const card = document.getElementById("symbolHoverCard");
  const cardW = 470;
  const cardH = 325;
  let left = anchorRect.right + 12;
  if (left + cardW > window.innerWidth - 12) {
    left = Math.max(12, anchorRect.left - cardW - 12);
  }
  let top = anchorRect.top - 40;
  if (top + cardH > window.innerHeight - 12) {
    top = Math.max(12, window.innerHeight - cardH - 12);
  }
  top = Math.max(12, top);
  card.style.left = `${left}px`;
  card.style.top = `${top}px`;

  const params = new URLSearchParams({
    strategy: ctx.strategy || state.strategy,
    timeframe: "daily",
    bars_before: "70",
    bars_after: "45",
    breakout_weeks: String(ctx.breakout_weeks || 52),
    daily_sma_fast: String(ctx.daily_sma_fast || 200),
    daily_sma_slow: String(ctx.daily_sma_slow || 400),
    weekly_sma_fast: String(ctx.weekly_sma_fast || 200),
    weekly_sma_slow: String(ctx.weekly_sma_slow || 400),
    daily_sma_high_period: String(ctx.daily_sma_high_period || 9),
    weekly_sma_high_period: String(ctx.weekly_sma_high_period || 9),
    monthly_sma_high_period: String(ctx.monthly_sma_high_period || 9),
  });
  if (ctx.breakout_date) params.set("breakout_date", ctx.breakout_date);
  if (ctx.exit_date) params.set("exit_date", ctx.exit_date);

  const cacheKey = `${ctx.symbol}?${params.toString()}`;
  let data = state.hoverChartCache.get(cacheKey);
  if (!data) {
    data = await apiGet(`/api/chart-data/${encodeURIComponent(ctx.symbol)}?${params.toString()}`);
    state.hoverChartCache.set(cacheKey, data);
  }

  document.getElementById("hoverCardTitle").textContent = `${data.symbol} — ${(data.name || data.symbol).slice(0, 28)}`;
  document.getElementById("hoverCardBadge").textContent = `Signal: ${ctx.breakout_date || "-"}`;

  const { initialSl, slTrail } = window.computeEntrySlTslLines(data, ctx);
  const lastTsl = slTrail.length ? slTrail[slTrail.length - 1][1] : null;
  const parts = [];
  if (data.market_cap_cr) parts.push(`<span>MCap: <strong>₹${fmtNum(data.market_cap_cr, 0)} Cr</strong></span>`);
  if (ctx.entry_date && ctx.entry_price !== null && ctx.entry_price !== undefined) {
    const et = ctx.entry_time ? ` ${ctx.entry_time}` : "";
    parts.push(`<span>Entry: <strong>${ctx.entry_date}${et} @ ₹${fmtNum(ctx.entry_price)}</strong></span>`);
  }
  if (initialSl) parts.push(`<span>SL: <strong class="neg">₹${fmtNum(initialSl)}</strong></span>`);
  if (lastTsl && (!initialSl || Math.abs(lastTsl - initialSl) > 0.05)) {
    parts.push(`<span>TSL: <strong style="color:#fdba74;">₹${fmtNum(lastTsl)}</strong></span>`);
  }
  if (ctx.exit_date) {
    const pCls = (ctx.pnl ?? 0) >= 0 ? "pos" : "neg";
    const xt = ctx.exit_time ? ` ${ctx.exit_time}` : "";
    parts.push(`<span>Exit: <strong>${ctx.exit_date}${xt} @ ₹${fmtNum(ctx.exit_price)} (${ctx.exit_reason})</strong></span>`);
    parts.push(`<span>P&amp;L: <strong class="${pCls}">${ctx.pnl >= 0 ? "+" : ""}₹${fmtNum(ctx.pnl)} (${fmtNum(ctx.return_pct)}%)</strong></span>`);
  } else if (ctx.growth_pct !== undefined && ctx.growth_pct !== null) {
    const gCls = ctx.growth_pct >= 0 ? "pos" : "neg";
    parts.push(`<span>Latest: <strong>₹${fmtNum(ctx.latest_price)}</strong></span>`);
    parts.push(`<span>Growth: <strong class="${gCls}">${ctx.growth_pct >= 0 ? "+" : ""}${fmtNum(ctx.growth_pct)}%</strong></span>`);
  }

  document.getElementById("hoverCardMeta").innerHTML = parts.join("");
  card.classList.remove("hidden");
  window.renderSwingChart("hoverCardChart", data, ctx, { compact: true });
}

function downloadCsv(filename, rows) {
  if (!rows.length) return;
  const keys = Object.keys(rows[0]).filter((k) => k !== "sl_trail");
  const lines = [keys.join(",")];
  rows.forEach((r) => {
    lines.push(
      keys
        .map((k) => {
          const val = r[k] ?? "";
          const s = String(val).replace(/"/g, '""');
          return s.includes(",") ? `"${s}"` : s;
        })
        .join(",")
    );
  });
  const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
}

function bindCollapseToggle(btnId, bodyId, showLabel, hideLabel) {
  const btn = document.getElementById(btnId);
  const body = document.getElementById(bodyId);
  if (!btn || !body) return;
  btn.addEventListener("click", () => {
    const collapsed = body.classList.toggle("hidden");
    btn.textContent = collapsed ? showLabel : hideLabel;
  });
}

// Wire events
window.addEventListener("DOMContentLoaded", () => {
  try {
    applyTheme(localStorage.getItem("swingbo_theme") || "dark");
  } catch (_) {
    applyTheme("dark");
  }
  const themeBtn = document.getElementById("btnThemeToggle");
  if (themeBtn) {
    themeBtn.onclick = () => applyTheme(getTheme() === "light" ? "dark" : "light");
  }
  const jumpTradeBtn = document.getElementById("btnJumpToTrading");
  if (jumpTradeBtn) {
    jumpTradeBtn.onclick = () => jumpToPaperSubTab("ptOverviewPanel");
  }

  initTabs();
  bindCollapseToggle("btnToggleScreenerCard", "screenerFilterBody", "▼ Show Filters", "▲ Hide Filters");
  bindCollapseToggle("btnToggleBtCard", "btConfigBody", "▼ Show Config", "▲ Hide Config");
  applyStrategyVisibility();
  loadStatus();

  document.getElementById("btnGlobalResetDefaults")?.addEventListener("click", resetAllScreensToDefaults);

  document.getElementById("globalStrategy").onchange = () => {
    try {
      localStorage.setItem("swingbo_strategy_v2", document.getElementById("globalStrategy").value);
    } catch (_) {}
    applyStrategyVisibility(true);
  };

  document.getElementById("btnDownloadFull").onclick = () => triggerDownload(null, "full");
  document.getElementById("btnDownloadQuick").onclick = () => triggerDownload(null, "incremental");
  document.getElementById("btnCancelDownload").onclick = () => apiPost("/api/download/cancel");
  document.getElementById("btnRefreshUniverses").onclick = async () => {
    await apiPost("/api/universes/refresh");
    await loadStatus();
  };

  document.getElementById("btnRunScreener").onclick = runScreener;
  document.querySelectorAll(".scr-range-btn").forEach((b) => {
    b.onclick = () => {
      setQuickScreenerRange(Number(b.dataset.days));
      runScreener();
    };
  });
  document.getElementById("btnScrPrevDay").onclick = () => {
    if (!state.screenerPrevDate) return;
    document.getElementById("scrStartDate").value = state.screenerPrevDate;
    document.getElementById("scrEndDate").value = state.screenerPrevDate;
    runScreener();
  };
  document.getElementById("btnScrNextDay").onclick = () => {
    if (!state.screenerNextDate) return;
    document.getElementById("scrStartDate").value = state.screenerNextDate;
    document.getElementById("scrEndDate").value = state.screenerNextDate;
    runScreener();
  };
  const hoverCardEl = document.getElementById("symbolHoverCard");
  hoverCardEl.addEventListener("mouseenter", () => {
    if (state.hoverHideTimer) {
      clearTimeout(state.hoverHideTimer);
      state.hoverHideTimer = null;
    }
  });
  hoverCardEl.addEventListener("mouseleave", scheduleHideHoverCard);

  document.getElementById("scrFilterStatus").onchange = renderScreenerTable;
  document.getElementById("scrSearch").oninput = renderScreenerTable;
  document.getElementById("btnScrVerifyExits")?.addEventListener("click", verifyScreenerIntradayExits);
  document.getElementById("btnExportScreenerCsv").onclick = () =>
    downloadCsv("swing_bo_61_screener.csv", getFilteredScreenerRows());

  document.getElementById("btnRunBacktest").onclick = runBacktest;
  document.getElementById("btnEquityLogScale").onclick = (e) => {
    state.equityLogScale = !state.equityLogScale;
    e.target.classList.toggle("btn-primary", state.equityLogScale);
    if (state.backtestResult) renderEquityCurve(state.backtestResult);
  };
  document.getElementById("btPreset").onchange = (e) => applyBtPreset(e.target.value);
  document.getElementById("scrPreset").onchange = (e) => applyBtPreset(e.target.value);
  document.getElementById("scrLayer2").onchange = (e) => syncLayer2Filter(e.target.value);
  document.getElementById("btLayer2").onchange = (e) => syncLayer2Filter(e.target.value);
  ["btSlPct", "btTpPct", "btEnableTsl", "btTslPct", "btTslAct", "btBreakeven", "btMaxPositions", "btExitExec"].forEach((id) => {
    document.getElementById(id).addEventListener("change", updateActiveOptionUI);
  });
  document.getElementById("btSizingMode").onchange = toggleEquityPctVisibility;
  document.getElementById("btFilterStatus").onchange = renderTradesTable;
  document.getElementById("btSearch").oninput = renderTradesTable;
  document.getElementById("btnExportTradesCsv").onclick = () =>
    downloadCsv("swing_bo_61_backtest_trades.csv", state.backtestResult?.trades || []);

  document.querySelectorAll("#tradesTable thead th[data-col]").forEach((th) => {
    th.onclick = () => {
      const col = th.dataset.col;
      if (state.tradesSort.col === col) state.tradesSort.dir *= -1;
      else state.tradesSort = { col, dir: -1 };
      renderTradesTable();
    };
  });

  document.querySelectorAll(".range-btn").forEach((b) => {
    b.onclick = () => setQuickBacktestRange(Number(b.dataset.years));
  });

  // Modal controls
  document.getElementById("btnCloseModal").onclick = () => {
    document.getElementById("chartModal").classList.add("hidden");
    document.getElementById("chartModal").classList.remove("is-maximized");
    document.getElementById("chartModalBox").classList.remove("maximized");
  };
  document.getElementById("chartModal").onclick = (e) => {
    if (e.target.id === "chartModal") {
      document.getElementById("chartModal").classList.add("hidden");
      document.getElementById("chartModal").classList.remove("is-maximized");
      document.getElementById("chartModalBox").classList.remove("maximized");
    }
  };
  document.getElementById("btnZoomIn").onclick = () => window.zoomSwingChart("popupChartDiv", 0.65);
  document.getElementById("btnZoomOut").onclick = () => window.zoomSwingChart("popupChartDiv", 1.55);
  document.getElementById("btnZoomYIn").onclick = () => window.zoomSwingChartY("popupChartDiv", 0.65);
  document.getElementById("btnZoomYOut").onclick = () => window.zoomSwingChartY("popupChartDiv", 1.55);
  document.getElementById("btnZoomYReset").onclick = () => window.zoomSwingChartY("popupChartDiv", 0);
  document.getElementById("btnZoomReset").onclick = () => window.zoomSwingChart("popupChartDiv", 0);
  document.getElementById("btnModalMaximize").onclick = (e) => {
    const box = document.getElementById("chartModalBox");
    const backdrop = document.getElementById("chartModal");
    const isMax = box.classList.toggle("maximized");
    backdrop.classList.toggle("is-maximized", isMax);
    e.target.textContent = isMax ? "🗗 Restore" : "⛶ Maximize";
    setTimeout(() => Plotly.Plots.resize("popupChartDiv"), 60);
  };
  document.getElementById("btnTfDaily").onclick = () => {
    state.modalTf = "daily";
    setModalTfButtons("daily");
    renderModalChart();
  };
  document.getElementById("btnTfWeekly").onclick = () => {
    state.modalTf = "weekly";
    setModalTfButtons("weekly");
    renderModalChart();
  };
  document.getElementById("btnTfMonthly").onclick = () => {
    state.modalTf = "monthly";
    setModalTfButtons("monthly");
    renderModalChart();
  };
  document.getElementById("btnAllHistory").onclick = (e) => {
    state.modalAllHistory = !state.modalAllHistory;
    e.target.classList.toggle("btn-primary", state.modalAllHistory);
    renderModalChart();
  };

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      document.getElementById("chartModal").classList.add("hidden");
      document.getElementById("chartModal").classList.remove("is-maximized");
      document.getElementById("chartModalBox").classList.remove("maximized");
      document.getElementById("paperOrderModal").classList.add("hidden");
    }
  });

  wirePaperTradingEvents();
  loadPaperState();
  wireDhanProdEvents();
  loadDhanState();
});

// ---------------- PAPER TRADING & REPLAY ----------------
function showToast(msg, isError = false) {
  const existing = document.getElementById("swingPoToast");
  if (existing) existing.remove();
  const el = document.createElement("div");
  el.id = "swingPoToast";
  el.className = "po-toast" + (isError ? " error" : "");
  el.textContent = msg;
  document.body.appendChild(el);
  setTimeout(() => {
    if (el.parentNode) el.remove();
  }, 4200);
}

function getPaperSymbolState(symbol) {
  const act = state.paperState?.active_symbols;
  if (!act) return null;
  if ((act.open || []).includes(symbol)) return "open";
  if ((act.pending || []).includes(symbol)) return "pending";
  return null;
}

function renderPaperRowBtn(symbol, signalDate, prev52 = 0, boPct = 0) {
  const st = getPaperSymbolState(symbol);
  if (st === "open") {
    return `<button type="button" class="btn btn-sm btn-paper-open" title="Already OPEN in Paper Trading — click to view" onclick="event.stopPropagation(); jumpToPaperSubTab('ptOpenPanel')">✓ Open</button>`;
  }
  if (st === "pending") {
    return `<button type="button" class="btn btn-sm btn-paper-pending" title="Queued PENDING in Paper Trading — click to view" onclick="event.stopPropagation(); jumpToPaperSubTab('ptOrdersPanel')">⏳ Queued</button>`;
  }
  const safeSym = String(symbol).replace(/'/g, "\\'");
  const safeDate = String(signalDate || "").replace(/'/g, "\\'");
  return `<button type="button" class="btn btn-sm btn-paper-row" title="Place manual paper order for ${symbol} (signal ${signalDate})" onclick="event.stopPropagation(); openPaperOrderModal('${safeSym}', '${safeDate}', ${Number(prev52) || 0}, ${Number(boPct) || 0})">📝 Trade</button>`;
}

function refreshRowPaperButtons() {
  if (state.screenerResults.length) renderScreenerTable();
  if (state.backtestResult) renderTradesTable();
}

function jumpToPaperSubTab(subTabId) {
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === "paperTab"));
  ["screenerTab", "backtestTab", "paperTab", "dhanProdTab", "dataTab"].forEach((id) => {
    document.getElementById(id).classList.toggle("hidden", id !== "paperTab");
  });
  switchPaperSubTab(subTabId);
  loadPaperState();
}

function jumpToDhanTab() {
  stopPaperAutoPlay();
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === "dhanProdTab"));
  ["screenerTab", "backtestTab", "paperTab", "dhanProdTab", "dataTab"].forEach((id) => {
    document.getElementById(id).classList.toggle("hidden", id !== "dhanProdTab");
  });
  loadDhanState();
}

function switchPaperSubTab(subTabId) {
  state.paperSubTab = subTabId;
  document.querySelectorAll("#paperSubTabs .sub-tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.ptab === subTabId);
  });
  document.querySelectorAll(".pt-panel").forEach((p) => {
    p.classList.toggle("hidden", p.id !== subTabId);
  });
  if (state.paperState) {
    setTimeout(() => {
      if (subTabId === "ptOverviewPanel") {
        Plotly.Plots.resize("paperEquityChart");
        Plotly.Plots.resize("paperOverviewMonthlyChart");
      } else if (subTabId === "ptMonthlyPanel") {
        Plotly.Plots.resize("paperMonthlyChart");
      } else if (subTabId === "ptYearlyPanel") {
        Plotly.Plots.resize("paperYearlyChart");
      }
    }, 50);
  }
}

function collectActiveRulesForPaper() {
  const strat = document.getElementById("globalStrategy").value;
  return {
    universe: document.getElementById("globalUniverse").value,
    strategy: strat,
    preset: document.getElementById("btPreset").value || "opt2_dyn5_comp",
    max_capital: Number(document.getElementById("btMaxCapital").value || 100000),
    per_stock_capital: Number(document.getElementById("btPerStock").value || 10000),
    sizing_mode: document.getElementById("btSizingMode").value || "fixed",
    equity_pct_per_stock: Number(document.getElementById("btEquityPct").value || 2.0),
    max_open_positions: Number(document.getElementById("btMaxPositions").value || 25),
    reinvest_profits: document.getElementById("btReinvest").checked,
    slippage_pct: Number(document.getElementById("btSlippage").value || 0),
    rank_by: document.getElementById("btRankBy").value || "breakout_pct",
    stop_loss_pct: Number(document.getElementById("btSlPct").value || 14),
    take_profit_pct: Number(document.getElementById("btTpPct").value || 15000),
    enable_trailing_sl: document.getElementById("btEnableTsl").checked,
    trailing_sl_pct: Number(document.getElementById("btTslPct").value || 6),
    trailing_activation_pct: Number(document.getElementById("btTslAct").value || 8),
    trail_reference: document.getElementById("btTrailRef").value || "high",
    breakeven_trigger_pct: Number(document.getElementById("btBreakeven").value || 0),
    signal_timing: document.getElementById("btSignalTiming").value || "daily_live",
    entry_price_mode: document.getElementById("btEntryMode").value || "next_open",
    exit_execution: document.getElementById("btExitExec").value || "intraday",
    fresh_breakout_only: document.getElementById("btFreshOnly").checked,
    apply_market_cap_filter: document.getElementById("btApplyMcap").checked,
    include_missing_mcap: document.getElementById("scrIncludeMissingMcap").checked,
    min_market_breadth_pct: Number(document.getElementById("btMinBreadth").value || 0),
    breakout_weeks: Number(document.getElementById("scrBreakoutWeeks").value || 52),
    min_market_cap_cr:
      strat === "mtf_sma9_high_cross"
        ? Number(document.getElementById("scrS2MinMcap").value || 500)
        : Number(document.getElementById("scrMinMcap").value || 500),
    daily_sma_fast: Number(document.getElementById("scrDailyFast").value || 200),
    daily_sma_slow: Number(document.getElementById("scrDailySlow").value || 400),
    weekly_sma_fast: Number(document.getElementById("scrWeeklyFast").value || 200),
    weekly_sma_slow: Number(document.getElementById("scrWeeklySlow").value || 400),
    daily_sma_high_period: Number(document.getElementById("scrS2DailyP").value || 9),
    weekly_sma_high_period: Number(document.getElementById("scrS2WeeklyP").value || 9),
    monthly_sma_high_period: Number(document.getElementById("scrS2MonthlyP").value || 9),
    max_close_price: Number(document.getElementById("scrS2MaxPrice").value || 1000),
    layer2_filter: document.getElementById("scrLayer2")?.value || "inst_trend_obv",
  };
}

function populatePaperSettingsForm(cfg) {
  if (!cfg) return;
  document.getElementById("ptCfgMaxCapital").value = cfg.max_capital ?? 100000;
  document.getElementById("ptCfgPerStock").value = cfg.per_stock_capital ?? 10000;
  document.getElementById("ptCfgSizingMode").value = cfg.sizing_mode || "fixed";
  document.getElementById("ptCfgEquityPct").value = cfg.equity_pct_per_stock ?? 2.0;
  document.getElementById("ptCfgMaxPos").value = cfg.max_open_positions ?? 25;
  document.getElementById("ptCfgSlippage").value = cfg.slippage_pct ?? 0;
  document.getElementById("ptCfgSl").value = cfg.stop_loss_pct ?? 14;
  document.getElementById("ptCfgTp").value = cfg.take_profit_pct ?? 15000;
  document.getElementById("ptCfgTsl").value = cfg.trailing_sl_pct ?? 6;
  document.getElementById("ptCfgTslAct").value = cfg.trailing_activation_pct ?? 8;
  document.getElementById("ptCfgTrailRef").value = cfg.trail_reference || "high";
  document.getElementById("ptCfgBe").value = cfg.breakeven_trigger_pct ?? 0;
  document.getElementById("ptCfgEntryMode").value = cfg.entry_price_mode || "next_open";
  document.getElementById("ptCfgExitExec").value = cfg.exit_execution || "intraday";
  document.getElementById("ptCfgEnableTsl").checked = !!cfg.enable_trailing_sl;
  document.getElementById("ptCfgGttEnabled").checked = cfg.gtt_enabled !== false;
  document.getElementById("ptCfgGttWebhook").value = cfg.gtt_push_webhook_url || "";
  const viEl = document.getElementById("ptCfgVerifyIntraday");
  if (viEl) viEl.checked = cfg.verify_intraday_exits !== false;
  document.getElementById("ptCfgReinvest").checked = !!cfg.reinvest_profits;

  const ch = cfg.charges || {};
  document.getElementById("ptChgBrokPct").value = ch.brokerage_pct ?? 0;
  document.getElementById("ptChgBrokCap").value = ch.brokerage_cap ?? 0;
  document.getElementById("ptChgBrokFlat").value = ch.brokerage_flat ?? 0;
  document.getElementById("ptChgDp").value = ch.dp_charge_sell ?? 15.34;
  document.getElementById("ptChgSttBuy").value = ch.stt_buy_pct ?? 0.1;
  document.getElementById("ptChgSttSell").value = ch.stt_sell_pct ?? 0.1;
  document.getElementById("ptChgExch").value = ch.exchange_txn_pct ?? 0.00297;
  document.getElementById("ptChgSebi").value = ch.sebi_pct ?? 0.0001;
  document.getElementById("ptChgStamp").value = ch.stamp_duty_buy_pct ?? 0.015;
  document.getElementById("ptChgGst").value = ch.gst_pct ?? 18.0;
  document.getElementById("ptChgStcg").value = ch.stcg_tax_pct ?? 20.0;
  document.getElementById("ptChgLtcg").value = ch.ltcg_tax_pct ?? 12.5;
  document.getElementById("ptChgLtcgEx").value = ch.ltcg_exemption ?? 125000;
  document.getElementById("ptChgApplyEx").checked = ch.apply_ltcg_exemption !== false;
}

function readPaperSettingsForm() {
  return {
    max_capital: Number(document.getElementById("ptCfgMaxCapital").value || 100000),
    per_stock_capital: Number(document.getElementById("ptCfgPerStock").value || 10000),
    sizing_mode: document.getElementById("ptCfgSizingMode").value || "fixed",
    equity_pct_per_stock: Number(document.getElementById("ptCfgEquityPct").value || 2.0),
    max_open_positions: Number(document.getElementById("ptCfgMaxPos").value || 25),
    slippage_pct: Number(document.getElementById("ptCfgSlippage").value || 0),
    stop_loss_pct: Number(document.getElementById("ptCfgSl").value || 0),
    take_profit_pct: Number(document.getElementById("ptCfgTp").value || 0),
    enable_trailing_sl: document.getElementById("ptCfgEnableTsl").checked,
    gtt_enabled: document.getElementById("ptCfgGttEnabled").checked,
    gtt_push_webhook_url: (document.getElementById("ptCfgGttWebhook").value || "").trim(),
    verify_intraday_exits: document.getElementById("ptCfgVerifyIntraday")?.checked !== false,
    trailing_sl_pct: Number(document.getElementById("ptCfgTsl").value || 0),
    trailing_activation_pct: Number(document.getElementById("ptCfgTslAct").value || 0),
    trail_reference: document.getElementById("ptCfgTrailRef").value || "high",
    breakeven_trigger_pct: Number(document.getElementById("ptCfgBe").value || 0),
    entry_price_mode: document.getElementById("ptCfgEntryMode").value || "next_open",
    exit_execution: document.getElementById("ptCfgExitExec").value || "intraday",
    reinvest_profits: document.getElementById("ptCfgReinvest").checked,
    auto_trade: document.getElementById("ptAutoTradeToggle").checked,
    charges: {
      brokerage_pct: Number(document.getElementById("ptChgBrokPct").value || 0),
      brokerage_cap: Number(document.getElementById("ptChgBrokCap").value || 0),
      brokerage_flat: Number(document.getElementById("ptChgBrokFlat").value || 0),
      dp_charge_sell: Number(document.getElementById("ptChgDp").value || 0),
      stt_buy_pct: Number(document.getElementById("ptChgSttBuy").value || 0),
      stt_sell_pct: Number(document.getElementById("ptChgSttSell").value || 0),
      exchange_txn_pct: Number(document.getElementById("ptChgExch").value || 0),
      sebi_pct: Number(document.getElementById("ptChgSebi").value || 0),
      stamp_duty_buy_pct: Number(document.getElementById("ptChgStamp").value || 0),
      gst_pct: Number(document.getElementById("ptChgGst").value || 0),
      stcg_tax_pct: Number(document.getElementById("ptChgStcg").value || 20),
      ltcg_tax_pct: Number(document.getElementById("ptChgLtcg").value || 12.5),
      ltcg_exemption: Number(document.getElementById("ptChgLtcgEx").value || 125000),
      apply_ltcg_exemption: document.getElementById("ptChgApplyEx").checked,
    },
  };
}

async function loadPaperState() {
  try {
    const data = await apiGet("/api/paper/state");
    if (!data.ok) return;
    state.paperState = data;
    renderPaperDashboard();
    refreshRowPaperButtons();
  } catch (err) {
    console.error("Failed to load paper state:", err);
  }
}

function renderPaperDashboard() {
  const st = state.paperState;
  if (!st) return;
  const s = st.summary || {};
  const cfg = st.config || {};

  // Tab badge count
  const badge = document.getElementById("paperTabBadge");
  const activeCnt = (s.open_positions || 0) + (s.pending_orders || 0);
  badge.textContent = String(activeCnt);
  badge.classList.toggle("hidden", activeCnt <= 0);

  // Mode pill
  const isReplay = st.mode === "replay";
  const dot = document.getElementById("paperModeDot");
  dot.classList.toggle("ok", !isReplay);
  dot.classList.toggle("replay", isReplay);
  document.getElementById("paperModeText").textContent = isReplay
    ? `REPLAY · ${st.current_date || "-"}`
    : `LIVE · ${st.current_date || "-"}`;

  document.getElementById("btnPaperLiveMode").classList.toggle("btn-primary", !isReplay);
  document.getElementById("btnPaperReplayMode").classList.toggle("btn-primary", isReplay);
  document.getElementById("ptAutoTradeToggle").checked = !!cfg.auto_trade;

  // Replay default date inputs
  const repStart = document.getElementById("ptReplayStart");
  const repEnd = document.getElementById("ptReplayEnd");
  if (!repStart.value && st.db_max_date) {
    const dt = new Date(st.db_max_date + "T00:00:00");
    dt.setDate(dt.getDate() - 35);
    const sDef = dt.toISOString().slice(0, 10);
    repStart.value = st.replay_start_date || (st.db_min_date && sDef < st.db_min_date ? st.db_min_date : sDef);
  }
  if (!repEnd.value && st.db_max_date) {
    repEnd.value = st.replay_end_date || st.db_max_date;
  }

  // Step buttons enabled/disabled
  const canStep = !!st.next_date;
  document.getElementById("btnPaperStep1").disabled = !canStep;
  document.getElementById("btnPaperStep5").disabled = !canStep;
  document.getElementById("btnPaperFastForward").disabled = !canStep;
  document.getElementById("btnPaperAutoPlay").disabled = !canStep && !state.paperAutoPlayTimer;
  if (!canStep) stopPaperAutoPlay();

  // Rules strip
  const tslTxt = cfg.enable_trailing_sl ? `TSL ${cfg.trailing_sl_pct}%@${cfg.trailing_activation_pct}% (${cfg.trail_reference})` : "TSL Off";
  const szTxt = cfg.sizing_mode === "equity_pct" ? `${cfg.equity_pct_per_stock}% Eq` : `₹${fmtInt(cfg.per_stock_capital)} Fixed`;
  const ch = cfg.charges || {};
  const stratTxt = cfg.strategy === "mtf_sma9_high_cross" ? "Strat 2 (MTF 9-SMA High)" : "Strat 1 (52W BO)";
  const l2Txt = cfg.layer2_filter && cfg.layer2_filter !== "none" ? ` | L2: ${cfg.layer2_filter}` : "";
  document.getElementById("paperRulesStrip").textContent =
    `${stratTxt} · ${cfg.universe} | ${szTxt} | SL ${cfg.stop_loss_pct}% | TP ${cfg.take_profit_pct}% | ${tslTxt} | BE ${cfg.breakeven_trigger_pct}% | MP ${cfg.max_open_positions} | Entry: ${cfg.entry_price_mode} | Exit: ${cfg.exit_execution}${l2Txt} | Tax: STCG ${ch.stcg_tax_pct}% / LTCG ${ch.ltcg_tax_pct}%`;

  populatePaperSettingsForm(cfg);

  // KPI strip
  const eqCls = s.total_pnl >= 0 ? "pos" : "neg";
  const realCls = s.realized_net_pnl >= 0 ? "pos" : "neg";
  const unrealCls = s.unrealized_pnl >= 0 ? "pos" : "neg";
  document.getElementById("paperKpiGrid").innerHTML = `
    <div class="kpi-card"><div class="kpi-label">Net Equity</div><div class="kpi-value ${eqCls}">₹${fmtNum(s.total_equity)}</div><div class="kpi-sub">Post-Tax: ₹${fmtNum(s.post_tax_equity)}</div></div>
    <div class="kpi-card"><div class="kpi-label">Total Net P&amp;L</div><div class="kpi-value ${eqCls}">${s.total_pnl >= 0 ? "+" : ""}₹${fmtNum(s.total_pnl)}</div><div class="kpi-sub">Ret: ${s.total_return_pct >= 0 ? "+" : ""}${fmtNum(s.total_return_pct)}% | Post-Tax: ${s.post_tax_return_pct >= 0 ? "+" : ""}${fmtNum(s.post_tax_return_pct)}%</div></div>
    <div class="kpi-card"><div class="kpi-label">Realized / Unrealized</div><div class="kpi-value"><span class="${realCls}">${s.realized_net_pnl >= 0 ? "+" : ""}₹${fmtNum(s.realized_net_pnl, 0)}</span> / <span class="${unrealCls}">${s.unrealized_pnl >= 0 ? "+" : ""}₹${fmtNum(s.unrealized_pnl, 0)}</span></div><div class="kpi-sub">Gross Real.: ${s.realized_gross_pnl >= 0 ? "+" : ""}₹${fmtNum(s.realized_gross_pnl, 0)}</div></div>
    <div class="kpi-card"><div class="kpi-label">Cash / Deployed</div><div class="kpi-value">₹${fmtNum(s.cash, 0)}</div><div class="kpi-sub">Deployed: ₹${fmtNum(s.deployed, 0)}</div></div>
    <div class="kpi-card"><div class="kpi-label">Brokerage &amp; Charges</div><div class="kpi-value neg">₹${fmtNum(s.total_charges)}</div><div class="kpi-sub">Buy: ₹${fmtNum(s.buy_charges, 0)} | Sell: ₹${fmtNum(s.sell_charges, 0)}</div></div>
    <div class="kpi-card"><div class="kpi-label">Est. Income Tax (FY)</div><div class="kpi-value neg">₹${fmtNum(s.total_tax)}</div><div class="kpi-sub">STCG: ₹${fmtNum(s.stcg_tax, 0)} | LTCG: ₹${fmtNum(s.ltcg_tax, 0)}</div></div>
    <div class="kpi-card"><div class="kpi-label">Win Rate (Closed)</div><div class="kpi-value">${fmtNum(s.win_rate_pct)}%</div><div class="kpi-sub">W:${s.wins} / L:${s.losses} · PF ${fmtNum(s.profit_factor)}</div></div>
    <div class="kpi-card"><div class="kpi-label">Max Drawdown</div><div class="kpi-value neg">-${fmtNum(s.max_drawdown_pct)}%</div><div class="kpi-sub">₹${fmtNum(s.max_drawdown)} | Avg ${s.avg_holding_days}d</div></div>
    <div class="kpi-card"><div class="kpi-label">Open / Pending / GTT</div><div class="kpi-value">${s.open_positions}/${s.max_open_positions}</div><div class="kpi-sub">Queued: ${s.pending_orders} | GTT: ${s.active_gtts ?? 0} (${s.gtt_pushes ?? 0} pushes)</div></div>
  `;

  document.getElementById("ptOpenCnt").textContent = String(s.open_positions || 0);
  document.getElementById("ptGttCnt").textContent = String(s.active_gtts ?? (st.gtt_orders || []).filter((g) => g.status === "ACTIVE").length);
  document.getElementById("ptOrderCnt").textContent = String(s.total_orders || 0);
  document.getElementById("ptClosedCnt").textContent = String(s.closed_trades || 0);

  renderPaperOpenPositions();
  renderPaperGtt();
  renderPaperOrders();
  renderPaperClosedTrades();
  renderPaperEquityCharts();
  renderPaperMonthly();
  renderPaperYearly();
}

function renderPaperEquityCharts() {
  const st = state.paperState;
  if (!st) return;
  const ec = st.equity_curve || [];
  const metaEl = document.getElementById("ptOverviewMeta");
  metaEl.textContent = ec.length
    ? `${ec[0].date} → ${ec[ec.length - 1].date} (${ec.length} sessions)`
    : "No sessions recorded yet";

  const traces = ec.length
    ? [
        {
          type: "scatter",
          mode: "lines",
          x: ec.map((p) => p.date),
          y: ec.map((p) => p.equity),
          name: "Net Equity (₹)",
          line: { color: "#10b981", width: 2 },
          fill: "tozeroy",
          fillcolor: "rgba(16,185,129,0.12)",
          yaxis: "y",
        },
        {
          type: "scatter",
          mode: "lines",
          x: ec.map((p) => p.date),
          y: ec.map((p) => p.drawdown_pct),
          name: "Drawdown (%)",
          line: { color: "#ef4444", width: 1.3 },
          fill: "tozeroy",
          fillcolor: "rgba(239,68,68,0.18)",
          yaxis: "y2",
        },
      ]
    : [];

  const th = getPlotlyThemeColors();
  Plotly.newPlot(
    "paperEquityChart",
    traces,
    {
      paper_bgcolor: th.paperBg,
      plot_bgcolor: th.plotBg,
      font: { color: th.textCol, size: 12 },
      margin: { l: 65, r: 24, t: 16, b: 28 },
      xaxis: { gridcolor: th.gridCol },
      yaxis: { domain: [0.3, 1.0], gridcolor: th.gridCol, title: "Equity (₹)" },
      yaxis2: { domain: [0.0, 0.24], gridcolor: th.gridCol, title: "DD %" },
      legend: { orientation: "h", y: 1.06, x: 0 },
    },
    { responsive: true, displayModeBar: false }
  );

  const mos = st.monthly || [];
  Plotly.newPlot(
    "paperOverviewMonthlyChart",
    mos.length
      ? [
          {
            type: "bar",
            x: mos.map((m) => m.period),
            y: mos.map((m) => m.net_pnl),
            name: "Net P&L (₹)",
            marker: { color: mos.map((m) => (m.net_pnl >= 0 ? "#10b981" : "#ef4444")) },
          },
          {
            type: "bar",
            x: mos.map((m) => m.period),
            y: mos.map((m) => m.post_tax_pnl),
            name: "Post-Tax P&L (₹)",
            marker: { color: "#3b82f6" },
          },
        ]
      : [],
    {
      barmode: "group",
      paper_bgcolor: th.paperBg,
      plot_bgcolor: th.plotBg,
      font: { color: th.textCol, size: 12 },
      margin: { l: 65, r: 24, t: 16, b: 36 },
      xaxis: { gridcolor: th.gridCol },
      yaxis: { gridcolor: th.gridCol, title: "₹" },
      legend: { orientation: "h", y: 1.12, x: 0 },
    },
    { responsive: true, displayModeBar: false }
  );
}

function renderPaperOpenPositions() {
  const st = state.paperState;
  if (!st) return;
  const q = (document.getElementById("ptOpenSearch")?.value || "").trim().toLowerCase();
  const rows = (st.open_positions || []).filter((r) => !q || r.symbol.toLowerCase().includes(q));
  document.getElementById("ptOpenSub").textContent = `${rows.length} open position(s) as of ${st.current_date || "-"}`;

  const body = document.getElementById("ptOpenBody");
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="18" style="text-align:center; color:var(--text-muted); padding:22px;">No open paper positions. Enable Auto-Trade or click <strong>📝 Trade</strong> on any Screener row.</td></tr>`;
    return;
  }
  body.innerHTML = rows
    .map((p) => {
      const cls = p.unrealized_pnl >= 0 ? "pos" : "neg";
      const srcCls = p.source === "MANUAL" ? "badge-info" : "badge-open";
      const tslFlag = p.tsl_activated ? " · TSL" : "";
      const slDistTxt = p.dist_to_sl_pct !== null && p.dist_to_sl_pct !== undefined ? `${fmtNum(p.dist_to_sl_pct)}%` : "-";
      const entryTime = p.entry_time || (p.entry_mode === "SIGNAL_CLOSE" ? "15:30 IST" : "09:15 IST");
      const gttTxt = p.gtt_id ? `<span class="badge badge-tsl" title="Active GTT Order (${p.gtt_push_count || 1} push)">${p.gtt_id} · ${p.gtt_push_count || 1}p</span>` : `<span style="color:var(--text-muted);">-</span>`;
      return `
      <tr onclick="openPaperChart('open', '${p.symbol}', '${p.entry_order_id}')">
        <td class="sym-hover-cell" onmouseenter="onSymbolHover(event, 'paper_open', '${p.symbol}', '${p.entry_order_id}')" onmouseleave="scheduleHideHoverCard()"><strong>${p.symbol}</strong></td>
        <td><span class="badge ${srcCls}">${p.source}</span></td>
        <td>${p.signal_date}</td>
        <td>${p.entry_date} <span style="color:var(--text-muted); font-size:10.5px;">${entryTime}</span></td>
        <td>₹${fmtNum(p.entry_price)}</td>
        <td><strong>₹${fmtNum(p.ltp)}</strong></td>
        <td>${p.shares}</td>
        <td>₹${fmtNum(p.invested, 0)}</td>
        <td class="neg">₹${fmtNum(p.initial_sl)}</td>
        <td><strong style="color:var(--amber);">₹${fmtNum(p.active_sl)}</strong><span style="font-size:10.5px; color:var(--text-muted);">${tslFlag}</span></td>
        <td>${slDistTxt}</td>
        <td class="pos">₹${fmtNum(p.peak_price)}</td>
        <td>${p.tp_price ? "₹" + fmtNum(p.tp_price) : "-"}</td>
        <td>${gttTxt}</td>
        <td>${p.holding_days}</td>
        <td class="${cls}"><strong>${p.unrealized_pnl >= 0 ? "+" : ""}₹${fmtNum(p.unrealized_pnl)}</strong></td>
        <td class="${cls}"><strong>${p.return_pct >= 0 ? "+" : ""}${fmtNum(p.return_pct)}%</strong></td>
        <td style="white-space:nowrap;">
          <button type="button" class="btn btn-sm btn-primary" onclick="event.stopPropagation(); openPaperChart('open', '${p.symbol}', '${p.entry_order_id}')">📈</button>
          <button type="button" class="btn btn-sm btn-danger" onclick="event.stopPropagation(); closePaperPosition('${p.symbol}')">✕ Close</button>
        </td>
      </tr>`;
    })
    .join("");
}

function renderPaperGtt() {
  const st = state.paperState;
  if (!st) return;
  const fStatus = document.getElementById("ptGttStatusFilter")?.value || "ALL";
  const q = (document.getElementById("ptGttSearch")?.value || "").trim().toLowerCase();
  const rows = (st.gtt_orders || []).filter((g) => {
    if (fStatus !== "ALL" && g.status !== fStatus) return false;
    if (q && !(g.symbol || "").toLowerCase().includes(q) && !(g.gtt_id || "").toLowerCase().includes(q)) return false;
    return true;
  });

  const body = document.getElementById("ptGttBody");
  if (body) {
    if (!rows.length) {
      body.innerHTML = `<tr><td colspan="12" style="text-align:center; color:var(--text-muted); padding:20px;">No GTT orders yet. Enter a trade to auto-place &amp; track GTT SL/TSL pushes.</td></tr>`;
    } else {
      body.innerHTML = rows
        .map((g) => {
          let sBadge = "badge-tsl";
          if (g.status === "ACTIVE") sBadge = "badge-open";
          else if (g.status === "TRIGGERED") sBadge = "badge-tp";
          else if (g.status === "CANCELLED") sBadge = "badge-cancel";
          const trigTxt =
            g.status === "TRIGGERED"
              ? `${g.triggered_date} @ ₹${fmtNum(g.triggered_price)} (${g.trigger_reason})`
              : g.status === "CANCELLED"
                ? `${g.triggered_date || ""} (${g.trigger_reason || "Cancelled"})`
                : `Monitoring Exact SL ₹${fmtNum(g.trigger_sl)}`;
          return `
          <tr>
            <td><code>${g.gtt_id}</code></td>
            <td><strong>${g.symbol}</strong></td>
            <td>${g.shares}</td>
            <td>₹${fmtNum(g.entry_price)}</td>
            <td class="neg">₹${fmtNum(g.initial_sl)}</td>
            <td><strong style="color:var(--amber);">₹${fmtNum(g.trigger_sl)}</strong></td>
            <td>${g.tp_price ? "₹" + fmtNum(g.tp_price) : "-"}</td>
            <td><span class="badge badge-info">${g.trigger_type || "SL"}</span></td>
            <td><strong>${g.push_count || 0}</strong></td>
            <td style="font-size:11.5px; color:var(--text-muted);">${g.last_pushed_date || "-"}</td>
            <td><span class="badge ${sBadge}">${g.status}</span></td>
            <td style="font-size:11.5px; color:var(--text-muted);">${trigTxt}</td>
          </tr>`;
        })
        .join("");
    }
  }

  const pushRows = (st.gtt_push_log || []).filter((p) => {
    if (!q) return true;
    return (p.symbol || "").toLowerCase().includes(q) || (p.gtt_id || "").toLowerCase().includes(q);
  });
  const pushBody = document.getElementById("ptGttPushBody");
  if (pushBody) {
    if (!pushRows.length) {
      pushBody.innerHTML = `<tr><td colspan="9" style="text-align:center; color:var(--text-muted); padding:18px;">No GTT push updates logged yet.</td></tr>`;
    } else {
      pushBody.innerHTML = pushRows
        .map((p) => {
          let aBadge = "badge-open";
          if (p.action === "MODIFY_TSL") aBadge = "badge-tsl";
          else if (p.action === "TRIGGER_GTT") aBadge = "badge-tp";
          else if (p.action === "CANCEL_GTT") aBadge = "badge-cancel";
          else if (p.action === "SYNC_PUSH") aBadge = "badge-info";
          return `
          <tr>
            <td><code>${p.push_id}</code></td>
            <td>${p.date}</td>
            <td style="font-size:11.5px; color:var(--text-muted);">${p.timestamp}</td>
            <td><code>${p.gtt_id}</code></td>
            <td><strong>${p.symbol}</strong></td>
            <td><span class="badge ${aBadge}">${p.action}</span></td>
            <td>${p.prev_sl !== null && p.prev_sl !== undefined ? "₹" + fmtNum(p.prev_sl) : "-"}</td>
            <td><strong>₹${fmtNum(p.new_sl)}</strong></td>
            <td style="font-size:12px;">${p.reason || ""}</td>
          </tr>`;
        })
        .join("");
    }
  }
}

function renderPaperOrders() {
  const st = state.paperState;
  if (!st) return;
  const fStatus = document.getElementById("ptOrderStatusFilter")?.value || "ALL";
  const fSide = document.getElementById("ptOrderSideFilter")?.value || "ALL";
  const q = (document.getElementById("ptOrderSearch")?.value || "").trim().toLowerCase();

  const rows = (st.orders || []).filter((o) => {
    if (fStatus !== "ALL" && o.status !== fStatus) return false;
    if (fSide !== "ALL" && o.side !== fSide) return false;
    if (q && !o.symbol.toLowerCase().includes(q) && !o.order_id.toLowerCase().includes(q)) return false;
    return true;
  });

  const body = document.getElementById("ptOrdersBody");
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="14" style="text-align:center; color:var(--text-muted); padding:22px;">No paper orders match filter.</td></tr>`;
    return;
  }
  body.innerHTML = rows
    .map((o) => {
      let sBadge = "badge-open";
      if (o.status === "FILLED") sBadge = "badge-tp";
      else if (o.status === "PENDING") sBadge = "badge-warn";
      else if (o.status === "REJECTED") sBadge = "badge-sl";
      else if (o.status === "CANCELLED") sBadge = "badge-cancel";
      const sideCls = o.side === "BUY" ? "pos" : "neg";
      const srcCls = o.source === "MANUAL" ? "badge-info" : "badge-open";
      const execDate = o.fill_date || o.scheduled_entry_date || "Next Open";
      const cancelBtn =
        o.status === "PENDING"
          ? `<button type="button" class="btn btn-sm btn-danger" onclick="event.stopPropagation(); cancelPaperOrder('${o.order_id}')">Cancel</button>`
          : "-";
      return `
      <tr onclick="openPaperChart('order', '${o.symbol}', '${o.order_id}')">
        <td><code>${o.order_id}</code></td>
        <td class="sym-hover-cell" onmouseenter="onSymbolHover(event, 'paper_order', '${o.symbol}', '${o.order_id}')" onmouseleave="scheduleHideHoverCard()"><strong>${o.symbol}</strong></td>
        <td class="${sideCls}"><strong>${o.side}</strong></td>
        <td>${o.order_type}</td>
        <td><span class="badge ${srcCls}">${o.source}</span></td>
        <td>${o.signal_date}</td>
        <td>${execDate}</td>
        <td>${o.shares || "-"}</td>
        <td>${o.price !== null && o.price !== undefined ? "₹" + fmtNum(o.price) : "Market Open"}</td>
        <td>${o.gross_value ? "₹" + fmtNum(o.gross_value, 0) : "-"}</td>
        <td>${o.charges ? "₹" + fmtNum(o.charges) : "-"}</td>
        <td><span class="badge ${sBadge}">${o.status}</span></td>
        <td style="color:var(--text-muted); font-size:11.5px; max-width:260px; overflow:hidden; text-overflow:ellipsis;" title="${o.note || ""}">${o.note || ""}</td>
        <td>${cancelBtn}</td>
      </tr>`;
    })
    .join("");
}

function renderPaperClosedTrades() {
  const st = state.paperState;
  if (!st) return;
  const fReason = document.getElementById("ptClosedReasonFilter")?.value || "ALL";
  const q = (document.getElementById("ptClosedSearch")?.value || "").trim().toLowerCase();
  const rows = (st.closed_trades || []).filter((t) => {
    if (fReason !== "ALL" && t.exit_reason !== fReason) return false;
    if (q && !t.symbol.toLowerCase().includes(q)) return false;
    return true;
  });

  const body = document.getElementById("ptClosedBody");
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="19" style="text-align:center; color:var(--text-muted); padding:22px;">No closed paper trades yet.</td></tr>`;
    return;
  }
  body.innerHTML = rows
    .map((t) => {
      const gCls = t.gross_pnl >= 0 ? "pos" : "neg";
      const nCls = t.net_pnl >= 0 ? "pos" : "neg";
      const pCls = t.post_tax_pnl >= 0 ? "pos" : "neg";
      const srcCls = t.source === "MANUAL" ? "badge-info" : "badge-open";
      let rBadge = "badge-open";
      if (t.exit_reason === "Take Profit") rBadge = "badge-tp";
      else if (t.exit_reason === "Trailing SL" || t.exit_reason === "Breakeven SL") rBadge = "badge-tsl";
      else if (t.exit_reason === "Stop Loss") rBadge = "badge-sl";
      const entryTime = t.entry_time || "09:15 IST";
      const exitTime = t.exit_time || "15:30 IST";
      const exitVerified = !!t.exit_verified;
      const exitTimeColor = exitVerified ? "var(--green)" : "var(--text-muted)";
      const exitTimePrefix = exitVerified ? "✓ " : "";
      const exitNoteTitle = t.exit_eval_note ? ` title="${String(t.exit_eval_note).replace(/"/g, "&quot;")}"` : "";
      return `
      <tr onclick="openPaperChart('closed', '${t.symbol}', '${t.trade_id}')">
        <td class="sym-hover-cell" onmouseenter="onSymbolHover(event, 'paper_closed', '${t.symbol}', '${t.trade_id}')" onmouseleave="scheduleHideHoverCard()"><strong>${t.symbol}</strong></td>
        <td><span class="badge ${srcCls}">${t.source}</span></td>
        <td>${t.signal_date}</td>
        <td>${t.entry_date} <span style="color:var(--text-muted); font-size:10.5px;">${entryTime}</span></td>
        <td>₹${fmtNum(t.entry_price)}</td>
        <td>${t.exit_date} <span style="color:${exitTimeColor}; font-size:10.5px; font-weight:${exitVerified ? "700" : "400"};"${exitNoteTitle}>${exitTimePrefix}${exitTime}</span></td>
        <td>₹${fmtNum(t.exit_price)}</td>
        <td>${t.shares}</td>
        <td>${t.holding_days}</td>
        <td><span class="badge ${t.tax_type === "LTCG" ? "badge-tp" : "badge-warn"}">${t.tax_type}</span></td>
        <td class="${gCls}">${t.gross_pnl >= 0 ? "+" : ""}₹${fmtNum(t.gross_pnl)}</td>
        <td class="neg">₹${fmtNum(t.total_charges)}</td>
        <td class="${nCls}"><strong>${t.net_pnl >= 0 ? "+" : ""}₹${fmtNum(t.net_pnl)}</strong></td>
        <td class="neg">₹${fmtNum(t.est_tax)}</td>
        <td class="${pCls}"><strong>${t.post_tax_pnl >= 0 ? "+" : ""}₹${fmtNum(t.post_tax_pnl)}</strong></td>
        <td class="${nCls}">${t.return_pct >= 0 ? "+" : ""}${fmtNum(t.return_pct)}%</td>
        <td class="pos">+${fmtNum(t.max_gain_pct)}%</td>
        <td><span class="badge ${rBadge}">${t.exit_reason}</span></td>
        <td><button type="button" class="btn btn-sm btn-primary" onclick="event.stopPropagation(); openPaperChart('closed', '${t.symbol}', '${t.trade_id}')">📈 Chart</button></td>
      </tr>`;
    })
    .join("");
}

function renderPaperMonthly() {
  const st = state.paperState;
  if (!st) return;
  const rows = st.monthly || [];
  const th = getPlotlyThemeColors();
  Plotly.newPlot(
    "paperMonthlyChart",
    rows.length
      ? [
          {
            type: "bar",
            x: rows.map((m) => m.period),
            y: rows.map((m) => m.net_pnl),
            name: "Net P&L (₹)",
            marker: { color: rows.map((m) => (m.net_pnl >= 0 ? "#10b981" : "#ef4444")) },
          },
          {
            type: "bar",
            x: rows.map((m) => m.period),
            y: rows.map((m) => m.charges),
            name: "Charges (₹)",
            marker: { color: "#f59e0b" },
          },
          {
            type: "bar",
            x: rows.map((m) => m.period),
            y: rows.map((m) => m.post_tax_pnl),
            name: "Post-Tax P&L (₹)",
            marker: { color: "#3b82f6" },
          },
        ]
      : [],
    {
      barmode: "group",
      paper_bgcolor: th.paperBg,
      plot_bgcolor: th.plotBg,
      font: { color: th.textCol, size: 12 },
      margin: { l: 65, r: 24, t: 16, b: 38 },
      xaxis: { gridcolor: th.gridCol },
      yaxis: { gridcolor: th.gridCol, title: "₹" },
      legend: { orientation: "h", y: 1.12, x: 0 },
    },
    { responsive: true, displayModeBar: false }
  );

  const body = document.getElementById("ptMonthlyBody");
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="13" style="text-align:center; color:var(--text-muted); padding:20px;">No monthly data yet.</td></tr>`;
    return;
  }
  body.innerHTML = rows
    .map((m) => {
      const nCls = m.net_pnl >= 0 ? "pos" : "neg";
      const pCls = m.post_tax_pnl >= 0 ? "pos" : "neg";
      const rCls = m.return_pct >= 0 ? "pos" : "neg";
      return `
      <tr>
        <td><strong>${m.period}</strong></td>
        <td>${m.trades}</td>
        <td class="pos">${m.wins}</td>
        <td class="neg">${m.losses}</td>
        <td>${fmtNum(m.win_rate_pct)}%</td>
        <td class="${m.gross_pnl >= 0 ? "pos" : "neg"}">${m.gross_pnl >= 0 ? "+" : ""}₹${fmtNum(m.gross_pnl)}</td>
        <td class="neg">₹${fmtNum(m.charges)}</td>
        <td class="${nCls}"><strong>${m.net_pnl >= 0 ? "+" : ""}₹${fmtNum(m.net_pnl)}</strong></td>
        <td class="neg">₹${fmtNum(m.est_tax)}</td>
        <td class="${pCls}"><strong>${m.post_tax_pnl >= 0 ? "+" : ""}₹${fmtNum(m.post_tax_pnl)}</strong></td>
        <td>₹${fmtNum(m.ending_equity)}</td>
        <td class="${rCls}"><strong>${m.return_pct >= 0 ? "+" : ""}${fmtNum(m.return_pct)}%</strong></td>
        <td class="neg">-${fmtNum(m.max_dd_pct)}%</td>
      </tr>`;
    })
    .join("");
}

function renderPaperYearly() {
  const st = state.paperState;
  if (!st) return;
  const rows = state.paperYearBasis === "cal" ? st.calendar_yearly || [] : st.financial_yearly || [];
  document.getElementById("btnYearBasisFY").classList.toggle("btn-primary", state.paperYearBasis === "fy");
  document.getElementById("btnYearBasisCal").classList.toggle("btn-primary", state.paperYearBasis === "cal");

  const th = getPlotlyThemeColors();
  Plotly.newPlot(
    "paperYearlyChart",
    rows.length
      ? [
          {
            type: "bar",
            x: rows.map((y) => y.period),
            y: rows.map((y) => y.net_pnl),
            name: "Net P&L (₹)",
            marker: { color: rows.map((y) => (y.net_pnl >= 0 ? "#10b981" : "#ef4444")) },
          },
          {
            type: "bar",
            x: rows.map((y) => y.period),
            y: rows.map((y) => y.total_tax),
            name: "Est. Tax (₹)",
            marker: { color: "#f97316" },
          },
          {
            type: "bar",
            x: rows.map((y) => y.period),
            y: rows.map((y) => y.post_tax_pnl),
            name: "Post-Tax P&L (₹)",
            marker: { color: "#3b82f6" },
          },
        ]
      : [],
    {
      barmode: "group",
      paper_bgcolor: th.paperBg,
      plot_bgcolor: th.plotBg,
      font: { color: th.textCol, size: 12 },
      margin: { l: 65, r: 24, t: 16, b: 38 },
      xaxis: { gridcolor: th.gridCol },
      yaxis: { gridcolor: th.gridCol, title: "₹" },
      legend: { orientation: "h", y: 1.12, x: 0 },
    },
    { responsive: true, displayModeBar: false }
  );

  const body = document.getElementById("ptYearlyBody");
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="18" style="text-align:center; color:var(--text-muted); padding:20px;">No yearly data yet.</td></tr>`;
    return;
  }
  body.innerHTML = rows
    .map((y) => {
      const nCls = y.net_pnl >= 0 ? "pos" : "neg";
      const pCls = y.post_tax_pnl >= 0 ? "pos" : "neg";
      const rCls = y.return_pct >= 0 ? "pos" : "neg";
      return `
      <tr>
        <td><strong>${y.period}</strong></td>
        <td>${y.trades}</td>
        <td class="pos">${y.wins}</td>
        <td class="neg">${y.losses}</td>
        <td>${fmtNum(y.win_rate_pct)}%</td>
        <td class="${y.gross_pnl >= 0 ? "pos" : "neg"}">${y.gross_pnl >= 0 ? "+" : ""}₹${fmtNum(y.gross_pnl)}</td>
        <td class="neg">₹${fmtNum(y.charges)}</td>
        <td class="${nCls}"><strong>${y.net_pnl >= 0 ? "+" : ""}₹${fmtNum(y.net_pnl)}</strong></td>
        <td class="${y.stcg_net >= 0 ? "pos" : "neg"}">₹${fmtNum(y.stcg_net)}</td>
        <td class="${y.ltcg_net >= 0 ? "pos" : "neg"}">₹${fmtNum(y.ltcg_net)}</td>
        <td>₹${fmtNum(y.ltcg_exemption_used)}</td>
        <td class="neg">₹${fmtNum(y.stcg_tax)}</td>
        <td class="neg">₹${fmtNum(y.ltcg_tax)}</td>
        <td class="neg"><strong>₹${fmtNum(y.total_tax)}</strong></td>
        <td class="${pCls}"><strong>${y.post_tax_pnl >= 0 ? "+" : ""}₹${fmtNum(y.post_tax_pnl)}</strong></td>
        <td>₹${fmtNum(y.ending_equity)}</td>
        <td class="${rCls}"><strong>${y.return_pct >= 0 ? "+" : ""}${fmtNum(y.return_pct)}%</strong></td>
        <td class="neg">-${fmtNum(y.max_dd_pct)}%</td>
      </tr>`;
    })
    .join("");
}

function buildPaperChartCtx(kind, symbol, idKey) {
  const st = state.paperState;
  if (!st) return null;
  if (kind === "order") {
    const o = (st.orders || []).find((x) => x.symbol === symbol && x.order_id === idKey);
    if (!o) return null;
    return {
      symbol: o.symbol,
      name: o.symbol,
      strategy: st.config?.strategy || state.strategy,
      breakout_date: o.signal_date,
      entry_date: o.fill_date || o.scheduled_entry_date || null,
      entry_time: o.order_type === "SIGNAL_CLOSE" ? "15:30 IST" : "09:15 IST",
      entry_price: o.price || null,
      exit_date: null,
      exit_price: null,
      exit_reason: null,
      prev_52w_high: o.prev_52w_high || null,
      ...getActiveChartSettings(),
    };
  }
  const row =
    kind === "open"
      ? (st.open_positions || []).find((p) => p.symbol === symbol && p.entry_order_id === idKey)
      : (st.closed_trades || []).find((t) => t.symbol === symbol && t.trade_id === idKey);
  if (!row) return null;
  return {
    symbol: row.symbol,
    name: row.name || row.symbol,
    strategy: st.config?.strategy || state.strategy,
    breakout_date: row.signal_date,
    entry_date: row.entry_date,
    entry_time: row.entry_time || (row.entry_mode === "SIGNAL_CLOSE" ? "15:30 IST" : "09:15 IST"),
    entry_price: row.entry_price,
    exit_date: kind === "closed" ? row.exit_date : null,
    exit_time: kind === "closed" ? (row.exit_time || "15:30 IST") : null,
    exit_verified: kind === "closed" ? !!row.exit_verified : false,
    exit_eval_note: kind === "closed" ? (row.exit_eval_note || "") : "",
    exit_price: kind === "closed" ? row.exit_price : null,
    exit_reason: kind === "closed" ? row.exit_reason : null,
    initial_sl: row.initial_sl,
    tp_price: row.tp_price,
    sl_trail: row.sl_trail,
    pnl: kind === "closed" ? row.net_pnl : row.unrealized_pnl,
    return_pct: row.return_pct,
    prev_52w_high: row.prev_52w_high || null,
    data_note: row.data_note || null,
    ...getActiveChartSettings(),
  };
}

function openPaperChart(kind, symbol, idKey) {
  hideHoverCardNow();
  const ctx = buildPaperChartCtx(kind, symbol, idKey);
  if (!ctx) return;
  openChartModal(ctx);
}

async function openPaperOrderModal(symbol, signalDate, prev52 = 0, boPct = 0) {
  state.paperOrderCtx = { symbol, signalDate, prev52, boPct };
  document.getElementById("poModalTitle").textContent = `Paper Trade — ${symbol}`;
  document.getElementById("poModalBadge").textContent = `Signal: ${signalDate || "Latest"}`;
  document.getElementById("poModalBody").innerHTML = `<div style="padding:18px; text-align:center; color:var(--text-muted);">Loading order preview...</div>`;
  document.getElementById("paperOrderModal").classList.remove("hidden");

  try {
    const q = signalDate ? `?signal_date=${encodeURIComponent(signalDate)}` : "";
    const pv = await apiGet(`/api/paper/preview-order/${encodeURIComponent(symbol)}${q}`);
    if (!pv.ok) {
      document.getElementById("poModalBody").innerHTML = `<div class="neg" style="padding:12px;">${pv.error || "Could not preview order."}</div>`;
      return;
    }
    const cBuy = pv.est_buy_charges || {};
    const cSell = pv.est_sell_charges_at_entry || {};
    const cs = pv.config_snapshot || {};
    const tslTxt = cs.enable_trailing_sl ? `TSL ${cs.trailing_sl_pct}% @ ${cs.trailing_activation_pct}% (${cs.trail_reference})` : "TSL Off";

    document.getElementById("poModalBody").innerHTML = `
      <div style="font-size:12.5px; color:var(--text-muted); margin-bottom:10px;">
        <strong style="color:var(--text);">${pv.name}</strong> · Paper Clock: <strong>${pv.paper_current_date}</strong> (${pv.paper_mode.toUpperCase()}) · Open Slots: <strong>${pv.open_count}/${pv.max_open_positions}</strong>
      </div>
      <div class="po-grid">
        <div><div class="po-k">Signal Date</div><div class="po-v">${pv.signal_date}</div></div>
        <div><div class="po-k">Entry Date (Next Open)</div><div class="po-v">${pv.scheduled_entry_date || "Next Session"}</div></div>
        <div><div class="po-k">Est. Entry Price</div><div class="po-v">₹${fmtNum(pv.estimated_price)} <span style="font-weight:400; color:var(--text-muted); font-size:11px;">(${pv.price_source})</span></div></div>
        <div><div class="po-k">Qty × Price = Invested</div><div class="po-v">${pv.shares} sh · ₹${fmtNum(pv.invested)}</div></div>
        <div><div class="po-k">Initial Stop Loss (${cs.stop_loss_pct}%)</div><div class="po-v neg">${pv.initial_sl ? "₹" + fmtNum(pv.initial_sl) : "Off"}</div></div>
        <div><div class="po-k">Take Profit (${cs.take_profit_pct}%)</div><div class="po-v" style="color:#67e8f9;">${pv.tp_price ? "₹" + fmtNum(pv.tp_price) : "Off"}</div></div>
        <div><div class="po-k">Trailing SL Rule</div><div class="po-v">${tslTxt}</div></div>
        <div><div class="po-k">Exit Trigger / Cash Avail</div><div class="po-v">${cs.exit_execution} · ₹${fmtNum(pv.available_cash, 0)}</div></div>
      </div>
      <div class="po-charges-box">
        <strong>Est. NSE Delivery Charges (Buy + Round-Trip):</strong><br/>
        Buy: <strong>₹${fmtNum(cBuy.total)}</strong> (Brok ₹${fmtNum(cBuy.brokerage)} · STT ₹${fmtNum(cBuy.stt)} · Stamp ₹${fmtNum(cBuy.stamp_duty)} · Exch/SEBI/GST ₹${fmtNum((cBuy.exchange_txn || 0) + (cBuy.sebi || 0) + (cBuy.gst || 0))})<br/>
        Est. Sell (at entry val): <strong>₹${fmtNum(cSell.total)}</strong> (incl. DP ₹${fmtNum(cSell.dp_charge)} &amp; STT ₹${fmtNum(cSell.stt)})
      </div>
      <label class="checkbox-row" style="margin-bottom:10px;">
        <input type="checkbox" id="poSyncActiveRules" checked />
        Use active Screener/Backtester preset &amp; risk rules (${PRESET_LABELS[document.getElementById("btPreset").value] || "Current"})
      </label>
      <label class="checkbox-row" style="margin-bottom:12px;">
        <input type="checkbox" id="poAutoTradeReplay" />
        In Replay mode, also auto-trade other strategy signals
      </label>
      <div class="po-actions">
        ${pv.can_simulate_from_signal ? `<button type="button" class="btn btn-success" onclick="submitManualPaperOrder('simulate_from_signal')">▶ Enter at ${pv.scheduled_entry_date} Open &amp; Simulate SL/TSL Exits</button>` : ""}
        <button type="button" class="btn btn-primary" onclick="submitManualPaperOrder('replay_from_signal')">⏪ Replay Step-by-Step from ${pv.signal_date} (Watch Open Entry → Exit)</button>
        <button type="button" class="btn" onclick="submitManualPaperOrder('queue')">⏳ Queue Pending Order for Next Market Open</button>
      </div>
    `;
  } catch (err) {
    document.getElementById("poModalBody").innerHTML = `<div class="neg" style="padding:12px;">Error: ${err.message}</div>`;
  }
}

async function submitManualPaperOrder(entryAction) {
  const ctx = state.paperOrderCtx;
  if (!ctx) return;
  const syncRules = document.getElementById("poSyncActiveRules")?.checked;
  const autoRep = document.getElementById("poAutoTradeReplay")?.checked || false;
  try {
    const res = await apiPost("/api/paper/order/manual", {
      symbol: ctx.symbol,
      signal_date: ctx.signalDate,
      entry_action: entryAction,
      prev_52w_high: ctx.prev52 || 0,
      breakout_pct: ctx.boPct || 0,
      auto_trade_in_replay: autoRep,
      config: syncRules ? collectActiveRulesForPaper() : null,
    });
    if (!res.ok) {
      showToast(res.error || "Order failed", true);
      return;
    }
    state.paperState = res;
    document.getElementById("paperOrderModal").classList.add("hidden");
    renderPaperDashboard();
    refreshRowPaperButtons();
    showToast(res.message || "Paper order placed.");
    if (entryAction === "replay_from_signal") {
      jumpToPaperSubTab("ptOrdersPanel");
    } else if (entryAction === "simulate_from_signal") {
      const stillOpen = (res.active_symbols?.open || []).includes(ctx.symbol);
      jumpToPaperSubTab(stillOpen ? "ptOpenPanel" : "ptClosedPanel");
    }
  } catch (err) {
    showToast(err.message || "Order error", true);
  }
}

async function cancelPaperOrder(orderId) {
  const res = await apiPost(`/api/paper/order/${encodeURIComponent(orderId)}/cancel`);
  if (!res.ok) {
    showToast(res.error || "Cancel failed", true);
    return;
  }
  state.paperState = res;
  renderPaperDashboard();
  refreshRowPaperButtons();
  showToast(`Order ${orderId} cancelled.`);
}

async function closePaperPosition(symbol) {
  if (!confirm(`Manually close open paper position ${symbol} at current close price?`)) return;
  const res = await apiPost(`/api/paper/position/${encodeURIComponent(symbol)}/close`);
  if (!res.ok) {
    showToast(res.error || "Close failed", true);
    return;
  }
  state.paperState = res;
  renderPaperDashboard();
  refreshRowPaperButtons();
  showToast(`${symbol} closed manually.`);
}

async function verifyPaperIntradayExits() {
  const btn = document.getElementById("btnPaperVerifyExits");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "⏳ Verifying...";
  }
  try {
    const res = await apiPost("/api/paper/evaluate-intraday-exits", { force: false });
    if (!res.ok) {
      showToast(res.error || "Intraday verification failed", true);
      return;
    }
    state.paperState = res;
    renderPaperDashboard();
    refreshRowPaperButtons();
    showToast(res.message || "Intraday exit evaluation complete.");
  } catch (err) {
    showToast(err.message || "Error verifying intraday exits", true);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "⏱ Verify Real Exits (1m/5m)";
    }
  }
}

async function verifyScreenerIntradayExits() {
  const btn = document.getElementById("btnScrVerifyExits");
  const closed = (state.screenerResults || []).filter(
    (r) => r.status === "CLOSED" && r.exit_date && !r.exit_verified
  );
  if (!closed.length) {
    showToast("No unverified closed Screener trades to evaluate.");
    return;
  }
  if (btn) {
    btn.disabled = true;
    btn.textContent = `⏳ Checking ${closed.length}...`;
  }
  try {
    const items = closed.map((r) => ({
      symbol: r.symbol,
      date: r.date,
      exit_date: r.exit_date,
      entry_price: r.entry_price,
      initial_sl: r.initial_sl,
      tp_price: r.tp_price,
      sl_trail: r.sl_trail,
      exit_reason: r.exit_reason,
    }));
    const res = await apiPost("/api/screener/evaluate-intraday-exits", { items });
    if (!res.ok) {
      showToast(res.error || "Screener intraday verification failed", true);
      return;
    }
    const updMap = new Map((res.updates || []).map((u) => [`${u.symbol}|${u.date}`, u]));
    state.screenerResults.forEach((r) => {
      const u = updMap.get(`${r.symbol}|${r.date}`);
      if (!u) return;
      r.exit_eval_note = u.eval_note || "";
      if (u.interval) r.exit_bar_interval = u.interval;
      if (u.verified) {
        r.exit_verified = true;
        if (u.exit_time) r.exit_time = u.exit_time;
        if (u.exit_price !== null && u.exit_price !== undefined) {
          r.exit_price = u.exit_price;
          if (r.entry_price) {
            r.growth_pct = Number((((r.exit_price - r.entry_price) / r.entry_price) * 100.0).toFixed(2));
          }
        }
        if (u.exit_reason) r.exit_reason = u.exit_reason;
      }
    });
    renderScreenerTable();
    showToast(`Screener: evaluated ${res.evaluated} closed trade(s), verified ${res.verified} with intraday bars.`);
  } catch (err) {
    showToast(err.message || "Error verifying Screener exits", true);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "⏱ Verify Real Exits (1m/5m)";
    }
  }
}

function showStepEventsBadge(res) {
  const badge = document.getElementById("paperEventBadge");
  const evs = res.step_events || [];
  if (!evs.length) {
    badge.classList.add("hidden");
    return;
  }
  const fills = evs.reduce((a, e) => a + (e.fills || 0), 0);
  const exits = evs.reduce((a, e) => a + (e.exits || 0), 0);
  const sigs = evs.reduce((a, e) => a + (e.new_signals || 0), 0);
  const gtts = evs.reduce((a, e) => a + (e.gtt_updates || 0), 0);
  badge.textContent = `+${evs.length}d · ${fills} fill(s) · ${exits} exit(s) · ${sigs} signal(s) · ${gtts} GTT push(es)`;
  badge.classList.remove("hidden");
}

async function stepPaper(steps = 1, toDate = null) {
  const res = await apiPost("/api/paper/step", { steps, to_date: toDate });
  if (!res.ok) {
    stopPaperAutoPlay();
    showToast(res.error || "Step failed", true);
    return false;
  }
  state.paperState = res;
  renderPaperDashboard();
  refreshRowPaperButtons();
  showStepEventsBadge(res);
  return (res.days_advanced || 0) > 0 && !!res.next_date;
}

function stopPaperAutoPlay() {
  if (state.paperAutoPlayTimer) {
    clearTimeout(state.paperAutoPlayTimer);
    state.paperAutoPlayTimer = null;
  }
  const btn = document.getElementById("btnPaperAutoPlay");
  if (btn) {
    btn.textContent = "▶ Auto-Play";
    btn.classList.remove("btn-danger");
  }
}

async function togglePaperAutoPlay() {
  if (state.paperAutoPlayTimer) {
    stopPaperAutoPlay();
    return;
  }
  const btn = document.getElementById("btnPaperAutoPlay");
  btn.textContent = "⏸ Pause";
  btn.classList.add("btn-danger");
  const tick = async () => {
    const more = await stepPaper(1);
    if (!more || !state.paperAutoPlayTimer) {
      stopPaperAutoPlay();
      return;
    }
    const ms = Number(document.getElementById("ptPlaySpeed").value || 700);
    state.paperAutoPlayTimer = setTimeout(tick, ms);
  };
  state.paperAutoPlayTimer = setTimeout(tick, 50);
}

function wirePaperTradingEvents() {
  // Sub-tabs
  document.querySelectorAll("#paperSubTabs .sub-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchPaperSubTab(btn.dataset.ptab));
  });

  // Settings collapse
  bindCollapseToggle("btnPaperToggleSettings", "paperSettingsBody", "⚙ Settings & Tax", "▲ Hide Settings");

  // Auto-trade toggle
  document.getElementById("ptAutoTradeToggle").addEventListener("change", async (e) => {
    const res = await apiPost("/api/paper/config", { config: { auto_trade: e.target.checked } });
    if (res.ok) {
      state.paperState = res;
      showToast(e.target.checked ? "Auto-Trade enabled." : "Auto-Trade paused (manual only).");
    }
  });

  document.getElementById("btnPaperSyncRules").onclick = async () => {
    const res = await apiPost("/api/paper/config", { config: collectActiveRulesForPaper() });
    if (res.ok) {
      state.paperState = res;
      renderPaperDashboard();
      showToast("Paper Trading rules synced from Screener / Backtester.");
    }
  };

  document.getElementById("btnPaperSyncData").onclick = async () => {
    const res = await apiPost("/api/paper/sync");
    if (res.ok) {
      state.paperState = res;
      renderPaperDashboard();
      refreshRowPaperButtons();
      showToast(`Paper account synced through ${res.current_date}.`);
    }
  };

  const pushAllGttAction = async () => {
    const res = await apiPost("/api/paper/gtt/push");
    if (res.ok) {
      state.paperState = res;
      renderPaperDashboard();
      refreshRowPaperButtons();
      showToast(res.message || "Pushed active GTT updates.");
    }
  };
  const gttTopBtn = document.getElementById("btnPaperPushGtt");
  const gttPanelBtn = document.getElementById("btnPaperPushGttPanel");
  if (gttTopBtn) gttTopBtn.onclick = pushAllGttAction;
  if (gttPanelBtn) gttPanelBtn.onclick = pushAllGttAction;

  document.getElementById("btnPaperSaveSettings").onclick = async () => {
    const res = await apiPost("/api/paper/config", { config: readPaperSettingsForm() });
    if (res.ok) {
      state.paperState = res;
      renderPaperDashboard();
      showToast("Paper Trading settings & tax schedule saved.");
    }
  };

  document.getElementById("btnPaperResetWithSettings").onclick = async () => {
    if (!confirm("Reset the paper trading account (clears orders, positions & history) with these settings?")) return;
    stopPaperAutoPlay();
    const isRep = state.paperState?.mode === "replay";
    const res = await apiPost("/api/paper/reset", {
      mode: isRep ? "replay" : "live",
      start_date: isRep ? document.getElementById("ptReplayStart").value || null : null,
      end_date: isRep ? document.getElementById("ptReplayEnd").value || null : null,
      config: readPaperSettingsForm(),
    });
    if (res.ok) {
      state.paperState = res;
      renderPaperDashboard();
      refreshRowPaperButtons();
      showToast("Paper account reset with updated settings.");
    }
  };

  document.getElementById("btnPaperReset").onclick = async () => {
    if (!confirm("Reset Paper Trading account to starting capital?")) return;
    stopPaperAutoPlay();
    const res = await apiPost("/api/paper/reset", {
      mode: "live",
      config: collectActiveRulesForPaper(),
    });
    if (res.ok) {
      state.paperState = res;
      renderPaperDashboard();
      refreshRowPaperButtons();
      showToast("Paper account reset to Live mode.");
    }
  };

  document.getElementById("btnPaperLiveMode").onclick = async () => {
    if (state.paperState?.mode === "live") return;
    if (!confirm("Switch to Live mode? This resets the paper account at the latest trading date.")) return;
    stopPaperAutoPlay();
    const res = await apiPost("/api/paper/reset", {
      mode: "live",
      config: collectActiveRulesForPaper(),
    });
    if (res.ok) {
      state.paperState = res;
      renderPaperDashboard();
      refreshRowPaperButtons();
      showToast(`Switched to Live mode (${res.current_date}).`);
    }
  };

  document.getElementById("btnPaperReplayMode").onclick = () => {
    document.getElementById("ptReplayStart").focus();
    showToast("Pick a Start Date and click '▶ Start Replay' to test day-by-day.");
  };

  document.getElementById("btnPaperStartReplay").onclick = async () => {
    stopPaperAutoPlay();
    const sDate = document.getElementById("ptReplayStart").value || null;
    const eDate = document.getElementById("ptReplayEnd").value || null;
    const res = await apiPost("/api/paper/reset", {
      mode: "replay",
      start_date: sDate,
      end_date: eDate,
      scan_initial_day: true,
      config: { ...collectActiveRulesForPaper(), auto_trade: document.getElementById("ptAutoTradeToggle").checked },
    });
    if (res.ok) {
      state.paperState = res;
      renderPaperDashboard();
      refreshRowPaperButtons();
      showToast(`Replay started on ${res.current_date}. Click 'Next Day ▶' to advance!`);
    }
  };

  document.getElementById("btnPaperStep1").onclick = () => stepPaper(1);
  document.getElementById("btnPaperStep5").onclick = () => stepPaper(5);
  document.getElementById("btnPaperAutoPlay").onclick = togglePaperAutoPlay;
  document.getElementById("btnPaperFastForward").onclick = () =>
    stepPaper(1, state.paperState?.replay_end_date || state.paperState?.db_max_date || null);

  document.getElementById("btnPaperScanReplayDate").onclick = () => {
    const curD = state.paperState?.current_date;
    if (!curD) return;
    document.getElementById("scrStartDate").value = curD;
    document.getElementById("scrEndDate").value = curD;
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === "screenerTab"));
    ["screenerTab", "backtestTab", "paperTab", "dhanProdTab", "dataTab"].forEach((id) => {
      document.getElementById(id).classList.toggle("hidden", id !== "screenerTab");
    });
    runScreener();
  };

  // Filters & search
  document.getElementById("ptOpenSearch").oninput = renderPaperOpenPositions;
  document.getElementById("ptGttStatusFilter")?.addEventListener("change", renderPaperGtt);
  document.getElementById("ptGttSearch")?.addEventListener("input", renderPaperGtt);
  document.getElementById("ptOrderStatusFilter").onchange = renderPaperOrders;
  document.getElementById("ptOrderSideFilter").onchange = renderPaperOrders;
  document.getElementById("ptOrderSearch").oninput = renderPaperOrders;
  document.getElementById("ptClosedReasonFilter").onchange = renderPaperClosedTrades;
  document.getElementById("ptClosedSearch").oninput = renderPaperClosedTrades;

  // Yearly basis toggle
  document.getElementById("btnYearBasisFY").onclick = () => {
    state.paperYearBasis = "fy";
    renderPaperYearly();
  };
  document.getElementById("btnYearBasisCal").onclick = () => {
    state.paperYearBasis = "cal";
    renderPaperYearly();
  };

  // CSV Exports
  document.getElementById("btnExportPaperGttCsv")?.addEventListener("click", () =>
    downloadCsv("paper_gtt_orders.csv", (state.paperState?.gtt_orders || []).map(({ push_history, ...rest }) => rest))
  );
  document.getElementById("btnExportPaperOrdersCsv").onclick = () =>
    downloadCsv("paper_orders.csv", (state.paperState?.orders || []).map(({ charges_breakdown, ...rest }) => rest));
  document.getElementById("btnExportPaperTradesCsv").onclick = () =>
    downloadCsv("paper_closed_trades.csv", state.paperState?.closed_trades || []);
  document.getElementById("btnPaperVerifyExits")?.addEventListener("click", verifyPaperIntradayExits);
  document.getElementById("btnExportPaperMonthlyCsv").onclick = () =>
    downloadCsv("paper_monthly_results.csv", state.paperState?.monthly || []);
  document.getElementById("btnExportPaperYearlyCsv").onclick = () =>
    downloadCsv(
      state.paperYearBasis === "cal" ? "paper_yearly_calendar.csv" : "paper_yearly_fy.csv",
      state.paperYearBasis === "cal" ? state.paperState?.calendar_yearly || [] : state.paperState?.financial_yearly || []
    );

  // Manual order modal close
  document.getElementById("btnClosePaperOrderModal").onclick = () => {
    document.getElementById("paperOrderModal").classList.add("hidden");
  };
  document.getElementById("paperOrderModal").onclick = (e) => {
    if (e.target.id === "paperOrderModal") {
      document.getElementById("paperOrderModal").classList.add("hidden");
    }
  };
}

// ---------------- DHAN PRODUCTION & LIVE TRACKER JOB UI ----------------
async function loadDhanState() {
  try {
    const res = await apiGet("/api/dhan/state");
    if (!res.ok) return;
    state.dhanState = res;
    renderDhanDashboard();
  } catch (err) {
    console.error("Failed to load Dhan state:", err);
  }
}

function readDhanConfigForm() {
  return {
    client_id: (document.getElementById("dhanClientId").value || "").trim(),
    access_token: (document.getElementById("dhanAccessToken").value || "").trim(),
    execution_mode: document.getElementById("dhanExecMode").value || "DRY_RUN",
    order_type: document.getElementById("dhanOrderType").value || "MARKET",
    follow_paper: document.getElementById("dhanFollowPaper").checked,
    armed: document.getElementById("dhanArmed").checked,
    max_order_value_rs: Number(document.getElementById("dhanMaxVal").value || 50000),
    max_daily_orders: Number(document.getElementById("dhanMaxOrders").value || 15),
    gtt_limit_slippage_pct: Number(document.getElementById("dhanGttSlip").value || 0.5),
    poll_interval_sec: Number(document.getElementById("dhanPollSec").value || 60),
    job_enabled: document.getElementById("dhanJobEnabled").checked,
  };
}

function renderDhanDashboard() {
  const st = state.dhanState;
  if (!st) return;
  const cfg = st.config || {};
  const ps = st.production_strategy || {};
  const js = st.job_state || {};
  const snap = st.broker_snapshot || {};
  const parity = st.parity_rows || [];
  const gtts = st.forever_orders || [];
  const orders = st.orders || [];
  const pushes = st.push_log || [];
  const jobs = st.job_history || [];

  // Topbar persistent production indicator pill
  const prodDot = document.getElementById("prodDot");
  const prodTxt = document.getElementById("prodPillText");
  const stratShort = ps.strategy === "weekly_bo_52w" ? "Strat 1" : "Strat 2";
  const optShort = PRESET_LABELS[ps.preset] || ps.preset || "Custom";
  const modeTxt = st.live_armed ? "LIVE ARMED" : cfg.execution_mode === "LIVE" ? "LIVE (DISARMED)" : "DRY_RUN";
  if (prodDot) {
    prodDot.classList.toggle("live-armed", !!st.live_armed);
    prodDot.classList.toggle("ok", !st.live_armed && !!js.running);
  }
  if (prodTxt) {
    prodTxt.textContent = `PROD: ${modeTxt} · ${stratShort} (${optShort}) · Job ${js.running ? "ON" : "OFF"}`;
  }

  // Tab badge
  const dhBadge = document.getElementById("dhanTabBadge");
  if (dhBadge) {
    dhBadge.textContent = String(gtts.length);
    dhBadge.classList.toggle("hidden", gtts.length <= 0);
  }

  // Mode pill inside Dhan tab
  const liveDot = document.getElementById("dhanLiveDot");
  const modeEl = document.getElementById("dhanModeText");
  if (liveDot) {
    liveDot.classList.toggle("live-armed", !!st.live_armed);
    liveDot.classList.toggle("ok", !st.live_armed && !!snap.connected);
  }
  if (modeEl) modeEl.textContent = st.live_armed ? "LIVE ARMED (REAL ORDERS ON)" : modeTxt;

  const jobBadge = document.getElementById("dhanJobBadge");
  if (jobBadge) {
    jobBadge.textContent = `Job #${js.run_count || 0} · ${js.market_status || "-"} · ${js.last_run_at ? js.last_run_at.slice(11) : "Waiting"}`;
    jobBadge.classList.remove("hidden");
  }

  // Production Strategy strip
  const prodStrip = document.getElementById("dhanProdStratStrip");
  if (prodStrip) {
    const szTxt = ps.sizing_mode === "equity_pct" ? `${ps.equity_pct_per_stock}% Equity` : `₹${fmtInt(ps.per_stock_capital)} Fixed`;
    prodStrip.textContent =
      `IN PRODUCTION (${ps.locked_at || "-"}) → ${ps.strategy_label || ps.strategy} | ${ps.universe} | ${optShort} (${szTxt}) | ` +
      `SL ${ps.stop_loss_pct}% | TSL ${ps.trailing_sl_pct}%@${ps.trailing_activation_pct}% (${ps.trail_reference}) | MP ${ps.max_open_positions} | ` +
      `Exit: ${ps.exit_execution} | Layer 2: ${ps.layer2_filter}`;
  }

  // Populate config inputs
  document.getElementById("dhanClientId").value = cfg.client_id || "";
  document.getElementById("dhanAccessToken").value = cfg.access_token || "";
  document.getElementById("dhanExecMode").value = cfg.execution_mode || "DRY_RUN";
  document.getElementById("dhanOrderType").value = cfg.order_type || "MARKET";
  document.getElementById("dhanFollowPaper").checked = cfg.follow_paper !== false;
  document.getElementById("dhanArmed").checked = !!cfg.armed;
  document.getElementById("dhanMaxVal").value = cfg.max_order_value_rs ?? 50000;
  document.getElementById("dhanMaxOrders").value = cfg.max_daily_orders ?? 15;
  document.getElementById("dhanGttSlip").value = cfg.gtt_limit_slippage_pct ?? 0.5;
  document.getElementById("dhanPollSec").value = cfg.poll_interval_sec ?? 60;
  document.getElementById("dhanJobEnabled").checked = cfg.job_enabled !== false;
  document.getElementById("dhanScripCnt").textContent = fmtInt(st.scrip_master_count || 0);

  // KPI strip
  const fl = snap.fund_limit || {};
  const cashAvail = fl.availabelBalance ?? fl.availableBalance ?? fl.withdrawableBalance;
  const utilized = fl.utilizedAmount ?? 0;
  const alerts = snap.parity_alerts || [];
  const activeGtts = gtts.filter((g) => String(g.status || "").includes("ACTIVE")).length;
  document.getElementById("dhanKpiGrid").innerHTML = `
    <div class="kpi-card"><div class="kpi-label">Prod Mode</div><div class="kpi-value ${st.live_armed ? "neg" : "pos"}">${st.live_armed ? "LIVE ARMED" : "DRY RUN"}</div><div class="kpi-sub">Follow Paper: ${cfg.follow_paper ? "ON" : "OFF"}</div></div>
    <div class="kpi-card"><div class="kpi-label">Dhan Connection</div><div class="kpi-value ${snap.connected ? "pos" : ""}">${snap.connected ? "Connected" : "Dry / Offline"}</div><div class="kpi-sub">${snap.last_synced_at || "-"}</div></div>
    <div class="kpi-card"><div class="kpi-label">Dhan Available Cash</div><div class="kpi-value">${cashAvail !== undefined ? "₹" + fmtNum(cashAvail) : "-"}</div><div class="kpi-sub">Utilized: ₹${fmtNum(utilized)}</div></div>
    <div class="kpi-card"><div class="kpi-label">Active Strategy</div><div class="kpi-value">${stratShort}</div><div class="kpi-sub">${optShort} · ${ps.layer2_filter}</div></div>
    <div class="kpi-card"><div class="kpi-label">Live Parity</div><div class="kpi-value ${alerts.length ? "neg" : "pos"}">${alerts.length ? alerts.length + " Alert(s)" : "In Sync"}</div><div class="kpi-sub">${parity.length} open paper pos</div></div>
    <div class="kpi-card"><div class="kpi-label">Forever GTT Mirror</div><div class="kpi-value">${activeGtts}</div><div class="kpi-sub">Total tracked: ${gtts.length}</div></div>
    <div class="kpi-card"><div class="kpi-label">Dhan Orders Log</div><div class="kpi-value">${orders.length}</div><div class="kpi-sub">Pushes: ${pushes.length}</div></div>
    <div class="kpi-card"><div class="kpi-label">NSE Scrip Master</div><div class="kpi-value">${fmtInt(st.scrip_master_count || 0)}</div><div class="kpi-sub">NSE_EQ symbols</div></div>
    <div class="kpi-card"><div class="kpi-label">Tracker Job</div><div class="kpi-value pos">#${js.run_count || 0}</div><div class="kpi-sub">${js.market_status || "-"}</div></div>
  `;

  document.getElementById("dhGttCnt").textContent = String(gtts.length);
  document.getElementById("dhOrdCnt").textContent = String(orders.length);
  document.getElementById("dhJobCnt").textContent = String(jobs.length);

  const alertEl = document.getElementById("dhParityAlertText");
  if (alertEl) {
    alertEl.innerHTML = alerts.length
      ? `<span class="neg">⚠ ${alerts.join(" · ")}</span>`
      : `<span class="pos">✓ All Live Paper positions &amp; GTTs match Dhan mirror</span>`;
  }

  // Parity table
  const pBody = document.getElementById("dhParityBody");
  if (pBody) {
    pBody.innerHTML = parity.length
      ? parity
          .map(
            (r) => `
        <tr>
          <td><strong>${r.symbol}</strong></td>
          <td>${r.qty}</td>
          <td>₹${fmtNum(r.entry_price)}</td>
          <td>₹${fmtNum(r.ltp)}</td>
          <td class="${(r.unrealized_pnl || 0) >= 0 ? "pos" : "neg"}">${r.unrealized_pnl >= 0 ? "+" : ""}₹${fmtNum(r.unrealized_pnl)}</td>
          <td><code>${r.paper_gtt_id || "-"}</code></td>
          <td><strong style="color:var(--amber);">₹${fmtNum(r.paper_sl)}</strong></td>
          <td><code>${r.dhan_gtt_id || "-"}</code></td>
          <td>${r.dhan_trigger_sl ? "<strong>₹" + fmtNum(r.dhan_trigger_sl) + "</strong>" : "-"}</td>
          <td>${r.gtt_pushes || 0}</td>
          <td><span class="badge ${String(r.dhan_status).includes("ACTIVE") ? "badge-tp" : "badge-warn"}">${r.dhan_status}</span></td>
          <td><span class="badge ${r.in_sync ? "badge-tp" : "badge-sl"}">${r.in_sync ? "✓ SYNCED" : "⚠ MIRROR NEEDED"}</span></td>
        </tr>`
          )
          .join("")
      : `<tr><td colspan="12" style="text-align:center; color:var(--text-muted); padding:18px;">No open Live Paper positions to compare. (Switch Paper Engine to Live mode or click Mirror Now.)</td></tr>`;
  }

  // Dhan Forever GTTs
  const gBody = document.getElementById("dhGttBody");
  if (gBody) {
    gBody.innerHTML = gtts.length
      ? gtts
          .map(
            (g) => `
        <tr>
          <td style="font-size:11.5px; color:var(--text-muted);">${g.updated_at || "-"}</td>
          <td><strong>${g.symbol}</strong></td>
          <td><code>${g.security_id || "-"}</code></td>
          <td><code>${g.paper_gtt_id}</code></td>
          <td><code>${g.dhan_forever_id || "-"}</code></td>
          <td>${g.qty}</td>
          <td><strong style="color:var(--amber);">₹${fmtNum(g.trigger_price)}</strong></td>
          <td>₹${fmtNum(g.limit_price)}</td>
          <td>${g.pushes || 1}</td>
          <td><span class="badge ${g.mode === "LIVE" ? "badge-sl" : "badge-open"}">${g.mode}</span></td>
          <td><span class="badge ${String(g.status).includes("ACTIVE") ? "badge-tp" : "badge-warn"}">${g.status}</span></td>
          <td style="font-size:11.5px; color:var(--text-muted);">${g.note || ""}</td>
        </tr>`
          )
          .join("")
      : `<tr><td colspan="12" style="text-align:center; color:var(--text-muted); padding:18px;">No Dhan Forever GTTs placed yet.</td></tr>`;
  }

  // Dhan Orders & Push Feed
  const oBody = document.getElementById("dhOrdersBody");
  if (oBody) {
    oBody.innerHTML = orders.length
      ? orders
          .map(
            (o) => `
        <tr>
          <td><code>${o.id}</code></td>
          <td style="font-size:11.5px; color:var(--text-muted);">${o.ts}</td>
          <td><strong>${o.symbol}</strong></td>
          <td><code>${o.security_id || "-"}</code></td>
          <td class="${o.side === "BUY" ? "pos" : "neg"}"><strong>${o.side}</strong></td>
          <td>${o.qty}</td>
          <td>₹${fmtNum(o.price)}</td>
          <td><span class="badge ${o.mode === "LIVE" ? "badge-sl" : "badge-open"}">${o.mode}</span></td>
          <td><code>${o.dhan_order_id || "-"}</code></td>
          <td><span class="badge ${String(o.status).includes("FAIL") || o.status === "REJECTED" ? "badge-sl" : "badge-tp"}">${o.status}</span></td>
          <td style="font-size:11.5px; color:var(--text-muted);">${o.note || ""}</td>
        </tr>`
          )
          .join("")
      : `<tr><td colspan="11" style="text-align:center; color:var(--text-muted); padding:16px;">No Dhan orders dispatched yet.</td></tr>`;
  }

  const pushBody = document.getElementById("dhPushBody");
  if (pushBody) {
    pushBody.innerHTML = pushes.length
      ? pushes
          .map(
            (p) => `
        <tr>
          <td style="font-size:11.5px; color:var(--text-muted);">${p.ts}</td>
          <td><strong>${p.symbol}</strong></td>
          <td><span class="badge badge-tsl">${p.action}</span></td>
          <td><code>${p.paper_gtt_id || "-"}</code></td>
          <td><code>${p.dhan_forever_id || "-"}</code></td>
          <td>${p.prev_sl ? "₹" + fmtNum(p.prev_sl) : "-"}</td>
          <td>${p.new_sl ? "₹" + fmtNum(p.new_sl) : "-"}</td>
          <td><span class="badge ${p.mode === "LIVE" ? "badge-sl" : "badge-open"}">${p.mode}</span></td>
          <td><span class="badge badge-info">${p.status}</span></td>
          <td style="font-size:11.5px; color:var(--text-muted);">${p.detail || ""}</td>
        </tr>`
          )
          .join("")
      : `<tr><td colspan="10" style="text-align:center; color:var(--text-muted); padding:16px;">No push events yet.</td></tr>`;
  }

  // Live Tracker Job History
  const jBody = document.getElementById("dhJobBody");
  if (jBody) {
    jBody.innerHTML = jobs.length
      ? jobs
          .map(
            (j) => `
        <tr>
          <td style="font-size:11.5px;">${j.ts}</td>
          <td>${j.market}</td>
          <td><span class="badge ${j.mode === "LIVE" ? "badge-sl" : "badge-open"}">${j.mode}</span></td>
          <td><span class="badge ${j.connected ? "badge-tp" : "badge-cancel"}">${j.connected ? "ONLINE" : "DRY"}</span></td>
          <td>${j.strategy || "-"}</td>
          <td>${PRESET_LABELS[j.preset] || j.preset || "-"}</td>
          <td>${j.mirrored_gtts ?? 0}</td>
          <td class="${j.parity_alerts ? "neg" : "pos"}">${j.parity_alerts ?? 0}</td>
          <td style="font-size:11.5px; color:var(--text-muted);">${j.message || ""}</td>
        </tr>`
          )
          .join("")
      : `<tr><td colspan="9" style="text-align:center; color:var(--text-muted); padding:16px;">Background tracker waiting for first heartbeat (or click ▶ Run Tracker Job Now).</td></tr>`;
  }
}

function wireDhanProdEvents() {
  document.getElementById("prodStrategyPill")?.addEventListener("click", jumpToDhanTab);

  document.querySelectorAll("#dhanSubTabs .sub-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#dhanSubTabs .sub-tab-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const target = btn.dataset.dtab;
      document.querySelectorAll(".dh-panel").forEach((p) => p.classList.toggle("hidden", p.id !== target));
    });
  });

  document.getElementById("btnDhanSaveCfg")?.addEventListener("click", async () => {
    const cfg = readDhanConfigForm();
    if (cfg.execution_mode === "LIVE" && cfg.armed && !confirm("ARM LIVE EXECUTION? Real orders & GTTs will be dispatched to your Dhan account!")) {
      return;
    }
    const res = await apiPost("/api/dhan/config", { config: cfg });
    if (res.ok) {
      state.dhanState = res;
      renderDhanDashboard();
      showToast(`Dhan config saved (${res.live_armed ? "LIVE ARMED" : res.config.execution_mode}).`);
    }
  });

  document.getElementById("btnDhanLockStrategy")?.addEventListener("click", async () => {
    const res = await apiPost("/api/dhan/strategy/lock", { strategy_config: collectActiveRulesForPaper() });
    if (res.ok) {
      state.dhanState = res;
      renderDhanDashboard();
      showToast("Active strategy & Option locked as Production Strategy!");
    }
  });

  document.getElementById("btnDhanPollNow")?.addEventListener("click", async () => {
    const res = await apiPost("/api/dhan/poll");
    if (res.ok) {
      state.dhanState = res;
      renderDhanDashboard();
      showToast(res.job_state?.last_message || "Live tracker job polled.");
    }
  });

  document.getElementById("btnDhanSyncPaper")?.addEventListener("click", async () => {
    const res = await apiPost("/api/dhan/sync-paper");
    if (res.ok) {
      state.dhanState = res;
      renderDhanDashboard();
      showToast(res.message || "Paper positions & GTTs mirrored to Dhan.");
    }
  });

  document.getElementById("btnDhanRefreshScrips")?.addEventListener("click", async () => {
    const res = await apiPost("/api/dhan/scrip-master/refresh");
    if (res.ok) {
      state.dhanState = res;
      renderDhanDashboard();
      showToast(`Loaded ${res.scrip_master_count || 0} NSE_EQ Security IDs from Dhan.`);
    }
  });

  document.getElementById("btnDhanKillSwitch")?.addEventListener("click", async () => {
    const res = await apiPost("/api/dhan/kill-switch");
    if (res.ok) {
      state.dhanState = res;
      renderDhanDashboard();
      showToast("KILL SWITCH ACTIVATED: Real Dhan execution DISARMED & mirroring paused.", true);
    }
  });

  // Periodic UI refresh when Live Dhan tab is visible
  setInterval(() => {
    const pane = document.getElementById("dhanProdTab");
    if (pane && !pane.classList.contains("hidden")) {
      loadDhanState();
    }
  }, 15000);
}
