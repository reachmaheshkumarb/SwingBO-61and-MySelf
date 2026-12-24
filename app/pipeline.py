from __future__ import annotations

import bisect
import time
from typing import Any

import numpy as np

import app.store as store_mod
from app.config import DEFAULT_CONFIG
from app.layer2 import evaluate_layer2_matrix
from app.screener import _compute_vol_ratio, _eval_strat1_indicators, _simulate_signal_forward
from app.store import (
    MarketDataStore,
    SymbolData,
    compute_daily_crossed_above_sma_high,
    compute_period_crossed_above_sma_high,
)
from app.universe import get_universe_symbols

STAGE2_PRESETS: dict[str, dict[str, Any]] = {
    "opt1_fixed_1y": {
        "label": "Option #1: Fixed ₹10k (SL 14%, TSL 6%@8%, MP 30)",
        "sizing_mode": "fixed",
        "max_capital": 100000.0,
        "per_stock_capital": 10000.0,
        "equity_pct_per_stock": 2.0,
        "max_open_positions": 30,
        "stop_loss_pct": 14.0,
        "take_profit_pct": 15000.0,
        "enable_trailing_sl": True,
        "trailing_sl_pct": 6.0,
        "trailing_activation_pct": 8.0,
        "trail_reference": "high",
        "breakeven_trigger_pct": 0.0,
        "exit_execution": "intraday",
    },
    "opt2_dyn5_comp": {
        "label": "Option #2: Dynamic 2% Equity (SL 16%, TSL 10%@12%, MP 25)",
        "sizing_mode": "equity_pct",
        "max_capital": 100000.0,
        "per_stock_capital": 10000.0,
        "equity_pct_per_stock": 2.0,
        "max_open_positions": 25,
        "stop_loss_pct": 16.0,
        "take_profit_pct": 15000.0,
        "enable_trailing_sl": True,
        "trailing_sl_pct": 10.0,
        "trailing_activation_pct": 12.0,
        "trail_reference": "high",
        "breakeven_trigger_pct": 0.0,
        "exit_execution": "intraday",
        "layer2_default": "inst_trend_obv",
    },
    "opt2b_dyn3_pf": {
        "label": "Option #2b: Dynamic 3.33% Equity (SL 16%, TSL 10%@12%, MP 30)",
        "sizing_mode": "equity_pct",
        "max_capital": 100000.0,
        "per_stock_capital": 10000.0,
        "equity_pct_per_stock": 3.33,
        "max_open_positions": 30,
        "stop_loss_pct": 16.0,
        "take_profit_pct": 15000.0,
        "enable_trailing_sl": True,
        "trailing_sl_pct": 10.0,
        "trailing_activation_pct": 12.0,
        "trail_reference": "close",
        "breakeven_trigger_pct": 0.0,
        "exit_execution": "intraday",
    },
    "opt_cons_1y": {
        "label": "Conservative 1Y (SL 8%, TSL 10%@15%, BE 10%, MP 30)",
        "sizing_mode": "fixed",
        "max_capital": 100000.0,
        "per_stock_capital": 10000.0,
        "equity_pct_per_stock": 2.0,
        "max_open_positions": 30,
        "stop_loss_pct": 8.0,
        "take_profit_pct": 15000.0,
        "enable_trailing_sl": True,
        "trailing_sl_pct": 10.0,
        "trailing_activation_pct": 15.0,
        "trail_reference": "high",
        "breakeven_trigger_pct": 10.0,
        "exit_execution": "intraday",
    },
}


def _norm_sector(raw_sec: str | None) -> str:
    s = (raw_sec or "").strip()
    return s.upper() if s else "UNCLASSIFIED"


def _compute_normalized_curve(sd: SymbolData, pos: int, lookback: int = 15) -> list[float]:
    st = max(0, pos - lookback + 1)
    closes = sd.close[st : pos + 1]
    if len(closes) == 0:
        return []
    base = float(closes[0])
    if base <= 0:
        return [0.0] * len(closes)
    return [round((float(c) - base) / base * 100.0, 2) for c in closes]


def _l2_checks_dict(sd: SymbolData, pos: int) -> tuple[dict[str, bool], int]:
    checks = {
        "near_52h": bool(sd.l2_near_52h[pos]) if pos < len(sd.l2_near_52h) else False,
        "sma50_up": bool(sd.l2_sma50_up[pos]) if pos < len(sd.l2_sma50_up) else False,
        "obv_rising": bool(sd.l2_obv_rising[pos]) if pos < len(sd.l2_obv_rising) else False,
        "inst_vol_10d": bool(sd.l2_inst_vol_10d[pos]) if pos < len(sd.l2_inst_vol_10d) else False,
        "fvg_15d": bool(sd.l2_fvg_15d[pos]) if pos < len(sd.l2_fvg_15d) else False,
    }
    score = sum(1 for v in checks.values() if v)
    return checks, score


def _passes_l2_mode(checks: dict[str, bool], mode: str) -> tuple[bool, list[str]]:
    req_map = {
        "none": [],
        "near_52h_15": ["near_52h"],
        "inst_obv": ["near_52h", "obv_rising"],
        "inst_trend_obv": ["near_52h", "sma50_up", "obv_rising"],
        "inst_vol_10d": ["near_52h", "sma50_up", "inst_vol_10d"],
        "inst_fvg_15d": ["near_52h", "fvg_15d"],
    }
    reqs = req_map.get(mode, ["near_52h", "sma50_up", "obv_rising"])
    missing = [r for r in reqs if not checks.get(r, False)]
    return len(missing) == 0, missing


def evaluate_pipeline(
    universe_key: str = "ALL_NSE",
    as_of_date: str | None = None,
    strategy: str = "weekly_bo_52w",
    preset: str = "opt2_dyn5_comp",
    layer2_filter: str = "inst_trend_obv",
    sector_filter: str = "ALL",
    rank_by: str = "breakout_pct",
    include_missing_mcap: bool = False,
    require_week_end: bool = False,
    data_store: MarketDataStore | None = None,
) -> dict[str, Any]:
    """
    Evaluate the 4-stage visual pipeline strictly from local cached data on `as_of_date`:
      - Stage 0: Full universe stocks grouped by Sector + day performance / 15d trajectory
      - Stage 1: Strategy 1 (52W Weekly Breakout) or Strategy 2 (MTF 9-SMA High Crossover)
      - Stage 2: Selected Option (#1 / #2 / #2b / Conservative) filter -> Passed + Filtered Out list
      - Stage 3: Layer 2 Institutional Filter -> Finalists + L2 Filtered Out list
    """
    t0 = time.perf_counter()
    ds = data_store or store_mod.store
    if not ds.loaded or not ds.all_dates:
        return {"ok": False, "error": "No local market data cached. Click Download / Flash Sync first."}

    latest_date = ds.all_dates[-1]
    eff_date = as_of_date if (as_of_date and as_of_date <= latest_date) else latest_date
    if eff_date < ds.all_dates[0]:
        eff_date = ds.all_dates[0]
    if eff_date not in ds.date_to_gidx:
        idx = bisect.bisect_right(ds.all_dates, eff_date) - 1
        eff_date = ds.all_dates[max(0, idx)]

    g_idx = ds.date_to_gidx[eff_date]
    prev_date = ds.all_dates[g_idx - 1] if g_idx > 0 else None
    next_date = ds.all_dates[g_idx + 1] if g_idx + 1 < len(ds.all_dates) else None

    opt = STAGE2_PRESETS.get(preset, STAGE2_PRESETS["opt2_dyn5_comp"])
    min_mcap_s1 = (
        float(DEFAULT_CONFIG["mtf_sma_cross"]["min_market_cap_cr"])
        if strategy == "mtf_sma9_high_cross"
        else float(DEFAULT_CONFIG["screener"]["min_market_cap_cr"])
    )
    max_px_s1 = float(DEFAULT_CONFIG["mtf_sma_cross"]["max_close_price"]) if strategy == "mtf_sma9_high_cross" else 0.0

    if universe_key == "ALL_DOWNLOADED":
        target_symbols = list(ds.symbol_list)
    else:
        uni_syms = get_universe_symbols(universe_key)
        target_symbols = [s for s in uni_syms if s in ds.symbols] if uni_syms else list(ds.symbol_list)

    sector_stats: dict[str, dict[str, Any]] = {}
    stage0_stocks: list[dict[str, Any]] = []
    stage1_raw: list[dict[str, Any]] = []

    bullish_cnt = 0
    bearish_cnt = 0
    exact_date_cnt = 0
    sec_norm_filter = sector_filter.strip().upper() if sector_filter and sector_filter != "ALL" else "ALL"

    for sym in target_symbols:
        sd = ds.symbols.get(sym)
        if sd is None or not sd.date_strs:
            continue

        pos = sd.date_to_pos.get(eff_date)
        if pos is None:
            # Allow recently traded symbol within 5 sessions
            idx = bisect.bisect_right(sd.date_strs, eff_date) - 1
            if idx < 0:
                continue
            if (np.datetime64(eff_date) - sd.dates_ns[idx]).astype(int) > 5:
                continue
            pos = idx
        else:
            exact_date_cnt += 1

        close_px = float(sd.close[pos])
        prev_px = float(sd.close[pos - 1]) if pos > 0 else close_px
        day_chg_pct = ((close_px - prev_px) / prev_px * 100.0) if prev_px > 0 else 0.0
        if day_chg_pct >= 0:
            bullish_cnt += 1
        else:
            bearish_cnt += 1

        sec = _norm_sector(sd.sector)
        st_rec = sector_stats.setdefault(sec, {
            "sector": sec,
            "total": 0,
            "bullish": 0,
            "bearish": 0,
            "sum_chg": 0.0,
            "s1": 0,
            "s2_pass": 0,
            "s2_out": 0,
            "s3": 0,
        })
        st_rec["total"] += 1
        st_rec["sum_chg"] += day_chg_pct
        if day_chg_pct >= 0:
            st_rec["bullish"] += 1
        else:
            st_rec["bearish"] += 1

        mcap_val = None if np.isnan(sd.market_cap_cr) else round(float(sd.market_cap_cr), 1)
        vol, vol_ratio = _compute_vol_ratio(sd, pos)
        curve_15d = _compute_normalized_curve(sd, pos, lookback=15)

        # Evaluate Stage 1 Technical Signal
        s1_pass = False
        bo_pct = 0.0
        ref_lvl = 0.0

        if strategy == "weekly_bo_52w":
            if (not require_week_end) or bool(sd.is_week_end[pos]):
                p52 = float(sd.prev_52w_high[pos]) if not np.isnan(sd.prev_52w_high[pos]) else np.nan
                d200 = float(sd.d_sma_200[pos]) if not np.isnan(sd.d_sma_200[pos]) else np.nan
                d400 = float(sd.d_sma_400[pos]) if not np.isnan(sd.d_sma_400[pos]) else np.nan
                w200 = float(sd.w_sma_200_live[pos]) if not np.isnan(sd.w_sma_200_live[pos]) else np.nan
                w400 = float(sd.w_sma_400_live[pos]) if not np.isnan(sd.w_sma_400_live[pos]) else np.nan
                if not any(np.isnan(x) for x in (p52, d200, d400, w200, w400)):
                    if close_px > p52 and close_px > d200 and close_px > d400 and close_px > w200 and close_px > w400:
                        s1_pass = True
                        ref_lvl = round(p52, 2)
                        bo_pct = round(((close_px - p52) / p52) * 100.0, 2) if p52 > 0 else 0.0
        else:
            d_h9 = float(sd.d_sma_high_9[pos]) if not np.isnan(sd.d_sma_high_9[pos]) else np.nan
            w_h9 = float(sd.w_sma_high_9_live[pos]) if not np.isnan(sd.w_sma_high_9_live[pos]) else np.nan
            m_h9 = float(sd.m_sma_high_9_live[pos]) if not np.isnan(sd.m_sma_high_9_live[pos]) else np.nan
            r_idx = ds.sym_to_idx.get(sym)
            stock_d = sd.date_strs[pos]
            stock_gidx = ds.date_to_gidx.get(stock_d)
            if r_idx is not None and stock_gidx is not None and ds.mat_strat2_cross_only is not None:
                # Match screener.py exactly: require full D/W/M 9-SMA(High) crossover mask at symbol's resolved bar
                s1_pass = bool(ds.mat_strat2_cross_only[r_idx, stock_gidx])
            elif pos > 0 and not any(np.isnan(x) for x in (d_h9, w_h9, m_h9)):
                _, dc = compute_daily_crossed_above_sma_high(sd.close, sd.high, 9)
                _, wc = compute_period_crossed_above_sma_high(
                    sd.close, sd.week_ids, sd.w_close, sd.w_high, sd.running_w_high, 9
                )
                _, mc = compute_period_crossed_above_sma_high(
                    sd.close, sd.month_ids, sd.m_close, sd.m_high, sd.running_m_high, 9
                )
                s1_pass = bool(dc[pos] and wc[pos] and mc[pos])
            if s1_pass and not np.isnan(d_h9) and d_h9 > 0:
                ref_lvl = round(d_h9, 2)
                bo_pct = round(((close_px - d_h9) / d_h9) * 100.0, 2)

        l2_checks, l2_score = _l2_checks_dict(sd, pos)

        base_item = {
            "symbol": sym,
            "name": sd.name,
            "sector": sec,
            "close": round(close_px, 2),
            "day_chg_pct": round(day_chg_pct, 2),
            "market_cap_cr": mcap_val,
            "volume": vol,
            "vol_ratio": vol_ratio,
            "curve_15d": curve_15d,
            "window_ret_pct": curve_15d[-1] if curve_15d else 0.0,
            "s1_pass": s1_pass,
            "breakout_pct": bo_pct,
            "ref_level": ref_lvl,
            "l2_checks": l2_checks,
            "l2_score": l2_score,
        }
        stage0_stocks.append(base_item)

        if s1_pass:
            st_rec["s1"] += 1
            stage1_raw.append(base_item)

    # Filter Stage 1 by sector ONLY for display if sector selected, or keep global Stage 2 ranking?
    # Keep Stage 2 option ranking across the universe first so MP rank is authentic!
    if rank_by == "volume_ratio":
        stage1_raw.sort(key=lambda x: x["vol_ratio"], reverse=True)
    elif rank_by == "market_cap":
        stage1_raw.sort(key=lambda x: x["market_cap_cr"] or 0.0, reverse=True)
    else:
        stage1_raw.sort(key=lambda x: x["breakout_pct"], reverse=True)

    max_pos_limit = int(opt["max_open_positions"])
    if opt["sizing_mode"] == "equity_pct":
        slot_alloc = max(float(opt["per_stock_capital"]), float(opt["max_capital"]) * (float(opt["equity_pct_per_stock"]) / 100.0))
    else:
        slot_alloc = float(opt["per_stock_capital"])

    stage2_passed: list[dict[str, Any]] = []
    stage2_filtered_out: list[dict[str, Any]] = []
    stage3_passed: list[dict[str, Any]] = []
    stage3_filtered_out: list[dict[str, Any]] = []

    eligible_slot_num = 0
    for idx_s1, item in enumerate(stage1_raw, start=1):
        sym = item["symbol"]
        sd = ds.symbols[sym]
        pos = sd.date_to_pos.get(eff_date)
        if pos is None:
            pos = bisect.bisect_right(sd.date_strs, eff_date) - 1

        # Forward risk simulation under selected Stage 2 Option
        sim, _ = _simulate_signal_forward(
            sd,
            pos,
            apply_exits=True,
            sl_pct=float(opt["stop_loss_pct"]),
            tp_pct=float(opt["take_profit_pct"]),
            enable_tsl=bool(opt["enable_trailing_sl"]),
            tsl_pct=float(opt["trailing_sl_pct"]),
            tsl_activation_pct=float(opt["trailing_activation_pct"]),
            trail_ref=str(opt["trail_reference"]),
            exit_execution=str(opt["exit_execution"]),
            breakeven_trigger_pct=float(opt["breakeven_trigger_pct"]),
        )

        filter_reasons: list[str] = []
        mcap_v = item["market_cap_cr"]
        if mcap_v is None:
            if not include_missing_mcap and min_mcap_s1 > 0:
                filter_reasons.append("Missing Market Cap")
        elif min_mcap_s1 > 0 and mcap_v < min_mcap_s1:
            filter_reasons.append(f"MCap ₹{mcap_v:.0f}Cr < ₹{min_mcap_s1:.0f}Cr")

        if strategy == "mtf_sma9_high_cross" and max_px_s1 > 0 and item["close"] >= max_px_s1:
            filter_reasons.append(f"Price ₹{item['close']:.0f} ≥ ₹{max_px_s1:.0f}")

        entry_px_ref = sim.get("entry_price") or item["close"]
        if entry_px_ref > slot_alloc:
            filter_reasons.append(f"Price ₹{entry_px_ref:.0f} > Slot ₹{slot_alloc:,.0f}")

        if not filter_reasons:
            eligible_slot_num += 1
            if max_pos_limit > 0 and eligible_slot_num > max_pos_limit:
                filter_reasons.append(f"MP Slot Cap (#{eligible_slot_num} > MP {max_pos_limit})")

        l2_ok, l2_missing = _passes_l2_mode(item["l2_checks"], layer2_filter)
        enriched = {
            **item,
            "s1_rank": idx_s1,
            "date": eff_date,
            "entry_date": sim.get("entry_date"),
            "entry_price": sim.get("entry_price"),
            "exit_date": sim.get("exit_date"),
            "exit_price": sim.get("exit_price"),
            "exit_reason": sim.get("exit_reason"),
            "status": sim.get("status"),
            "growth_pct": sim.get("growth_pct"),
            "max_gain_pct": sim.get("max_gain_pct"),
            "initial_sl": sim.get("initial_sl") or round(entry_px_ref * (1.0 - float(opt["stop_loss_pct"]) / 100.0), 2),
            "tp_price": sim.get("tp_price"),
            "sl_trail": sim.get("sl_trail") or [],
            "slot_alloc": round(slot_alloc, 0),
            "s2_pass": len(filter_reasons) == 0,
            "s2_reasons": filter_reasons,
            "s3_pass": (len(filter_reasons) == 0) and l2_ok,
            "l2_missing": l2_missing,
        }

        sec_rec = sector_stats.get(item["sector"])
        if enriched["s2_pass"]:
            if sec_rec:
                sec_rec["s2_pass"] += 1
            stage2_passed.append(enriched)
            if l2_ok:
                if sec_rec:
                    sec_rec["s3"] += 1
                stage3_passed.append(enriched)
            else:
                stage3_filtered_out.append(enriched)
        else:
            if sec_rec:
                sec_rec["s2_out"] += 1
            stage2_filtered_out.append(enriched)

    # Sector table sorted by avg % change descending
    sectors_out = []
    for sec_rec in sector_stats.values():
        cnt = max(1, sec_rec["total"])
        sectors_out.append({
            "sector": sec_rec["sector"],
            "total": sec_rec["total"],
            "bullish": sec_rec["bullish"],
            "bearish": sec_rec["bearish"],
            "avg_chg_pct": round(sec_rec["sum_chg"] / cnt, 2),
            "s1": sec_rec["s1"],
            "s2_pass": sec_rec["s2_pass"],
            "s2_out": sec_rec["s2_out"],
            "s3": sec_rec["s3"],
        })
    sectors_out.sort(key=lambda x: x["avg_chg_pct"], reverse=True)

    # Apply optional sector filter for displayed tiles & waterfall curves
    def _match_sec(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if sec_norm_filter == "ALL":
            return rows
        return [r for r in rows if r["sector"] == sec_norm_filter]

    s0_vis = _match_sec(stage0_stocks)
    s1_vis = _match_sec([{**r, "date": eff_date} for r in stage1_raw])
    s2_pass_vis = _match_sec(stage2_passed)
    s2_out_vis = _match_sec(stage2_filtered_out)
    s3_pass_vis = _match_sec(stage3_passed)
    s3_out_vis = _match_sec(stage3_filtered_out)

    # Build trajectory lines for the center canvas (prioritize Stage 1/2/3 + top/bottom movers up to 85 curves)
    s0_sorted = sorted(s0_vis, key=lambda x: x["window_ret_pct"], reverse=True)
    waterfall_pool: list[dict[str, Any]] = []
    seen_wf: set[str] = set()
    for r in s1_vis:
        seen_wf.add(r["symbol"])
        waterfall_pool.append(r)
    for r in s0_sorted[:30] + s0_sorted[-30:]:
        if r["symbol"] not in seen_wf:
            seen_wf.add(r["symbol"])
            waterfall_pool.append(r)
    waterfall_pool.sort(key=lambda x: x["window_ret_pct"], reverse=True)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "ok": True,
        "elapsed_ms": elapsed_ms,
        "as_of_date": eff_date,
        "prev_date": prev_date,
        "next_date": next_date,
        "min_date": ds.all_dates[0],
        "max_date": ds.all_dates[-1],
        "universe": universe_key,
        "strategy": strategy,
        "preset": preset,
        "preset_meta": opt,
        "layer2_filter": layer2_filter,
        "sector_filter": sec_norm_filter,
        "summary": {
            "stage0_total": len(s0_vis),
            "exact_bars_on_date": exact_date_cnt,
            "is_partial_day": len(stage0_stocks) > 0 and exact_date_cnt < (len(stage0_stocks) * 0.7),
            "bullish_count": bullish_cnt,
            "bearish_count": bearish_cnt,
            "stage1_count": len(s1_vis),
            "stage2_passed_count": len(s2_pass_vis),
            "stage2_filtered_count": len(s2_out_vis),
            "stage3_passed_count": len(s3_pass_vis),
            "stage3_filtered_count": len(s3_out_vis),
            "leading_sector": sectors_out[0] if sectors_out else None,
            "lagging_sector": sectors_out[-1] if sectors_out else None,
        },
        "stage0_sectors": sectors_out,
        "waterfall_stocks": waterfall_pool[:85],
        "stage1_passed": s1_vis,
        "stage2_passed": s2_pass_vis,
        "stage2_filtered_out": s2_out_vis,
        "stage3_passed": s3_pass_vis,
        "stage3_filtered_out": s3_out_vis,
        "presets": STAGE2_PRESETS,
    }
