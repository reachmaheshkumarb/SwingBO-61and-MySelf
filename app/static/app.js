const state = {
  store: null,
  universes: [],
  defaults: null,
  strategy: "mtf_sma9_high_cross",
  screenerResults: [],
  screenerStrategy: "mtf_sma9_high_cross",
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

function initTabs() {
  const btns = document.querySelectorAll(".tab-btn");
  const sections = ["screenerTab", "backtestTab", "dataTab"];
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
    });
  });
}

function applyStrategyDefaults(strat) {
  const map = state.defaults?.strategy_backtest_defaults;
  const d = map?.[strat];
  if (!d) return;
  const defPreset = d.preset || "default";
  document.getElementById("btPreset").value = defPreset;
  document.getElementById("scrPreset").value = defPreset;

  const uniSel = document.getElementById("globalUniverse");
  if (d.universe && Array.from(uniSel.options).some((o) => o.value === d.universe)) {
    uniSel.value = d.universe;
  }
  document.getElementById("btMaxCapital").value = d.max_capital;
  document.getElementById("btPerStock").value = d.per_stock_capital;
  document.getElementById("btSizingMode").value = d.sizing_mode || "fixed";
  document.getElementById("btEquityPct").value = d.equity_pct_per_stock ?? 3.33;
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
    take_profit_pct: 500,
    enable_trailing_sl: true,
    trailing_sl_pct: 6,
    trailing_activation_pct: 8,
    trail_reference: "high",
    breakeven_trigger_pct: 0,
    exit_execution: "close",
  },
  opt2_dyn5_comp: {
    sizing_mode: "equity_pct",
    equity_pct_per_stock: 5.0,
    per_stock_capital: 10000,
    max_open_positions: 25,
    reinvest_profits: true,
    stop_loss_pct: 16,
    take_profit_pct: 500,
    enable_trailing_sl: true,
    trailing_sl_pct: 10,
    trailing_activation_pct: 12,
    trail_reference: "high",
    breakeven_trigger_pct: 0,
    exit_execution: "close",
  },
  opt2b_dyn3_pf: {
    sizing_mode: "equity_pct",
    equity_pct_per_stock: 3.33,
    per_stock_capital: 10000,
    max_open_positions: 30,
    reinvest_profits: true,
    stop_loss_pct: 16,
    take_profit_pct: 500,
    enable_trailing_sl: true,
    trailing_sl_pct: 10,
    trailing_activation_pct: 12,
    trail_reference: "close",
    breakeven_trigger_pct: 0,
    exit_execution: "close",
  },
  opt_cons_1y: {
    sizing_mode: "fixed",
    per_stock_capital: 10000,
    max_open_positions: 30,
    reinvest_profits: true,
    stop_loss_pct: 8,
    take_profit_pct: 500,
    enable_trailing_sl: true,
    trailing_sl_pct: 10,
    trailing_activation_pct: 15,
    trail_reference: "high",
    breakeven_trigger_pct: 10,
    exit_execution: "close",
  },
};

const PRESET_LABELS = {
  opt_cons_1y: "Conservative 1Y",
  opt1_fixed_1y: "Option #1 (Fixed ₹10k)",
  opt2_dyn5_comp: "Option #2 (Dynamic 5%)",
  opt2b_dyn3_pf: "Option #2b (Dynamic 3.33%)",
  default: "Strategy Default",
};

function updateActiveOptionUI() {
  const btSel = document.getElementById("btPreset");
  const scrSel = document.getElementById("scrPreset");
  const key = btSel.value || "opt1_fixed_1y";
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
  const prev = sel.value || "NIFTY_500";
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

  sel.value = Array.from(sel.options).some((o) => o.value === prev) ? prev : "NIFTY_500";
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
    `<th>Chart</th></tr>`;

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
      take_profit_pct: Number(document.getElementById("btTpPct").value || 500),
      enable_trailing_sl: document.getElementById("btEnableTsl").checked,
      trailing_sl_pct: Number(document.getElementById("btTslPct").value || 6),
      trailing_activation_pct: Number(document.getElementById("btTslAct").value || 8),
      trail_reference: document.getElementById("btTrailRef").value || "high",
      exit_execution: document.getElementById("btExitExec").value || "close",
      breakeven_trigger_pct: Number(document.getElementById("btBreakeven").value || 0),
      max_open_positions: document.getElementById("scrCapMaxOpen").checked
        ? Number(document.getElementById("btMaxPositions").value || 30)
        : 0,
      layer2_filter: document.getElementById("scrLayer2")?.value || "none",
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
  const colSpan = 14;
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
      const entryDateTxt = r.entry_date || "Pending";
      const entryPxTxt = r.entry_price !== null && r.entry_price !== undefined ? `₹${fmtNum(r.entry_price)}` : "-";
      const exitDateTxt = r.exit_date || r.latest_date || "-";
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
    tp_pct: Number(document.getElementById("btTpPct").value || 500),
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
    entry_price: row.entry_price,
    exit_date: row.status === "CLOSED" ? row.exit_date : null,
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
      equity_pct_per_stock: Number(document.getElementById("btEquityPct").value || 3.33),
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
      layer2_filter: document.getElementById("btLayer2")?.value || "none",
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

  const layout = {
    paper_bgcolor: "#121826",
    plot_bgcolor: "#121826",
    font: { color: "#e6edf7", size: 12 },
    margin: { l: 65, r: 24, t: 16, b: 28 },
    dragmode: false,
    xaxis: {
      gridcolor: "#1e293b",
      rangeslider: { visible: true, thickness: 0.08, bgcolor: "#0b0f17", bordercolor: "#263248" },
    },
    yaxis: {
      domain: [0.3, 1.0],
      gridcolor: "#1e293b",
      title: state.equityLogScale ? "Equity (₹, Log)" : "Equity (₹)",
      type: state.equityLogScale ? "log" : "linear",
      fixedrange: true,
    },
    yaxis2: { domain: [0.0, 0.24], gridcolor: "#1e293b", title: "DD %", fixedrange: true },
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
    body.innerHTML = `<tr><td colspan="16" style="text-align:center; color:var(--text-muted); padding:20px;">No trades match filter.</td></tr>`;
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
        <td>${t.entry_date}</td>
        <td><strong>₹${fmtNum(t.entry_price)}</strong></td>
        <td>${t.exit_date}</td>
        <td>₹${fmtNum(t.exit_price)}</td>
        <td>${t.shares}</td>
        <td>₹${fmtNum(t.invested, 0)}</td>
        <td class="${pnlCls}"><strong>${t.pnl >= 0 ? "+" : ""}₹${fmtNum(t.pnl)}</strong></td>
        <td class="${pnlCls}"><strong>${t.return_pct >= 0 ? "+" : ""}${fmtNum(t.return_pct)}%</strong></td>
        <td class="pos">+${fmtNum(t.max_gain_pct)}%</td>
        <td>${t.holding_days}</td>
        <td><span class="badge ${badgeCls}">${t.exit_reason}</span>${adjTag}</td>
        <td><button class="btn btn-sm btn-primary" onclick="event.stopPropagation(); openTradeChart('${t.symbol}', '${t.breakout_date}', '${t.entry_date}')">📈 Chart</button></td>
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
    entry_price: t.entry_price,
    exit_date: t.exit_date,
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
    metaParts.push(`<span>Entry (Open): <strong>${ctx.entry_date} @ ₹${fmtNum(ctx.entry_price)}</strong></span>`);
  }
  const { initialSl, tpPrice } = window.computeEntrySlTslLines(data, ctx);
  if (initialSl) metaParts.push(`<span>SL: <strong class="neg">₹${fmtNum(initialSl)}</strong></span>`);
  if (tpPrice) metaParts.push(`<span>Target: <strong style="color:#67e8f9;">₹${fmtNum(tpPrice)}</strong></span>`);
  if (ctx.growth_pct !== undefined && ctx.growth_pct !== null && !ctx.exit_date) {
    const cls = ctx.growth_pct >= 0 ? "pos" : "neg";
    metaParts.push(`<span>Growth from Entry: <strong class="${cls}">${ctx.growth_pct >= 0 ? "+" : ""}${fmtNum(ctx.growth_pct)}%</strong></span>`);
  }
  if (ctx.exit_date) metaParts.push(`<span>Exit: <strong>${ctx.exit_date} @ ₹${fmtNum(ctx.exit_price)} (${ctx.exit_reason})</strong></span>`);
  if (ctx.pnl !== undefined && ctx.pnl !== null) {
    const cls = ctx.pnl >= 0 ? "pos" : "neg";
    metaParts.push(`<span>P&amp;L: <strong class="${cls}">${ctx.pnl >= 0 ? "+" : ""}₹${fmtNum(ctx.pnl)} (${fmtNum(ctx.return_pct)}%)</strong></span>`);
  }
  const adjNote = ctx.data_note || (data.sanitized_events && data.sanitized_events.length ? data.sanitized_events.map((e) => e.note).join("; ") : "");
  if (adjNote) metaParts.push(`<span>Data Adj: <strong style="color:#7dd3fc;">${adjNote}</strong></span>`);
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
    parts.push(`<span>Entry: <strong>${ctx.entry_date} @ ₹${fmtNum(ctx.entry_price)}</strong></span>`);
  }
  if (initialSl) parts.push(`<span>SL: <strong class="neg">₹${fmtNum(initialSl)}</strong></span>`);
  if (lastTsl && (!initialSl || Math.abs(lastTsl - initialSl) > 0.05)) {
    parts.push(`<span>TSL: <strong style="color:#fdba74;">₹${fmtNum(lastTsl)}</strong></span>`);
  }
  if (ctx.exit_date) {
    const pCls = (ctx.pnl ?? 0) >= 0 ? "pos" : "neg";
    parts.push(`<span>Exit: <strong>${ctx.exit_date} @ ₹${fmtNum(ctx.exit_price)} (${ctx.exit_reason})</strong></span>`);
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
  initTabs();
  bindCollapseToggle("btnToggleScreenerCard", "screenerFilterBody", "▼ Show Filters", "▲ Hide Filters");
  bindCollapseToggle("btnToggleBtCard", "btConfigBody", "▼ Show Config", "▲ Hide Config");
  applyStrategyVisibility();
  loadStatus();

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
  };
  document.getElementById("chartModal").onclick = (e) => {
    if (e.target.id === "chartModal") {
      document.getElementById("chartModal").classList.add("hidden");
    }
  };
  document.getElementById("btnZoomIn").onclick = () => window.zoomSwingChart("popupChartDiv", 0.65);
  document.getElementById("btnZoomOut").onclick = () => window.zoomSwingChart("popupChartDiv", 1.55);
  document.getElementById("btnZoomReset").onclick = () => window.zoomSwingChart("popupChartDiv", 0);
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
      document.getElementById("chartModalBox").classList.remove("maximized");
    }
  });
});
