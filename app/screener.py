from __future__ import annotations

import bisect
import math
import time
from typing import Any

import numpy as np

import app.store as store_mod
from app.layer2 import get_layer2_symbol_mask
from app.sanitizer import get_trade_data_note
from app.store import (
    MarketDataStore,
    SymbolData,
    compute_daily_crossed_above_sma_high,
    compute_live_weekly_sma,
    compute_period_crossed_above_sma_high,
    rolling_max_prev_1d,
    rolling_mean_1d,
)
from app.universe import get_universe_symbols


def _resolve_symbol_pos(sd: SymbolData, target_date: str | None) -> int | None:
    if not sd.date_strs:
        return None
    if not target_date:
        return len(sd.date_strs) - 1
    if target_date in sd.date_to_pos:
        return sd.date_to_pos[target_date]
    idx = bisect.bisect_right(sd.date_strs, target_date) - 1
    if idx < 0:
        return None
    return idx


def _eval_strat1_indicators(
    sd: SymbolData,
    breakout_weeks: int,
    d_fast: int,
    d_slow: int,
    w_fast: int,
    w_slow: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    if (
        breakout_weeks == 52
        and d_fast == 200
        and d_slow == 400
        and w_fast == 200
        and w_slow == 400
    ):
        return (
            sd.prev_52w_high,
            sd.d_sma_200,
            sd.d_sma_400,
            sd.w_sma_200_live,
            sd.w_sma_400_live,
        )

    prev_max = rolling_max_prev_1d(sd.w_high, breakout_weeks)[sd.week_ids]
    d_sma_f = rolling_mean_1d(sd.close, d_fast)
    d_sma_s = rolling_mean_1d(sd.close, d_slow)
    w_sma_f = compute_live_weekly_sma(sd.close, sd.week_ids, sd.w_close, w_fast)
    w_sma_s = compute_live_weekly_sma(sd.close, sd.week_ids, sd.w_close, w_slow)
    return prev_max, d_sma_f, d_sma_s, w_sma_f, w_sma_s


def _simulate_signal_forward(
    sd: SymbolData,
    pos: int,
    apply_exits: bool,
    sl_pct: float,
    tp_pct: float,
    enable_tsl: bool,
    tsl_pct: float,
    tsl_activation_pct: float,
    trail_ref: str,
    exit_execution: str,
    breakeven_trigger_pct: float = 0.0,
) -> tuple[dict[str, Any], int]:
    """
    Simulate trade outcome starting from Entered Date (pos + 1 morning Open) to latest bar.
    Returns (outcome_dict, next_eligible_pos).
    """
    n = len(sd.date_strs)
    latest_date = sd.date_strs[-1]
    latest_price = round(float(sd.close[-1]), 2)

    if pos + 1 >= n:
        return {
            "status": "PENDING",
            "entry_date": None,
            "entry_time": None,
            "entry_price": None,
            "exit_date": None,
            "exit_time": None,
            "exit_price": None,
            "latest_date": latest_date,
            "latest_price": latest_price,
            "growth_pct": None,
            "max_gain_pct": None,
            "holding_days": 0,
            "exit_reason": "Pending Entry",
            "initial_sl": None,
            "tp_price": None,
            "sl_trail": [],
        }, pos + 1

    entry_idx = pos + 1
    entry_date = sd.date_strs[entry_idx]
    entry_px = float(sd.open[entry_idx])
    if entry_px <= 0:
        return {
            "status": "PENDING",
            "entry_date": entry_date,
            "entry_time": None,
            "entry_price": None,
            "exit_date": None,
            "exit_time": None,
            "exit_price": None,
            "latest_date": latest_date,
            "latest_price": latest_price,
            "growth_pct": None,
            "max_gain_pct": None,
            "holding_days": 0,
            "exit_reason": "Invalid Open",
            "initial_sl": None,
            "tp_price": None,
            "sl_trail": [],
        }, entry_idx + 1

    init_sl = entry_px * (1.0 - sl_pct / 100.0) if (apply_exits and sl_pct > 0) else 0.0
    tp_px = entry_px * (1.0 + tp_pct / 100.0) if (apply_exits and tp_pct > 0) else math.inf
    active_sl = init_sl
    peak_px = entry_px
    tsl_activated = tsl_activation_pct <= 0
    sl_trail: list[list[Any]] = [[entry_date, round(init_sl, 2)]] if init_sl > 0 else []

    exit_idx: int | None = None
    exit_px: float | None = None
    exit_reason = "Open"

    for i in range(entry_idx, n):
        o = float(sd.open[i])
        h = float(sd.high[i])
        l = float(sd.low[i])
        c = float(sd.close[i])
        d_str = sd.date_strs[i]

        if apply_exits:
            if exit_execution == "intraday":
                if active_sl > 0 and l <= active_sl:
                    exit_px = min(o, active_sl)
                    if active_sl > init_sl + 1e-4:
                        exit_reason = "Breakeven SL" if abs(active_sl - entry_px) < 1e-2 and init_sl < entry_px else "Trailing SL"
                    else:
                        exit_reason = "Stop Loss"
                    exit_idx = i
                elif not math.isinf(tp_px) and h >= tp_px:
                    exit_px = max(o, tp_px)
                    exit_reason = "Take Profit"
                    exit_idx = i
            else:
                if active_sl > 0 and c <= active_sl:
                    exit_px = c
                    if active_sl > init_sl + 1e-4:
                        exit_reason = "Breakeven SL" if abs(active_sl - entry_px) < 1e-2 and init_sl < entry_px else "Trailing SL"
                    else:
                        exit_reason = "Stop Loss"
                    exit_idx = i
                elif not math.isinf(tp_px) and c >= tp_px:
                    exit_px = c
                    exit_reason = "Take Profit"
                    exit_idx = i

            if exit_idx is not None:
                if active_sl > 0 and (not sl_trail or sl_trail[-1][0] != d_str):
                    sl_trail.append([d_str, round(active_sl, 2)])
                break

        ref_px = h if trail_ref == "high" else c
        if ref_px > peak_px:
            peak_px = ref_px

        if apply_exits and breakeven_trigger_pct > 0 and peak_px >= entry_px * (1.0 + breakeven_trigger_pct / 100.0):
            if entry_px > active_sl:
                active_sl = entry_px

        if apply_exits and enable_tsl and tsl_pct > 0:
            if not tsl_activated and peak_px >= entry_px * (1.0 + tsl_activation_pct / 100.0):
                tsl_activated = True
            if tsl_activated:
                new_trail = peak_px * (1.0 - tsl_pct / 100.0)
                if new_trail > active_sl:
                    active_sl = new_trail
            if active_sl > 0 and (not sl_trail or abs(sl_trail[-1][1] - round(active_sl, 2)) >= 0.01):
                sl_trail.append([d_str, round(active_sl, 2)])

    if exit_idx is not None and exit_px is not None:
        gain_pct = (exit_px - entry_px) / entry_px * 100.0
        peak_seen = max(peak_px, float(sd.high[exit_idx]))
        max_gain_pct = (peak_seen - entry_px) / entry_px * 100.0
        if exit_execution == "close":
            exit_time = "15:30 IST"
        else:
            ex_o = float(sd.open[exit_idx])
            if (exit_reason == "Take Profit" and ex_o >= tp_px) or (exit_reason != "Take Profit" and active_sl > 0 and ex_o <= active_sl):
                exit_time = "09:15 IST"
            else:
                exit_time = "Intraday"
        return {
            "status": "CLOSED",
            "entry_date": entry_date,
            "entry_time": "09:15 IST",
            "entry_price": round(entry_px, 2),
            "exit_date": sd.date_strs[exit_idx],
            "exit_time": exit_time,
            "exit_price": round(exit_px, 2),
            "latest_date": latest_date,
            "latest_price": latest_price,
            "growth_pct": round(gain_pct, 2),
            "max_gain_pct": round(max_gain_pct, 2),
            "holding_days": exit_idx - entry_idx,
            "exit_reason": exit_reason,
            "initial_sl": round(init_sl, 2) if init_sl > 0 else None,
            "tp_price": round(tp_px, 2) if not math.isinf(tp_px) else None,
            "sl_trail": sl_trail,
        }, exit_idx + 1

    # Still Open at latest bar
    last_close = float(sd.close[-1])
    gain_pct = (last_close - entry_px) / entry_px * 100.0
    max_gain_pct = (peak_px - entry_px) / entry_px * 100.0
    if active_sl > 0 and (not sl_trail or sl_trail[-1][0] != latest_date):
        sl_trail.append([latest_date, round(active_sl, 2)])

    return {
        "status": "OPEN",
        "entry_date": entry_date,
        "entry_time": "09:15 IST",
        "entry_price": round(entry_px, 2),
        "exit_date": latest_date,
        "exit_time": "15:30 IST",
        "exit_price": latest_price,
        "latest_date": latest_date,
        "latest_price": latest_price,
        "growth_pct": round(gain_pct, 2),
        "max_gain_pct": round(max_gain_pct, 2),
        "holding_days": (n - 1) - entry_idx,
        "exit_reason": "Open",
        "initial_sl": round(init_sl, 2) if init_sl > 0 else None,
        "tp_price": round(tp_px, 2) if not math.isinf(tp_px) else None,
        "sl_trail": sl_trail,
    }, n


def _compute_vol_ratio(sd: SymbolData, pos: int) -> tuple[int, float]:
    vol = float(sd.volume[pos])
    start_v = max(0, pos - 20)
    avg_vol_20 = float(np.mean(sd.volume[start_v:pos])) if pos > 0 else vol
    vol_ratio = (vol / avg_vol_20) if avg_vol_20 > 0 else 1.0
    return int(vol), round(vol_ratio, 2)


def run_screener(
    universe_key: str = "ALL_NSE",
    strategy: str = "weekly_bo_52w",
    scan_date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    # Strategy 1 params (weekly_bo_52w)
    breakout_weeks: int = 52,
    min_market_cap_cr: float = 500.0,
    daily_sma_fast: int = 200,
    daily_sma_slow: int = 400,
    weekly_sma_fast: int = 200,
    weekly_sma_slow: int = 400,
    include_missing_mcap: bool = False,
    require_week_end: bool = False,
    # Strategy 2 params (mtf_sma9_high_cross)
    daily_sma_high_period: int = 9,
    weekly_sma_high_period: int = 9,
    monthly_sma_high_period: int = 9,
    max_close_price: float = 1000.0,
    # Forward simulation / exit rules for screener table
    apply_exits: bool = True,
    stop_loss_pct: float = 16.0,
    take_profit_pct: float = 15000.0,
    enable_trailing_sl: bool = True,
    trailing_sl_pct: float = 10.0,
    trailing_activation_pct: float = 12.0,
    trail_reference: str = "high",
    exit_execution: str = "intraday",
    breakeven_trigger_pct: float = 0.0,
    max_open_positions: int = 25,
    layer2_filter: str = "inst_trend_obv",
    max_capital: float = 100000.0,
    per_stock_capital: float = 10000.0,
    data_store: MarketDataStore | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    ds = data_store or store_mod.store
    if not ds.loaded:
        return {
            "ok": False,
            "error": "No local market data loaded. Click 'Download All Data' first.",
            "results": [],
            "elapsed_ms": 0.0,
        }

    if universe_key == "ALL_DOWNLOADED":
        target_symbols = list(ds.symbol_list)
    else:
        uni_syms = get_universe_symbols(universe_key)
        target_symbols = [s for s in uni_syms if s in ds.symbols] if uni_syms else list(ds.symbol_list)

    latest_global = ds.all_dates[-1] if ds.all_dates else None
    eff_end = end_date or scan_date or latest_global
    eff_start = start_date or scan_date or eff_end
    if eff_start and eff_end and eff_start > eff_end:
        eff_start, eff_end = eff_end, eff_start

    is_range_scan = bool(eff_start and eff_end and eff_start < eff_end)
    results: list[dict[str, Any]] = []
    evaluated = 0
    insufficient_history = 0

    for sym in target_symbols:
        sd = ds.symbols.get(sym)
        if sd is None or not sd.date_strs:
            continue

        # Find trading index range inside this symbol
        if not is_range_scan:
            pos = _resolve_symbol_pos(sd, eff_end)
            if pos is None:
                continue
            if eff_end and sd.date_strs[pos] != eff_end:
                d_target = np.datetime64(eff_end)
                if (d_target - sd.dates_ns[pos]).astype(int) > 7:
                    continue
            if strategy == "weekly_bo_52w" and require_week_end and not bool(sd.is_week_end[pos]):
                continue
            pos_list = [pos]
        else:
            lo_i = bisect.bisect_left(sd.date_strs, eff_start)
            hi_i = bisect.bisect_right(sd.date_strs, eff_end) - 1
            if lo_i > hi_i or hi_i < 0 or lo_i >= len(sd.date_strs):
                continue
            pos_list = list(range(lo_i, hi_i + 1))

        evaluated += 1

        # Market Cap check
        mcap = sd.market_cap_cr
        mcap_missing = bool(np.isnan(mcap))
        if mcap_missing:
            if not include_missing_mcap and min_market_cap_cr > 0:
                continue
        elif mcap < min_market_cap_cr:
            continue

        l2_mask = get_layer2_symbol_mask(sd, layer2_filter)

        # Precompute or slice indicators once per symbol
        if strategy == "mtf_sma9_high_cross":
            if (
                daily_sma_high_period == 9
                and weekly_sma_high_period == 9
                and monthly_sma_high_period == 9
            ):
                d_sma_h = sd.d_sma_high_9
                w_sma_h = sd.w_sma_high_9_live
                m_sma_h = sd.m_sma_high_9_live
                # Use fast dense precomputed cross mask when available
                if sym in ds.sym_to_idx and ds.mat_strat2_cross_only is not None:
                    s_row = ds.sym_to_idx[sym]
                    g_indices = [ds.date_to_gidx[sd.date_strs[p]] for p in pos_list]
                    cross_flags = ds.mat_strat2_cross_only[s_row, g_indices]
                else:
                    _, dc = compute_daily_crossed_above_sma_high(sd.close, sd.high, 9)
                    _, wc = compute_period_crossed_above_sma_high(
                        sd.close, sd.week_ids, sd.w_close, sd.w_high, sd.running_w_high, 9
                    )
                    _, mc = compute_period_crossed_above_sma_high(
                        sd.close, sd.month_ids, sd.m_close, sd.m_high, sd.running_m_high, 9
                    )
                    cross_flags = (dc & wc & mc)[pos_list]
            else:
                d_sma_h, dc = compute_daily_crossed_above_sma_high(sd.close, sd.high, daily_sma_high_period)
                w_sma_h, wc = compute_period_crossed_above_sma_high(
                    sd.close, sd.week_ids, sd.w_close, sd.w_high, sd.running_w_high, weekly_sma_high_period
                )
                m_sma_h, mc = compute_period_crossed_above_sma_high(
                    sd.close, sd.month_ids, sd.m_close, sd.m_high, sd.running_m_high, monthly_sma_high_period
                )
                cross_flags = (dc & wc & mc)[pos_list]

            # Check if last pos has NaN indicators (insufficient history)
            last_p = pos_list[-1]
            if any(np.isnan(x) for x in (d_sma_h[last_p], w_sma_h[last_p], m_sma_h[last_p])):
                insufficient_history += 1

            next_allowed_pos = 0
            for local_k, p in enumerate(pos_list):
                if p < next_allowed_pos:
                    continue
                if not bool(cross_flags[local_k]):
                    continue
                if l2_mask is not None and not bool(l2_mask[p]):
                    continue
                c = float(sd.close[p])
                if max_close_price > 0 and c >= max_close_price:
                    continue
                d_val = float(d_sma_h[p])
                w_val = float(w_sma_h[p])
                m_val = float(m_sma_h[p])
                if any(np.isnan(x) for x in (c, d_val, w_val, m_val)):
                    continue

                vol, vol_ratio = _compute_vol_ratio(sd, p)
                outcome, next_pos = _simulate_signal_forward(
                    sd, p, apply_exits, stop_loss_pct, take_profit_pct,
                    enable_trailing_sl, trailing_sl_pct, trailing_activation_pct,
                    trail_reference, exit_execution, breakeven_trigger_pct,
                )
                next_allowed_pos = next_pos
                cross_pct = ((c - d_val) / d_val * 100.0) if d_val > 0 else 0.0
                data_note = get_trade_data_note(sd.sanitized_events, sd.date_strs[p], outcome["exit_date"] or sd.date_strs[-1])
                results.append({
                    "symbol": sym,
                    "name": sd.name,
                    "sector": sd.sector,
                    "strategy": strategy,
                    "date": sd.date_strs[p],
                    "close": round(c, 2),
                    "market_cap_cr": round(float(mcap), 1) if not mcap_missing else None,
                    "d_sma_high": round(d_val, 2),
                    "w_sma_high": round(w_val, 2),
                    "m_sma_high": round(m_val, 2),
                    "breakout_pct": round(cross_pct, 2),
                    "volume": vol,
                    "vol_ratio": vol_ratio,
                    "data_note": data_note,
                    **outcome,
                })
        else:
            prev_max, d_sma_f, d_sma_s, w_sma_f, w_sma_s = _eval_strat1_indicators(
                sd, breakout_weeks, daily_sma_fast, daily_sma_slow, weekly_sma_fast, weekly_sma_slow
            )
            last_p = pos_list[-1]
            if any(np.isnan(x) for x in (prev_max[last_p], d_sma_f[last_p], d_sma_s[last_p], w_sma_f[last_p], w_sma_s[last_p])):
                insufficient_history += 1

            next_allowed_pos = 0
            for p in pos_list:
                if p < next_allowed_pos:
                    continue
                if is_range_scan and require_week_end and not bool(sd.is_week_end[p]):
                    continue
                c = float(sd.close[p])
                p52 = float(prev_max[p])
                df_val = float(d_sma_f[p])
                ds_val = float(d_sma_s[p])
                wf_val = float(w_sma_f[p])
                ws_val = float(w_sma_s[p])
                if any(np.isnan(x) for x in (c, p52, df_val, ds_val, wf_val, ws_val)):
                    continue
                if c > p52 and c > df_val and c > ds_val and c > wf_val and c > ws_val:
                    if l2_mask is not None and not bool(l2_mask[p]):
                        continue
                    vol, vol_ratio = _compute_vol_ratio(sd, p)
                    outcome, next_pos = _simulate_signal_forward(
                        sd, p, apply_exits, stop_loss_pct, take_profit_pct,
                        enable_trailing_sl, trailing_sl_pct, trailing_activation_pct,
                        trail_reference, exit_execution, breakeven_trigger_pct,
                    )
                    next_allowed_pos = next_pos
                    bo_pct = ((c - p52) / p52 * 100.0) if p52 > 0 else 0.0
                    data_note = get_trade_data_note(sd.sanitized_events, sd.date_strs[p], outcome["exit_date"] or sd.date_strs[-1])
                    results.append({
                        "symbol": sym,
                        "name": sd.name,
                        "sector": sd.sector,
                        "strategy": strategy,
                        "date": sd.date_strs[p],
                        "close": round(c, 2),
                        "prev_52w_high": round(p52, 2),
                        "breakout_pct": round(bo_pct, 2),
                        "market_cap_cr": round(float(mcap), 1) if not mcap_missing else None,
                        "d_sma_200": round(df_val, 2),
                        "d_sma_400": round(ds_val, 2),
                        "w_sma_200": round(wf_val, 2),
                        "w_sma_400": round(ws_val, 2),
                        "volume": vol,
                        "vol_ratio": vol_ratio,
                        "is_week_end": bool(sd.is_week_end[p]),
                        "data_note": data_note,
                        **outcome,
                    })

    raw_signals_count = len(results)
    skipped_cap_count = 0
    applied_max_open = max_open_positions if (max_open_positions > 0 and is_range_scan and apply_exits) else 0
    if applied_max_open > 0 and results:
        results, skipped_cap_count = _apply_max_open_positions(results, applied_max_open)

    results.sort(key=lambda r: (r.get("growth_pct") is not None, r.get("growth_pct") or -9999.0), reverse=True)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    prev_date = None
    next_date = None
    if eff_end and ds.all_dates:
        idx = bisect.bisect_left(ds.all_dates, eff_end)
        if idx > 0:
            prev_date = ds.all_dates[min(idx - 1, len(ds.all_dates) - 1)]
        if idx < len(ds.all_dates) and ds.all_dates[idx] == eff_end:
            if idx + 1 < len(ds.all_dates):
                next_date = ds.all_dates[idx + 1]
        elif idx < len(ds.all_dates):
            next_date = ds.all_dates[idx]

    passed_trades = sum(1 for r in results if (r.get("growth_pct") is not None and r["growth_pct"] > 0))
    failed_trades = sum(1 for r in results if (r.get("growth_pct") is not None and r["growth_pct"] <= 0))
    open_count = sum(1 for r in results if r.get("status") == "OPEN")
    closed_count = sum(1 for r in results if r.get("status") == "CLOSED")
    max_dd, max_dd_pct = _compute_screener_mtm_drawdown(
        ds, results, eff_start, eff_end, max_capital, per_stock_capital
    )

    return {
        "ok": True,
        "strategy": strategy,
        "layer2_filter": layer2_filter,
        "universe": universe_key,
        "scan_date": eff_end,
        "start_date": eff_start,
        "end_date": eff_end,
        "prev_date": prev_date,
        "next_date": next_date,
        "evaluated_count": evaluated,
        "insufficient_history_count": insufficient_history,
        "raw_signals_count": raw_signals_count,
        "skipped_cap_count": skipped_cap_count,
        "max_open_positions": applied_max_open,
        "passed_count": len(results),
        "total_trades": len(results),
        "passed_trades": passed_trades,
        "failed_trades": failed_trades,
        "open_count": open_count,
        "closed_count": closed_count,
        "max_drawdown": max_dd,
        "max_drawdown_pct": max_dd_pct,
        "results": results,
        "elapsed_ms": elapsed_ms,
    }


def _compute_screener_mtm_drawdown(
    ds: MarketDataStore,
    results: list[dict[str, Any]],
    start_date: str | None,
    end_date: str | None,
    max_capital: float,
    per_stock_capital: float,
) -> tuple[float, float]:
    """Compute daily mark-to-market Max Drawdown (₹ and %) across Screener taken trades."""
    if not results or not ds.all_dates or ds.mat_close is None or max_capital <= 0 or per_stock_capital <= 0:
        return 0.0, 0.0

    entered = [r for r in results if r.get("entry_date") and (r.get("entry_price") or 0) > 0]
    if not entered:
        return 0.0, 0.0

    d0 = start_date or min(r["entry_date"] for r in entered)
    d1 = end_date or ds.all_dates[-1]
    s_g = max(0, bisect.bisect_left(ds.all_dates, d0))
    e_g = min(len(ds.all_dates) - 1, bisect.bisect_right(ds.all_dates, d1) - 1)
    if s_g > e_g:
        return 0.0, 0.0

    entries_by_g: dict[int, list[tuple[int, int, float]]] = {}
    exits_by_g: dict[int, list[tuple[int, float]]] = {}
    for tid, r in enumerate(entered):
        sym_idx = ds.sym_to_idx.get(r["symbol"])
        if sym_idx is None:
            continue
        eg = bisect.bisect_left(ds.all_dates, r["entry_date"])
        if eg > e_g:
            continue
        epx = float(r["entry_price"])
        entries_by_g.setdefault(max(s_g, eg), []).append((tid, sym_idx, epx))
        if r.get("status") == "CLOSED" and r.get("exit_date") and r.get("exit_price") is not None:
            xg = bisect.bisect_left(ds.all_dates, r["exit_date"])
            if xg <= e_g:
                ret_amt = (float(r["exit_price"]) - epx) / epx * per_stock_capital
                exits_by_g.setdefault(xg, []).append((tid, ret_amt))

    active: dict[int, tuple[int, float]] = {}  # tid -> (sym_idx, entry_price)
    last_px: dict[int, float] = {}
    realized_pnl = 0.0
    peak = max_capital
    max_dd = 0.0
    max_dd_pct = 0.0

    for g in range(s_g, e_g + 1):
        for tid, sym_idx, epx in entries_by_g.get(g, []):
            active[tid] = (sym_idx, epx)
            last_px[tid] = epx
        for tid, ret_amt in exits_by_g.get(g, []):
            if tid in active:
                del active[tid]
                realized_pnl += ret_amt

        open_mtm = 0.0
        for tid, (sym_idx, epx) in active.items():
            px = float(ds.mat_close[sym_idx, g])
            if np.isnan(px):
                px = last_px.get(tid, epx)
            else:
                last_px[tid] = px
            open_mtm += (px - epx) / epx * per_stock_capital

        eq = max_capital + realized_pnl + open_mtm
        if eq > peak:
            peak = eq
        dd = peak - eq
        if dd > max_dd:
            max_dd = dd
        dd_pct = (dd / peak * 100.0) if peak > 0 else 0.0
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct

    return round(max_dd, 2), round(max_dd_pct, 2)


def _apply_max_open_positions(
    candidates: list[dict[str, Any]],
    max_open: int,
) -> tuple[list[dict[str, Any]], int]:
    """Enforce chronological Max Concurrent open positions across range-scan screener signals."""
    ordered = sorted(
        candidates,
        key=lambda r: (
            r.get("entry_date") or "9999-12-30",
            r.get("date") or "",
            -(float(r.get("breakout_pct") or 0.0)),
            r["symbol"],
        ),
    )
    admitted: list[dict[str, Any]] = []
    active: list[tuple[str, str]] = []  # (exit_date_or_inf, symbol)
    skipped = 0

    for row in ordered:
        entry_d = row.get("entry_date") or "9999-12-30"
        # Next-open entries execute before same-day close exits, so exit frees slot on exit_date + 1
        active = [(ex_d, sym) for ex_d, sym in active if ex_d >= entry_d]
        sym = row["symbol"]
        if any(s == sym for _, s in active):
            skipped += 1
            continue
        if len(active) >= max_open:
            skipped += 1
            continue
        ex_d = row["exit_date"] if row.get("status") == "CLOSED" and row.get("exit_date") else "9999-12-31"
        active.append((ex_d, sym))
        admitted.append(row)

    return admitted, skipped
