const pipeState = {
  data: null,
  sectorFilter: "ALL",
  s2Mode: "both", // "both" | "pass" | "out"
  hoveredSym: null,
  modalCtx: null,
  modalTf: "daily",
  dlPollTimer: null,
};

const fmtN = (n, d = 2) =>
  n === null || n === undefined || Number.isNaN(n)
    ? "-"
    : Number(n).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });

function getPipeTheme() {
  return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
}

function applyPipeTheme(theme) {
  const norm = theme === "light" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", norm);
  const btn = document.getElementById("btnPipeTheme");
  if (btn) btn.textContent = norm === "light" ? "🌙 Dark Mode" : "☀️ Light Mode";
  try {
    localStorage.setItem("swingbo_theme", norm);
  } catch (_) {}
  if (pipeState.data) drawTrajectoryCanvas();
  const modal = document.getElementById("chartModal");
  if (modal && !modal.classList.contains("hidden") && pipeState.modalCtx) renderPipeModalChart();
}

async function pGet(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}

async function pPost(url, body = {}) {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}

function makeSparkSvg(curve, isPos) {
  if (!curve || curve.length < 2) return "";
  const w = 110;
  const h = 24;
  let minV = Math.min(...curve);
  let maxV = Math.max(...curve);
  if (maxV - minV < 1e-4) {
    maxV += 1;
    minV -= 1;
  }
  const pts = curve
    .map((v, i) => {
      const x = (i / (curve.length - 1)) * w;
      const y = h - 2 - ((v - minV) / (maxV - minV)) * (h - 4);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
  const col = isPos ? "#10b981" : "#ef4444";
  const area = `0,${h} ${pts} ${w},${h}`;
  return `<svg class="spark-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
    <polygon points="${area}" fill="${col}" fill-opacity="0.14"></polygon>
    <polyline points="${pts}" fill="none" stroke="${col}" stroke-width="1.5" stroke-linejoin="round"></polyline>
  </svg>`;
}

async function loadPipeStatusAndInit() {
  const st = await pGet("/api/status");
  const s = st.store || {};
  const dot = document.getElementById("pipeDot");
  const txt = document.getElementById("pipeStatusText");
  if (s.loaded) {
    dot.classList.add("ok");
    txt.textContent = `Cache: ${s.symbols_count} stocks · ${s.min_date} → ${s.max_date}`;
  } else {
    dot.classList.remove("ok");
    txt.textContent = "Local cache empty — click Flash Sync or Download";
  }

  const uniSel = document.getElementById("pipeUniverse");
  const prevUni = uniSel.value;
  uniSel.innerHTML = "";
  (st.universes || []).forEach((u) => {
    const opt = document.createElement("option");
    opt.value = u.key;
    opt.textContent = `${u.label} (${u.count})`;
    uniSel.appendChild(opt);
  });
  const allOpt = document.createElement("option");
  allOpt.value = "ALL_DOWNLOADED";
  allOpt.textContent = `All Downloaded (${s.symbols_count || 0})`;
  uniSel.appendChild(allOpt);
  if (prevUni && Array.from(uniSel.options).some((o) => o.value === prevUni)) {
    uniSel.value = prevUni;
  } else if (Array.from(uniSel.options).some((o) => o.value === "ALL_NSE")) {
    uniSel.value = "ALL_NSE";
  }

  const dateEl = document.getElementById("pipeDate");
  if (s.max_date) {
    dateEl.min = s.min_date || "";
    dateEl.max = s.max_date;
    if (!dateEl.value) dateEl.value = s.max_date;
  }

  if (st.download?.running) startPipeSyncPoll();
  if (s.loaded) await evaluatePipelineUI();
}

async function evaluatePipelineUI() {
  const btn = document.getElementById("btnPipeRun");
  btn.disabled = true;
  try {
    const payload = {
      universe: document.getElementById("pipeUniverse").value || "ALL_NSE",
      as_of_date: document.getElementById("pipeDate").value || null,
      strategy: document.getElementById("pipeStrategy").value || "weekly_bo_52w",
      preset: document.getElementById("pipePreset").value || "opt2_dyn5_comp",
      layer2_filter: document.getElementById("pipeLayer2").value || "inst_trend_obv",
      sector_filter: pipeState.sectorFilter || "ALL",
    };
    const res = await pPost("/api/pipeline/evaluate", payload);
    if (!res.ok) {
      alert(res.error || "Pipeline evaluation failed.");
      return;
    }
    pipeState.data = res;
    document.getElementById("pipeDate").value = res.as_of_date;
    document.getElementById("btnPipePrevDate").disabled = !res.prev_date;
    document.getElementById("btnPipeNextDate").disabled = !res.next_date;
    document.getElementById("btnPipePrevDate").title = res.prev_date ? `Go to ${res.prev_date}` : "Earliest date";
    document.getElementById("btnPipeNextDate").title = res.next_date ? `Go to ${res.next_date}` : "Latest date";
    renderAllPipelineViews();
  } finally {
    btn.disabled = false;
  }
}

function matchesSearch(item) {
  const q = (document.getElementById("pipeSearch")?.value || "").trim().toLowerCase();
  if (!q) return true;
  return (
    (item.symbol || "").toLowerCase().includes(q) ||
    (item.name || "").toLowerCase().includes(q) ||
    (item.sector || "").toLowerCase().includes(q)
  );
}

function renderAllPipelineViews() {
  const d = pipeState.data;
  if (!d) return;
  const sm = d.summary || {};

  document.getElementById("kpiDateBadge").textContent = sm.is_partial_day
    ? `${d.as_of_date} (Partial ${sm.exact_bars_on_date}/${sm.stage0_total})`
    : d.as_of_date;
  const flowMetaEl = document.getElementById("flowHeaderMeta");
  if (flowMetaEl) {
    flowMetaEl.textContent = sm.is_partial_day
      ? `⚠ Partial Candle Day: ${sm.exact_bars_on_date} stocks on ${d.as_of_date} (waiting 15:30 IST close)`
      : "Anchored to Stage 0 Sectors";
    flowMetaEl.style.color = sm.is_partial_day ? "var(--amber)" : "var(--text-muted)";
  }
  document.getElementById("kpiS0Total").textContent = sm.stage0_total;
  document.getElementById("kpiAdvDec").innerHTML =
    `<span class="pos">▲${sm.bullish_count}</span> <span class="neg">▼${sm.bearish_count}</span>`;
  const lead = sm.leading_sector ? `${sm.leading_sector.sector} (${sm.leading_sector.avg_chg_pct >= 0 ? "+" : ""}${sm.leading_sector.avg_chg_pct}%)` : "-";
  const lag = sm.lagging_sector ? `${sm.lagging_sector.sector} (${sm.lagging_sector.avg_chg_pct >= 0 ? "+" : ""}${sm.lagging_sector.avg_chg_pct}%)` : "-";
  document.getElementById("kpiLeadLag").textContent = `Lead: ${lead} | Lag: ${lag}`;

  document.getElementById("kpiS1Tag").textContent = d.strategy === "weekly_bo_52w" ? "Strat 1 · 52W BO" : "Strat 2 · 9-SMA";
  document.getElementById("s1StratLbl").textContent = d.strategy === "weekly_bo_52w" ? "52W + 200/400" : "D/W/M 9-SMA(H)";
  document.getElementById("kpiS1Count").textContent = sm.stage1_count;
  document.getElementById("kpiS2Tag").textContent = d.preset_meta?.label?.split(":")[0] || d.preset;
  document.getElementById("kpiS2PassCount").textContent = sm.stage2_passed_count;
  document.getElementById("kpiS2Sub").textContent = `Alloc ₹${fmtN(d.preset_meta?.per_stock_capital || 10000, 0)} · MP ${d.preset_meta?.max_open_positions || "-"}`;
  document.getElementById("kpiS2OutCount").textContent = sm.stage2_filtered_count;
  document.getElementById("kpiS3Count").textContent = sm.stage3_passed_count;
  document.getElementById("kpiS3Tag").textContent = d.layer2_filter;
  document.getElementById("kpiS3Sub").textContent = `Filtered out by L2: ${sm.stage3_filtered_count}`;
  document.getElementById("pipeEvalSpeed").textContent = `Local cache evaluated in ${d.elapsed_ms} ms`;

  renderStage0Sectors();
  drawTrajectoryCanvas();
  renderStage1Tiles();
  renderStage2Tiles();
  renderStage3Cards();
}

function renderStage0Sectors() {
  const secs = pipeState.data?.stage0_sectors || [];
  document.getElementById("s0SecCount").textContent = secs.length;
  const wrap = document.getElementById("s0SectorList");
  if (!secs.length) {
    wrap.innerHTML = `<div style="color:var(--text-muted); padding:12px;">No sectors loaded.</div>`;
    return;
  }
  wrap.innerHTML = secs
    .map((s) => {
      const active = pipeState.sectorFilter === s.sector;
      const tot = Math.max(1, s.total);
      const bPct = ((s.bullish / tot) * 100).toFixed(0);
      const rPct = (100 - Number(bPct)).toFixed(0);
      const chgCls = s.avg_chg_pct >= 0 ? "pos" : "neg";
      const chgTxt = `${s.avg_chg_pct >= 0 ? "+" : ""}${fmtN(s.avg_chg_pct)}%`;
      const pipeBadges =
        s.s1 > 0
          ? `S1:${s.s1} · <span class="pos">S2:${s.s2_pass}</span> · <span style="color:var(--amber);">Out:${s.s2_out}</span> · <strong class="pos">S3:${s.s3}</strong>`
          : `${s.total} stocks`;
      return `
      <div class="sector-row ${active ? "active" : ""}" data-sector="${s.sector.replace(/"/g, "&quot;")}" onclick="toggleSectorFilter('${s.sector.replace(/'/g, "\\'")}')">
        <div class="sector-top">
          <span>${s.sector}</span>
          <span class="${chgCls}">${chgTxt}</span>
        </div>
        <div class="sector-bar-track">
          <div class="sector-bar-bull" style="width:${bPct}%;"></div>
          <div class="sector-bar-bear" style="width:${rPct}%;"></div>
        </div>
        <div class="sector-meta">
          <span>${pipeBadges}</span>
          <span>${s.bullish}▲/${s.bearish}▼</span>
        </div>
      </div>`;
    })
    .join("");
}

function toggleSectorFilter(sec) {
  pipeState.sectorFilter = pipeState.sectorFilter === sec ? "ALL" : sec;
  evaluatePipelineUI();
}

function renderMiniTile(item, kind) {
  const isPos = (item.day_chg_pct ?? 0) >= 0;
  const cls =
    kind === "s2_out"
      ? "filtered-out"
      : kind === "l2_fail"
        ? "l2-fail"
        : isPos
          ? "bull"
          : "bear";
  const reasonBadge =
    kind === "s2_out" && item.s2_reasons?.length
      ? `<div class="tile-reason" title="${item.s2_reasons.join(" · ")}">${item.s2_reasons[0]}</div>`
      : kind === "l2_fail" && item.l2_missing?.length
        ? `<div class="tile-reason" style="background:rgba(100,116,139,0.22); color:var(--text-muted);">Miss: ${item.l2_missing.join(", ")}</div>`
        : "";
  const extraTag =
    kind === "s2_pass" && item.exit_reason && item.exit_reason !== "Pending Entry"
      ? `<span class="badge ${item.growth_pct >= 0 ? "badge-tp" : "badge-sl"}" style="font-size:9px; padding:1px 4px;">${item.growth_pct >= 0 ? "+" : ""}${fmtN(item.growth_pct, 1)}%</span>`
      : `<span style="color:var(--cyan); font-size:10px; font-weight:700;">+${fmtN(item.breakout_pct, 1)}%</span>`;

  return `
  <div class="mini-tile ${cls}" onmouseenter="highlightStock('${item.symbol}')" onmouseleave="highlightStock(null)" onclick="openPipeStockChart('${item.symbol}')">
    <div class="tile-head">
      <span>${item.symbol}</span>
      <span class="${isPos ? "pos" : "neg"}">${isPos ? "+" : ""}${fmtN(item.day_chg_pct, 1)}%</span>
    </div>
    ${makeSparkSvg(item.curve_15d, isPos)}
    <div class="tile-sub">
      <span>₹${fmtN(item.close, 1)} · ${item.sector.slice(0, 8)}</span>
      ${extraTag}
    </div>
    ${reasonBadge}
  </div>`;
}

function renderStage1Tiles() {
  const rows = (pipeState.data?.stage1_passed || []).filter(matchesSearch);
  document.getElementById("s1BadgeCnt").textContent = rows.length;
  const wrap = document.getElementById("s1TilesWrap");
  if (!rows.length) {
    wrap.innerHTML = `<div style="color:var(--text-muted); padding:16px; text-align:center;">No Stage 1 signals on ${pipeState.data?.as_of_date || "-"}.</div>`;
    return;
  }
  wrap.innerHTML = `<div class="tile-grid">${rows.map((r) => renderMiniTile(r, "s1")).join("")}</div>`;
}

function renderStage2Tiles() {
  const passed = (pipeState.data?.stage2_passed || []).filter(matchesSearch);
  const out = (pipeState.data?.stage2_filtered_out || []).filter(matchesSearch);
  const wrap = document.getElementById("s2TilesWrap");
  const mode = pipeState.s2Mode;

  let html = "";
  if (mode === "both" || mode === "pass") {
    html += `<div class="stage-subhead pass"><span>✅ Stage 2 Passed (Option Accepted)</span><strong>${passed.length}</strong></div>`;
    html += passed.length
      ? `<div class="tile-grid">${passed.map((r) => renderMiniTile(r, "s2_pass")).join("")}</div>`
      : `<div style="color:var(--text-muted); font-size:11.5px; padding:8px;">None passed this Option.</div>`;
  }
  if (mode === "both" || mode === "out") {
    html += `<div class="stage-subhead out"><span>🚫 Filtered Out in Stage 2</span><strong>${out.length}</strong></div>`;
    html += out.length
      ? `<div class="tile-grid">${out.map((r) => renderMiniTile(r, "s2_out")).join("")}</div>`
      : `<div style="color:var(--text-muted); font-size:11.5px; padding:8px;">0 stocks excluded by this Option.</div>`;
  }
  wrap.innerHTML = html;
}

function renderStage3Cards() {
  const finalists = (pipeState.data?.stage3_passed || []).filter(matchesSearch);
  const l2Out = (pipeState.data?.stage3_filtered_out || []).filter(matchesSearch);
  document.getElementById("s3BadgeCnt").textContent = finalists.length;
  const wrap = document.getElementById("s3CardsWrap");
  const showOut = document.getElementById("chkS3ShowOut")?.checked;

  let html = "";
  if (!finalists.length) {
    html += `<div style="color:var(--text-muted); font-size:12px; padding:12px; text-align:center;">No stocks passed all Stage 0 → 3 filters on this date.</div>`;
  } else {
    html += finalists
      .map((r) => {
        const chgCls = r.day_chg_pct >= 0 ? "pos" : "neg";
        const c = r.l2_checks || {};
        const pill = (ok, lbl) => `<span class="l2-pill ${ok ? "ok" : "miss"}">${ok ? "✓" : "✗"} ${lbl}</span>`;
        return `
        <div class="spot-card" onmouseenter="highlightStock('${r.symbol}')" onmouseleave="highlightStock(null)" onclick="openPipeStockChart('${r.symbol}')">
          <div class="spot-head">
            <div>
              <span class="spot-sym">${r.symbol}</span>
              <span class="badge badge-info">${r.sector}</span>
            </div>
            <div style="text-align:right;">
              <strong style="font-size:13.5px;">₹${fmtN(r.close)}</strong>
              <div class="${chgCls}" style="font-size:11px; font-weight:700;">${r.day_chg_pct >= 0 ? "+" : ""}${fmtN(r.day_chg_pct)}% (BO +${fmtN(r.breakout_pct, 1)}%)</div>
            </div>
          </div>
          ${makeSparkSvg(r.curve_15d, true)}
          <div class="spot-chips">
            ${pill(c.near_52h, "52W High")}
            ${pill(c.sma50_up, "SMA50↑")}
            ${pill(c.obv_rising, "OBV↑")}
            ${pill(c.inst_vol_10d, "10D Vol")}
            ${pill(c.fvg_15d, "FVG")}
          </div>
          <div style="display:flex; justify-content:space-between; font-size:10.5px; color:var(--text-muted);">
            <span>MCap: <strong>${r.market_cap_cr ? "₹" + fmtN(r.market_cap_cr, 0) + " Cr" : "-"}</strong> · L2 <strong>${r.l2_score}/5</strong></span>
            <span>SL: <strong class="neg">₹${fmtN(r.initial_sl)}</strong></span>
          </div>
        </div>`;
      })
      .join("");
  }

  if (showOut && l2Out.length) {
    html += `<div class="stage-subhead l2out" style="margin-top:6px;"><span>Filtered Out by Layer 2</span><strong>${l2Out.length}</strong></div>`;
    html += `<div class="tile-grid">${l2Out.map((r) => renderMiniTile(r, "l2_fail")).join("")}</div>`;
  }
  wrap.innerHTML = html;
}

// Compute each Sector's exact left-side Y coordinate from Stage 0 DOM rows (live-synced on scroll!)
function getSectorOriginMap(canvasRect, padT, plotH) {
  const sectors = pipeState.data?.stage0_sectors || [];
  const map = {};
  const listEl = document.getElementById("s0SectorList");
  const rows = listEl ? Array.from(listEl.querySelectorAll(".sector-row[data-sector]")) : [];

  rows.forEach((row) => {
    const sec = row.getAttribute("data-sector");
    const r = row.getBoundingClientRect();
    const relY = r.top + r.height / 2 - canvasRect.top;
    // Clamp softly to canvas bounds if scrolled above/below viewport
    map[sec] = Math.max(padT + 4, Math.min(padT + plotH - 4, relY));
  });

  // Fallback for any sector without a row
  sectors.forEach((s, i) => {
    if (map[s.sector] === undefined) {
      map[s.sector] = padT + ((i + 0.5) / Math.max(1, sectors.length)) * plotH;
    }
  });
  return map;
}

// Sector-Anchored Flow & Trajectory Canvas: curves start at stock's Stage 0 Sector Y -> flow to Stage 1+!
function drawTrajectoryCanvas() {
  const canvas = document.getElementById("pipeTrajectoryCanvas");
  const d = pipeState.data;
  if (!canvas || !d) return;

  const rect = canvas.parentElement.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  const W = Math.max(250, Math.floor(rect.width));
  const H = Math.max(380, Math.floor(rect.height));
  canvas.width = W * dpr;
  canvas.height = H * dpr;

  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  const isLight = getPipeTheme() === "light";
  ctx.fillStyle = isLight ? "#f8fafc" : "#0b0f17";
  ctx.fillRect(0, 0, W, H);

  const items = d.waterfall_stocks || [];
  if (!items.length) return;

  const padL = 12;
  const padR = 72; // space on right for ranked waterfall bars + Stage 1 handoff lines
  const padT = 30;
  const padB = 20;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const sectorYMap = getSectorOriginMap(rect, padT, plotH);

  // Compute Y scale for target positions on right side (based on 15D normalized return)
  let minY = -8;
  let maxY = 8;
  items.forEach((it) => {
    (it.curve_15d || []).forEach((v) => {
      if (v < minY) minY = v;
      if (v > maxY) maxY = v;
    });
  });
  const span = Math.max(4, maxY - minY);
  minY -= span * 0.08;
  maxY += span * 0.08;
  const yForRet = (v) => padT + ((maxY - v) / (maxY - minY)) * plotH;

  // Background horizontal grid & right-side % labels
  ctx.strokeStyle = isLight ? "#e2e8f0" : "#1e293b";
  ctx.lineWidth = 1;
  ctx.font = "9.5px system-ui, sans-serif";
  ctx.fillStyle = isLight ? "#64748b" : "#94a3b8";
  const ticks = 4;
  for (let i = 0; i <= ticks; i++) {
    const val = minY + ((maxY - minY) * i) / ticks;
    const y = yForRet(val);
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(padL + plotW, y);
    ctx.stroke();
  }

  // Right-side ranked waterfall target slots
  const barX0 = padL + plotW + 10;
  const maxBarW = padR - 28;
  const maxAbs = Math.max(1, ...items.map((it) => Math.abs(it.window_ret_pct || 0)));
  const rowH = Math.max(2, plotH / Math.max(1, items.length));
  const targetYMap = {};
  items.forEach((it, idx) => {
    targetYMap[it.symbol] = padT + (idx + 0.5) * rowH;
  });

  // Top Stage bead concentration strip
  items.forEach((it, idx) => {
    if (!it.s1_pass) return;
    const bx = padL + ((idx + 0.5) / Math.max(1, items.length)) * plotW;
    ctx.fillStyle = it.s3_pass ? "#10b981" : it.s2_pass ? "#8b5cf6" : "#f59e0b";
    ctx.beginPath();
    ctx.arc(bx, it.s3_pass ? 12 : 21, it.s3_pass ? 3.8 : 2.8, 0, Math.PI * 2);
    ctx.fill();
  });

  // Draw curves anchored at LEFT = exact Sector Y, flowing cleanly -> RIGHT = stock's ranked row & Stage 1
  const sortedForDraw = [...items].sort((a, b) => (a.s1_pass ? 1 : 0) - (b.s1_pass ? 1 : 0));

  sortedForDraw.forEach((it) => {
    const c = it.curve_15d || [];
    const originY = sectorYMap[it.sector] ?? padT + plotH * 0.5;
    const destY = targetYMap[it.symbol] ?? yForRet(it.window_ret_pct || 0);
    const isHov = pipeState.hoveredSym === it.symbol;
    const lastV = c.length ? c[c.length - 1] : 0;

    // Blend smooth Sector -> Momentum Trajectory -> DestY path
    ctx.beginPath();
    const steps = Math.max(12, c.length || 15);
    const ampScale = Math.min(26, plotH * 0.08);
    for (let j = 0; j < steps; j++) {
      const t = j / (steps - 1); // 0..1 from Sector (left) to Stage 1 (right)
      const x = padL + t * plotW;
      // Smooth S-curve transition from sector originY to ranked destY
      const smoothT = t * t * (3 - 2 * t);
      const baseLineY = originY + (destY - originY) * smoothT;
      // Overlay normalized 15d price swing ripple in the middle (taped to 0 at t=0 and t=1)
      const env = Math.sin(Math.PI * t);
      const cIdx = Math.min(Math.max(0, c.length - 1), Math.floor(t * Math.max(0, c.length - 1)));
      const vRel = c.length ? ((c[cIdx] - (c[0] || 0)) / Math.max(4, span)) * ampScale : 0;
      const y = Math.max(padT, Math.min(padT + plotH, baseLineY - vRel * env));
      if (j === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }

    if (isHov) {
      ctx.strokeStyle = "#22d3ee";
      ctx.lineWidth = 2.8;
      ctx.globalAlpha = 1.0;
    } else if (it.s3_pass) {
      ctx.strokeStyle = "#10b981";
      ctx.lineWidth = 1.9;
      ctx.globalAlpha = 0.92;
    } else if (it.s1_pass) {
      ctx.strokeStyle = it.s2_pass ? "#3b82f6" : "#f59e0b";
      ctx.lineWidth = 1.4;
      ctx.globalAlpha = 0.78;
    } else {
      ctx.strokeStyle = lastV >= 0 ? "#10b981" : "#ef4444";
      ctx.lineWidth = 0.8;
      ctx.globalAlpha = isLight ? 0.22 : 0.18;
    }
    ctx.stroke();

    // Draw Sector anchor dot on left + Stage 1 handoff arrow on right for active signals / hovered stock
    if (isHov || it.s1_pass) {
      ctx.globalAlpha = 1.0;
      ctx.fillStyle = isHov ? "#22d3ee" : it.s3_pass ? "#10b981" : "#f59e0b";
      ctx.beginPath();
      ctx.arc(padL, originY, isHov ? 4.5 : 3.0, 0, Math.PI * 2);
      ctx.fill();

      // Dotted connector moving right to Stage 1
      ctx.save();
      ctx.setLineDash([2, 2]);
      ctx.beginPath();
      ctx.moveTo(barX0, destY);
      ctx.lineTo(W - 2, destY);
      ctx.stroke();
      ctx.restore();
    }
    ctx.globalAlpha = 1.0;
  });

  // Ranked Waterfall bars on the right edge leading into Stage 1
  pipeState._wfBoxes = [];
  items.forEach((it, idx) => {
    const by = padT + idx * rowH;
    const ret = it.window_ret_pct || 0;
    const bw = Math.max(4, (Math.abs(ret) / maxAbs) * maxBarW);
    const isHov = pipeState.hoveredSym === it.symbol;
    ctx.fillStyle = isHov
      ? "#22d3ee"
      : it.s3_pass
        ? "#10b981"
        : it.s2_pass
          ? "#3b82f6"
          : it.s1_pass
            ? "#f59e0b"
            : ret >= 0
              ? "rgba(16,185,129,0.55)"
              : "rgba(239,68,68,0.55)";
    ctx.fillRect(barX0, by, bw, Math.max(1.6, rowH - 1));
    pipeState._wfBoxes.push({ x: barX0, y: by, w: padR, h: Math.max(5, rowH), item: it });
  });
}

function highlightStock(sym) {
  pipeState.hoveredSym = sym;
  drawTrajectoryCanvas();
}

function wireCanvasInteractions() {
  const canvas = document.getElementById("pipeTrajectoryCanvas");
  const tip = document.getElementById("pipeCanvasTip");
  if (!canvas) return;

  canvas.addEventListener("mousemove", (e) => {
    const boxes = pipeState._wfBoxes || [];
    const rect = canvas.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const hit = boxes.find((b) => my >= b.y && my <= b.y + b.h && mx >= b.x - 20);
    if (hit) {
      const it = hit.item;
      if (pipeState.hoveredSym !== it.symbol) {
        pipeState.hoveredSym = it.symbol;
        drawTrajectoryCanvas();
      }
      const stLbl = it.s3_pass ? "Stage 3 Finalist" : it.s2_pass ? "Stage 2 Pass" : it.s1_pass ? "Stage 1 Signal" : "Stage 0 Universe";
      tip.innerHTML = `<strong>${it.symbol}</strong> (${it.sector})<br/>Close: ₹${fmtN(it.close)} · 15D: <strong>${it.window_ret_pct >= 0 ? "+" : ""}${fmtN(it.window_ret_pct)}%</strong><br/><span style="color:var(--cyan);">${stLbl}</span>`;
      tip.style.left = `${Math.min(rect.width - 200, Math.max(8, mx - 180))}px`;
      tip.style.top = `${Math.max(8, my - 24)}px`;
      tip.classList.remove("hidden");
    } else {
      tip.classList.add("hidden");
      if (pipeState.hoveredSym) {
        pipeState.hoveredSym = null;
        drawTrajectoryCanvas();
      }
    }
  });
  canvas.addEventListener("mouseleave", () => {
    tip.classList.add("hidden");
    if (pipeState.hoveredSym) {
      pipeState.hoveredSym = null;
      drawTrajectoryCanvas();
    }
  });
  canvas.addEventListener("click", () => {
    if (pipeState.hoveredSym) openPipeStockChart(pipeState.hoveredSym);
  });
}

async function openPipeStockChart(symbol) {
  const d = pipeState.data;
  if (!d) return;
  const allPools = [...(d.stage3_passed || []), ...(d.stage2_passed || []), ...(d.stage2_filtered_out || []), ...(d.stage1_passed || []), ...(d.waterfall_stocks || [])];
  const row = allPools.find((x) => x.symbol === symbol) || { symbol };
  pipeState.modalCtx = {
    symbol,
    name: row.name || symbol,
    strategy: d.strategy,
    breakout_date: row.s1_pass ? d.as_of_date : "",
    entry_date: row.entry_date || null,
    entry_price: row.entry_price || null,
    exit_date: row.status === "CLOSED" ? row.exit_date : null,
    exit_price: row.status === "CLOSED" ? row.exit_price : null,
    exit_reason: row.status === "CLOSED" ? row.exit_reason : null,
    initial_sl: row.initial_sl || null,
    tp_price: row.tp_price || null,
    sl_trail: row.sl_trail || null,
    prev_52w_high: row.ref_level || null,
  };
  pipeState.modalTf = "daily";
  document.getElementById("chartModalBox").classList.remove("maximized");
  document.getElementById("chartModal").classList.remove("is-maximized");
  document.getElementById("btnModalMaximize").textContent = "⛶ Maximize";
  document.getElementById("modalMaxLink").href = `/chart/${encodeURIComponent(symbol)}?strategy=${encodeURIComponent(d.strategy)}&breakout_date=${encodeURIComponent(d.as_of_date)}`;
  document.getElementById("chartModal").classList.remove("hidden");
  await renderPipeModalChart();
}

async function renderPipeModalChart() {
  const ctx = pipeState.modalCtx;
  if (!ctx) return;
  const params = new URLSearchParams({
    strategy: ctx.strategy || "mtf_sma9_high_cross",
    timeframe: pipeState.modalTf,
  });
  if (ctx.breakout_date) params.set("breakout_date", ctx.breakout_date);
  if (ctx.exit_date) params.set("exit_date", ctx.exit_date);
  const data = await pGet(`/api/chart-data/${encodeURIComponent(ctx.symbol)}?${params.toString()}`);
  document.getElementById("modalTitleText").textContent = `${data.symbol} — ${data.name || data.symbol}`;
  document.getElementById("modalBreakoutBadge").textContent = `Date: ${pipeState.data?.as_of_date || "-"}`;
  const parts = [
    `<span>Sector: <strong>${data.sector || "-"}</strong></span>`,
    `<span>MCap: <strong>${data.market_cap_cr ? "₹" + fmtN(data.market_cap_cr, 1) + " Cr" : "-"}</strong></span>`,
  ];
  if (data.layer2 && window.formatLayer2MetaHtml) {
    parts.push(`<span style="flex-basis:100%;">${window.formatLayer2MetaHtml(data.layer2)}</span>`);
  }
  document.getElementById("modalMetaBar").innerHTML = parts.join("");
  window.renderSwingChart("popupChartDiv", data, ctx);
}

async function triggerPipeFlashSync() {
  const res = await pPost("/api/download/start", {
    universe: document.getElementById("pipeUniverse").value || "ALL_NSE",
    history_years: 15,
    mode: "incremental",
  });
  if (res.ok) startPipeSyncPoll();
  else alert(res.message || "Sync already running");
}

function startPipeSyncPoll() {
  document.getElementById("pipeSyncBanner").classList.remove("hidden");
  if (pipeState.dlPollTimer) clearInterval(pipeState.dlPollTimer);
  pipeState.dlPollTimer = setInterval(async () => {
    try {
      const st = await pGet("/api/download/status");
      const dl = st.download;
      document.getElementById("pipeSyncPhase").textContent = (dl.phase || "sync").toUpperCase();
      document.getElementById("pipeSyncMsg").textContent = dl.message || "";
      document.getElementById("pipeSyncPct").textContent = `${dl.progress_pct || 0}%`;
      document.getElementById("pipeSyncFill").style.width = `${dl.progress_pct || 0}%`;
      if (!dl.running) {
        clearInterval(pipeState.dlPollTimer);
        pipeState.dlPollTimer = null;
        await loadPipeStatusAndInit();
        setTimeout(() => document.getElementById("pipeSyncBanner").classList.add("hidden"), 2500);
      }
    } catch (_) {}
  }, 600);
}

window.addEventListener("DOMContentLoaded", () => {
  try {
    applyPipeTheme(localStorage.getItem("swingbo_theme") || "dark");
  } catch (_) {}

  document.getElementById("btnPipeTheme").onclick = () =>
    applyPipeTheme(getPipeTheme() === "light" ? "dark" : "light");
  document.getElementById("btnPipeFlashSync").onclick = triggerPipeFlashSync;
  document.getElementById("btnPipeRun").onclick = evaluatePipelineUI;
  document.getElementById("pipeUniverse").onchange = evaluatePipelineUI;
  document.getElementById("pipeDate").onchange = evaluatePipelineUI;
  document.getElementById("pipeStrategy").onchange = evaluatePipelineUI;
  document.getElementById("pipePreset").onchange = (e) => {
    if (e.target.value === "opt2_dyn5_comp") {
      document.getElementById("pipeLayer2").value = "inst_trend_obv";
    }
    evaluatePipelineUI();
  };
  document.getElementById("btnPipeResetDefaults")?.addEventListener("click", () => {
    const u = document.getElementById("pipeUniverse");
    if (u && Array.from(u.options).some((o) => o.value === "ALL_NSE")) u.value = "ALL_NSE";
    document.getElementById("pipeStrategy").value = "weekly_bo_52w";
    document.getElementById("pipePreset").value = "opt2_dyn5_comp";
    document.getElementById("pipeLayer2").value = "inst_trend_obv";
    if (pipeState.data?.max_date) document.getElementById("pipeDate").value = pipeState.data.max_date;
    pipeState.sectorFilter = "ALL";
    evaluatePipelineUI();
  });
  document.getElementById("pipeLayer2").onchange = evaluatePipelineUI;
  document.getElementById("pipeSearch").oninput = () => {
    renderStage1Tiles();
    renderStage2Tiles();
    renderStage3Cards();
  };
  document.getElementById("s0SectorList")?.addEventListener("scroll", () => {
    if (pipeState.data) requestAnimationFrame(drawTrajectoryCanvas);
  });
  document.getElementById("btnPipeResetSector").onclick = () => {
    pipeState.sectorFilter = "ALL";
    evaluatePipelineUI();
  };
  document.getElementById("btnPipePrevDate").onclick = () => {
    if (pipeState.data?.prev_date) {
      document.getElementById("pipeDate").value = pipeState.data.prev_date;
      evaluatePipelineUI();
    }
  };
  document.getElementById("btnPipeNextDate").onclick = () => {
    if (pipeState.data?.next_date) {
      document.getElementById("pipeDate").value = pipeState.data.next_date;
      evaluatePipelineUI();
    }
  };
  document.getElementById("btnPipeLatestDate").onclick = () => {
    if (pipeState.data?.max_date) {
      document.getElementById("pipeDate").value = pipeState.data.max_date;
      evaluatePipelineUI();
    }
  };

  const setS2Mode = (m) => {
    pipeState.s2Mode = m;
    document.getElementById("btnS2ModeBoth").classList.toggle("btn-primary", m === "both");
    document.getElementById("btnS2ModePass").classList.toggle("btn-primary", m === "pass");
    document.getElementById("btnS2ModeOut").classList.toggle("btn-primary", m === "out");
    renderStage2Tiles();
  };
  document.getElementById("btnS2ModeBoth").onclick = () => setS2Mode("both");
  document.getElementById("btnS2ModePass").onclick = () => setS2Mode("pass");
  document.getElementById("btnS2ModeOut").onclick = () => setS2Mode("out");
  document.getElementById("chkS3ShowOut").onchange = renderStage3Cards;

  // Chart modal wiring
  document.getElementById("btnCloseModal").onclick = () => document.getElementById("chartModal").classList.add("hidden");
  document.getElementById("btnTfDaily").onclick = () => { pipeState.modalTf = "daily"; renderPipeModalChart(); };
  document.getElementById("btnTfWeekly").onclick = () => { pipeState.modalTf = "weekly"; renderPipeModalChart(); };
  document.getElementById("btnTfMonthly").onclick = () => { pipeState.modalTf = "monthly"; renderPipeModalChart(); };
  document.getElementById("btnZoomIn").onclick = () => window.zoomSwingChart("popupChartDiv", 0.65);
  document.getElementById("btnZoomOut").onclick = () => window.zoomSwingChart("popupChartDiv", 1.55);
  document.getElementById("btnZoomYIn").onclick = () => window.zoomSwingChartY("popupChartDiv", 0.65);
  document.getElementById("btnZoomYOut").onclick = () => window.zoomSwingChartY("popupChartDiv", 1.55);
  document.getElementById("btnZoomYReset").onclick = () => window.zoomSwingChartY("popupChartDiv", 0);
  document.getElementById("btnZoomReset").onclick = () => window.zoomSwingChart("popupChartDiv", 0);
  document.getElementById("btnModalMaximize").onclick = (e) => {
    const box = document.getElementById("chartModalBox");
    const isMax = box.classList.toggle("maximized");
    document.getElementById("chartModal").classList.toggle("is-maximized", isMax);
    e.target.textContent = isMax ? "🗗 Restore" : "⛶ Maximize";
    setTimeout(() => Plotly.Plots.resize("popupChartDiv"), 60);
  };

  window.addEventListener("resize", () => { if (pipeState.data) drawTrajectoryCanvas(); });
  wireCanvasInteractions();
  loadPipeStatusAndInit();
});
