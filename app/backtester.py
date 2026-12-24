from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np

import app.store as store_mod
from app.config import DEFAULT_CONFIG
from app.layer2 import evaluate_layer2_matrix
from app.sanitizer import get_trade_data_note
from app.store import (
    MarketDataStore,
    compute_daily_crossed_above_sma_high,
    compute_live_weekly_sma,
    compute_period_crossed_above_sma_high,
    rolling_max_prev_1d,
    rolling_mean_1d,
)
from app.universe import get_universe_symbols


@dataclass
class OpenPosition:
    symbol: str
    sym_idx: int
    breakout_date: str
    breakout_gidx: int
    prev_52w_high: float
    breakout_pct: float
    entry_date: str
    entry_gidx: int
    entry_price: float
    shares: int
    invested: float
    initial_sl: float
    tp_price: float
    active_sl: float
    peak_price: float
    tsl_activated: bool
    sl_trail: list[list[Any]] = field(default_factory=list)


def _compute_custom_signal_matrix(
    ds: MarketDataStore,
    row_indices: np.ndarray,
    breakout_weeks: int,
    d_fast: int,
    d_slow: int,
    w_fast: int,
    w_slow: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute pass_no_mcap, breakout_pct, prev_52w_high matrices for custom indicator params."""
    n_sel = len(row_indices)
    n_dates = len(ds.all_dates)
    pass_mat = np.zeros((n_sel, n_dates), dtype=bool)
    bo_mat = np.full((n_sel, n_dates), np.nan, dtype=np.float32)
    p52_mat = np.full((n_sel, n_dates), np.nan, dtype=np.float32)

    for local_i, r_idx in enumerate(row_indices):
        sym = ds.symbol_list[r_idx]
        sd = ds.symbols[sym]
        g_indices = np.array([ds.date_to_gidx[d] for d in sd.date_strs], dtype=np.int32)

        p52 = rolling_max_prev_1d(sd.w_high, breakout_weeks)[sd.week_ids]
        df_s = rolling_mean_1d(sd.close, d_fast)
        ds_s = rolling_mean_1d(sd.close, d_slow)
        wf_s = compute_live_weekly_sma(sd.close, sd.week_ids, sd.w_close, w_fast)
        ws_s = compute_live_weekly_sma(sd.close, sd.week_ids, sd.w_close, w_slow)

        p_vec = (
            (sd.close > p52)
            & (sd.close > df_s)
            & (sd.close > ds_s)
            & (sd.close > wf_s)
            & (sd.close > ws_s)
        )
        pass_mat[local_i, g_indices] = p_vec
        p52_mat[local_i, g_indices] = p52
        with np.errstate(divide="ignore", invalid="ignore"):
            bo_mat[local_i, g_indices] = np.where(p52 > 0, (sd.close - p52) / p52 * 100.0, np.nan)

    return pass_mat, bo_mat, p52_mat


def _compute_custom_strat2_matrix(
    ds: MarketDataStore,
    row_indices: np.ndarray,
    d_p: int,
    w_p: int,
    m_p: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute pass_no_mcap_no_price, cross_strength_pct, d_sma_high matrices for custom MTF SMA(High) params."""
    n_sel = len(row_indices)
    n_dates = len(ds.all_dates)
    pass_mat = np.zeros((n_sel, n_dates), dtype=bool)
    str_mat = np.full((n_sel, n_dates), np.nan, dtype=np.float32)
    ref_mat = np.full((n_sel, n_dates), np.nan, dtype=np.float32)

    for local_i, r_idx in enumerate(row_indices):
        sym = ds.symbol_list[r_idx]
        sd = ds.symbols[sym]
        g_indices = np.array([ds.date_to_gidx[d] for d in sd.date_strs], dtype=np.int32)

        d_sma_h, d_cross = compute_daily_crossed_above_sma_high(sd.close, sd.high, d_p)
        _, w_cross = compute_period_crossed_above_sma_high(
            sd.close, sd.week_ids, sd.w_close, sd.w_high, sd.running_w_high, w_p
        )
        _, m_cross = compute_period_crossed_above_sma_high(
            sd.close, sd.month_ids, sd.m_close, sd.m_high, sd.running_m_high, m_p
        )

        pass_mat[local_i, g_indices] = d_cross & w_cross & m_cross
        ref_mat[local_i, g_indices] = d_sma_h
        with np.errstate(divide="ignore", invalid="ignore"):
            str_mat[local_i, g_indices] = np.where(d_sma_h > 0, (sd.close - d_sma_h) / d_sma_h * 100.0, np.nan)

    return pass_mat, str_mat, ref_mat


def run_backtest(params: dict[str, Any], data_store: MarketDataStore | None = None) -> dict[str, Any]:
    t0 = time.perf_counter()
    ds = data_store or store_mod.store
    if not ds.loaded or ds.mat_close is None:
        return {"ok": False, "error": "No local market data loaded. Download data first."}

    universe_key = str(params.get("universe", "NIFTY_500"))
    strategy = str(params.get("strategy", "weekly_bo_52w"))
    strat_defaults = DEFAULT_CONFIG["strategy_backtest_defaults"].get(
        strategy, DEFAULT_CONFIG["strategy_backtest_defaults"]["weekly_bo_52w"]
    )
    start_date = params.get("start_date") or ds.all_dates[0]
    end_date = params.get("end_date") or ds.all_dates[-1]

    # Capital config
    max_capital = float(params.get("max_capital", strat_defaults["max_capital"]))
    per_stock_capital = float(params.get("per_stock_capital", strat_defaults["per_stock_capital"]))
    sizing_mode = str(params.get("sizing_mode", strat_defaults.get("sizing_mode", "fixed")))
    equity_pct_per_stock = float(params.get("equity_pct_per_stock", strat_defaults.get("equity_pct_per_stock", 5.0)))
    max_open_positions = int(params.get("max_open_positions", strat_defaults["max_open_positions"]))
    reinvest_profits = bool(params.get("reinvest_profits", strat_defaults["reinvest_profits"]))
    slippage_pct = float(params.get("slippage_pct", strat_defaults["slippage_pct"]))

    # Exit config
    sl_pct = float(params.get("stop_loss_pct", strat_defaults["stop_loss_pct"]))
    tp_pct = float(params.get("take_profit_pct", strat_defaults["take_profit_pct"]))
    enable_tsl = bool(params.get("enable_trailing_sl", strat_defaults["enable_trailing_sl"]))
    tsl_pct = float(params.get("trailing_sl_pct", strat_defaults["trailing_sl_pct"]))
    tsl_activation_pct = float(params.get("trailing_activation_pct", strat_defaults["trailing_activation_pct"]))
    trail_ref = str(params.get("trail_reference", strat_defaults["trail_reference"]))  # "high" or "close"
    breakeven_pct = float(params.get("breakeven_trigger_pct", strat_defaults["breakeven_trigger_pct"]))
    exit_execution = str(params.get("exit_execution", strat_defaults["exit_execution"]))  # "intraday" or "close"

    # Signal config
    signal_timing = str(params.get("signal_timing", strat_defaults["signal_timing"]))  # "week_end" or "daily_live"
    entry_mode = str(params.get("entry_price_mode", strat_defaults["entry_price_mode"]))  # "next_open" or "signal_close"
    fresh_only = bool(params.get("fresh_breakout_only", strat_defaults["fresh_breakout_only"]))
    rank_by = str(params.get("rank_by", strat_defaults["rank_by"]))
    min_breadth_pct = float(params.get("min_market_breadth_pct", 0.0))

    # Strategy 1 indicator params
    breakout_weeks = int(params.get("breakout_weeks", 52))
    min_mcap = float(params.get("min_market_cap_cr", DEFAULT_CONFIG["screener"]["min_market_cap_cr"]))
    apply_mcap = bool(params.get("apply_market_cap_filter", True))
    include_missing_mcap = bool(params.get("include_missing_mcap", False))
    d_fast = int(params.get("daily_sma_fast", 200))
    d_slow = int(params.get("daily_sma_slow", 400))
    w_fast = int(params.get("weekly_sma_fast", 200))
    w_slow = int(params.get("weekly_sma_slow", 400))

    # Strategy 2 indicator params
    d_high_p = int(params.get("daily_sma_high_period", 9))
    w_high_p = int(params.get("weekly_sma_high_period", 9))
    m_high_p = int(params.get("monthly_sma_high_period", 9))
    max_close_price = float(params.get("max_close_price", 1000.0))
    layer2_filter = str(params.get("layer2_filter", "inst_trend_obv") or "inst_trend_obv")

    if max_capital <= 0 or per_stock_capital <= 0:
        return {"ok": False, "error": "Max capital and per-stock allocation must be positive."}

    # Resolve universe rows
    if universe_key == "ALL_DOWNLOADED":
        sel_syms = ds.symbol_list
    else:
        uni_syms = get_universe_symbols(universe_key)
        sel_syms = [s for s in uni_syms if s in ds.sym_to_idx] if uni_syms else ds.symbol_list

    if not sel_syms:
        return {"ok": False, "error": f"No downloaded symbols match universe '{universe_key}'."}

    row_indices = np.array([ds.sym_to_idx[s] for s in sel_syms], dtype=np.int32)

    # Filter by Market Cap upfront (vectorized)
    if apply_mcap and min_mcap > 0 and ds.mcap_vec is not None:
        mcaps = ds.mcap_vec[row_indices]
        if include_missing_mcap:
            mcap_ok = np.isnan(mcaps) | (mcaps >= min_mcap)
        else:
            mcap_ok = (~np.isnan(mcaps)) & (mcaps >= min_mcap)
        row_indices = row_indices[mcap_ok]

    if len(row_indices) == 0:
        return {"ok": False, "error": "No stocks pass the Market Cap filter in this universe."}

    # Resolve date window
    all_dates = ds.all_dates
    start_gidx = int(np.searchsorted(all_dates, start_date, side="left"))
    end_gidx = int(np.searchsorted(all_dates, end_date, side="right")) - 1
    start_gidx = max(0, start_gidx)
    end_gidx = min(len(all_dates) - 1, end_gidx)
    if start_gidx > end_gidx:
        return {"ok": False, "error": "Invalid backtest date range."}

    # Slice matrices (n_sel x n_dates)
    op_mat = ds.mat_open[row_indices]
    hi_mat = ds.mat_high[row_indices]
    lo_mat = ds.mat_low[row_indices]
    cl_mat = ds.mat_close[row_indices]
    vol_mat = ds.mat_vol[row_indices]
    wk_end_mat = ds.mat_is_week_end[row_indices]
    mcaps_sel = ds.mcap_vec[row_indices] if ds.mcap_vec is not None else np.zeros(len(row_indices))

    if strategy == "mtf_sma9_high_cross":
        is_default_s2 = d_high_p == 9 and w_high_p == 9 and m_high_p == 9 and ds.mat_strat2_cross_only is not None
        if is_default_s2:
            pass_mat = ds.mat_strat2_cross_only[row_indices].copy()
            bo_mat = ds.mat_strat2_strength[row_indices]
            p52_mat = np.zeros_like(cl_mat)
        else:
            pass_mat, bo_mat, p52_mat = _compute_custom_strat2_matrix(
                ds, row_indices, d_high_p, w_high_p, m_high_p
            )
        if max_close_price > 0:
            with np.errstate(invalid="ignore"):
                pass_mat &= cl_mat < max_close_price
        sig_mat = pass_mat
    else:
        is_default_ind = (
            breakout_weeks == 52
            and d_fast == 200
            and d_slow == 400
            and w_fast == 200
            and w_slow == 400
        )
        if is_default_ind:
            pass_mat = ds.mat_default_pass_no_mcap[row_indices]
            bo_mat = ds.mat_breakout_pct[row_indices]
            p52_mat = ds.mat_prev_52w_high[row_indices]
        else:
            pass_mat, bo_mat, p52_mat = _compute_custom_signal_matrix(
                ds, row_indices, breakout_weeks, d_fast, d_slow, w_fast, w_slow
            )

        # Apply signal_timing & fresh_breakout_only
        sig_mat = pass_mat.copy()
        if signal_timing == "week_end":
            sig_mat &= wk_end_mat

        if fresh_only:
            # Only trigger if the previous signal-eligible bar did NOT pass
            prev_pass = np.zeros_like(sig_mat)
            if signal_timing == "week_end":
                # Compare against prior week-end bar per stock
                for r in range(sig_mat.shape[0]):
                    wk_cols = np.flatnonzero(wk_end_mat[r])
                    if len(wk_cols) > 1:
                        prev_wk_pass = pass_mat[r, wk_cols[:-1]]
                        sig_mat[r, wk_cols[1:]] &= ~prev_wk_pass
            else:
                prev_pass[:, 1:] = pass_mat[:, :-1]
                sig_mat &= ~prev_pass

    if layer2_filter != "none":
        l2_mat = evaluate_layer2_matrix(ds, layer2_filter, row_indices)
        if l2_mat is not None:
            sig_mat = sig_mat & l2_mat

    # Precompute 20-day avg volume ratio only if needed for ranking
    vol_ratio_mat = None
    if rank_by == "volume_ratio":
        vol_ratio_mat = np.ones_like(vol_mat, dtype=np.float32)
        cs_v = np.cumsum(vol_mat.astype(np.float64), axis=1)
        avg20 = np.ones_like(cs_v)
        avg20[:, 20:] = np.maximum((cs_v[:, 20:] - cs_v[:, :-20]) / 20.0, 1.0)
        vol_ratio_mat = (vol_mat / avg20).astype(np.float32)

    # Precompute daily market breadth (% of active universe stocks > 200D SMA) if regime filter enabled
    breadth_pct_vec = None
    if min_breadth_pct > 0:
        n_sel, n_tot_dates = cl_mat.shape
        above_200 = np.zeros((n_sel, n_tot_dates), dtype=bool)
        valid_200 = np.zeros((n_sel, n_tot_dates), dtype=bool)
        for local_i, r_idx in enumerate(row_indices):
            sd = ds.symbols[ds.symbol_list[r_idx]]
            g_indices = np.array([ds.date_to_gidx[d] for d in sd.date_strs], dtype=np.int32)
            sma200 = sd.d_sma_200
            v_mask = ~np.isnan(sma200)
            valid_200[local_i, g_indices] = v_mask
            above_200[local_i, g_indices] = v_mask & (sd.close > sma200)
        denom = np.maximum(np.sum(valid_200, axis=0), 1)
        breadth_pct_vec = (np.sum(above_200, axis=0) / denom) * 100.0

    # Portfolio Simulation Loop
    cash = max_capital
    open_positions: dict[int, OpenPosition] = {}  # local_row_idx -> OpenPosition
    pending_entries: list[dict[str, Any]] = []
    closed_trades: list[dict[str, Any]] = []
    equity_curve: list[dict[str, Any]] = []

    peak_equity = max_capital
    max_drawdown = 0.0
    max_drawdown_pct = 0.0

    # Track last valid close per stock for accurate MTM even on stock-specific holidays
    last_known_close = np.full(len(row_indices), np.nan, dtype=np.float32)
    if start_gidx > 0:
        # Warm up last_known_close before start_gidx
        pre_cl = cl_mat[:, :start_gidx]
        # Simple fast fill using last non-nan column
        for r in range(len(row_indices)):
            valid = pre_cl[r]
            nz = np.flatnonzero(~np.isnan(valid))
            if len(nz) > 0:
                last_known_close[r] = valid[nz[-1]]

    slip_factor = slippage_pct / 100.0

    for d_idx in range(start_gidx, end_gidx + 1):
        d_str = all_dates[d_idx]
        cl_today = cl_mat[:, d_idx]
        valid_today = ~np.isnan(cl_today)
        last_known_close[valid_today] = cl_today[valid_today]

        # 1. Execute pending next_open entries at today's Open
        if entry_mode == "next_open" and pending_entries:
            still_pending = []
            for pend in pending_entries:
                r_idx = pend["local_r"]
                if r_idx in open_positions:
                    continue
                if max_open_positions > 0 and len(open_positions) >= max_open_positions:
                    break
                if np.isnan(op_mat[r_idx, d_idx]) or np.isnan(cl_today[r_idx]):
                    continue
                raw_op = float(op_mat[r_idx, d_idx])
                entry_px = raw_op * (1.0 + slip_factor)
                if entry_px <= 0:
                    continue

                deployed_cost = sum(p.invested for p in open_positions.values())
                avail_cap = cash if reinvest_profits else min(cash, max_capital - deployed_cost)
                if sizing_mode == "equity_pct":
                    cur_open_val = sum(
                        p.shares * (float(last_known_close[p.sym_idx]) if not np.isnan(last_known_close[p.sym_idx]) else p.entry_price)
                        for p in open_positions.values()
                    )
                    target_alloc = max(per_stock_capital, (cash + cur_open_val) * (equity_pct_per_stock / 100.0))
                else:
                    target_alloc = per_stock_capital
                shares, invested = _try_size_position(avail_cap, target_alloc, entry_px)
                if shares <= 0:
                    continue
                cash -= invested

                init_sl = entry_px * (1.0 - sl_pct / 100.0) if sl_pct > 0 else 0.0
                tp_px = entry_px * (1.0 + tp_pct / 100.0) if tp_pct > 0 else math.inf
                pos = OpenPosition(
                    symbol=pend["symbol"],
                    sym_idx=r_idx,
                    breakout_date=pend["breakout_date"],
                    breakout_gidx=pend["breakout_gidx"],
                    prev_52w_high=pend["prev_52w_high"],
                    breakout_pct=pend["breakout_pct"],
                    entry_date=d_str,
                    entry_gidx=d_idx,
                    entry_price=entry_px,
                    shares=shares,
                    invested=invested,
                    initial_sl=init_sl,
                    tp_price=tp_px,
                    active_sl=init_sl,
                    peak_price=entry_px,
                    tsl_activated=(tsl_activation_pct <= 0),
                    sl_trail=[[d_str, round(init_sl, 2)]] if init_sl > 0 else [],
                )
                open_positions[r_idx] = pos
            pending_entries = still_pending

        # 2. Check exits on all open positions
        to_close: list[int] = []
        for r_idx, pos in open_positions.items():
            # Skip exit check on the exact same bar if entered at signal_close
            if entry_mode == "signal_close" and d_idx == pos.entry_gidx:
                continue
            if np.isnan(cl_today[r_idx]):
                continue

            o = float(op_mat[r_idx, d_idx])
            h = float(hi_mat[r_idx, d_idx])
            l = float(lo_mat[r_idx, d_idx])
            c = float(cl_today[r_idx])

            exit_px: float | None = None
            reason: str = ""

            if exit_execution == "intraday":
                if pos.active_sl > 0 and l <= pos.active_sl:
                    exit_px = min(o, pos.active_sl) * (1.0 - slip_factor)
                    reason = _classify_sl_reason(pos)
                elif not math.isinf(pos.tp_price) and h >= pos.tp_price:
                    exit_px = max(o, pos.tp_price) * (1.0 - slip_factor)
                    reason = "Take Profit"
            else:
                if pos.active_sl > 0 and c <= pos.active_sl:
                    exit_px = c * (1.0 - slip_factor)
                    reason = _classify_sl_reason(pos)
                elif not math.isinf(pos.tp_price) and c >= pos.tp_price:
                    exit_px = c * (1.0 - slip_factor)
                    reason = "Take Profit"

            if exit_px is not None:
                if pos.active_sl > 0 and (not pos.sl_trail or pos.sl_trail[-1][0] != d_str):
                    pos.sl_trail.append([d_str, round(pos.active_sl, 2)])
                proceeds = pos.shares * exit_px
                cash += proceeds
                pnl = proceeds - pos.invested
                ret_pct = (pnl / pos.invested * 100.0) if pos.invested > 0 else 0.0
                max_gain_pct = ((max(pos.peak_price, h) - pos.entry_price) / pos.entry_price * 100.0)
                sd_sym = ds.symbols.get(pos.symbol)
                data_note = get_trade_data_note(sd_sym.sanitized_events if sd_sym else [], pos.breakout_date, d_str)
                entry_time_str = "15:30 IST" if entry_mode == "signal_close" else "09:15 IST"
                if exit_execution != "intraday":
                    exit_time_str = "15:30 IST"
                elif (reason == "Take Profit" and o >= pos.tp_price) or (reason != "Take Profit" and pos.active_sl > 0 and o <= pos.active_sl):
                    exit_time_str = "09:15 IST"
                else:
                    exit_time_str = "Intraday"
                closed_trades.append({
                    "symbol": pos.symbol,
                    "status": "CLOSED",
                    "breakout_date": pos.breakout_date,
                    "prev_52w_high": round(pos.prev_52w_high, 2),
                    "breakout_pct": round(pos.breakout_pct, 2),
                    "entry_date": pos.entry_date,
                    "entry_time": entry_time_str,
                    "entry_price": round(pos.entry_price, 2),
                    "exit_date": d_str,
                    "exit_time": exit_time_str,
                    "exit_price": round(exit_px, 2),
                    "shares": pos.shares,
                    "invested": round(pos.invested, 2),
                    "proceeds": round(proceeds, 2),
                    "pnl": round(pnl, 2),
                    "return_pct": round(ret_pct, 2),
                    "max_gain_pct": round(max_gain_pct, 2),
                    "holding_days": d_idx - pos.entry_gidx,
                    "exit_reason": reason,
                    "initial_sl": round(pos.initial_sl, 2),
                    "tp_price": round(pos.tp_price, 2) if not math.isinf(pos.tp_price) else None,
                    "final_sl": round(pos.active_sl, 2),
                    "sl_trail": pos.sl_trail,
                    "data_note": data_note,
                })
                to_close.append(r_idx)
            else:
                # Update peak & trailing SL for next bar
                ref_px = h if trail_ref == "high" else c
                if ref_px > pos.peak_price:
                    pos.peak_price = ref_px

                if breakeven_pct > 0 and pos.peak_price >= pos.entry_price * (1.0 + breakeven_pct / 100.0):
                    if pos.entry_price > pos.active_sl:
                        pos.active_sl = pos.entry_price

                if enable_tsl and tsl_pct > 0:
                    if not pos.tsl_activated and pos.peak_price >= pos.entry_price * (1.0 + tsl_activation_pct / 100.0):
                        pos.tsl_activated = True
                    if pos.tsl_activated:
                        new_trail = pos.peak_price * (1.0 - tsl_pct / 100.0)
                        if new_trail > pos.active_sl:
                            pos.active_sl = new_trail

                if pos.active_sl > 0:
                    if not pos.sl_trail or abs(pos.sl_trail[-1][1] - round(pos.active_sl, 2)) >= 0.01:
                        pos.sl_trail.append([d_str, round(pos.active_sl, 2)])

        for r_idx in to_close:
            del open_positions[r_idx]

        # 3. Evaluate today's breakout signals (gated by Market Breadth regime filter if enabled)
        regime_ok = True
        if breadth_pct_vec is not None and breadth_pct_vec[d_idx] < min_breadth_pct:
            regime_ok = False
        sig_rows = np.flatnonzero(sig_mat[:, d_idx]) if regime_ok else np.array([], dtype=np.int32)
        if len(sig_rows) > 0:
            candidates = []
            for r_idx in sig_rows:
                if r_idx in open_positions:
                    continue
                if np.isnan(cl_today[r_idx]):
                    continue
                bo_v = float(bo_mat[r_idx, d_idx]) if not np.isnan(bo_mat[r_idx, d_idx]) else 0.0
                if rank_by == "volume_ratio" and vol_ratio_mat is not None:
                    score = float(vol_ratio_mat[r_idx, d_idx])
                elif rank_by == "market_cap":
                    mv = mcaps_sel[r_idx]
                    score = float(mv) if not np.isnan(mv) else 0.0
                else:
                    score = bo_v
                candidates.append((score, r_idx, bo_v))

            candidates.sort(key=lambda x: x[0], reverse=True)

            if entry_mode == "signal_close":
                for _, r_idx, bo_v in candidates:
                    if max_open_positions > 0 and len(open_positions) >= max_open_positions:
                        break
                    deployed_cost = sum(p.invested for p in open_positions.values())
                    avail_cap = cash if reinvest_profits else min(cash, max_capital - deployed_cost)
                    if sizing_mode == "equity_pct":
                        cur_open_val = sum(
                            p.shares * (float(last_known_close[p.sym_idx]) if not np.isnan(last_known_close[p.sym_idx]) else p.entry_price)
                            for p in open_positions.values()
                        )
                        target_alloc = max(per_stock_capital, (cash + cur_open_val) * (equity_pct_per_stock / 100.0))
                    else:
                        target_alloc = per_stock_capital
                    entry_px = float(cl_today[r_idx]) * (1.0 + slip_factor)
                    shares, invested = _try_size_position(avail_cap, target_alloc, entry_px)
                    if shares <= 0:
                        continue
                    cash -= invested
                    init_sl = entry_px * (1.0 - sl_pct / 100.0) if sl_pct > 0 else 0.0
                    tp_px = entry_px * (1.0 + tp_pct / 100.0) if tp_pct > 0 else math.inf
                    sym = ds.symbol_list[row_indices[r_idx]]
                    p52_val = float(p52_mat[r_idx, d_idx])
                    open_positions[r_idx] = OpenPosition(
                        symbol=sym,
                        sym_idx=r_idx,
                        breakout_date=d_str,
                        breakout_gidx=d_idx,
                        prev_52w_high=p52_val,
                        breakout_pct=bo_v,
                        entry_date=d_str,
                        entry_gidx=d_idx,
                        entry_price=entry_px,
                        shares=shares,
                        invested=invested,
                        initial_sl=init_sl,
                        tp_price=tp_px,
                        active_sl=init_sl,
                        peak_price=entry_px,
                        tsl_activated=(tsl_activation_pct <= 0),
                        sl_trail=[[d_str, round(init_sl, 2)]] if init_sl > 0 else [],
                    )
            else:
                # Queue for next trading day open
                for _, r_idx, bo_v in candidates:
                    sym = ds.symbol_list[row_indices[r_idx]]
                    p52_val = float(p52_mat[r_idx, d_idx])
                    pending_entries.append({
                        "local_r": int(r_idx),
                        "symbol": sym,
                        "breakout_date": d_str,
                        "breakout_gidx": d_idx,
                        "prev_52w_high": p52_val,
                        "breakout_pct": bo_v,
                    })

        # 4. Daily Equity & Drawdown snapshot
        open_val = 0.0
        for r_idx, pos in open_positions.items():
            px = float(last_known_close[r_idx]) if not np.isnan(last_known_close[r_idx]) else pos.entry_price
            open_val += pos.shares * px
        total_equity = cash + open_val
        if total_equity > peak_equity:
            peak_equity = total_equity
        dd = peak_equity - total_equity
        dd_pct = (dd / peak_equity * 100.0) if peak_equity > 0 else 0.0
        if dd > max_drawdown:
            max_drawdown = dd
        if dd_pct > max_drawdown_pct:
            max_drawdown_pct = dd_pct

        equity_curve.append({
            "date": d_str,
            "equity": round(total_equity, 2),
            "cash": round(cash, 2),
            "deployed": round(open_val, 2),
            "drawdown_pct": round(-dd_pct, 2),
            "open_positions": len(open_positions),
        })

    # Convert remaining open positions for trade log (MTM at end_date)
    end_d_str = all_dates[end_gidx]
    open_trades_list: list[dict[str, Any]] = []
    for r_idx, pos in open_positions.items():
        mtm_px = float(last_known_close[r_idx]) if not np.isnan(last_known_close[r_idx]) else pos.entry_price
        mtm_val = pos.shares * mtm_px
        pnl = mtm_val - pos.invested
        ret_pct = (pnl / pos.invested * 100.0) if pos.invested > 0 else 0.0
        max_gain_pct = ((pos.peak_price - pos.entry_price) / pos.entry_price * 100.0)
        if pos.active_sl > 0 and (not pos.sl_trail or pos.sl_trail[-1][0] != end_d_str):
            pos.sl_trail.append([end_d_str, round(pos.active_sl, 2)])
        sd_sym = ds.symbols.get(pos.symbol)
        data_note = get_trade_data_note(sd_sym.sanitized_events if sd_sym else [], pos.breakout_date, end_d_str)
        open_trades_list.append({
            "symbol": pos.symbol,
            "status": "OPEN",
            "breakout_date": pos.breakout_date,
            "prev_52w_high": round(pos.prev_52w_high, 2),
            "breakout_pct": round(pos.breakout_pct, 2),
            "entry_date": pos.entry_date,
            "entry_time": "15:30 IST" if entry_mode == "signal_close" else "09:15 IST",
            "entry_price": round(pos.entry_price, 2),
            "exit_date": end_d_str,
            "exit_time": "15:30 IST",
            "exit_price": round(mtm_px, 2),
            "shares": pos.shares,
            "invested": round(pos.invested, 2),
            "proceeds": round(mtm_val, 2),
            "pnl": round(pnl, 2),
            "return_pct": round(ret_pct, 2),
            "max_gain_pct": round(max_gain_pct, 2),
            "holding_days": end_gidx - pos.entry_gidx,
            "exit_reason": "Open (MTM)",
            "initial_sl": round(pos.initial_sl, 2),
            "tp_price": round(pos.tp_price, 2) if not math.isinf(pos.tp_price) else None,
            "final_sl": round(pos.active_sl, 2),
            "sl_trail": pos.sl_trail,
            "data_note": data_note,
        })

    # Summary Statistics
    final_equity = equity_curve[-1]["equity"] if equity_curve else max_capital
    total_pnl = final_equity - max_capital
    total_return_pct = (total_pnl / max_capital * 100.0) if max_capital > 0 else 0.0

    # CAGR
    n_days_calendar = max(
        1,
        int((np.datetime64(all_dates[end_gidx]) - np.datetime64(all_dates[start_gidx])).astype(int)),
    )
    years = n_days_calendar / 365.25
    if years >= 0.05 and final_equity > 0 and max_capital > 0:
        cagr_pct = ((final_equity / max_capital) ** (1.0 / years) - 1.0) * 100.0
    else:
        cagr_pct = total_return_pct

    wins = [t for t in closed_trades if t["pnl"] > 0]
    losses = [t for t in closed_trades if t["pnl"] <= 0]
    n_closed = len(closed_trades)
    win_rate = (len(wins) / n_closed * 100.0) if n_closed > 0 else 0.0
    gross_profit = sum(t["pnl"] for t in wins)
    gross_loss = abs(sum(t["pnl"] for t in losses))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (99.9 if gross_profit > 0 else 0.0)
    avg_win_pct = float(np.mean([t["return_pct"] for t in wins])) if wins else 0.0
    avg_loss_pct = float(np.mean([t["return_pct"] for t in losses])) if losses else 0.0
    avg_hold = float(np.mean([t["holding_days"] for t in closed_trades])) if closed_trades else 0.0

    reason_counts: dict[str, int] = {}
    for t in closed_trades + open_trades_list:
        r = t["exit_reason"]
        reason_counts[r] = reason_counts.get(r, 0) + 1

    all_trades = open_trades_list + list(reversed(closed_trades))
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    return {
        "ok": True,
        "strategy": strategy,
        "layer2_filter": layer2_filter,
        "elapsed_ms": elapsed_ms,
        "universe": universe_key,
        "stocks_evaluated": len(row_indices),
        "start_date": all_dates[start_gidx],
        "end_date": end_d_str,
        "summary": {
            "initial_capital": round(max_capital, 2),
            "final_equity": round(final_equity, 2),
            "total_pnl": round(total_pnl, 2),
            "total_return_pct": round(total_return_pct, 2),
            "cagr_pct": round(cagr_pct, 2),
            "max_drawdown": round(max_drawdown, 2),
            "max_drawdown_pct": round(max_drawdown_pct, 2),
            "total_closed_trades": n_closed,
            "passed_trades": len(wins),
            "failed_trades": len(losses),
            "total_trades": n_closed + len(open_trades_list),
            "open_positions": len(open_trades_list),
            "win_rate_pct": round(win_rate, 2),
            "profit_factor": round(profit_factor, 2),
            "avg_win_pct": round(avg_win_pct, 2),
            "avg_loss_pct": round(avg_loss_pct, 2),
            "avg_holding_days": round(avg_hold, 1),
            "exit_reasons": reason_counts,
        },
        "equity_curve": equity_curve,
        "trades": all_trades,
    }


def _try_size_position(avail_cap: float, per_stock_capital: float, entry_px: float) -> tuple[int, float]:
    """Allocate a full per_stock_capital slice; skip if remaining cash is below per_stock_capital."""
    if entry_px <= 0 or avail_cap < per_stock_capital or entry_px > per_stock_capital:
        return 0, 0.0
    shares = int(per_stock_capital // entry_px)
    if shares <= 0:
        return 0, 0.0
    return shares, shares * entry_px


def _classify_sl_reason(pos: OpenPosition) -> str:
    if pos.active_sl > pos.initial_sl + 1e-4:
        if pos.initial_sl < pos.entry_price and abs(pos.active_sl - pos.entry_price) < 1e-2:
            return "Breakeven SL"
        return "Trailing SL"
    return "Stop Loss"
