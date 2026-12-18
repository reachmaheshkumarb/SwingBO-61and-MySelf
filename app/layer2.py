from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from app.store import MarketDataStore, SymbolData

LAYER2_MODES: dict[str, str] = {
    "none": "Off (Layer 1 Signals Only)",
    "near_52h_15": "Near 52W High (Within -15%)",
    "inst_obv": "Inst. Leadership + OBV Accumulation",
    "inst_trend_obv": "Inst. Trend + OBV (52W High + Rising 50SMA + OBV)",
    "inst_vol_10d": "Inst. High Hit Rate (52W High + 50SMA + 10D Vol Surge)",
    "inst_fvg_15d": "Inst. Imbalance (52W High + Bullish FVG 15d)",
}


def _rolling_mean_1d(arr: np.ndarray, window: int) -> np.ndarray:
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if window <= 0 or n < window:
        return out
    cs = np.cumsum(arr.astype(np.float64))
    out[window - 1] = cs[window - 1] / window
    if n > window:
        out[window:] = (cs[window:] - cs[:-window]) / window
    return out


def compute_layer2_masks_1d(
    op_in: np.ndarray,
    hi_in: np.ndarray,
    lo_in: np.ndarray,
    cl_in: np.ndarray,
    vo_in: np.ndarray,
) -> dict[str, np.ndarray]:
    """
    Precompute fast vectorized Layer-2 Institutional confirmation boolean masks per symbol:
      - near_52h:   Close >= 0.85 * 252-day High (min_periods=60)
      - sma50_up:   Close > SMA50, SMA50 > SMA50[10d ago], and (Close > SMA200 or <200 bars)
      - obv_rising: OBV > 20-day SMA(OBV)
      - inst_vol_10d: At least 1 green high-volume bar (Close > Open & Vol >= 1.5x 20D Avg Vol) in last 10 sessions
      - fvg_15d:    Unbroken high-volume Bullish Fair Value Gap (Low[k] > High[k-2], Vol >= 1.2x Avg) within last 15 sessions
    """
    n = len(cl_in)
    empty = lambda: np.zeros(n, dtype=bool)
    if n < 30:
        return {
            "near_52h": empty(),
            "sma50_up": empty(),
            "obv_rising": empty(),
            "inst_vol_10d": empty(),
            "fvg_15d": empty(),
        }

    op = op_in.astype(np.float64, copy=False)
    hi = hi_in.astype(np.float64, copy=False)
    lo = lo_in.astype(np.float64, copy=False)
    cl = cl_in.astype(np.float64, copy=False)
    vo = vo_in.astype(np.float64, copy=False)

    # 1. Near 52W High (-15%): 252-bar rolling max of High (min_periods=60)
    near_52h = np.zeros(n, dtype=bool)
    if n >= 60:
        hi_252 = np.full(n, np.nan, dtype=np.float64)
        exp_end = min(n, 251)
        exp_max = np.maximum.accumulate(hi[:exp_end])
        hi_252[59:exp_end] = exp_max[59:exp_end]
        if n >= 252:
            win = np.lib.stride_tricks.sliding_window_view(hi, 252)
            hi_252[251:] = np.max(win, axis=1)
        with np.errstate(invalid="ignore"):
            near_52h = cl >= (0.85 * hi_252)

    # 2. Rising SMA50 + Primary Uptrend (> SMA200)
    sma50 = _rolling_mean_1d(cl, 50)
    sma200 = _rolling_mean_1d(cl, 200)
    sma50_up = np.zeros(n, dtype=bool)
    if n > 59:
        with np.errstate(invalid="ignore"):
            sma50_up[10:] = (
                (cl[10:] > sma50[10:])
                & (sma50[10:] > sma50[:-10])
                & ((cl[10:] > sma200[10:]) | np.isnan(sma200[10:]))
            )

    # 3. OBV Rising (On-Balance Volume > 20D SMA of OBV)
    signed_v = np.zeros(n, dtype=np.float64)
    signed_v[1:] = np.where(cl[1:] > cl[:-1], vo[1:], np.where(cl[1:] < cl[:-1], -vo[1:], 0.0))
    obv = np.cumsum(signed_v)
    obv_sma20 = _rolling_mean_1d(obv, 20)
    with np.errstate(invalid="ignore"):
        obv_rising = obv > obv_sma20

    # Prior 20-day average volume for volume surges and FVGs
    cs_v = np.concatenate(([0.0], np.cumsum(vo)))
    avg_v20 = np.full(n, np.nan, dtype=np.float64)
    avg_v20[20:] = (cs_v[20:-1] - cs_v[:-21]) / 20.0

    # 4. 10-Day Institutional Volume Surge (Green bar with Vol >= 1.5x prior 20D avg in [i-9 .. i])
    with np.errstate(invalid="ignore"):
        green_surge = ((cl > op) & (avg_v20 > 0) & (vo >= 1.5 * avg_v20)).astype(np.int32)
    cs_gs = np.concatenate(([0], np.cumsum(green_surge)))
    iv10_cnt = np.empty(n, dtype=np.int32)
    iv10_cnt[:10] = cs_gs[1:11]
    if n > 10:
        iv10_cnt[10:] = cs_gs[11:] - cs_gs[1:-10]
    inst_vol_10d = iv10_cnt > 0

    # 5. Bullish Fair Value Gap (FVG) within 15 sessions, unbroken (close >= fvg_low * 0.98)
    fvg_15d = np.zeros(n, dtype=bool)
    with np.errstate(invalid="ignore"):
        fvg_candidates = np.flatnonzero((lo[2:] > hi[:-2]) & (avg_v20[2:] > 0) & (vo[2:] >= 1.2 * avg_v20[2:])) + 2
    for k in fvg_candidates:
        fvg_lo = float(hi[k - 2]) * 0.98
        end_j = min(n, k + 16)
        for j in range(k, end_j):
            if cl[j] < fvg_lo:
                break
            fvg_15d[j] = True

    return {
        "near_52h": near_52h,
        "sma50_up": sma50_up,
        "obv_rising": obv_rising,
        "inst_vol_10d": inst_vol_10d,
        "fvg_15d": fvg_15d,
    }


def get_layer2_symbol_mask(sd: SymbolData, mode: str) -> np.ndarray | None:
    """Return 1D boolean Layer-2 pass mask matching SymbolData length, or None when Off."""
    if not mode or mode == "none":
        return None
    if mode == "near_52h_15":
        return sd.l2_near_52h
    if mode == "inst_obv":
        return sd.l2_near_52h & sd.l2_obv_rising
    if mode == "inst_trend_obv":
        return sd.l2_near_52h & sd.l2_sma50_up & sd.l2_obv_rising
    if mode == "inst_vol_10d":
        return sd.l2_near_52h & sd.l2_sma50_up & sd.l2_inst_vol_10d
    if mode == "inst_fvg_15d":
        return sd.l2_near_52h & sd.l2_fvg_15d
    return None


def evaluate_layer2_matrix(
    ds: MarketDataStore,
    mode: str,
    row_indices: np.ndarray | None = None,
) -> np.ndarray | None:
    """Return aligned (len(row_indices) x n_dates) boolean Layer-2 matrix for vectorized backtesting."""
    if not mode or mode == "none":
        return None

    def _slice(mat: np.ndarray | None) -> np.ndarray:
        if mat is None:
            n_r = len(row_indices) if row_indices is not None else len(ds.symbol_list)
            return np.ones((n_r, len(ds.all_dates)), dtype=bool)
        return mat[row_indices] if row_indices is not None else mat

    if mode == "near_52h_15":
        return _slice(ds.mat_l2_near_52h)
    if mode == "inst_obv":
        return _slice(ds.mat_l2_near_52h) & _slice(ds.mat_l2_obv_rising)
    if mode == "inst_trend_obv":
        return _slice(ds.mat_l2_near_52h) & _slice(ds.mat_l2_sma50_up) & _slice(ds.mat_l2_obv_rising)
    if mode == "inst_vol_10d":
        return _slice(ds.mat_l2_near_52h) & _slice(ds.mat_l2_sma50_up) & _slice(ds.mat_l2_inst_vol_10d)
    if mode == "inst_fvg_15d":
        return _slice(ds.mat_l2_near_52h) & _slice(ds.mat_l2_fvg_15d)
    return None


def compute_layer2_chart_details(
    sd: SymbolData,
    start_i: int,
    end_i: int,
    breakout_date: str | None = None,
) -> dict[str, object]:
    """
    Compute full Layer-2 Institutional chart arrays (sliced to [start_i:end_i])
    and signal-day Institutional Scorecard snapshot for chart inspection.
    """
    import bisect

    n = len(sd.close)
    if n == 0:
        return {"snapshot": None}

    op = sd.open.astype(np.float64, copy=False)
    hi = sd.high.astype(np.float64, copy=False)
    lo = sd.low.astype(np.float64, copy=False)
    cl = sd.close.astype(np.float64, copy=False)
    vo = sd.volume.astype(np.float64, copy=False)

    sma50 = _rolling_mean_1d(cl, 50)
    sma200 = sd.d_sma_200.astype(np.float64, copy=False)

    hi_252 = np.full(n, np.nan, dtype=np.float64)
    if n >= 60:
        exp_end = min(n, 251)
        exp_max = np.maximum.accumulate(hi[:exp_end])
        hi_252[59:exp_end] = exp_max[59:exp_end]
        if n >= 252:
            win = np.lib.stride_tricks.sliding_window_view(hi, 252)
            hi_252[251:] = np.max(win, axis=1)
    high_252_85pct = 0.85 * hi_252

    cs_v = np.concatenate(([0.0], np.cumsum(vo)))
    avg_v20 = np.full(n, np.nan, dtype=np.float64)
    if n > 20:
        avg_v20[20:] = (cs_v[20:-1] - cs_v[:-21]) / 20.0

    with np.errstate(invalid="ignore"):
        inst_vol_surge = (cl > op) & (avg_v20 > 0) & (vo >= 1.5 * avg_v20)

    # Recent Bullish FVG zones overlapping [start_i .. end_i]
    fvg_zones: list[dict[str, object]] = []
    if n >= 3:
        with np.errstate(invalid="ignore"):
            cands = np.flatnonzero((lo[2:] > hi[:-2]) & (avg_v20[2:] > 0) & (vo[2:] >= 1.2 * avg_v20[2:])) + 2
        for k in cands:
            if k >= end_i:
                break
            top = float(lo[k])
            bottom = float(hi[k - 2])
            end_j = min(n - 1, k + 15)
            for j in range(k, min(n, k + 16)):
                if cl[j] < bottom * 0.98:
                    end_j = max(k, j - 1)
                    break
                end_j = j
            if end_j < start_i:
                continue
            rvol_k = round(float(vo[k] / avg_v20[k]), 2) if avg_v20[k] > 0 else 1.0
            fvg_zones.append({
                "start_date": sd.date_strs[max(start_i, int(k))],
                "end_date": sd.date_strs[min(end_i - 1, int(end_j))],
                "bottom": round(bottom, 2),
                "top": round(top, 2),
                "rvol": rvol_k,
            })

    # Snapshot at breakout_date (or latest bar)
    p = n - 1
    if breakout_date:
        idx = bisect.bisect_left(sd.date_strs, breakout_date)
        p = min(max(idx, 0), n - 1)

    rvol_p = round(float(vo[p] / avg_v20[p]), 2) if (p >= 20 and avg_v20[p] > 0) else None
    w0 = max(0, p - 9)
    max_g_10d = None
    if p >= 20:
        rats = [
            float(vo[j] / avg_v20[j])
            for j in range(w0, p + 1)
            if cl[j] > op[j] and not np.isnan(avg_v20[j]) and avg_v20[j] > 0
        ]
        max_g_10d = round(max(rats), 2) if rats else 0.0

    dist_52h = (
        round(float((cl[p] / hi_252[p] - 1.0) * 100.0), 2)
        if not np.isnan(hi_252[p]) and hi_252[p] > 0
        else None
    )
    near_52h = bool(sd.l2_near_52h[p])
    sma50_up = bool(sd.l2_sma50_up[p])
    above_200 = bool(np.isnan(sma200[p]) or cl[p] > sma200[p])
    obv_rising = bool(sd.l2_obv_rising[p])
    iv10 = bool(sd.l2_inst_vol_10d[p])
    fvg_ok = bool(sd.l2_fvg_15d[p])
    score = int(near_52h) + int(sma50_up) + int(obv_rising) + int(iv10) + int(fvg_ok)

    def _slice_clean(arr: np.ndarray) -> list[float | None]:
        return [None if np.isnan(x) else round(float(x), 2) for x in arr[start_i:end_i]]

    return {
        "sma_50": _slice_clean(sma50),
        "sma_200": _slice_clean(sma200),
        "high_252_85pct": _slice_clean(high_252_85pct),
        "vol_sma_20": [None if np.isnan(x) else int(round(float(x))) for x in avg_v20[start_i:end_i]],
        "inst_vol_flags": [bool(x) for x in inst_vol_surge[start_i:end_i]],
        "fvg_zones": fvg_zones[-8:],  # keep recent clean bands inside view
        "snapshot": {
            "date": sd.date_strs[p],
            "dist_52h_pct": dist_52h,
            "near_52h": near_52h,
            "sma50": None if np.isnan(sma50[p]) else round(float(sma50[p]), 2),
            "sma50_up": sma50_up,
            "above_200": above_200,
            "obv_rising": obv_rising,
            "rvol": rvol_p,
            "max_green_rvol_10d": max_g_10d,
            "inst_vol_10d": iv10,
            "fvg_15d": fvg_ok,
            "score": score,
        },
    }

