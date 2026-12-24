/**
 * Shared Plotly chart renderer for Popup Modal, Maximized Chart Page, and Hover Mini-Chart.
 * - Centers Breakout/Signal Day in the middle of the viewport by default.
 * - Draws Entry, Initial SL, Trailing SL (TSL), and Potential Target (TP) lines from entered candle.
 * - Supports Zoom In / Zoom Out / Reset buttons + mouse/scrollbar zoom with automatic Y-axis fit.
 */
window.computeEntrySlTslLines = function computeEntrySlTslLines(data, ctx) {
  const hasEntry = ctx.entry_date && ctx.entry_price !== null && ctx.entry_price !== undefined;
  if (!hasEntry || !data.dates || !data.dates.length) {
    return { initialSl: null, tpPrice: null, slTrail: [] };
  }

  const entryPx = Number(ctx.entry_price);
  const slPct = Number(ctx.sl_pct ?? 8);
  const tpPct = Number(ctx.tp_pct ?? 500);
  const enableTsl = ctx.enable_tsl !== undefined ? !!ctx.enable_tsl : true;
  const tslPct = Number(ctx.tsl_pct ?? 10);
  const tslActPct = Number(ctx.tsl_act_pct ?? 15);
  const bePct = Number(ctx.be_pct ?? 0);
  const trailRef = ctx.trail_ref || "high";

  const initialSl =
    ctx.initial_sl !== null && ctx.initial_sl !== undefined && ctx.initial_sl > 0
      ? Number(ctx.initial_sl)
      : slPct > 0
        ? Number((entryPx * (1 - slPct / 100)).toFixed(2))
        : null;

  const tpPrice =
    ctx.tp_price !== null && ctx.tp_price !== undefined && ctx.tp_price > 0
      ? Number(ctx.tp_price)
      : tpPct > 0
        ? Number((entryPx * (1 + tpPct / 100)).toFixed(2))
        : null;

  // Use exact backtest/screener sl_trail if provided
  if (Array.isArray(ctx.sl_trail) && ctx.sl_trail.length > 0) {
    const trail = ctx.sl_trail.map((p) => [p[0], Number(p[1])]);
    const lastDate = ctx.exit_date || data.dates[data.dates.length - 1];
    if (trail[0][0] !== ctx.entry_date && initialSl) {
      trail.unshift([ctx.entry_date, initialSl]);
    }
    if (lastDate && trail[trail.length - 1][0] < lastDate) {
      trail.push([lastDate, trail[trail.length - 1][1]]);
    }
    return { initialSl, tpPrice, slTrail: trail };
  }

  // Otherwise compute daily stepped TSL from entered candle forward
  if (!enableTsl || tslPct <= 0 || data.timeframe !== "daily") {
    return { initialSl, tpPrice, slTrail: [] };
  }

  const startIdx = data.dates.findIndex((d) => d >= ctx.entry_date);
  if (startIdx < 0) return { initialSl, tpPrice, slTrail: [] };

  let activeSl = initialSl || 0;
  let peak = entryPx;
  let activated = tslActPct <= 0;
  const trail = activeSl > 0 ? [[data.dates[startIdx], Number(activeSl.toFixed(2))]] : [];

  for (let i = startIdx; i < data.dates.length; i++) {
    const h = data.high[i];
    const c = data.close[i];
    const refPx = trailRef === "close" ? c : h;
    if (refPx !== null && refPx > peak) peak = refPx;

    if (bePct > 0 && peak >= entryPx * (1 + bePct / 100)) {
      if (entryPx > activeSl) activeSl = entryPx;
    }
    if (!activated && peak >= entryPx * (1 + tslActPct / 100)) {
      activated = true;
    }
    if (activated) {
      const candidate = peak * (1 - tslPct / 100);
      if (candidate > activeSl) activeSl = candidate;
    }
    if (activeSl > 0) {
      const rounded = Number(activeSl.toFixed(2));
      if (!trail.length || Math.abs(trail[trail.length - 1][1] - rounded) >= 0.01 || i === data.dates.length - 1) {
        trail.push([data.dates[i], rounded]);
      }
    }
  }
  return { initialSl, tpPrice, slTrail: trail };
};

window._swingChartState = {};

window.formatLayer2MetaHtml = function formatLayer2MetaHtml(layer2) {
  const s = layer2 && layer2.snapshot ? layer2.snapshot : null;
  if (!s) return "";
  const isLight = document.documentElement.getAttribute("data-theme") === "light";
  const okCol = isLight ? "#059669" : "#6ee7b7";
  const failCol = isLight ? "#64748b" : "#94a3b8";
  const ok = (b, txt) =>
    `<span style="color:${b ? okCol : failCol};">${b ? "✓" : "✗"} ${txt}</span>`;
  const distTxt = s.dist_52h_pct !== null && s.dist_52h_pct !== undefined ? `${s.dist_52h_pct >= 0 ? "+" : ""}${s.dist_52h_pct.toFixed(1)}%` : "-";
  const rvolTxt = s.rvol !== null && s.rvol !== undefined ? `${s.rvol.toFixed(1)}x` : "-";
  const g10Txt = s.max_green_rvol_10d !== null && s.max_green_rvol_10d !== undefined ? `${s.max_green_rvol_10d.toFixed(1)}x` : "-";
  return (
    `<span class="badge badge-info" style="margin-left:0;">L2 Inst (${s.score}/5 @ ${s.date})</span> ` +
    `${ok(s.near_52h, `52W High (${distTxt})`)} · ` +
    `${ok(s.sma50_up, "SMA50↑")} · ` +
    `${ok(s.above_200, ">SMA200")} · ` +
    `${ok(s.obv_rising, "OBV↑")} · ` +
    `${ok(s.inst_vol_10d, `10D Vol (Sig ${rvolTxt}, Max ${g10Txt})`)} · ` +
    `${ok(s.fvg_15d, "Bullish FVG")}`
  );
};

window.zoomSwingChart = function zoomSwingChart(elId, factor) {
  const gd = document.getElementById(elId);
  const st = window._swingChartState[elId];
  if (!gd || !st || !gd.layout || !gd.layout.xaxis) return;

  if (factor === 0) {
    st.manualYZoom = false;
    Plotly.relayout(gd, {
      "xaxis.range": [...st.defaultRange],
      "yaxis.range": [...st.defaultYRange],
    });
    return;
  }

  const cur = gd.layout.xaxis.range || st.defaultRange;
  let r0 = Number(cur[0]);
  let r1 = Number(cur[1]);
  if (Number.isNaN(r0) || Number.isNaN(r1)) return;

  // Keep zoom centered around breakout/current center
  const center = (r0 + r1) / 2;
  const half = Math.max(6, ((r1 - r0) / 2) * factor);
  const maxSpan = st.nDates + Math.max(30, Math.round(st.nDates * 0.25));
  const new0 = Math.max(0, center - half);
  const new1 = Math.min(maxSpan, center + half);
  if (new1 - new0 < 6) return;

  Plotly.relayout(gd, { "xaxis.range": [new0, new1] });
};

window.zoomSwingChartY = function zoomSwingChartY(elId, factor) {
  const gd = document.getElementById(elId);
  const st = window._swingChartState[elId];
  if (!gd || !st || !gd.layout || !gd.layout.yaxis) return;

  if (factor === 0) {
    st.manualYZoom = false;
    const xCur = gd.layout.xaxis?.range || st.defaultRange;
    const i0 = Math.max(0, Math.floor(Number(xCur[0])));
    const i1 = Math.min(st.nDates - 1, Math.ceil(Number(xCur[1])));
    const d = st.data;
    if (d && !Number.isNaN(i0) && !Number.isNaN(i1) && i0 <= i1) {
      let lMin = Infinity;
      let hMax = -Infinity;
      for (let i = i0; i <= i1; i++) {
        if (d.low[i] !== null && d.low[i] < lMin) lMin = d.low[i];
        if (d.high[i] !== null && d.high[i] > hMax) hMax = d.high[i];
      }
      if (lMin < Infinity && hMax > -Infinity) {
        Plotly.relayout(gd, { "yaxis.range": [lMin * 0.975, hMax * 1.025] });
        return;
      }
    }
    Plotly.relayout(gd, { "yaxis.range": [...st.defaultYRange] });
    return;
  }

  const curY = gd.layout.yaxis.range || st.defaultYRange;
  const y0 = Number(curY[0]);
  const y1 = Number(curY[1]);
  if (Number.isNaN(y0) || Number.isNaN(y1)) return;
  const mid = (y0 + y1) / 2;
  const half = Math.max(0.5, ((y1 - y0) / 2) * factor);
  st.manualYZoom = true;
  Plotly.relayout(gd, { "yaxis.range": [Math.max(0, mid - half), mid + half] });
};

window.renderSwingChart = function renderSwingChart(elId, data, ctx, opts = {}) {
  const compact = !!opts.compact;
  const isLight = document.documentElement.getAttribute("data-theme") === "light";
  const paperBg = isLight ? "#ffffff" : "#0b0f17";
  const plotBg = isLight ? "#ffffff" : "#0b0f17";
  const textCol = isLight ? "#0f172a" : "#e6edf7";
  const gridCol = isLight ? "#e2e8f0" : "#1b2436";
  const sliderBg = isLight ? "#f1f5f9" : "#111827";
  const sliderBorder = isLight ? "#cbd5e1" : "#263248";
  const lblPos = isLight ? "#047857" : "#6ee7b7";
  const lblNeg = isLight ? "#b91c1c" : "#fca5a5";
  const lblWarn = isLight ? "#b45309" : "#fcd34d";
  const lblInfo = isLight ? "#0e7490" : "#67e8f9";
  const lblTsl = isLight ? "#c2410c" : "#fdba74";
  const fmt = (n) =>
    n === null || n === undefined || Number.isNaN(n)
      ? "-"
      : Number(n).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  const traces = [
    {
      type: "candlestick",
      x: data.dates,
      open: data.open,
      high: data.high,
      low: data.low,
      close: data.close,
      name: data.symbol,
      increasing: { line: { color: "#10b981" }, fillcolor: "#10b981" },
      decreasing: { line: { color: "#ef4444" }, fillcolor: "#ef4444" },
      xaxis: "x",
      yaxis: "y",
    },
  ];

  const isStrat2 = (ctx.strategy || data.strategy) === "mtf_sma9_high_cross";

  if (isStrat2) {
    if (data.timeframe === "daily") {
      traces.push(
        {
          type: "scatter",
          mode: "lines",
          x: data.dates,
          y: data.d_sma_high,
          name: `Daily SMA(High, ${ctx.daily_sma_high_period || 9})`,
          line: { color: "#3b82f6", width: compact ? 1.2 : 1.6 },
        },
        {
          type: "scatter",
          mode: "lines",
          x: data.dates,
          y: data.w_sma_high,
          name: `Weekly SMA(High, ${ctx.weekly_sma_high_period || 9})`,
          line: { color: "#f59e0b", width: compact ? 1.1 : 1.5, dash: "dash" },
        },
        {
          type: "scatter",
          mode: "lines",
          x: data.dates,
          y: data.m_sma_high,
          name: `Monthly SMA(High, ${ctx.monthly_sma_high_period || 9})`,
          line: { color: "#ec4899", width: compact ? 1.1 : 1.6, dash: "dot" },
        }
      );
    } else if (data.timeframe === "weekly") {
      traces.push({
        type: "scatter",
        mode: "lines",
        x: data.dates,
        y: data.w_sma_high,
        name: `Weekly SMA(High, ${ctx.weekly_sma_high_period || 9})`,
        line: { color: "#f59e0b", width: 1.7 },
      });
    } else {
      traces.push({
        type: "scatter",
        mode: "lines",
        x: data.dates,
        y: data.m_sma_high,
        name: `Monthly SMA(High, ${ctx.monthly_sma_high_period || 9})`,
        line: { color: "#ec4899", width: 1.7 },
      });
    }
  } else {
    traces.push({
      type: "scatter",
      mode: "lines",
      x: data.dates,
      y: data.prev_52w_high,
      name: `${ctx.breakout_weeks || 52}W High (Prior)`,
      line: { color: "#a855f7", width: compact ? 1.1 : 1.4, dash: "dot" },
    });

    if (data.timeframe === "daily") {
      traces.push(
        {
          type: "scatter",
          mode: "lines",
          x: data.dates,
          y: data.d_sma_fast,
          name: `Daily SMA ${ctx.daily_sma_fast || 200}`,
          line: { color: "#3b82f6", width: compact ? 1.1 : 1.4 },
        },
        {
          type: "scatter",
          mode: "lines",
          x: data.dates,
          y: data.d_sma_slow,
          name: `Daily SMA ${ctx.daily_sma_slow || 400}`,
          line: { color: "#06b6d4", width: compact ? 1.0 : 1.4 },
        },
        {
          type: "scatter",
          mode: "lines",
          x: data.dates,
          y: data.w_sma_fast,
          name: `Weekly SMA ${ctx.weekly_sma_fast || 200}`,
          line: { color: "#f59e0b", width: compact ? 1.0 : 1.4, dash: "dash" },
        },
        {
          type: "scatter",
          mode: "lines",
          x: data.dates,
          y: data.w_sma_slow,
          name: `Weekly SMA ${ctx.weekly_sma_slow || 400}`,
          line: { color: "#ec4899", width: compact ? 1.0 : 1.4, dash: "dash" },
        }
      );
    } else if (data.timeframe === "weekly") {
      traces.push(
        {
          type: "scatter",
          mode: "lines",
          x: data.dates,
          y: data.w_sma_fast,
          name: `Weekly SMA ${ctx.weekly_sma_fast || 200}`,
          line: { color: "#f59e0b", width: 1.5 },
        },
        {
          type: "scatter",
          mode: "lines",
          x: data.dates,
          y: data.w_sma_slow,
          name: `Weekly SMA ${ctx.weekly_sma_slow || 400}`,
          line: { color: "#ec4899", width: 1.5 },
        }
      );
    }
  }

  if (!compact) {
    const l2 = data.layer2 || null;
    if (data.timeframe === "daily" && l2) {
      traces.push({
        type: "scatter",
        mode: "lines",
        x: data.dates,
        y: l2.sma_50,
        name: "SMA 50 (L2 Trend)",
        line: { color: "#818cf8", width: 1.3 },
      });
      if (isStrat2 && l2.sma_200) {
        traces.push({
          type: "scatter",
          mode: "lines",
          x: data.dates,
          y: l2.sma_200,
          name: "SMA 200 (L2 Long)",
          line: { color: "#06b6d4", width: 1.2, dash: "dot" },
        });
      }
      if (l2.high_252_85pct) {
        traces.push({
          type: "scatter",
          mode: "lines",
          x: data.dates,
          y: l2.high_252_85pct,
          name: "85% of 52W High (L2 Zone)",
          line: { color: "#c084fc", width: 1.15, dash: "dashdot" },
        });
      }
    }

    const ivFlags = data.timeframe === "daily" && l2 && Array.isArray(l2.inst_vol_flags) ? l2.inst_vol_flags : null;
    const volColors = data.close.map((c, i) => {
      if (ivFlags && ivFlags[i]) return "rgba(34,211,238,0.85)";
      return c >= data.open[i] ? "rgba(16,185,129,0.42)" : "rgba(239,68,68,0.42)";
    });
    traces.push({
      type: "bar",
      x: data.dates,
      y: data.volume,
      name: "Volume (Cyan = ≥1.5× Inst Green)",
      marker: { color: volColors },
      yaxis: "y2",
      showlegend: false,
    });

    if (data.timeframe === "daily" && l2 && l2.vol_sma_20) {
      traces.push({
        type: "scatter",
        mode: "lines",
        x: data.dates,
        y: l2.vol_sma_20,
        name: "20D Avg Vol",
        line: { color: "#94a3b8", width: 1.0, dash: "dot" },
        yaxis: "y2",
        showlegend: false,
      });
    }

    if (ivFlags) {
      const ivX = [];
      const ivY = [];
      for (let i = 0; i < data.dates.length; i++) {
        if (ivFlags[i] && data.low[i] !== null) {
          ivX.push(data.dates[i]);
          ivY.push(Number((data.low[i] * 0.985).toFixed(2)));
        }
      }
      if (ivX.length) {
        traces.push({
          type: "scatter",
          mode: "markers",
          x: ivX,
          y: ivY,
          name: "Inst Vol ≥1.5×",
          marker: { symbol: "diamond", size: 6, color: "#22d3ee" },
        });
      }
    }
  }

  const resolveBarIdx = (dStr) => {
    if (!dStr || !data.dates.length) return data.dates.length - 1;
    const idx = data.dates.findIndex((d) => d >= dStr);
    return idx >= 0 ? idx : data.dates.length - 1;
  };
  const resolveBarDate = (dStr) => data.dates[resolveBarIdx(dStr)];

  const hasEntry = ctx.entry_date && ctx.entry_price !== null && ctx.entry_price !== undefined;
  const { initialSl, tpPrice, slTrail } = window.computeEntrySlTslLines(data, ctx);

  // Entry marker on entered candle
  if (hasEntry) {
    const entryX = resolveBarDate(ctx.entry_date);
    traces.push({
      type: "scatter",
      mode: compact ? "markers" : "markers+text",
      x: [entryX],
      y: [ctx.entry_price],
      text: [`ENTRY ₹${fmt(ctx.entry_price)}`],
      textposition: "bottom center",
      textfont: { color: lblPos, size: 11 },
      marker: {
        symbol: "triangle-up",
        size: compact ? 10 : 13,
        color: "#10b981",
        line: { color: "#ffffff", width: 1 },
      },
      name: `Entry ₹${fmt(ctx.entry_price)}`,
    });
  }

  // Exit marker (if exited)
  if (ctx.exit_date && ctx.exit_price !== null && ctx.exit_price !== undefined) {
    const exitX = resolveBarDate(ctx.exit_date);
    const isWin = (ctx.pnl ?? 0) >= 0;
    traces.push({
      type: "scatter",
      mode: compact ? "markers" : "markers+text",
      x: [exitX],
      y: [ctx.exit_price],
      text: [`${ctx.exit_reason || "EXIT"} ₹${fmt(ctx.exit_price)}`],
      textposition: "top center",
      textfont: { color: isWin ? lblPos : lblNeg, size: 11 },
      marker: {
        symbol: "triangle-down",
        size: compact ? 10 : 13,
        color: isWin ? "#3b82f6" : "#ef4444",
        line: { color: "#ffffff", width: 1 },
      },
      name: "Exit",
    });
  }

  // Trailing SL line from entered candle
  if (slTrail.length >= 2 && data.timeframe === "daily") {
    traces.push({
      type: "scatter",
      mode: "lines",
      x: slTrail.map((p) => p[0]),
      y: slTrail.map((p) => p[1]),
      name: "Trailing SL (TSL)",
      line: { color: "#fb923c", width: compact ? 1.5 : 2.0, shape: "hv" },
    });
  }

  // Compute centered initial X-range around breakout_date (default: breakout day dead-center)
  const nDates = data.dates.length;
  let boIdx = ctx.breakout_date ? resolveBarIdx(ctx.breakout_date) : Math.floor(nDates / 2);
  let defaultRange = [0, Math.max(1, nDates - 1)];
  if (ctx.breakout_date && nDates > 10 && !ctx.all_history) {
    const exIdx = ctx.exit_date ? resolveBarIdx(ctx.exit_date) : nDates - 1;
    const afterReal = Math.max(0, exIdx - boIdx);
    const halfSpan = compact
      ? Math.max(18, Math.min(35, afterReal + 12))
      : Math.max(30, Math.min(75, afterReal + 20));
    const r0 = Math.max(0, boIdx - halfSpan);
    // Extending right range past nDates - 1 leaves clean right margin so boIdx sits in the middle!
    const r1 = boIdx + halfSpan;
    defaultRange = [r0, r1];
  }

  const shapes = [];
  const annotations = [];

  // Layer-2 Institutional Bullish Fair Value Gap (FVG) demand zones
  if (!compact && data.timeframe === "daily" && data.layer2 && Array.isArray(data.layer2.fvg_zones)) {
    data.layer2.fvg_zones.forEach((z) => {
      shapes.push({
        type: "rect",
        x0: z.start_date,
        x1: z.end_date,
        y0: z.bottom,
        y1: z.top,
        fillcolor: "rgba(16, 185, 129, 0.12)",
        line: { color: "rgba(16, 185, 129, 0.45)", width: 1 },
        layer: "below",
      });
    });
  }

  // Signal / Breakout Day vertical highlight
  if (ctx.breakout_date) {
    const markerDate = resolveBarDate(ctx.breakout_date);
    shapes.push({
      type: "line",
      x0: markerDate,
      x1: markerDate,
      y0: 0,
      y1: 1,
      yref: "paper",
      line: { color: "#f59e0b", width: compact ? 1.3 : 1.8, dash: "dash" },
    });
    if (!compact) {
      annotations.push({
        x: markerDate,
        y: 1.0,
        yref: "paper",
        text: `Breakout ${ctx.breakout_date}`,
        showarrow: false,
        yanchor: "bottom",
        font: { color: lblWarn, size: 11 },
        bgcolor: "rgba(245,158,11,0.18)",
        bordercolor: "#f59e0b",
      });
    }
  }

  // Entry, Stop Loss, and Potential Target lines starting from entered candle
  if (hasEntry && nDates > 0) {
    const entryX = resolveBarDate(ctx.entry_date);
    const endX = ctx.exit_date ? resolveBarDate(ctx.exit_date) : data.dates[nDates - 1];

    // Entry line
    shapes.push({
      type: "line",
      x0: entryX,
      x1: endX,
      y0: ctx.entry_price,
      y1: ctx.entry_price,
      line: { color: "#10b981", width: 1.7, dash: "dash" },
    });
    if (!compact) {
      annotations.push({
        x: endX,
        y: ctx.entry_price,
        text: `Entry ₹${fmt(ctx.entry_price)}`,
        showarrow: false,
        xanchor: "left",
        font: { color: lblPos, size: 10.5 },
        bgcolor: "rgba(16,185,129,0.16)",
        bordercolor: "#10b981",
      });
    }

    // Initial SL line
    if (initialSl && initialSl > 0) {
      shapes.push({
        type: "line",
        x0: entryX,
        x1: endX,
        y0: initialSl,
        y1: initialSl,
        line: { color: "#ef4444", width: 1.6, dash: "dot" },
      });
      if (!compact) {
        annotations.push({
          x: endX,
          y: initialSl,
          text: `SL ₹${fmt(initialSl)}`,
          showarrow: false,
          xanchor: "left",
          font: { color: lblNeg, size: 10.5 },
          bgcolor: "rgba(239,68,68,0.16)",
          bordercolor: "#ef4444",
        });
      }
    }

    // Potential Target line
    if (tpPrice && tpPrice > 0) {
      shapes.push({
        type: "line",
        x0: entryX,
        x1: endX,
        y0: tpPrice,
        y1: tpPrice,
        line: { color: "#22d3ee", width: 1.5, dash: "dot" },
      });
      if (!compact) {
        annotations.push({
          x: endX,
          y: tpPrice,
          text: `Target ₹${fmt(tpPrice)}`,
          showarrow: false,
          xanchor: "left",
          font: { color: lblInfo, size: 10.5 },
          bgcolor: "rgba(34,211,238,0.14)",
          bordercolor: "#22d3ee",
        });
      }
    }

    // Final TSL label
    if (!compact && slTrail.length >= 2) {
      const lastTsl = slTrail[slTrail.length - 1][1];
      if (!initialSl || Math.abs(lastTsl - initialSl) > 0.05) {
        annotations.push({
          x: endX,
          y: lastTsl,
          text: `TSL ₹${fmt(lastTsl)}`,
          showarrow: false,
          xanchor: "left",
          font: { color: lblTsl, size: 10.5 },
          bgcolor: "rgba(251,146,60,0.16)",
          bordercolor: "#fb923c",
        });
      }
    }
  }

  // Fit initial Y-axis strictly to the visible default X-range
  const vis0 = Math.max(0, Math.floor(defaultRange[0]));
  const vis1 = Math.min(nDates - 1, Math.ceil(defaultRange[1]));
  let loMin = Infinity;
  let hiMax = -Infinity;
  for (let i = vis0; i <= vis1; i++) {
    if (data.low[i] !== null && data.low[i] < loMin) loMin = data.low[i];
    if (data.high[i] !== null && data.high[i] > hiMax) hiMax = data.high[i];
  }
  if (loMin === Infinity) loMin = 0;
  if (hiMax === -Infinity) hiMax = 100;
  if (initialSl && initialSl > 0 && initialSl < loMin) loMin = initialSl;
  // Include Potential Target in Y-range when reasonably close (<= 1.45x visible high) so candles aren't squashed by 500% TP
  if (tpPrice && tpPrice > hiMax && tpPrice <= hiMax * 1.45) {
    hiMax = tpPrice;
  }
  const yMinInit = loMin * 0.975;
  const yMaxInit = hiMax * 1.025;

  window._swingChartState[elId] = {
    nDates,
    defaultRange,
    defaultYRange: [yMinInit, yMaxInit],
    data,
    manualYZoom: false,
  };

  const layout = {
    paper_bgcolor: paperBg,
    plot_bgcolor: plotBg,
    font: { color: textCol, size: compact ? 10 : 12 },
    margin: compact ? { l: 42, r: 10, t: 8, b: 22 } : { l: 55, r: 92, t: 38, b: 28 },
    dragmode: compact ? false : "pan",
    showlegend: !compact,
    xaxis: {
      type: "category",
      gridcolor: gridCol,
      nticks: compact ? 6 : 12,
      range: [...defaultRange],
      rangeslider: {
        visible: !compact,
        thickness: 0.09,
        bgcolor: sliderBg,
        bordercolor: sliderBorder,
        borderwidth: 1,
      },
    },
    yaxis: {
      domain: compact ? [0.0, 1.0] : [0.22, 1.0],
      gridcolor: gridCol,
      fixedrange: false,
      range: [yMinInit, yMaxInit],
    },
    legend: { orientation: "h", y: 1.06, x: 0, bgcolor: "rgba(0,0,0,0)" },
    shapes,
    annotations,
  };

  if (!compact) {
    layout.yaxis2 = {
      domain: [0.0, 0.17],
      gridcolor: gridCol,
      showticklabels: false,
      fixedrange: true,
    };
  }

  const plotlyConfig = {
    responsive: true,
    scrollZoom: !compact,
    doubleClick: compact ? false : "reset",
    displayModeBar: !compact,
    modeBarButtonsToRemove: ["select2d", "lasso2d"],
  };

  Plotly.newPlot(elId, traces, layout, plotlyConfig).then((gd) => {
    if (compact) return;
    gd.on("plotly_relayout", (ev) => {
      if (!ev) return;
      const st = window._swingChartState[elId];
      if (ev["yaxis.range"] || ev["yaxis.range[0]"] !== undefined || ev["yaxis.range[1]"] !== undefined) {
        if (st) st.manualYZoom = true;
        return;
      }
      if (st && st.manualYZoom) return;
      let r0 = null;
      let r1 = null;
      if (Array.isArray(ev["xaxis.range"])) {
        r0 = ev["xaxis.range"][0];
        r1 = ev["xaxis.range"][1];
      } else if (ev["xaxis.range[0]"] !== undefined || ev["xaxis.range[1]"] !== undefined) {
        r0 = ev["xaxis.range[0]"] ?? gd.layout.xaxis.range?.[0];
        r1 = ev["xaxis.range[1]"] ?? gd.layout.xaxis.range?.[1];
      } else if (ev["xaxis.autorange"]) {
        r0 = 0;
        r1 = nDates - 1;
      }
      if (r0 === null || r1 === null) return;

      const i0 = Math.max(0, Math.floor(Number(r0)));
      const i1 = Math.min(nDates - 1, Math.ceil(Number(r1)));
      if (Number.isNaN(i0) || Number.isNaN(i1) || i0 > i1) return;

      let lMin = Infinity;
      let hMax = -Infinity;
      for (let i = i0; i <= i1; i++) {
        if (data.low[i] !== null && data.low[i] < lMin) lMin = data.low[i];
        if (data.high[i] !== null && data.high[i] > hMax) hMax = data.high[i];
      }
      if (lMin < Infinity && hMax > -Infinity) {
        if (initialSl && initialSl > 0 && initialSl < lMin && i1 >= resolveBarIdx(ctx.entry_date || "")) {
          lMin = Math.min(lMin, initialSl);
        }
        Plotly.relayout(gd, { "yaxis.range": [lMin * 0.975, hMax * 1.025] });
      }
    });
  });
};
