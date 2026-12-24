from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from app.config import CACHE_META_FILE, METADATA_FILE, OHLCV_FILE
from app.layer2 import compute_layer2_masks_1d
from app.sanitizer import sanitize_symbol_ohlcv
from app.universe import load_universes_raw

logger = logging.getLogger(__name__)


def rolling_mean_1d(arr: np.ndarray, window: int) -> np.ndarray:
    """Fast 1D rolling mean with min_periods=window (NaN-safe for leading values)."""
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float32)
    if window <= 0 or n < window:
        return out
    cs = np.cumsum(arr.astype(np.float64))
    out[window - 1] = cs[window - 1] / window
    if n > window:
        out[window:] = (cs[window:] - cs[:-window]) / window
    return out


def rolling_max_prev_1d(arr: np.ndarray, window: int) -> np.ndarray:
    """Prior-window max: out[i] = max(arr[i-window : i]), i.e., 1 bar ago Max(window, arr)."""
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float32)
    if window <= 0 or n <= window:
        return out
    windows = np.lib.stride_tricks.sliding_window_view(arr[:-1], window)
    out[window:] = np.max(windows, axis=1)
    return out


@dataclass
class SymbolData:
    symbol: str
    name: str
    sector: str
    market_cap_cr: float
    # Daily arrays (strictly sorted by date, no missing OHLC)
    dates_ns: np.ndarray        # int64 nanoseconds / datetime64[D]
    date_strs: list[str]        # YYYY-MM-DD strings
    date_to_pos: dict[str, int] # date_str -> local index
    open: np.ndarray            # float32
    high: np.ndarray            # float32
    low: np.ndarray             # float32
    close: np.ndarray           # float32
    volume: np.ndarray          # float64
    # Weekly structure aligned to daily bars
    week_ids: np.ndarray        # int32 index into weekly arrays for each day
    is_week_end: np.ndarray     # bool, True on last trading day of each week
    running_w_high: np.ndarray  # running max high within each week up to day d
    w_dates_str: list[str]
    w_open: np.ndarray
    w_high: np.ndarray
    w_low: np.ndarray
    w_close: np.ndarray
    w_volume: np.ndarray
    # Monthly structure aligned to daily bars
    month_ids: np.ndarray       # int32 index into monthly arrays for each day
    is_month_end: np.ndarray    # bool, True on last trading day of each month
    running_m_high: np.ndarray  # running max high within each month up to day d
    m_dates_str: list[str]
    m_open: np.ndarray
    m_high: np.ndarray
    m_low: np.ndarray
    m_close: np.ndarray
    m_volume: np.ndarray
    # Cached default Strategy 1 indicators (52W, 200D, 400D, 200W, 400W)
    d_sma_200: np.ndarray
    d_sma_400: np.ndarray
    prev_52w_high: np.ndarray   # aligned to daily length
    w_sma_200_live: np.ndarray  # aligned to daily length (forming week close)
    w_sma_400_live: np.ndarray  # aligned to daily length (forming week close)
    # Cached default Strategy 2 indicators (9-SMA of High on D/W/M)
    d_sma_high_9: np.ndarray
    w_sma_high_9_live: np.ndarray
    m_sma_high_9_live: np.ndarray
    # Auto-sanitized corporate action / bad-tick events for this symbol
    sanitized_events: list[dict[str, Any]]
    # Precomputed Layer-2 Institutional Filter masks
    l2_near_52h: np.ndarray
    l2_sma50_up: np.ndarray
    l2_obv_rising: np.ndarray
    l2_inst_vol_10d: np.ndarray
    l2_fvg_15d: np.ndarray


class MarketDataStore:
    """In-memory columnar + NumPy store backed by local Parquet files for sub-second scans & backtests."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.loaded: bool = False
        self.load_time_ms: float = 0.0
        self.symbols: dict[str, SymbolData] = {}
        self.all_dates: list[str] = []          # Global sorted trading calendar YYYY-MM-DD
        self.date_to_gidx: dict[str, int] = {}  # YYYY-MM-DD -> global day index
        self.cache_meta: dict[str, Any] = {}
        self.sanitized_summary: dict[str, Any] = {"symbols": 0, "events": 0, "splits": 0, "ticks": 0}
        # Dense aligned matrices for ultra-fast vectorized backtesting (N_sym x N_dates)
        self.symbol_list: list[str] = []
        self.sym_to_idx: dict[str, int] = {}
        self.mat_open: np.ndarray | None = None
        self.mat_high: np.ndarray | None = None
        self.mat_low: np.ndarray | None = None
        self.mat_close: np.ndarray | None = None
        self.mat_vol: np.ndarray | None = None
        self.mat_is_week_end: np.ndarray | None = None
        self.mat_default_pass_no_mcap: np.ndarray | None = None
        self.mat_strat2_cross_only: np.ndarray | None = None
        self.mat_strat2_strength: np.ndarray | None = None
        self.mat_breakout_pct: np.ndarray | None = None
        self.mat_prev_52w_high: np.ndarray | None = None
        self.mat_l2_near_52h: np.ndarray | None = None
        self.mat_l2_sma50_up: np.ndarray | None = None
        self.mat_l2_obv_rising: np.ndarray | None = None
        self.mat_l2_inst_vol_10d: np.ndarray | None = None
        self.mat_l2_fvg_15d: np.ndarray | None = None
        self.mcap_vec: np.ndarray | None = None

    def reload(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        with self._lock:
            self.symbols.clear()
            self.all_dates = []
            self.date_to_gidx = {}
            self.sanitized_summary = {"symbols": 0, "events": 0, "splits": 0, "ticks": 0}
            self.symbol_list = []
            self.sym_to_idx = {}
            self.mat_open = None
            self.mat_high = None
            self.mat_low = None
            self.mat_close = None
            self.mat_vol = None
            self.mat_is_week_end = None
            self.mat_default_pass_no_mcap = None
            self.mat_strat2_cross_only = None
            self.mat_strat2_strength = None
            self.mat_breakout_pct = None
            self.mat_prev_52w_high = None
            self.mat_l2_near_52h = None
            self.mat_l2_sma50_up = None
            self.mat_l2_obv_rising = None
            self.mat_l2_inst_vol_10d = None
            self.mat_l2_fvg_15d = None
            self.mcap_vec = None
            self.loaded = False

            if CACHE_META_FILE.exists():
                try:
                    self.cache_meta = json.loads(CACHE_META_FILE.read_text(encoding="utf-8"))
                except Exception:
                    self.cache_meta = {}

            if not OHLCV_FILE.exists():
                return self.get_summary()

            df = pd.read_parquet(OHLCV_FILE)
            if df.empty:
                return self.get_summary()

            meta_map: dict[str, dict[str, Any]] = {}
            if METADATA_FILE.exists():
                df_meta = pd.read_parquet(METADATA_FILE)
                for _, r in df_meta.iterrows():
                    meta_map[str(r["symbol"]).upper()] = {
                        "name": str(r.get("name") or r["symbol"]),
                        "sector": str(r.get("sector") or ""),
                        "market_cap_cr": float(r["market_cap_cr"]) if pd.notna(r.get("market_cap_cr")) else np.nan,
                    }

            uni_info = load_universes_raw().get("symbol_info", {})

            df["symbol"] = df["symbol"].astype(str).str.upper()
            df["date"] = pd.to_datetime(df["date"]).dt.normalize()
            df = df.sort_values(["symbol", "date"], kind="mergesort")

            # Global trading calendar (convert date strings ONCE across ~3,700 dates instead of 5.7M rows)
            all_dates_np = df["date"].to_numpy().astype("datetime64[D]")
            unique_dates = np.unique(all_dates_np)
            self.all_dates = [str(d) for d in unique_dates]
            self.date_to_gidx = {d: i for i, d in enumerate(self.all_dates)}
            n_dates = len(self.all_dates)

            # Precompute global W-FRI and Monthly period codes once
            g_ts_idx = pd.DatetimeIndex(unique_dates)
            g_w_codes, g_w_unique = pd.factorize(g_ts_idx.to_period("W-FRI"), sort=True)
            g_w_strs = [p.end_time.strftime("%Y-%m-%d") for p in g_w_unique]
            g_m_codes, g_m_unique = pd.factorize(g_ts_idx.to_period("M"), sort=True)
            g_m_strs = [p.end_time.strftime("%Y-%m-%d") for p in g_m_unique]

            # Flat NumPy columns & symbol slice boundaries
            sym_col = df["symbol"].to_numpy()
            g_idx_col = np.searchsorted(unique_dates, all_dates_np).astype(np.int32)
            op_col = df["open"].to_numpy(dtype=np.float32)
            hi_col = df["high"].to_numpy(dtype=np.float32)
            lo_col = df["low"].to_numpy(dtype=np.float32)
            cl_col = df["close"].to_numpy(dtype=np.float32)
            vo_col = df["volume"].to_numpy(dtype=np.float64)

            sym_changes = np.flatnonzero(sym_col[1:] != sym_col[:-1]) + 1
            sym_starts = np.concatenate(([0], sym_changes))
            sym_ends = np.concatenate((sym_changes, [len(sym_col)]))
            sym_names = [str(sym_col[st]) for st in sym_starts]
            n_syms = len(sym_names)

            mat_open = np.full((n_syms, n_dates), np.nan, dtype=np.float32)
            mat_high = np.full((n_syms, n_dates), np.nan, dtype=np.float32)
            mat_low = np.full((n_syms, n_dates), np.nan, dtype=np.float32)
            mat_close = np.full((n_syms, n_dates), np.nan, dtype=np.float32)
            mat_vol = np.zeros((n_syms, n_dates), dtype=np.float32)
            mat_week_end = np.zeros((n_syms, n_dates), dtype=bool)
            mat_pass = np.zeros((n_syms, n_dates), dtype=bool)
            mat_s2_cross = np.zeros((n_syms, n_dates), dtype=bool)
            mat_s2_str = np.full((n_syms, n_dates), np.nan, dtype=np.float32)
            mat_bo_pct = np.full((n_syms, n_dates), np.nan, dtype=np.float32)
            mat_52h = np.full((n_syms, n_dates), np.nan, dtype=np.float32)
            mat_l2_52h = np.zeros((n_syms, n_dates), dtype=bool)
            mat_l2_50up = np.zeros((n_syms, n_dates), dtype=bool)
            mat_l2_obv = np.zeros((n_syms, n_dates), dtype=bool)
            mat_l2_iv10 = np.zeros((n_syms, n_dates), dtype=bool)
            mat_l2_fvg = np.zeros((n_syms, n_dates), dtype=bool)
            mcap_vec = np.full(n_syms, np.nan, dtype=np.float64)

            sanitized_syms_count = 0
            sanitized_events_count = 0
            sanitized_splits_count = 0
            sanitized_ticks_count = 0
            all_dates_local = self.all_dates
            for s_idx, (sym, st, en) in enumerate(zip(sym_names, sym_starts, sym_ends)):
                dates_dt = all_dates_np[st:en]
                g_indices = g_idx_col[st:en]
                date_strs = [all_dates_local[g] for g in g_indices]

                op, hi, lo, cl, vo, san_events = sanitize_symbol_ohlcv(
                    date_strs,
                    op_col[st:en],
                    hi_col[st:en],
                    lo_col[st:en],
                    cl_col[st:en],
                    vo_col[st:en],
                )
                if san_events:
                    sanitized_syms_count += 1
                    sanitized_events_count += len(san_events)
                    sanitized_splits_count += sum(1 for e in san_events if e["kind"] == "split_adj")
                    sanitized_ticks_count += sum(1 for e in san_events if e["kind"] in ("tick_repair", "ohlc_fix"))

                (
                    week_codes,
                    w_dates_str,
                    w_open,
                    w_high,
                    w_low,
                    w_close,
                    w_vol,
                    is_week_end,
                    running_w_high,
                ) = aggregate_period_bars_from_codes(g_w_codes[g_indices], g_w_strs, op, hi, lo, cl, vo)

                (
                    month_codes,
                    m_dates_str,
                    m_open,
                    m_high,
                    m_low,
                    m_close,
                    m_vol,
                    is_month_end,
                    running_m_high,
                ) = aggregate_period_bars_from_codes(g_m_codes[g_indices], g_m_strs, op, hi, lo, cl, vo)

                # Default Strategy 1 indicators (52W, 200D, 400D, 200W, 400W)
                d_sma_200 = rolling_mean_1d(cl, 200)
                d_sma_400 = rolling_mean_1d(cl, 400)

                prev_52w_w = rolling_max_prev_1d(w_high, 52)
                prev_52w_high = prev_52w_w[week_codes]

                w_sma_200_live = compute_live_weekly_sma(cl, week_codes, w_close, 200)
                w_sma_400_live = compute_live_weekly_sma(cl, week_codes, w_close, 400)

                # Default Strategy 2 indicators (9-SMA of High across Daily/Weekly/Monthly)
                d_sma_h9, d_cross_9 = compute_daily_crossed_above_sma_high(cl, hi, 9)
                w_sma_h9_live, w_cross_9 = compute_period_crossed_above_sma_high(
                    cl, week_codes, w_close, w_high, running_w_high, 9
                )
                m_sma_h9_live, m_cross_9 = compute_period_crossed_above_sma_high(
                    cl, month_codes, m_close, m_high, running_m_high, 9
                )
                l2 = compute_layer2_masks_1d(op, hi, lo, cl, vo)

                m_info = meta_map.get(sym, {})
                u_info = uni_info.get(sym, {})
                mcap = m_info.get("market_cap_cr", np.nan)
                name = m_info.get("name") or u_info.get("name") or sym
                sector = m_info.get("sector") or u_info.get("sector") or ""

                sd = SymbolData(
                    symbol=sym,
                    name=name,
                    sector=sector,
                    market_cap_cr=float(mcap) if mcap is not None else np.nan,
                    dates_ns=dates_dt.astype("datetime64[D]"),
                    date_strs=date_strs,
                    date_to_pos={d: i for i, d in enumerate(date_strs)},
                    open=op,
                    high=hi,
                    low=lo,
                    close=cl,
                    volume=vo,
                    week_ids=week_codes.astype(np.int32),
                    is_week_end=is_week_end,
                    running_w_high=running_w_high,
                    w_dates_str=w_dates_str,
                    w_open=w_open,
                    w_high=w_high,
                    w_low=w_low,
                    w_close=w_close,
                    w_volume=w_vol,
                    month_ids=month_codes.astype(np.int32),
                    is_month_end=is_month_end,
                    running_m_high=running_m_high,
                    m_dates_str=m_dates_str,
                    m_open=m_open,
                    m_high=m_high,
                    m_low=m_low,
                    m_close=m_close,
                    m_volume=m_vol,
                    d_sma_200=d_sma_200,
                    d_sma_400=d_sma_400,
                    prev_52w_high=prev_52w_high,
                    w_sma_200_live=w_sma_200_live,
                    w_sma_400_live=w_sma_400_live,
                    d_sma_high_9=d_sma_h9,
                    w_sma_high_9_live=w_sma_h9_live,
                    m_sma_high_9_live=m_sma_h9_live,
                    sanitized_events=san_events,
                    l2_near_52h=l2["near_52h"],
                    l2_sma50_up=l2["sma50_up"],
                    l2_obv_rising=l2["obv_rising"],
                    l2_inst_vol_10d=l2["inst_vol_10d"],
                    l2_fvg_15d=l2["fvg_15d"],
                )
                self.symbols[sym] = sd

                # Populate dense matrices
                mat_open[s_idx, g_indices] = op
                mat_high[s_idx, g_indices] = hi
                mat_low[s_idx, g_indices] = lo
                mat_close[s_idx, g_indices] = cl
                mat_vol[s_idx, g_indices] = vo.astype(np.float32)
                mat_week_end[s_idx, g_indices] = is_week_end
                mat_52h[s_idx, g_indices] = prev_52w_high

                pass_vec = (
                    (cl > prev_52w_high)
                    & (cl > d_sma_200)
                    & (cl > d_sma_400)
                    & (cl > w_sma_200_live)
                    & (cl > w_sma_400_live)
                )
                mat_pass[s_idx, g_indices] = pass_vec
                mat_s2_cross[s_idx, g_indices] = d_cross_9 & w_cross_9 & m_cross_9
                with np.errstate(divide="ignore", invalid="ignore"):
                    bo_pct = np.where(prev_52w_high > 0, (cl - prev_52w_high) / prev_52w_high * 100.0, np.nan)
                    s2_str = np.where(d_sma_h9 > 0, (cl - d_sma_h9) / d_sma_h9 * 100.0, np.nan)
                mat_bo_pct[s_idx, g_indices] = bo_pct.astype(np.float32)
                mat_s2_str[s_idx, g_indices] = s2_str.astype(np.float32)
                mat_l2_52h[s_idx, g_indices] = l2["near_52h"]
                mat_l2_50up[s_idx, g_indices] = l2["sma50_up"]
                mat_l2_obv[s_idx, g_indices] = l2["obv_rising"]
                mat_l2_iv10[s_idx, g_indices] = l2["inst_vol_10d"]
                mat_l2_fvg[s_idx, g_indices] = l2["fvg_15d"]
                mcap_vec[s_idx] = sd.market_cap_cr

            self.symbol_list = sym_names
            self.sym_to_idx = {s: i for i, s in enumerate(sym_names)}
            self.mat_open = mat_open
            self.mat_high = mat_high
            self.mat_low = mat_low
            self.mat_close = mat_close
            self.mat_vol = mat_vol
            self.mat_is_week_end = mat_week_end
            self.mat_default_pass_no_mcap = mat_pass
            self.mat_strat2_cross_only = mat_s2_cross
            self.mat_strat2_strength = mat_s2_str
            self.mat_breakout_pct = mat_bo_pct
            self.mat_prev_52w_high = mat_52h
            self.mat_l2_near_52h = mat_l2_52h
            self.mat_l2_sma50_up = mat_l2_50up
            self.mat_l2_obv_rising = mat_l2_obv
            self.mat_l2_inst_vol_10d = mat_l2_iv10
            self.mat_l2_fvg_15d = mat_l2_fvg
            self.mcap_vec = mcap_vec
            self.sanitized_summary = {
                "symbols": sanitized_syms_count,
                "events": sanitized_events_count,
                "splits": sanitized_splits_count,
                "ticks": sanitized_ticks_count,
            }
            self.loaded = True
            self.load_time_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            logger.info(
                "Loaded %d symbols x %d dates in %.1f ms (auto-sanitized %d events across %d stocks)",
                n_syms, n_dates, self.load_time_ms, sanitized_events_count, sanitized_syms_count,
            )
            return self.get_summary()

    def apply_incremental_delta(
        self,
        delta_df: pd.DataFrame,
        cache_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Ultra-fast in-memory update for incremental 1..N-day delta bars without re-reading
        130MB+ ohlcv.parquet or recomputing untouched symbols. Falls back to reload() if
        store is unloaded or contains brand-new symbols.
        """
        if delta_df is None or delta_df.empty:
            with self._lock:
                if cache_meta is not None:
                    self.cache_meta = dict(cache_meta)
            return self.get_summary()

        t0 = time.perf_counter()
        with self._lock:
            if not self.loaded or self.mat_close is None:
                return self.reload()

            inc = delta_df.copy()
            inc["symbol"] = inc["symbol"].astype(str).str.upper()
            inc["date"] = pd.to_datetime(inc["date"]).dt.normalize()
            inc_syms = set(inc["symbol"].unique())
            if not inc_syms.issubset(self.sym_to_idx.keys()):
                return self.reload()

            inc_dates_np = inc["date"].to_numpy().astype("datetime64[D]")
            inc["date_str"] = [str(d) for d in inc_dates_np]
            new_dates = sorted(set(inc["date_str"].unique()) - set(self.all_dates))

            if new_dates:
                old_n = len(self.all_dates)
                self.all_dates = sorted(set(self.all_dates) | set(new_dates))
                self.date_to_gidx = {d: i for i, d in enumerate(self.all_dates)}
                pad_n = len(self.all_dates) - old_n
                n_syms = len(self.symbol_list)

                def _pad_f32(m: np.ndarray | None, fill: float = np.nan) -> np.ndarray | None:
                    if m is None:
                        return None
                    pad = np.full((n_syms, pad_n), fill, dtype=np.float32)
                    return np.hstack([m, pad])

                def _pad_bool(m: np.ndarray | None) -> np.ndarray | None:
                    if m is None:
                        return None
                    pad = np.zeros((n_syms, pad_n), dtype=bool)
                    return np.hstack([m, pad])

                self.mat_open = _pad_f32(self.mat_open, np.nan)
                self.mat_high = _pad_f32(self.mat_high, np.nan)
                self.mat_low = _pad_f32(self.mat_low, np.nan)
                self.mat_close = _pad_f32(self.mat_close, np.nan)
                self.mat_vol = _pad_f32(self.mat_vol, 0.0)
                self.mat_is_week_end = _pad_bool(self.mat_is_week_end)
                self.mat_default_pass_no_mcap = _pad_bool(self.mat_default_pass_no_mcap)
                self.mat_strat2_cross_only = _pad_bool(self.mat_strat2_cross_only)
                self.mat_strat2_strength = _pad_f32(self.mat_strat2_strength, np.nan)
                self.mat_breakout_pct = _pad_f32(self.mat_breakout_pct, np.nan)
                self.mat_prev_52w_high = _pad_f32(self.mat_prev_52w_high, np.nan)
                self.mat_l2_near_52h = _pad_bool(self.mat_l2_near_52h)
                self.mat_l2_sma50_up = _pad_bool(self.mat_l2_sma50_up)
                self.mat_l2_obv_rising = _pad_bool(self.mat_l2_obv_rising)
                self.mat_l2_inst_vol_10d = _pad_bool(self.mat_l2_inst_vol_10d)
                self.mat_l2_fvg_15d = _pad_bool(self.mat_l2_fvg_15d)

            g_ts_idx = pd.DatetimeIndex(np.array(self.all_dates, dtype="datetime64[D]"))
            g_w_codes, g_w_unique = pd.factorize(g_ts_idx.to_period("W-FRI"), sort=True)
            g_w_strs = [p.end_time.strftime("%Y-%m-%d") for p in g_w_unique]
            g_m_codes, g_m_unique = pd.factorize(g_ts_idx.to_period("M"), sort=True)
            g_m_strs = [p.end_time.strftime("%Y-%m-%d") for p in g_m_unique]

            for sym, grp in inc.groupby("symbol", sort=False):
                sym_u = str(sym).upper()
                sd = self.symbols.get(sym_u)
                s_idx = self.sym_to_idx.get(sym_u)
                if sd is None or s_idx is None:
                    continue

                # Merge existing in-memory OHLCV with delta rows, keeping delta on date overlaps
                by_date: dict[str, tuple[float, float, float, float, float]] = {
                    d_s: (
                        float(sd.open[i]),
                        float(sd.high[i]),
                        float(sd.low[i]),
                        float(sd.close[i]),
                        float(sd.volume[i]),
                    )
                    for i, d_s in enumerate(sd.date_strs)
                }
                for _, r in grp.iterrows():
                    by_date[str(r["date_str"])] = (
                        float(r["open"]),
                        float(r["high"]),
                        float(r["low"]),
                        float(r["close"]),
                        float(r["volume"]),
                    )

                merged_dates = sorted(by_date.keys())
                m_len = len(merged_dates)
                op_arr = np.empty(m_len, dtype=np.float32)
                hi_arr = np.empty(m_len, dtype=np.float32)
                lo_arr = np.empty(m_len, dtype=np.float32)
                cl_arr = np.empty(m_len, dtype=np.float32)
                vo_arr = np.empty(m_len, dtype=np.float64)
                for i, d_s in enumerate(merged_dates):
                    o_v, h_v, l_v, c_v, v_v = by_date[d_s]
                    op_arr[i] = o_v
                    hi_arr[i] = h_v
                    lo_arr[i] = l_v
                    cl_arr[i] = c_v
                    vo_arr[i] = v_v

                op, hi, lo, cl, vo, san_events = sanitize_symbol_ohlcv(
                    merged_dates, op_arr, hi_arr, lo_arr, cl_arr, vo_arr
                )
                g_indices = np.array([self.date_to_gidx[d_s] for d_s in merged_dates], dtype=np.int32)
                dates_dt = np.array(merged_dates, dtype="datetime64[D]")

                (
                    week_codes,
                    w_dates_str,
                    w_open,
                    w_high,
                    w_low,
                    w_close,
                    w_vol,
                    is_week_end,
                    running_w_high,
                ) = aggregate_period_bars_from_codes(g_w_codes[g_indices], g_w_strs, op, hi, lo, cl, vo)
                (
                    month_codes,
                    m_dates_str,
                    m_open,
                    m_high,
                    m_low,
                    m_close,
                    m_vol,
                    is_month_end,
                    running_m_high,
                ) = aggregate_period_bars_from_codes(g_m_codes[g_indices], g_m_strs, op, hi, lo, cl, vo)

                d_sma_200 = rolling_mean_1d(cl, 200)
                d_sma_400 = rolling_mean_1d(cl, 400)
                prev_52w_high = rolling_max_prev_1d(w_high, 52)[week_codes]
                w_sma_200_live = compute_live_weekly_sma(cl, week_codes, w_close, 200)
                w_sma_400_live = compute_live_weekly_sma(cl, week_codes, w_close, 400)

                d_sma_h9, d_cross_9 = compute_daily_crossed_above_sma_high(cl, hi, 9)
                w_sma_h9_live, w_cross_9 = compute_period_crossed_above_sma_high(
                    cl, week_codes, w_close, w_high, running_w_high, 9
                )
                m_sma_h9_live, m_cross_9 = compute_period_crossed_above_sma_high(
                    cl, month_codes, m_close, m_high, running_m_high, 9
                )
                l2 = compute_layer2_masks_1d(op, hi, lo, cl, vo)

                self.symbols[sym_u] = SymbolData(
                    symbol=sym_u,
                    name=sd.name,
                    sector=sd.sector,
                    market_cap_cr=sd.market_cap_cr,
                    dates_ns=dates_dt,
                    date_strs=merged_dates,
                    date_to_pos={d_s: i for i, d_s in enumerate(merged_dates)},
                    open=op,
                    high=hi,
                    low=lo,
                    close=cl,
                    volume=vo,
                    week_ids=week_codes.astype(np.int32),
                    is_week_end=is_week_end,
                    running_w_high=running_w_high,
                    w_dates_str=w_dates_str,
                    w_open=w_open,
                    w_high=w_high,
                    w_low=w_low,
                    w_close=w_close,
                    w_volume=w_vol,
                    month_ids=month_codes.astype(np.int32),
                    is_month_end=is_month_end,
                    running_m_high=running_m_high,
                    m_dates_str=m_dates_str,
                    m_open=m_open,
                    m_high=m_high,
                    m_low=m_low,
                    m_close=m_close,
                    m_volume=m_vol,
                    d_sma_200=d_sma_200,
                    d_sma_400=d_sma_400,
                    prev_52w_high=prev_52w_high,
                    w_sma_200_live=w_sma_200_live,
                    w_sma_400_live=w_sma_400_live,
                    d_sma_high_9=d_sma_h9,
                    w_sma_high_9_live=w_sma_h9_live,
                    m_sma_high_9_live=m_sma_h9_live,
                    sanitized_events=san_events,
                    l2_near_52h=l2["near_52h"],
                    l2_sma50_up=l2["sma50_up"],
                    l2_obv_rising=l2["obv_rising"],
                    l2_inst_vol_10d=l2["inst_vol_10d"],
                    l2_fvg_15d=l2["fvg_15d"],
                )

                self.mat_open[s_idx, g_indices] = op
                self.mat_high[s_idx, g_indices] = hi
                self.mat_low[s_idx, g_indices] = lo
                self.mat_close[s_idx, g_indices] = cl
                self.mat_vol[s_idx, g_indices] = vo.astype(np.float32)
                self.mat_is_week_end[s_idx, g_indices] = is_week_end
                self.mat_prev_52w_high[s_idx, g_indices] = prev_52w_high
                self.mat_default_pass_no_mcap[s_idx, g_indices] = (
                    (cl > prev_52w_high)
                    & (cl > d_sma_200)
                    & (cl > d_sma_400)
                    & (cl > w_sma_200_live)
                    & (cl > w_sma_400_live)
                )
                self.mat_strat2_cross_only[s_idx, g_indices] = d_cross_9 & w_cross_9 & m_cross_9
                with np.errstate(divide="ignore", invalid="ignore"):
                    bo_pct = np.where(prev_52w_high > 0, (cl - prev_52w_high) / prev_52w_high * 100.0, np.nan)
                    s2_str = np.where(d_sma_h9 > 0, (cl - d_sma_h9) / d_sma_h9 * 100.0, np.nan)
                self.mat_breakout_pct[s_idx, g_indices] = bo_pct.astype(np.float32)
                self.mat_strat2_strength[s_idx, g_indices] = s2_str.astype(np.float32)
                self.mat_l2_near_52h[s_idx, g_indices] = l2["near_52h"]
                self.mat_l2_sma50_up[s_idx, g_indices] = l2["sma50_up"]
                self.mat_l2_obv_rising[s_idx, g_indices] = l2["obv_rising"]
                self.mat_l2_inst_vol_10d[s_idx, g_indices] = l2["inst_vol_10d"]
                self.mat_l2_fvg_15d[s_idx, g_indices] = l2["fvg_15d"]

            if cache_meta is not None:
                self.cache_meta = dict(cache_meta)
            self.load_time_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            return self.get_summary()

    def get_summary(self) -> dict[str, Any]:
        with self._lock:
            mcap_count = 0
            if self.mcap_vec is not None:
                mcap_count = int(np.sum(~np.isnan(self.mcap_vec)))
            return {
                "loaded": self.loaded,
                "symbols_count": len(self.symbol_list),
                "dates_count": len(self.all_dates),
                "min_date": self.all_dates[0] if self.all_dates else None,
                "max_date": self.all_dates[-1] if self.all_dates else None,
                "mcap_available_count": mcap_count,
                "load_time_ms": self.load_time_ms,
                "sanitized": self.sanitized_summary,
                "cache_meta": self.cache_meta,
            }


def aggregate_period_bars_from_codes(
    global_period_codes: np.ndarray,
    global_period_strs: list[str],
    op: np.ndarray,
    hi: np.ndarray,
    lo: np.ndarray,
    cl: np.ndarray,
    vo: np.ndarray,
) -> tuple[
    np.ndarray,
    list[str],
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
]:
    """Aggregate daily OHLCV into contiguous non-empty Weekly or Monthly buckets from global period codes."""
    boundaries = np.flatnonzero(np.diff(global_period_codes) != 0) + 1
    starts = np.concatenate(([0], boundaries))
    ends = np.concatenate((boundaries, [len(cl)]))
    n_p = len(starts)

    codes = np.repeat(np.arange(n_p, dtype=np.int32), ends - starts)
    p_open = np.empty(n_p, dtype=np.float32)
    p_high = np.empty(n_p, dtype=np.float32)
    p_low = np.empty(n_p, dtype=np.float32)
    p_close = np.empty(n_p, dtype=np.float32)
    p_vol = np.empty(n_p, dtype=np.float64)
    is_period_end = np.zeros(len(cl), dtype=bool)
    running_p_high = np.empty(len(cl), dtype=np.float32)

    for p_i, (st, en) in enumerate(zip(starts, ends)):
        p_open[p_i] = op[st]
        p_high[p_i] = np.max(hi[st:en])
        p_low[p_i] = np.min(lo[st:en])
        p_close[p_i] = cl[en - 1]
        p_vol[p_i] = np.sum(vo[st:en])
        is_period_end[en - 1] = True
        running_p_high[st:en] = np.maximum.accumulate(hi[st:en])

    p_dates_str = [global_period_strs[global_period_codes[st]] for st in starts]
    return codes, p_dates_str, p_open, p_high, p_low, p_close, p_vol, is_period_end, running_p_high


def compute_live_period_sma(
    forming_daily_val: np.ndarray,
    period_codes: np.ndarray,
    completed_period_vals: np.ndarray,
    period: int,
) -> np.ndarray:
    """
    Computes exact live period SMA(period) mapped to every daily bar:
    uses sum of prior (period - 1) completed periods + forming_daily_val[d], divided by period.
    """
    n_days = len(forming_daily_val)
    out = np.full(n_days, np.nan, dtype=np.float32)
    n_p = len(completed_period_vals)
    if period <= 0 or n_p < period:
        return out
    if period == 1:
        return forming_daily_val.astype(np.float32)

    p_cs = np.concatenate(([0.0], np.cumsum(completed_period_vals.astype(np.float64))))
    prior_sum = np.full(n_p, np.nan, dtype=np.float64)
    k = period - 1
    prior_sum[k:] = p_cs[k:n_p] - p_cs[: n_p - k]

    mapped_prior = prior_sum[period_codes]
    with np.errstate(invalid="ignore"):
        out = ((mapped_prior + forming_daily_val.astype(np.float64)) / period).astype(np.float32)
    return out


def compute_live_weekly_sma(
    daily_close: np.ndarray,
    week_codes: np.ndarray,
    w_close: np.ndarray,
    period: int,
) -> np.ndarray:
    """Live Weekly SMA(Weekly Close, period) mapped to every daily bar."""
    return compute_live_period_sma(daily_close, week_codes, w_close, period)


def compute_daily_crossed_above_sma_high(
    daily_close: np.ndarray,
    daily_high: np.ndarray,
    period: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Returns (Daily SMA(Daily High, period), boolean Crossed-Above mask)."""
    d_sma_h = rolling_mean_1d(daily_high, period)
    crossed = np.zeros(len(daily_close), dtype=bool)
    if len(daily_close) > 1:
        with np.errstate(invalid="ignore"):
            crossed[1:] = (daily_close[1:] > d_sma_h[1:]) & (daily_close[:-1] <= d_sma_h[:-1])
    return d_sma_h, crossed


def compute_period_crossed_above_sma_high(
    daily_close: np.ndarray,
    period_codes: np.ndarray,
    p_close: np.ndarray,
    p_high: np.ndarray,
    running_p_high: np.ndarray,
    period: int,
) -> tuple[np.ndarray, np.ndarray]:
    """
    Returns (live Period SMA(Period High, period), boolean Crossed-Above mask).
    Crossed above on day d inside period p means:
      daily_close[d] > live_p_sma_high[d] AND p_close[p - 1] <= p_sma_high_completed[p - 1].
    """
    live_sma_h = compute_live_period_sma(running_p_high, period_codes, p_high, period)
    p_sma_h = rolling_mean_1d(p_high, period)

    n_p = len(p_close)
    prev_p_close = np.full(n_p, np.nan, dtype=np.float32)
    prev_p_sma = np.full(n_p, np.nan, dtype=np.float32)
    if n_p > 1:
        prev_p_close[1:] = p_close[:-1]
        prev_p_sma[1:] = p_sma_h[:-1]

    mapped_prev_c = prev_p_close[period_codes]
    mapped_prev_s = prev_p_sma[period_codes]
    with np.errstate(invalid="ignore"):
        crossed = (daily_close > live_sma_h) & (mapped_prev_c <= mapped_prev_s)
    return live_sma_h, crossed


store = MarketDataStore()
