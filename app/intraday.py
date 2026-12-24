from __future__ import annotations

import logging
import math
import os
import threading
from datetime import datetime, timedelta
from typing import Any, Callable

import pandas as pd
import yfinance as yf

logger = logging.getLogger(__name__)

# Yahoo Finance intraday retention limits
MAX_1M_AGE_DAYS = 7
MAX_5M_AGE_DAYS = 59

# Process-wide cache: (symbol, date_str, interval) -> normalized DataFrame with IST index
_INTRADAY_CACHE: dict[tuple[str, str, str], pd.DataFrame] = {}
_CACHE_LOCK = threading.Lock()


def clear_intraday_cache() -> None:
    with _CACHE_LOCK:
        _INTRADAY_CACHE.clear()


def _normalize_intraday_df(df: pd.DataFrame | None) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    out = df.copy()
    if isinstance(out.columns, pd.MultiIndex):
        out.columns = [str(c[0]).strip().capitalize() for c in out.columns]
    else:
        out.columns = [str(c).strip().capitalize() for c in out.columns]

    needed = {"Open", "High", "Low", "Close"}
    if not needed.issubset(set(out.columns)):
        return pd.DataFrame()

    idx = pd.to_datetime(out.index)
    if idx.tz is None:
        idx = idx.tz_localize("Asia/Kolkata")
    else:
        idx = idx.tz_convert("Asia/Kolkata")
    out.index = idx
    out = out.sort_index()
    out = out.dropna(subset=["Open", "High", "Low", "Close"])
    return out


def _default_yf_fetch(symbol: str, date_str: str, interval: str) -> pd.DataFrame:
    # Avoid live Yahoo calls inside automated pytest runs unless caller injects a fetcher
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return pd.DataFrame()
    try:
        dt = datetime.strptime(date_str[:10], "%Y-%m-%d")
        end_str = (dt + timedelta(days=1)).strftime("%Y-%m-%d")
        ticker = f"{symbol.strip().upper()}.NS"
        raw = yf.download(
            tickers=ticker,
            start=date_str[:10],
            end=end_str,
            interval=interval,
            auto_adjust=True,
            progress=False,
            threads=False,
        )
        return _normalize_intraday_df(raw)
    except Exception as exc:
        logger.debug("Intraday %s fetch failed for %s on %s: %s", interval, symbol, date_str, exc)
        return pd.DataFrame()


def fetch_intraday_bars(
    symbol: str,
    date_str: str,
    fetcher: Callable[[str, str, str], pd.DataFrame] | None = None,
    reference_date: datetime | None = None,
) -> tuple[pd.DataFrame, str | None]:
    """
    Fetch (or return cached) IST intraday OHLCV bars for `symbol` on `date_str`.
    Tries '1m' first when within 7 days, then '5m' when within 59 days.
    Returns (DataFrame, interval_used_or_None).
    """
    sym = symbol.strip().upper()
    d_str = date_str[:10]
    try:
        target_dt = datetime.strptime(d_str, "%Y-%m-%d").date()
    except Exception:
        return pd.DataFrame(), None

    today_d = (reference_date or datetime.now()).date()
    age_days = (today_d - target_dt).days

    if fetcher is not None:
        # Test/custom fetcher path: try 1m if recent or fallback to 5m
        intervals = ["1m", "5m"] if age_days <= MAX_1M_AGE_DAYS else ["5m"]
        for iv in intervals:
            df = _normalize_intraday_df(fetcher(sym, d_str, iv))
            if not df.empty:
                day_df = df[df.index.strftime("%Y-%m-%d") == d_str]
                if not day_df.empty:
                    return day_df, iv
        return pd.DataFrame(), None

    if age_days > MAX_5M_AGE_DAYS or age_days < 0:
        return pd.DataFrame(), None

    intervals = ["1m", "5m"] if age_days <= MAX_1M_AGE_DAYS else ["5m"]
    for iv in intervals:
        key = (sym, d_str, iv)
        with _CACHE_LOCK:
            cached = _INTRADAY_CACHE.get(key)
        if cached is not None:
            if not cached.empty:
                return cached, iv
            continue

        df = _default_yf_fetch(sym, d_str, iv)
        if not df.empty:
            df = df[df.index.strftime("%Y-%m-%d") == d_str]
        with _CACHE_LOCK:
            _INTRADAY_CACHE[key] = df
        if not df.empty:
            return df, iv

    return pd.DataFrame(), None


def evaluate_intraday_exit(
    symbol: str,
    exit_date: str,
    active_sl: float,
    tp_price: float | None = None,
    daily_open: float | None = None,
    daily_low: float | None = None,
    daily_high: float | None = None,
    slip: float = 0.0,
    reason_hint: str = "Stop Loss",
    fetcher: Callable[[str, str, str], pd.DataFrame] | None = None,
    reference_date: datetime | None = None,
) -> dict[str, Any]:
    """
    Walk chronological IST intraday bars (1m / 5m) on `exit_date` to determine:
      1. Exact clock timestamp ('HH:MM IST') when SL / TSL or TP first triggered.
      2. Chronological tie-breaking when both SL and TP occur on the same trading day.
      3. Honest fallback timestamp ('~HH:MM IST') when daily OHLC shows an SL breach
         but free intraday ticks dropped a low-volume wick.
    """
    tp_val = float(tp_price) if (tp_price is not None and not math.isinf(float(tp_price)) and float(tp_price) > 0) else math.inf
    sl_val = float(active_sl) if (active_sl is not None and float(active_sl) > 0) else 0.0

    # Immediate opening-bell gap check from daily open
    if daily_open is not None:
        if sl_val > 0 and daily_open <= sl_val:
            return {
                "verified": True,
                "exact_hit": True,
                "exit_time": "09:15 IST",
                "exit_price": round(daily_open * (1.0 - slip), 2),
                "exit_reason": reason_hint,
                "interval": "open",
                "eval_note": f"Gap-down at 09:15 IST Open (₹{daily_open:.2f} <= SL ₹{sl_val:.2f})",
            }
        if not math.isinf(tp_val) and daily_open >= tp_val:
            return {
                "verified": True,
                "exact_hit": True,
                "exit_time": "09:15 IST",
                "exit_price": round(daily_open * (1.0 - slip), 2),
                "exit_reason": "Take Profit",
                "interval": "open",
                "eval_note": f"Gap-up at 09:15 IST Open (₹{daily_open:.2f} >= TP ₹{tp_val:.2f})",
            }

    bars, interval = fetch_intraday_bars(symbol, exit_date, fetcher=fetcher, reference_date=reference_date)
    if bars.empty or interval is None:
        try:
            d_dt = datetime.strptime(exit_date[:10], "%Y-%m-%d").date()
            age = ((reference_date or datetime.now()).date() - d_dt).days
            note = (
                f"Outside {MAX_5M_AGE_DAYS}-day intraday history window ({age}d old) — daily OHLC trigger used"
                if age > MAX_5M_AGE_DAYS
                else "Intraday bars unavailable for this session — daily OHLC trigger used"
            )
        except Exception:
            note = "Intraday bars unavailable — daily OHLC trigger used"
        return {
            "verified": False,
            "exact_hit": False,
            "exit_time": None,
            "exit_price": None,
            "exit_reason": None,
            "interval": None,
            "eval_note": note,
        }

    # Walk chronological IST intraday bars
    for ts, row in bars.iterrows():
        o = float(row["Open"])
        h = float(row["High"])
        l = float(row["Low"])
        t_str = ts.strftime("%H:%M IST")

        sl_hit = sl_val > 0 and l <= sl_val
        tp_hit = (not math.isinf(tp_val)) and h >= tp_val

        if sl_hit and not tp_hit:
            ex_px = min(o, sl_val) * (1.0 - slip)
            return {
                "verified": True,
                "exact_hit": True,
                "exit_time": f"{t_str} ({interval})",
                "exit_price": round(ex_px, 2),
                "exit_reason": reason_hint,
                "interval": interval,
                "eval_note": f"Exact {interval} candle @ {t_str} (Low ₹{l:.2f} <= SL ₹{sl_val:.2f})",
            }
        if tp_hit and not sl_hit:
            ex_px = max(o, tp_val) * (1.0 - slip)
            return {
                "verified": True,
                "exact_hit": True,
                "exit_time": f"{t_str} ({interval})",
                "exit_price": round(ex_px, 2),
                "exit_reason": "Take Profit",
                "interval": interval,
                "eval_note": f"Exact {interval} candle @ {t_str} (High ₹{h:.2f} >= TP ₹{tp_val:.2f})",
            }
        if sl_hit and tp_hit:
            # Inside the same 1m/5m bar: break tie by distance from bar open
            if abs(o - sl_val) <= abs(tp_val - o):
                ex_px = min(o, sl_val) * (1.0 - slip)
                return {
                    "verified": True,
                    "exact_hit": True,
                    "exit_time": f"{t_str} ({interval})",
                    "exit_price": round(ex_px, 2),
                    "exit_reason": reason_hint,
                    "interval": interval,
                    "eval_note": f"Same {interval} bar @ {t_str} touched SL & TP (closer to Open: SL ₹{sl_val:.2f})",
                }
            ex_px = max(o, tp_val) * (1.0 - slip)
            return {
                "verified": True,
                "exact_hit": True,
                "exit_time": f"{t_str} ({interval})",
                "exit_price": round(ex_px, 2),
                "exit_reason": "Take Profit",
                "interval": interval,
                "eval_note": f"Same {interval} bar @ {t_str} touched TP & SL (closer to Open: TP ₹{tp_val:.2f})",
            }

    # Sparse intraday stream case: daily OHLC proved SL/TP breach, while sampled 1m/5m ticks missed the extreme
    if sl_val > 0 and daily_low is not None and daily_low <= sl_val:
        min_idx = bars["Low"].idxmin()
        min_low = float(bars.loc[min_idx, "Low"])
        approx_t = min_idx.strftime("%H:%M IST")
        ex_px = min(daily_open, sl_val) * (1.0 - slip) if daily_open is not None else sl_val * (1.0 - slip)
        return {
            "verified": True,
            "exact_hit": False,
            "exit_time": f"~{approx_t} ({interval})",
            "exit_price": round(ex_px, 2),
            "exit_reason": reason_hint,
            "interval": interval,
            "eval_note": (
                f"Daily Low (₹{daily_low:.2f}) breached SL ₹{sl_val:.2f}; "
                f"nearest {interval} bar low ₹{min_low:.2f} @ {approx_t} (sparse ticks)"
            ),
        }

    if not math.isinf(tp_val) and daily_high is not None and daily_high >= tp_val:
        max_idx = bars["High"].idxmax()
        max_hi = float(bars.loc[max_idx, "High"])
        approx_t = max_idx.strftime("%H:%M IST")
        ex_px = max(daily_open, tp_val) * (1.0 - slip) if daily_open is not None else tp_val * (1.0 - slip)
        return {
            "verified": True,
            "exact_hit": False,
            "exit_time": f"~{approx_t} ({interval})",
            "exit_price": round(ex_px, 2),
            "exit_reason": "Take Profit",
            "interval": interval,
            "eval_note": (
                f"Daily High (₹{daily_high:.2f}) reached TP ₹{tp_val:.2f}; "
                f"nearest {interval} bar high ₹{max_hi:.2f} @ {approx_t} (sparse ticks)"
            ),
        }

    return {
        "verified": False,
        "exact_hit": False,
        "exit_time": None,
        "exit_price": None,
        "exit_reason": None,
        "interval": interval,
        "eval_note": f"Scanned {len(bars)} {interval} bars on {exit_date} — no breach found",
    }
