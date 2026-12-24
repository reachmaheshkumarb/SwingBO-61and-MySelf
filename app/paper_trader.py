from __future__ import annotations

import bisect
import copy
import json
import logging
import math
import os
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

import app.dhan_live as dhan_mod
import app.store as store_mod
from app.config import DEFAULT_CONFIG, DEFAULT_PAPER_CHARGES, PAPER_TRADING_FILE
from app.intraday import evaluate_intraday_exit
from app.layer2 import evaluate_layer2_matrix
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

logger = logging.getLogger(__name__)


def _default_paper_config() -> dict[str, Any]:
    def_strat = str(DEFAULT_CONFIG.get("strategy", "weekly_bo_52w"))
    s_def = DEFAULT_CONFIG["strategy_backtest_defaults"].get(
        def_strat,
        DEFAULT_CONFIG["strategy_backtest_defaults"]["weekly_bo_52w"],
    )
    min_mcap = (
        float(DEFAULT_CONFIG["mtf_sma_cross"]["min_market_cap_cr"])
        if def_strat == "mtf_sma9_high_cross"
        else float(DEFAULT_CONFIG["screener"]["min_market_cap_cr"])
    )
    return {
        "universe": str(s_def.get("universe", DEFAULT_CONFIG.get("universe", "ALL_NSE"))),
        "strategy": def_strat,
        "preset": str(s_def.get("preset", "opt2_dyn5_comp")),
        "auto_trade": True,
        "max_capital": float(s_def["max_capital"]),
        "per_stock_capital": float(s_def["per_stock_capital"]),
        "sizing_mode": str(s_def.get("sizing_mode", "equity_pct")),
        "equity_pct_per_stock": float(s_def.get("equity_pct_per_stock", 2.0)),
        "max_open_positions": int(s_def["max_open_positions"]),
        "reinvest_profits": bool(s_def["reinvest_profits"]),
        "slippage_pct": float(s_def["slippage_pct"]),
        "rank_by": str(s_def["rank_by"]),
        "stop_loss_pct": float(s_def["stop_loss_pct"]),
        "take_profit_pct": float(s_def["take_profit_pct"]),
        "enable_trailing_sl": bool(s_def["enable_trailing_sl"]),
        "trailing_sl_pct": float(s_def["trailing_sl_pct"]),
        "trailing_activation_pct": float(s_def["trailing_activation_pct"]),
        "trail_reference": str(s_def["trail_reference"]),
        "breakeven_trigger_pct": float(s_def["breakeven_trigger_pct"]),
        "signal_timing": str(s_def["signal_timing"]),
        "entry_price_mode": str(s_def["entry_price_mode"]),
        "exit_execution": str(s_def["exit_execution"]),
        "fresh_breakout_only": bool(s_def["fresh_breakout_only"]),
        "apply_market_cap_filter": bool(s_def["apply_market_cap_filter"]),
        "include_missing_mcap": False,
        "min_market_breadth_pct": float(s_def.get("min_market_breadth_pct", 0.0)),
        # Strategy 1 params
        "breakout_weeks": int(DEFAULT_CONFIG["screener"]["breakout_weeks"]),
        "min_market_cap_cr": min_mcap,
        "daily_sma_fast": int(DEFAULT_CONFIG["screener"]["daily_sma_fast"]),
        "daily_sma_slow": int(DEFAULT_CONFIG["screener"]["daily_sma_slow"]),
        "weekly_sma_fast": int(DEFAULT_CONFIG["screener"]["weekly_sma_fast"]),
        "weekly_sma_slow": int(DEFAULT_CONFIG["screener"]["weekly_sma_slow"]),
        # Strategy 2 params
        "daily_sma_high_period": int(DEFAULT_CONFIG["mtf_sma_cross"]["daily_sma_high_period"]),
        "weekly_sma_high_period": int(DEFAULT_CONFIG["mtf_sma_cross"]["weekly_sma_high_period"]),
        "monthly_sma_high_period": int(DEFAULT_CONFIG["mtf_sma_cross"]["monthly_sma_high_period"]),
        "max_close_price": float(DEFAULT_CONFIG["mtf_sma_cross"]["max_close_price"]),
        "layer2_filter": str(s_def.get("layer2_filter", "inst_trend_obv")),
        "gtt_enabled": True,
        "gtt_push_webhook_url": "",
        "verify_intraday_exits": True,
        # Indian NSE delivery charges & tax schedule
        "charges": copy.deepcopy(DEFAULT_PAPER_CHARGES),
    }


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _parse_date(d_str: str) -> datetime:
    return datetime.strptime(d_str[:10], "%Y-%m-%d")


def _calendar_days(d_start: str, d_end: str) -> int:
    try:
        return max(0, (_parse_date(d_end) - _parse_date(d_start)).days)
    except Exception:
        return 0


def _indian_fy_label(d_str: str) -> str:
    try:
        dt = _parse_date(d_str)
        start_y = dt.year if dt.month >= 4 else dt.year - 1
        end_yy = (start_y + 1) % 100
        return f"FY {start_y}-{end_yy:02d}"
    except Exception:
        return "FY Unknown"


def calculate_order_charges(
    order_value: float,
    side: str,
    charges_cfg: dict[str, Any] | None = None,
) -> dict[str, float]:
    """Compute realistic Indian NSE equity delivery (CNC) brokerage & statutory charges."""
    c = charges_cfg or DEFAULT_PAPER_CHARGES
    val = max(0.0, float(order_value))
    if val <= 0:
        return {
            "brokerage": 0.0,
            "stt": 0.0,
            "exchange_txn": 0.0,
            "sebi": 0.0,
            "stamp_duty": 0.0,
            "gst": 0.0,
            "dp_charge": 0.0,
            "total": 0.0,
        }

    side_u = side.upper()
    brok_flat = float(c.get("brokerage_flat", 0.0) or 0.0)
    brok_pct = float(c.get("brokerage_pct", 0.0) or 0.0)
    brok_cap = float(c.get("brokerage_cap", 0.0) or 0.0)

    if brok_flat > 0:
        brokerage = brok_flat
    else:
        brokerage = val * (brok_pct / 100.0)
        if brok_cap > 0 and brokerage > brok_cap:
            brokerage = brok_cap

    if side_u == "BUY":
        stt = val * (float(c.get("stt_buy_pct", 0.1) or 0.0) / 100.0)
        stamp_duty = val * (float(c.get("stamp_duty_buy_pct", 0.015) or 0.0) / 100.0)
        dp_charge = 0.0
    else:
        stt = val * (float(c.get("stt_sell_pct", 0.1) or 0.0) / 100.0)
        stamp_duty = 0.0
        dp_charge = float(c.get("dp_charge_sell", 15.34) or 0.0)

    exchange_txn = val * (float(c.get("exchange_txn_pct", 0.00297) or 0.0) / 100.0)
    sebi = val * (float(c.get("sebi_pct", 0.0001) or 0.0) / 100.0)
    gst_pct = float(c.get("gst_pct", 18.0) or 0.0)
    gst = (brokerage + exchange_txn + sebi) * (gst_pct / 100.0)

    brokerage = round(brokerage, 2)
    stt = round(stt, 2)
    exchange_txn = round(exchange_txn, 2)
    sebi = round(sebi, 2)
    stamp_duty = round(stamp_duty, 2)
    gst = round(gst, 2)
    dp_charge = round(dp_charge, 2)
    total = round(brokerage + stt + exchange_txn + sebi + stamp_duty + gst + dp_charge, 2)
    return {
        "brokerage": brokerage,
        "stt": stt,
        "exchange_txn": exchange_txn,
        "sebi": sebi,
        "stamp_duty": stamp_duty,
        "gst": gst,
        "dp_charge": dp_charge,
        "total": total,
    }


def _compute_fy_tax(
    stcg_net: float,
    ltcg_net: float,
    charges_cfg: dict[str, Any],
) -> dict[str, float]:
    """
    Indian equity capital gains tax computation for a single Financial Year:
    - STCL offsets STCG first, then remaining STCL offsets LTCG.
    - LTCL offsets LTCG only.
    - Optional ₹1,25,000 annual LTCG exemption.
    """
    stcg_rate = float(charges_cfg.get("stcg_tax_pct", 20.0) or 0.0) / 100.0
    ltcg_rate = float(charges_cfg.get("ltcg_tax_pct", 12.5) or 0.0) / 100.0
    apply_ex = bool(charges_cfg.get("apply_ltcg_exemption", True))
    ltcg_ex = float(charges_cfg.get("ltcg_exemption", 125000.0) or 0.0) if apply_ex else 0.0

    rem_stcg = stcg_net
    rem_ltcg = ltcg_net

    if rem_stcg < 0 and rem_ltcg > 0:
        offset = min(abs(rem_stcg), rem_ltcg)
        rem_stcg += offset
        rem_ltcg -= offset

    taxable_stcg = max(0.0, rem_stcg)
    taxable_ltcg = max(0.0, rem_ltcg - ltcg_ex)
    stcg_tax = taxable_stcg * stcg_rate
    ltcg_tax = taxable_ltcg * ltcg_rate
    return {
        "stcg_net": round(stcg_net, 2),
        "ltcg_net": round(ltcg_net, 2),
        "taxable_stcg": round(taxable_stcg, 2),
        "taxable_ltcg": round(taxable_ltcg, 2),
        "ltcg_exemption_used": round(min(max(0.0, rem_ltcg), ltcg_ex), 2),
        "stcg_tax": round(stcg_tax, 2),
        "ltcg_tax": round(ltcg_tax, 2),
        "total_tax": round(stcg_tax + ltcg_tax, 2),
    }


def _period_equity_metrics(
    eq_slice: list[dict[str, Any]],
    prev_equity: float,
) -> tuple[float, float, float]:
    """Return (ending_equity, return_pct, max_dd_pct) for an equity curve slice."""
    if not eq_slice:
        return round(prev_equity, 2), 0.0, 0.0
    end_eq = float(eq_slice[-1]["equity"])
    ret_pct = ((end_eq - prev_equity) / prev_equity * 100.0) if prev_equity > 0 else 0.0
    peak = prev_equity
    max_dd_pct = 0.0
    for pt in eq_slice:
        eq = float(pt["equity"])
        if eq > peak:
            peak = eq
        if peak > 0:
            dd_pct = (peak - eq) / peak * 100.0
            if dd_pct > max_dd_pct:
                max_dd_pct = dd_pct
    return round(end_eq, 2), round(ret_pct, 2), round(max_dd_pct, 2)


def compute_period_analytics(
    closed_trades: list[dict[str, Any]],
    equity_curve: list[dict[str, Any]],
    initial_capital: float,
    charges_cfg: dict[str, Any],
) -> dict[str, Any]:
    """Build monthly, calendar-year, and Indian financial-year P&L, brokerage & tax breakdowns."""
    # Group equity curve points
    eq_by_month: dict[str, list[dict[str, Any]]] = {}
    eq_by_year: dict[str, list[dict[str, Any]]] = {}
    eq_by_fy: dict[str, list[dict[str, Any]]] = {}
    for pt in equity_curve:
        d = pt["date"]
        eq_by_month.setdefault(d[:7], []).append(pt)
        eq_by_year.setdefault(d[:4], []).append(pt)
        eq_by_fy.setdefault(_indian_fy_label(d), []).append(pt)

    # Group closed trades
    tr_by_month: dict[str, list[dict[str, Any]]] = {}
    tr_by_year: dict[str, list[dict[str, Any]]] = {}
    tr_by_fy: dict[str, list[dict[str, Any]]] = {}
    for t in closed_trades:
        xd = t.get("exit_date") or ""
        if len(xd) < 7:
            continue
        tr_by_month.setdefault(xd[:7], []).append(t)
        tr_by_year.setdefault(xd[:4], []).append(t)
        tr_by_fy.setdefault(_indian_fy_label(xd), []).append(t)

    # Compute FY taxes accurately first
    fy_keys = sorted(set(eq_by_fy.keys()) | set(tr_by_fy.keys()))
    fy_rows: list[dict[str, Any]] = []
    fy_tax_total = 0.0
    fy_stcg_tax_total = 0.0
    fy_ltcg_tax_total = 0.0
    fy_stcg_net_total = 0.0
    fy_ltcg_net_total = 0.0
    prev_eq = initial_capital

    for fy in fy_keys:
        trs = tr_by_fy.get(fy, [])
        wins = sum(1 for t in trs if t["net_pnl"] > 0)
        losses = len(trs) - wins
        gross = sum(float(t["gross_pnl"]) for t in trs)
        charges = sum(float(t["total_charges"]) for t in trs)
        net = sum(float(t["net_pnl"]) for t in trs)
        stcg_net = sum(float(t["net_pnl"]) for t in trs if t.get("tax_type") != "LTCG")
        ltcg_net = sum(float(t["net_pnl"]) for t in trs if t.get("tax_type") == "LTCG")
        tax_info = _compute_fy_tax(stcg_net, ltcg_net, charges_cfg)
        end_eq, ret_pct, dd_pct = _period_equity_metrics(eq_by_fy.get(fy, []), prev_eq)
        prev_eq = end_eq

        fy_tax_total += tax_info["total_tax"]
        fy_stcg_tax_total += tax_info["stcg_tax"]
        fy_ltcg_tax_total += tax_info["ltcg_tax"]
        fy_stcg_net_total += stcg_net
        fy_ltcg_net_total += ltcg_net

        fy_rows.append({
            "period": fy,
            "trades": len(trs),
            "wins": wins,
            "losses": losses,
            "win_rate_pct": round((wins / len(trs) * 100.0) if trs else 0.0, 2),
            "gross_pnl": round(gross, 2),
            "charges": round(charges, 2),
            "net_pnl": round(net, 2),
            "stcg_net": tax_info["stcg_net"],
            "ltcg_net": tax_info["ltcg_net"],
            "stcg_tax": tax_info["stcg_tax"],
            "ltcg_tax": tax_info["ltcg_tax"],
            "total_tax": tax_info["total_tax"],
            "post_tax_pnl": round(net - tax_info["total_tax"], 2),
            "ltcg_exemption_used": tax_info["ltcg_exemption_used"],
            "ending_equity": end_eq,
            "return_pct": ret_pct,
            "max_dd_pct": dd_pct,
        })

    # Calendar year rows
    yr_keys = sorted(set(eq_by_year.keys()) | set(tr_by_year.keys()))
    yr_rows: list[dict[str, Any]] = []
    prev_eq = initial_capital
    for yr in yr_keys:
        trs = tr_by_year.get(yr, [])
        wins = sum(1 for t in trs if t["net_pnl"] > 0)
        losses = len(trs) - wins
        gross = sum(float(t["gross_pnl"]) for t in trs)
        charges = sum(float(t["total_charges"]) for t in trs)
        net = sum(float(t["net_pnl"]) for t in trs)
        stcg_net = sum(float(t["net_pnl"]) for t in trs if t.get("tax_type") != "LTCG")
        ltcg_net = sum(float(t["net_pnl"]) for t in trs if t.get("tax_type") == "LTCG")
        tax_info = _compute_fy_tax(stcg_net, ltcg_net, charges_cfg)
        end_eq, ret_pct, dd_pct = _period_equity_metrics(eq_by_year.get(yr, []), prev_eq)
        prev_eq = end_eq

        yr_rows.append({
            "period": yr,
            "trades": len(trs),
            "wins": wins,
            "losses": losses,
            "win_rate_pct": round((wins / len(trs) * 100.0) if trs else 0.0, 2),
            "gross_pnl": round(gross, 2),
            "charges": round(charges, 2),
            "net_pnl": round(net, 2),
            "stcg_net": tax_info["stcg_net"],
            "ltcg_net": tax_info["ltcg_net"],
            "stcg_tax": tax_info["stcg_tax"],
            "ltcg_tax": tax_info["ltcg_tax"],
            "total_tax": tax_info["total_tax"],
            "post_tax_pnl": round(net - tax_info["total_tax"], 2),
            "ltcg_exemption_used": tax_info["ltcg_exemption_used"],
            "ending_equity": end_eq,
            "return_pct": ret_pct,
            "max_dd_pct": dd_pct,
        })

    # Monthly rows
    mo_keys = sorted(set(eq_by_month.keys()) | set(tr_by_month.keys()))
    mo_rows: list[dict[str, Any]] = []
    prev_eq = initial_capital
    stcg_rate = float(charges_cfg.get("stcg_tax_pct", 20.0) or 0.0) / 100.0
    ltcg_rate = float(charges_cfg.get("ltcg_tax_pct", 12.5) or 0.0) / 100.0
    for mo in mo_keys:
        trs = tr_by_month.get(mo, [])
        wins = sum(1 for t in trs if t["net_pnl"] > 0)
        losses = len(trs) - wins
        gross = sum(float(t["gross_pnl"]) for t in trs)
        charges = sum(float(t["total_charges"]) for t in trs)
        net = sum(float(t["net_pnl"]) for t in trs)
        stcg_m = sum(float(t["net_pnl"]) for t in trs if t.get("tax_type") != "LTCG")
        ltcg_m = sum(float(t["net_pnl"]) for t in trs if t.get("tax_type") == "LTCG")
        est_tax_m = max(0.0, stcg_m) * stcg_rate + max(0.0, ltcg_m) * ltcg_rate
        end_eq, ret_pct, dd_pct = _period_equity_metrics(eq_by_month.get(mo, []), prev_eq)
        prev_eq = end_eq

        mo_rows.append({
            "period": mo,
            "trades": len(trs),
            "wins": wins,
            "losses": losses,
            "win_rate_pct": round((wins / len(trs) * 100.0) if trs else 0.0, 2),
            "gross_pnl": round(gross, 2),
            "charges": round(charges, 2),
            "net_pnl": round(net, 2),
            "est_tax": round(est_tax_m, 2),
            "post_tax_pnl": round(net - est_tax_m, 2),
            "ending_equity": end_eq,
            "return_pct": ret_pct,
            "max_dd_pct": dd_pct,
        })

    return {
        "monthly": mo_rows,
        "calendar_yearly": yr_rows,
        "financial_yearly": fy_rows,
        "tax_summary": {
            "stcg_net": round(fy_stcg_net_total, 2),
            "ltcg_net": round(fy_ltcg_net_total, 2),
            "stcg_tax": round(fy_stcg_tax_total, 2),
            "ltcg_tax": round(fy_ltcg_tax_total, 2),
            "total_tax": round(fy_tax_total, 2),
            "basis": "Indian Financial Year (Apr–Mar)",
        },
    }


def _classify_sl_reason(pos: dict[str, Any]) -> str:
    active_sl = float(pos["active_sl"])
    init_sl = float(pos["initial_sl"])
    entry_px = float(pos["entry_price"])
    if active_sl > init_sl + 1e-4:
        if init_sl < entry_px and abs(active_sl - entry_px) < 1e-2:
            return "Breakeven SL"
        return "Trailing SL"
    return "Stop Loss"


def _bar_on_date(sd: SymbolData, d_str: str) -> tuple[int, float, float, float, float, float] | None:
    pos = sd.date_to_pos.get(d_str)
    if pos is None:
        return None
    return (
        pos,
        float(sd.open[pos]),
        float(sd.high[pos]),
        float(sd.low[pos]),
        float(sd.close[pos]),
        float(sd.volume[pos]),
    )


def _last_close_on_or_before(sd: SymbolData, d_str: str, fallback: float) -> float:
    if not sd.date_strs:
        return fallback
    pos = sd.date_to_pos.get(d_str)
    if pos is not None:
        return float(sd.close[pos])
    idx = bisect.bisect_right(sd.date_strs, d_str) - 1
    if idx < 0:
        return fallback
    return float(sd.close[idx])


def _next_trading_date_after(all_dates: list[str], d_str: str) -> str | None:
    idx = bisect.bisect_right(all_dates, d_str)
    if idx < len(all_dates):
        return all_dates[idx]
    return None


def _prev_trading_date_before(all_dates: list[str], d_str: str) -> str | None:
    idx = bisect.bisect_left(all_dates, d_str)
    if idx > 0:
        return all_dates[idx - 1]
    return None


class PaperTradingEngine:
    """
    Persistent paper trading & bar-by-bar replay engine matching Swing BO 61 backtester logic.
    Supports both Auto-Trade (strategy signals queued for next open) and Manual Orders.
    """

    def __init__(self, state_file: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._state_file = Path(state_file) if state_file is not None else PAPER_TRADING_FILE
        self._reset_fields(mode="live", start_date=None, end_date=None, config=_default_paper_config())
        self.load()

    def _reset_fields(
        self,
        mode: str,
        start_date: str | None,
        end_date: str | None,
        config: dict[str, Any],
    ) -> None:
        self.version = 1
        self.mode = mode  # "live" or "replay"
        self.config = copy.deepcopy(config)
        self.initial_capital = float(config["max_capital"])
        self.cash = float(config["max_capital"])
        self.current_date = start_date
        self.replay_start_date = start_date if mode == "replay" else None
        self.replay_end_date = end_date if mode == "replay" else None
        self.created_at = _now_iso()
        self.updated_at = self.created_at
        self.orders: list[dict[str, Any]] = []
        self.gtt_orders: list[dict[str, Any]] = []
        self.gtt_push_log: list[dict[str, Any]] = []
        self.open_positions: dict[str, dict[str, Any]] = {}
        self.closed_trades: list[dict[str, Any]] = []
        self.equity_curve: list[dict[str, Any]] = []
        self.peak_equity = self.initial_capital
        self.max_drawdown = 0.0
        self.max_drawdown_pct = 0.0
        self.next_order_seq = 1
        self.next_trade_seq = 1
        self.next_gtt_seq = 1
        self.next_push_seq = 1
        self._last_signal_cache_key: tuple[Any, ...] | None = None
        self._cached_sig_info: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray | None, np.ndarray | None, np.ndarray | None] | None = None

    def _invalidate_signal_cache(self) -> None:
        self._last_signal_cache_key = None
        self._cached_sig_info = None

    def save(self) -> None:
        with self._lock:
            self.updated_at = _now_iso()
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": self.version,
                "mode": self.mode,
                "config": self.config,
                "initial_capital": self.initial_capital,
                "cash": self.cash,
                "current_date": self.current_date,
                "replay_start_date": self.replay_start_date,
                "replay_end_date": self.replay_end_date,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
                "orders": self.orders,
                "gtt_orders": self.gtt_orders,
                "gtt_push_log": self.gtt_push_log[-500:],
                "open_positions": self.open_positions,
                "closed_trades": self.closed_trades,
                "equity_curve": self.equity_curve,
                "peak_equity": self.peak_equity,
                "max_drawdown": self.max_drawdown,
                "max_drawdown_pct": self.max_drawdown_pct,
                "next_order_seq": self.next_order_seq,
                "next_trade_seq": self.next_trade_seq,
                "next_gtt_seq": self.next_gtt_seq,
                "next_push_seq": self.next_push_seq,
            }
            tmp_path = self._state_file.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp_path, self._state_file)

    def load(self) -> None:
        with self._lock:
            if not self._state_file.exists():
                return
            try:
                raw = json.loads(self._state_file.read_text(encoding="utf-8"))
                cfg = _default_paper_config()
                saved_cfg = raw.get("config") or {}
                for k, v in saved_cfg.items():
                    if k == "charges" and isinstance(v, dict):
                        cfg["charges"].update(v)
                    else:
                        cfg[k] = v
                self.version = int(raw.get("version", 1))
                self.mode = str(raw.get("mode", "live"))
                self.config = cfg
                self.initial_capital = float(raw.get("initial_capital", cfg["max_capital"]))
                self.cash = float(raw.get("cash", self.initial_capital))
                self.current_date = raw.get("current_date")
                self.replay_start_date = raw.get("replay_start_date")
                self.replay_end_date = raw.get("replay_end_date")
                self.created_at = raw.get("created_at", _now_iso())
                self.updated_at = raw.get("updated_at", self.created_at)
                self.orders = list(raw.get("orders") or [])
                self.gtt_orders = list(raw.get("gtt_orders") or [])
                self.gtt_push_log = list(raw.get("gtt_push_log") or [])
                self.open_positions = dict(raw.get("open_positions") or {})
                self.closed_trades = list(raw.get("closed_trades") or [])
                self.equity_curve = list(raw.get("equity_curve") or [])
                self.peak_equity = float(raw.get("peak_equity", self.initial_capital))
                self.max_drawdown = float(raw.get("max_drawdown", 0.0))
                self.max_drawdown_pct = float(raw.get("max_drawdown_pct", 0.0))
                self.next_order_seq = int(raw.get("next_order_seq", len(self.orders) + 1))
                self.next_trade_seq = int(raw.get("next_trade_seq", len(self.closed_trades) + 1))
                self.next_gtt_seq = int(raw.get("next_gtt_seq", len(self.gtt_orders) + 1))
                self.next_push_seq = int(raw.get("next_push_seq", len(self.gtt_push_log) + 1))
            except Exception as exc:
                logger.warning("Failed to load paper trading state (%s). Starting fresh.", exc)

    def _new_order_id(self) -> str:
        oid = f"PO-{self.next_order_seq:05d}"
        self.next_order_seq += 1
        return oid

    def _new_trade_id(self) -> str:
        tid = f"PT-{self.next_trade_seq:05d}"
        self.next_trade_seq += 1
        return tid

    def _new_gtt_id(self) -> str:
        gid = f"GTT-{self.next_gtt_seq:05d}"
        self.next_gtt_seq += 1
        return gid

    def _new_push_id(self) -> str:
        pid = f"PUSH-{self.next_push_seq:05d}"
        self.next_push_seq += 1
        return pid

    def _dispatch_gtt_webhook(self, push_ev: dict[str, Any]) -> None:
        url = str(self.config.get("gtt_push_webhook_url") or "").strip()
        if not url or not (url.startswith("http://") or url.startswith("https://")):
            return
        body = json.dumps(push_ev).encode("utf-8")

        def _send() -> None:
            try:
                req = urllib.request.Request(
                    url,
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=2.0):
                    pass
            except Exception as exc:
                logger.debug("GTT webhook push skipped/failed: %s", exc)

        threading.Thread(target=_send, daemon=True).start()

    def _find_active_gtt(self, sym: str, gtt_id: str | None = None) -> dict[str, Any] | None:
        if gtt_id:
            for g in self.gtt_orders:
                if g.get("gtt_id") == gtt_id and g.get("status") == "ACTIVE":
                    return g
        for g in reversed(self.gtt_orders):
            if g.get("symbol") == sym and g.get("status") == "ACTIVE":
                return g
        return None

    def _record_gtt_push(
        self,
        gtt: dict[str, Any],
        action: str,
        prev_sl: float | None,
        new_sl: float,
        d_str: str,
        reason: str,
    ) -> dict[str, Any]:
        ts = _now_iso()
        ev = {
            "push_id": self._new_push_id(),
            "timestamp": ts,
            "date": d_str,
            "gtt_id": gtt["gtt_id"],
            "symbol": gtt["symbol"],
            "action": action,
            "prev_sl": round(float(prev_sl), 2) if prev_sl is not None else None,
            "new_sl": round(float(new_sl), 2),
            "tp_price": gtt.get("tp_price"),
            "shares": gtt.get("shares", 0),
            "reason": reason,
        }
        gtt.setdefault("push_history", []).append(ev)
        gtt["push_count"] = int(gtt.get("push_count", 0)) + 1
        gtt["last_pushed_date"] = d_str
        gtt["last_pushed_at"] = ts
        self.gtt_push_log.append(ev)
        if len(self.gtt_push_log) > 1000:
            self.gtt_push_log = self.gtt_push_log[-1000:]
        self._dispatch_gtt_webhook(ev)
        return ev

    def _place_gtt_for_position(
        self,
        pos: dict[str, Any],
        d_str: str,
    ) -> dict[str, Any] | None:
        if not bool(self.config.get("gtt_enabled", True)):
            return None
        active_sl = float(pos.get("active_sl") or 0.0)
        tp_px = pos.get("tp_price")
        if active_sl <= 0 and tp_px is None:
            return None
        gid = self._new_gtt_id()
        trig_type = _classify_sl_reason(pos) if active_sl > 0 else "Take Profit"
        gtt = {
            "gtt_id": gid,
            "symbol": pos["symbol"],
            "entry_order_id": pos.get("entry_order_id"),
            "created_date": d_str,
            "shares": int(pos["shares"]),
            "entry_price": round(float(pos["entry_price"]), 2),
            "initial_sl": round(float(pos.get("initial_sl") or 0.0), 2),
            "trigger_sl": round(active_sl, 2),
            "tp_price": round(float(tp_px), 2) if tp_px is not None else None,
            "trigger_type": trig_type,
            "status": "ACTIVE",
            "push_count": 0,
            "last_pushed_date": d_str,
            "last_pushed_at": _now_iso(),
            "triggered_date": None,
            "triggered_price": None,
            "trigger_reason": None,
            "push_history": [],
        }
        self.gtt_orders.append(gtt)
        pos["gtt_id"] = gid
        pos["gtt_push_count"] = 1
        self._record_gtt_push(
            gtt,
            action="CREATE_GTT",
            prev_sl=None,
            new_sl=active_sl,
            d_str=d_str,
            reason=f"Initial GTT placed (SL ₹{active_sl:.2f}" + (f", TP ₹{float(tp_px):.2f})" if tp_px else ")"),
        )
        return gtt

    def _sync_gtt_on_sl_change(
        self,
        pos: dict[str, Any],
        prev_sl: float,
        new_sl: float,
        d_str: str,
    ) -> bool:
        if not bool(self.config.get("gtt_enabled", True)) or new_sl <= prev_sl + 1e-4:
            return False
        sym = pos["symbol"]
        gtt = self._find_active_gtt(sym, pos.get("gtt_id"))
        if gtt is None:
            gtt = self._place_gtt_for_position(pos, d_str)
            return gtt is not None
        gtt["trigger_sl"] = round(new_sl, 2)
        gtt["trigger_type"] = _classify_sl_reason(pos)
        self._record_gtt_push(
            gtt,
            action="MODIFY_TSL",
            prev_sl=prev_sl,
            new_sl=new_sl,
            d_str=d_str,
            reason=f"{gtt['trigger_type']} updated ₹{prev_sl:.2f} → ₹{new_sl:.2f}",
        )
        pos["gtt_id"] = gtt["gtt_id"]
        pos["gtt_push_count"] = gtt["push_count"]
        if self.mode == "live":
            try:
                dhan_mod.dhan_engine.on_paper_gtt_push(gtt, action="MODIFY_TSL", prev_sl=prev_sl, new_sl=new_sl)
            except Exception as exc:
                logger.warning("Dhan mirror on GTT TSL failed: %s", exc)
        return True

    def push_all_active_gtts(self, data_store: MarketDataStore | None = None) -> dict[str, Any]:
        ds = data_store or store_mod.store
        with self._lock:
            cur = self._ensure_current_date(ds) or _now_iso()[:10]
            pushed = 0
            for sym, pos in self.open_positions.items():
                gtt = self._find_active_gtt(sym, pos.get("gtt_id"))
                active_sl = float(pos.get("active_sl") or 0.0)
                if gtt is None:
                    created = self._place_gtt_for_position(pos, cur)
                    if created is not None:
                        pushed += 1
                        if self.mode == "live":
                            try:
                                dhan_mod.dhan_engine.on_paper_gtt_push(created, action="CREATE_GTT", prev_sl=None, new_sl=active_sl)
                            except Exception:
                                pass
                else:
                    prev_gtt_sl = float(gtt.get("trigger_sl") or 0.0)
                    gtt["trigger_sl"] = round(active_sl, 2)
                    gtt["trigger_type"] = _classify_sl_reason(pos) if active_sl > 0 else "Take Profit"
                    self._record_gtt_push(
                        gtt,
                        action="SYNC_PUSH",
                        prev_sl=prev_gtt_sl,
                        new_sl=active_sl,
                        d_str=cur,
                        reason=f"Manual GTT sync push @ SL ₹{active_sl:.2f}",
                    )
                    if self.mode == "live":
                        try:
                            dhan_mod.dhan_engine.on_paper_gtt_push(gtt, action="SYNC_PUSH", prev_sl=prev_gtt_sl, new_sl=active_sl)
                        except Exception:
                            pass
                    pos["gtt_push_count"] = gtt["push_count"]
                    pushed += 1
            self.save()
            st = self.get_state(data_store=ds)
            st["message"] = f"Pushed {pushed} active GTT order(s)."
            return st

    def _merge_config(self, updates: dict[str, Any] | None) -> dict[str, Any]:
        cfg = copy.deepcopy(self.config)
        if not updates:
            return cfg
        for k, v in updates.items():
            if v is None:
                continue
            if k == "charges" and isinstance(v, dict):
                base_c = copy.deepcopy(DEFAULT_PAPER_CHARGES)
                base_c.update(cfg.get("charges") or {})
                base_c.update(v)
                cfg["charges"] = base_c
            else:
                cfg[k] = v
        return cfg

    def update_config(self, updates: dict[str, Any]) -> None:
        with self._lock:
            self.config = self._merge_config(updates)
            self._invalidate_signal_cache()
            # Keep initial_capital aligned only if no trades/orders yet
            if not self.orders and not self.open_positions and not self.closed_trades:
                self.initial_capital = float(self.config["max_capital"])
                self.cash = self.initial_capital
                self.peak_equity = self.initial_capital
            self.save()

    def _ensure_current_date(self, ds: MarketDataStore) -> str | None:
        if not ds.loaded or not ds.all_dates:
            return None
        if not self.current_date:
            self.current_date = ds.all_dates[-1]
        return self.current_date

    def _compute_open_equity(self, ds: MarketDataStore, as_of_date: str) -> float:
        total = 0.0
        for sym, pos in self.open_positions.items():
            sd = ds.symbols.get(sym)
            px = _last_close_on_or_before(sd, as_of_date, float(pos["entry_price"])) if sd else float(pos["entry_price"])
            total += int(pos["shares"]) * px
        return total

    def _size_position_with_charges(
        self,
        avail_cap: float,
        target_alloc: float,
        entry_px: float,
    ) -> tuple[int, float, dict[str, float]]:
        """Allocate shares mirroring backtester's full-slice rule while accounting for buy charges."""
        if entry_px <= 0 or avail_cap < target_alloc or entry_px > target_alloc:
            return 0, 0.0, calculate_order_charges(0.0, "BUY", self.config["charges"])
        shares = int(target_alloc // entry_px)
        while shares > 0:
            invested = shares * entry_px
            chg = calculate_order_charges(invested, "BUY", self.config["charges"])
            if invested + chg["total"] <= avail_cap + 1e-6:
                return shares, invested, chg
            shares -= 1
        return 0, 0.0, calculate_order_charges(0.0, "BUY", self.config["charges"])

    def _target_allocation(self, ds: MarketDataStore, as_of_date: str) -> tuple[float, float]:
        """Return (avail_cap, target_alloc) matching backtester sizing_mode & reinvest_profits."""
        cfg = self.config
        deployed_cost = sum(float(p["invested"]) for p in self.open_positions.values())
        if cfg["reinvest_profits"]:
            avail_cap = self.cash
        else:
            avail_cap = min(self.cash, float(cfg["max_capital"]) - deployed_cost)

        per_stock = float(cfg["per_stock_capital"])
        if cfg["sizing_mode"] == "equity_pct":
            open_val = self._compute_open_equity(ds, as_of_date)
            eq_pct = float(cfg["equity_pct_per_stock"]) / 100.0
            target_alloc = max(per_stock, (self.cash + open_val) * eq_pct)
        else:
            target_alloc = per_stock
        return avail_cap, target_alloc

    def _get_signal_bundle(self, ds: MarketDataStore):
        """Cache aligned signal matrices for the active config so replay steps run in sub-millisecond time."""
        cfg = self.config
        key = (
            id(ds),
            len(ds.all_dates),
            ds.all_dates[-1] if ds.all_dates else "",
            cfg["universe"],
            cfg["strategy"],
            bool(cfg["apply_market_cap_filter"]),
            float(cfg["min_market_cap_cr"]),
            bool(cfg["include_missing_mcap"]),
            str(cfg["signal_timing"]),
            bool(cfg["fresh_breakout_only"]),
            int(cfg["breakout_weeks"]),
            int(cfg["daily_sma_fast"]),
            int(cfg["daily_sma_slow"]),
            int(cfg["weekly_sma_fast"]),
            int(cfg["weekly_sma_slow"]),
            int(cfg["daily_sma_high_period"]),
            int(cfg["weekly_sma_high_period"]),
            int(cfg["monthly_sma_high_period"]),
            float(cfg["max_close_price"]),
            str(cfg["layer2_filter"]),
            str(cfg["rank_by"]),
            float(cfg["min_market_breadth_pct"]),
        )
        if self._last_signal_cache_key == key and self._cached_sig_info is not None:
            return self._cached_sig_info

        universe_key = str(cfg["universe"])
        if universe_key == "ALL_DOWNLOADED":
            sel_syms = list(ds.symbol_list)
        else:
            uni_syms = get_universe_symbols(universe_key)
            sel_syms = [s for s in uni_syms if s in ds.sym_to_idx] if uni_syms else list(ds.symbol_list)

        if not sel_syms or ds.mat_close is None:
            empty_i = np.array([], dtype=np.int32)
            empty_b = np.zeros((0, len(ds.all_dates)), dtype=bool)
            empty_f = np.zeros((0, len(ds.all_dates)), dtype=np.float32)
            bundle = (empty_i, empty_b, empty_f, empty_f, None, None, None)
            self._last_signal_cache_key = key
            self._cached_sig_info = bundle
            return bundle

        row_indices = np.array([ds.sym_to_idx[s] for s in sel_syms], dtype=np.int32)
        min_mcap = float(cfg["min_market_cap_cr"])
        if cfg["apply_market_cap_filter"] and min_mcap > 0 and ds.mcap_vec is not None:
            mcaps = ds.mcap_vec[row_indices]
            if cfg["include_missing_mcap"]:
                mcap_ok = np.isnan(mcaps) | (mcaps >= min_mcap)
            else:
                mcap_ok = (~np.isnan(mcaps)) & (mcaps >= min_mcap)
            row_indices = row_indices[mcap_ok]

        if len(row_indices) == 0:
            empty_b = np.zeros((0, len(ds.all_dates)), dtype=bool)
            empty_f = np.zeros((0, len(ds.all_dates)), dtype=np.float32)
            bundle = (row_indices, empty_b, empty_f, empty_f, None, None, None)
            self._last_signal_cache_key = key
            self._cached_sig_info = bundle
            return bundle

        cl_mat = ds.mat_close[row_indices]
        vol_mat = ds.mat_vol[row_indices]
        wk_end_mat = ds.mat_is_week_end[row_indices]
        mcaps_sel = ds.mcap_vec[row_indices] if ds.mcap_vec is not None else np.zeros(len(row_indices))
        strategy = str(cfg["strategy"])

        if strategy == "mtf_sma9_high_cross":
            d_p = int(cfg["daily_sma_high_period"])
            w_p = int(cfg["weekly_sma_high_period"])
            m_p = int(cfg["monthly_sma_high_period"])
            if d_p == 9 and w_p == 9 and m_p == 9 and ds.mat_strat2_cross_only is not None:
                pass_mat = ds.mat_strat2_cross_only[row_indices].copy()
                bo_mat = ds.mat_strat2_strength[row_indices]
                p52_mat = np.zeros_like(cl_mat)
            else:
                from app.backtester import _compute_custom_strat2_matrix

                pass_mat, bo_mat, p52_mat = _compute_custom_strat2_matrix(ds, row_indices, d_p, w_p, m_p)
            max_px = float(cfg["max_close_price"])
            if max_px > 0:
                with np.errstate(invalid="ignore"):
                    pass_mat &= cl_mat < max_px
            sig_mat = pass_mat
        else:
            bw = int(cfg["breakout_weeks"])
            df = int(cfg["daily_sma_fast"])
            ds_p = int(cfg["daily_sma_slow"])
            wf = int(cfg["weekly_sma_fast"])
            ws = int(cfg["weekly_sma_slow"])
            if bw == 52 and df == 200 and ds_p == 400 and wf == 200 and ws == 400 and ds.mat_default_pass_no_mcap is not None:
                pass_mat = ds.mat_default_pass_no_mcap[row_indices]
                bo_mat = ds.mat_breakout_pct[row_indices]
                p52_mat = ds.mat_prev_52w_high[row_indices]
            else:
                from app.backtester import _compute_custom_signal_matrix

                pass_mat, bo_mat, p52_mat = _compute_custom_signal_matrix(ds, row_indices, bw, df, ds_p, wf, ws)

            sig_mat = pass_mat.copy()
            if cfg["signal_timing"] == "week_end":
                sig_mat &= wk_end_mat
            if cfg["fresh_breakout_only"]:
                prev_pass = np.zeros_like(sig_mat)
                if cfg["signal_timing"] == "week_end":
                    for r in range(sig_mat.shape[0]):
                        wk_cols = np.flatnonzero(wk_end_mat[r])
                        if len(wk_cols) > 1:
                            sig_mat[r, wk_cols[1:]] &= ~pass_mat[r, wk_cols[:-1]]
                else:
                    prev_pass[:, 1:] = pass_mat[:, :-1]
                    sig_mat &= ~prev_pass

        l2_filter = str(cfg.get("layer2_filter") or "inst_trend_obv")
        if l2_filter != "none":
            l2_mat = evaluate_layer2_matrix(ds, l2_filter, row_indices)
            if l2_mat is not None:
                sig_mat = sig_mat & l2_mat

        vol_ratio_mat = None
        if cfg["rank_by"] == "volume_ratio":
            cs_v = np.cumsum(vol_mat.astype(np.float64), axis=1)
            avg20 = np.ones_like(cs_v)
            if cs_v.shape[1] > 20:
                avg20[:, 20:] = np.maximum((cs_v[:, 20:] - cs_v[:, :-20]) / 20.0, 1.0)
            vol_ratio_mat = (vol_mat / avg20).astype(np.float32)

        breadth_pct_vec = None
        if float(cfg.get("min_market_breadth_pct", 0.0)) > 0:
            n_sel, n_tot = cl_mat.shape
            above_200 = np.zeros((n_sel, n_tot), dtype=bool)
            valid_200 = np.zeros((n_sel, n_tot), dtype=bool)
            for local_i, r_idx in enumerate(row_indices):
                sd = ds.symbols[ds.symbol_list[r_idx]]
                g_indices = np.array([ds.date_to_gidx[d] for d in sd.date_strs], dtype=np.int32)
                sma200 = sd.d_sma_200
                v_mask = ~np.isnan(sma200)
                valid_200[local_i, g_indices] = v_mask
                above_200[local_i, g_indices] = v_mask & (sd.close > sma200)
            denom = np.maximum(np.sum(valid_200, axis=0), 1)
            breadth_pct_vec = (np.sum(above_200, axis=0) / denom) * 100.0

        bundle = (row_indices, sig_mat, bo_mat, p52_mat, vol_ratio_mat, mcaps_sel, breadth_pct_vec)
        self._last_signal_cache_key = key
        self._cached_sig_info = bundle
        return bundle

    def _get_day_candidates(self, ds: MarketDataStore, d_idx: int) -> list[dict[str, Any]]:
        row_indices, sig_mat, bo_mat, p52_mat, vol_ratio_mat, mcaps_sel, breadth_pct_vec = self._get_signal_bundle(ds)
        if len(row_indices) == 0:
            return []
        min_breadth = float(self.config.get("min_market_breadth_pct", 0.0))
        if breadth_pct_vec is not None and breadth_pct_vec[d_idx] < min_breadth:
            return []
        sig_rows = np.flatnonzero(sig_mat[:, d_idx])
        if len(sig_rows) == 0:
            return []

        cl_today = ds.mat_close[row_indices, d_idx]
        rank_by = str(self.config["rank_by"])
        cands: list[tuple[float, dict[str, Any]]] = []
        for local_r in sig_rows:
            if np.isnan(cl_today[local_r]):
                continue
            sym = ds.symbol_list[int(row_indices[local_r])]
            bo_v = float(bo_mat[local_r, d_idx]) if not np.isnan(bo_mat[local_r, d_idx]) else 0.0
            p52_v = float(p52_mat[local_r, d_idx]) if not np.isnan(p52_mat[local_r, d_idx]) else 0.0
            if rank_by == "volume_ratio" and vol_ratio_mat is not None:
                score = float(vol_ratio_mat[local_r, d_idx])
            elif rank_by == "market_cap" and mcaps_sel is not None:
                mv = mcaps_sel[local_r]
                score = float(mv) if not np.isnan(mv) else 0.0
            else:
                score = bo_v
            cands.append((
                score,
                {
                    "symbol": sym,
                    "breakout_pct": round(bo_v, 2),
                    "prev_52w_high": round(p52_v, 2),
                    "close": round(float(cl_today[local_r]), 2),
                },
            ))
        cands.sort(key=lambda x: x[0], reverse=True)
        return [x[1] for x in cands]

    def _fill_buy_order(
        self,
        ds: MarketDataStore,
        order: dict[str, Any],
        d_str: str,
        raw_price: float,
    ) -> bool:
        """Execute a BUY order at raw_price (with slippage) and create an OpenPosition."""
        sym = order["symbol"]
        cfg = self.config
        if sym in self.open_positions:
            order["status"] = "REJECTED"
            order["note"] = "Position already open"
            order["fill_date"] = d_str
            return False

        max_open = int(cfg["max_open_positions"])
        if max_open > 0 and len(self.open_positions) >= max_open:
            order["status"] = "REJECTED"
            order["note"] = f"Max Concurrent Positions ({max_open}) reached"
            order["fill_date"] = d_str
            return False

        slip = float(cfg["slippage_pct"]) / 100.0
        entry_px = raw_price * (1.0 + slip)
        if entry_px <= 0:
            order["status"] = "REJECTED"
            order["note"] = "Invalid execution price"
            order["fill_date"] = d_str
            return False

        avail_cap, target_alloc = self._target_allocation(ds, d_str)
        shares, invested, chg = self._size_position_with_charges(avail_cap, target_alloc, entry_px)
        if shares <= 0:
            order["status"] = "REJECTED"
            order["note"] = f"Insufficient capital (avail ₹{avail_cap:,.0f} < slot ₹{target_alloc:,.0f})"
            order["fill_date"] = d_str
            return False

        self.cash -= invested + chg["total"]
        sl_pct = float(cfg["stop_loss_pct"])
        tp_pct = float(cfg["take_profit_pct"])
        tsl_act_pct = float(cfg["trailing_activation_pct"])

        init_sl = entry_px * (1.0 - sl_pct / 100.0) if sl_pct > 0 else 0.0
        tp_px = entry_px * (1.0 + tp_pct / 100.0) if tp_pct > 0 else None

        order["status"] = "FILLED"
        order["fill_date"] = d_str
        order["price"] = round(entry_px, 2)
        order["shares"] = shares
        order["gross_value"] = round(invested, 2)
        order["charges"] = chg["total"]
        order["charges_breakdown"] = chg
        order["note"] = f"Filled @ ₹{entry_px:.2f} (SL ₹{init_sl:.2f})" if init_sl > 0 else f"Filled @ ₹{entry_px:.2f}"

        sd = ds.symbols.get(sym)
        entry_mode_str = order.get("order_type", "NEXT_OPEN")
        entry_time_str = "15:30 IST" if entry_mode_str == "SIGNAL_CLOSE" else "09:15 IST"
        self.open_positions[sym] = {
            "symbol": sym,
            "name": sd.name if sd else sym,
            "source": order.get("source", "AUTO"),
            "signal_date": order["signal_date"],
            "prev_52w_high": float(order.get("prev_52w_high", 0.0)),
            "breakout_pct": float(order.get("breakout_pct", 0.0)),
            "entry_order_id": order["order_id"],
            "entry_date": d_str,
            "entry_time": entry_time_str,
            "entry_price": round(entry_px, 4),
            "entry_mode": entry_mode_str,
            "shares": shares,
            "invested": round(invested, 2),
            "buy_charges": chg["total"],
            "buy_charges_breakdown": chg,
            "initial_sl": round(init_sl, 4),
            "tp_price": round(tp_px, 4) if tp_px is not None else None,
            "active_sl": round(init_sl, 4),
            "peak_price": round(entry_px, 4),
            "tsl_activated": tsl_act_pct <= 0,
            "sl_trail": [[d_str, round(init_sl, 2)]] if init_sl > 0 else [],
            "holding_days": 0,
            "last_processed_date": None,
            "gtt_id": None,
            "gtt_push_count": 0,
        }
        gtt_created = self._place_gtt_for_position(self.open_positions[sym], d_str)
        if self.mode == "live":
            try:
                dhan_mod.dhan_engine.on_paper_buy_filled(self.open_positions[sym], gtt=gtt_created)
            except Exception as exc:
                logger.warning("Dhan mirror on BUY failed: %s", exc)
        return True

    def _close_position(
        self,
        ds: MarketDataStore,
        sym: str,
        d_str: str,
        exit_px: float,
        reason: str,
        order_type: str,
        bar_high: float | None = None,
        exit_time: str = "15:30 IST",
    ) -> dict[str, Any]:
        pos = self.open_positions.pop(sym)
        shares = int(pos["shares"])
        proceeds = shares * exit_px
        sell_chg = calculate_order_charges(proceeds, "SELL", self.config["charges"])
        self.cash += proceeds - sell_chg["total"]

        invested = float(pos["invested"])
        buy_charges = float(pos["buy_charges"])
        total_charges = round(buy_charges + sell_chg["total"], 2)
        gross_pnl = proceeds - invested
        net_pnl = gross_pnl - total_charges
        ret_pct = (net_pnl / invested * 100.0) if invested > 0 else 0.0
        gross_ret_pct = (gross_pnl / invested * 100.0) if invested > 0 else 0.0

        cal_days = _calendar_days(pos["entry_date"], d_str)
        tax_type = "LTCG" if cal_days > 365 else "STCG"
        tax_rate = (
            float(self.config["charges"].get("ltcg_tax_pct", 12.5))
            if tax_type == "LTCG"
            else float(self.config["charges"].get("stcg_tax_pct", 20.0))
        )
        est_tax = max(0.0, net_pnl) * (tax_rate / 100.0)
        post_tax_pnl = net_pnl - est_tax

        peak_seen = max(float(pos["peak_price"]), float(bar_high) if bar_high is not None else exit_px)
        entry_px = float(pos["entry_price"])
        max_gain_pct = ((peak_seen - entry_px) / entry_px * 100.0) if entry_px > 0 else 0.0

        sl_trail = list(pos.get("sl_trail") or [])
        active_sl = float(pos["active_sl"])
        if active_sl > 0 and (not sl_trail or sl_trail[-1][0] != d_str):
            sl_trail.append([d_str, round(active_sl, 2)])

        sd = ds.symbols.get(sym)
        holding_trading_days = int(pos.get("holding_days", 0))
        if sd is not None and pos["entry_date"] in sd.date_to_pos and d_str in sd.date_to_pos:
            holding_trading_days = max(0, sd.date_to_pos[d_str] - sd.date_to_pos[pos["entry_date"]])

        data_note = get_trade_data_note(sd.sanitized_events if sd else [], pos["signal_date"], d_str)

        gtt = self._find_active_gtt(sym, pos.get("gtt_id"))
        eff_order_type = order_type
        if gtt is not None:
            if reason == "Manual Exit":
                gtt["status"] = "CANCELLED"
                gtt["triggered_date"] = d_str
                gtt["trigger_reason"] = reason
                self._record_gtt_push(
                    gtt,
                    action="CANCEL_GTT",
                    prev_sl=float(gtt.get("trigger_sl") or 0.0),
                    new_sl=float(gtt.get("trigger_sl") or 0.0),
                    d_str=d_str,
                    reason="Cancelled on manual position close",
                )
            else:
                gtt["status"] = "TRIGGERED"
                gtt["triggered_date"] = d_str
                gtt["triggered_price"] = round(exit_px, 2)
                gtt["trigger_reason"] = reason
                eff_order_type = f"GTT_{order_type}" if not str(order_type).startswith("GTT_") else order_type
                self._record_gtt_push(
                    gtt,
                    action="TRIGGER_GTT",
                    prev_sl=float(gtt.get("trigger_sl") or 0.0),
                    new_sl=round(exit_px, 2),
                    d_str=d_str,
                    reason=f"GTT {reason} triggered @ ₹{exit_px:.2f} ({exit_time})",
                )

        sell_order_id = self._new_order_id()
        self.orders.append({
            "order_id": sell_order_id,
            "created_date": d_str,
            "scheduled_entry_date": d_str,
            "fill_date": d_str,
            "symbol": sym,
            "side": "SELL",
            "order_type": eff_order_type,
            "gtt_id": gtt["gtt_id"] if gtt else pos.get("gtt_id"),
            "source": pos.get("source", "AUTO"),
            "signal_date": pos["signal_date"],
            "shares": shares,
            "price": round(exit_px, 2),
            "gross_value": round(proceeds, 2),
            "charges": sell_chg["total"],
            "charges_breakdown": sell_chg,
            "status": "FILLED",
            "note": f"{reason} @ ₹{exit_px:.2f} (Net P&L ₹{net_pnl:+.2f})",
            "prev_52w_high": pos.get("prev_52w_high", 0.0),
            "breakout_pct": pos.get("breakout_pct", 0.0),
        })

        trade = {
            "trade_id": self._new_trade_id(),
            "symbol": sym,
            "name": pos.get("name", sym),
            "source": pos.get("source", "AUTO"),
            "status": "CLOSED",
            "breakout_date": pos["signal_date"],
            "signal_date": pos["signal_date"],
            "prev_52w_high": round(float(pos.get("prev_52w_high", 0.0)), 2),
            "breakout_pct": round(float(pos.get("breakout_pct", 0.0)), 2),
            "entry_order_id": pos["entry_order_id"],
            "exit_order_id": sell_order_id,
            "entry_date": pos["entry_date"],
            "entry_time": pos.get("entry_time") or ("15:30 IST" if pos.get("entry_mode") == "SIGNAL_CLOSE" else "09:15 IST"),
            "entry_price": round(entry_px, 2),
            "exit_date": d_str,
            "exit_time": exit_time,
            "exit_verified": False,
            "exit_bar_interval": None,
            "exit_eval_note": "",
            "exit_price": round(exit_px, 2),
            "shares": shares,
            "invested": round(invested, 2),
            "proceeds": round(proceeds, 2),
            "buy_charges": round(buy_charges, 2),
            "sell_charges": sell_chg["total"],
            "total_charges": total_charges,
            "gross_pnl": round(gross_pnl, 2),
            "net_pnl": round(net_pnl, 2),
            "pnl": round(net_pnl, 2),
            "gross_return_pct": round(gross_ret_pct, 2),
            "return_pct": round(ret_pct, 2),
            "max_gain_pct": round(max_gain_pct, 2),
            "holding_days": holding_trading_days,
            "calendar_days": cal_days,
            "tax_type": tax_type,
            "est_tax": round(est_tax, 2),
            "post_tax_pnl": round(post_tax_pnl, 2),
            "exit_reason": reason,
            "initial_sl": round(float(pos["initial_sl"]), 2),
            "tp_price": round(float(pos["tp_price"]), 2) if pos.get("tp_price") is not None else None,
            "final_sl": round(active_sl, 2),
            "sl_trail": sl_trail,
            "data_note": data_note,
        }
        self.closed_trades.append(trade)
        return trade

    def _record_equity_snapshot(self, ds: MarketDataStore, d_str: str) -> dict[str, Any]:
        open_val = self._compute_open_equity(ds, d_str)
        total_equity = self.cash + open_val
        if total_equity > self.peak_equity:
            self.peak_equity = total_equity
        dd = max(0.0, self.peak_equity - total_equity)
        dd_pct = (dd / self.peak_equity * 100.0) if self.peak_equity > 0 else 0.0
        if dd > self.max_drawdown:
            self.max_drawdown = dd
        if dd_pct > self.max_drawdown_pct:
            self.max_drawdown_pct = dd_pct

        realized_net = sum(float(t["net_pnl"]) for t in self.closed_trades)
        unrealized = 0.0
        for sym, pos in self.open_positions.items():
            sd = ds.symbols.get(sym)
            px = _last_close_on_or_before(sd, d_str, float(pos["entry_price"])) if sd else float(pos["entry_price"])
            unrealized += int(pos["shares"]) * px - float(pos["invested"]) - float(pos["buy_charges"])
        charges_cum = sum(float(o.get("charges", 0.0)) for o in self.orders if o.get("status") == "FILLED")

        snap = {
            "date": d_str,
            "equity": round(total_equity, 2),
            "cash": round(self.cash, 2),
            "deployed": round(open_val, 2),
            "drawdown_pct": round(-dd_pct, 2),
            "open_positions": len(self.open_positions),
            "realized_net_pnl": round(realized_net, 2),
            "unrealized_pnl": round(unrealized, 2),
            "charges_cum": round(charges_cum, 2),
        }
        if self.equity_curve and self.equity_curve[-1]["date"] == d_str:
            self.equity_curve[-1] = snap
        else:
            self.equity_curve.append(snap)
        return snap

    def _process_single_day(
        self,
        ds: MarketDataStore,
        d_idx: int,
        run_auto_signals: bool = True,
    ) -> dict[str, Any]:
        """Process one trading day following exact backtester execution order."""
        d_str = ds.all_dates[d_idx]
        cfg = self.config
        entry_mode = str(cfg["entry_price_mode"])
        exit_exec = str(cfg["exit_execution"])
        enable_tsl = bool(cfg["enable_trailing_sl"])
        tsl_pct = float(cfg["trailing_sl_pct"])
        tsl_act_pct = float(cfg["trailing_activation_pct"])
        trail_ref = str(cfg["trail_reference"])
        be_pct = float(cfg["breakeven_trigger_pct"])
        slip = float(cfg["slippage_pct"]) / 100.0

        fills = 0
        exits = 0
        new_signals = 0
        gtt_updates = 0

        # 1. Execute eligible PENDING BUY orders at today's Open
        pending = [
            o for o in self.orders
            if o["side"] == "BUY"
            and o["status"] == "PENDING"
            and (
                (o.get("scheduled_entry_date") and o["scheduled_entry_date"] <= d_str)
                or (not o.get("scheduled_entry_date") and o["signal_date"] < d_str)
            )
        ]
        # Manual orders first (user explicitly requested), then preserve rank order
        pending.sort(key=lambda o: (0 if o.get("source") == "MANUAL" else 1, o["order_id"]))

        for order in pending:
            sym = order["symbol"]
            sd = ds.symbols.get(sym)
            bar = _bar_on_date(sd, d_str) if sd else None
            if bar is None:
                # Stock didn't trade today (holiday/halt) — expire if past scheduled day? Leave pending if never traded, else reject
                if order.get("scheduled_entry_date") and order["scheduled_entry_date"] < d_str:
                    order["status"] = "REJECTED"
                    order["note"] = f"No OHLC bar on {d_str}"
                continue
            _, raw_o, _, _, _, _ = bar
            if self._fill_buy_order(ds, order, d_str, raw_o):
                fills += 1

        # 2. Check exits on all OPEN positions
        for sym in list(self.open_positions.keys()):
            pos = self.open_positions[sym]
            if entry_mode == "signal_close" and pos["entry_date"] == d_str:
                continue
            if pos.get("entry_mode") == "SIGNAL_CLOSE" and pos["entry_date"] == d_str:
                continue
            if pos.get("last_processed_date") == d_str:
                continue

            sd = ds.symbols.get(sym)
            bar = _bar_on_date(sd, d_str) if sd else None
            if bar is None:
                continue
            bar_pos, o, h, l, c, _ = bar

            active_sl = float(pos["active_sl"])
            tp_px = float(pos["tp_price"]) if pos.get("tp_price") is not None else math.inf
            exit_px: float | None = None
            reason = ""
            otype = ""

            if exit_exec == "intraday":
                if active_sl > 0 and l <= active_sl:
                    exit_px = min(o, active_sl) * (1.0 - slip)
                    reason = _classify_sl_reason(pos)
                    otype = reason.upper().replace(" ", "_")
                elif not math.isinf(tp_px) and h >= tp_px:
                    exit_px = max(o, tp_px) * (1.0 - slip)
                    reason = "Take Profit"
                    otype = "TAKE_PROFIT"
            else:
                if active_sl > 0 and c <= active_sl:
                    exit_px = c * (1.0 - slip)
                    reason = _classify_sl_reason(pos)
                    otype = reason.upper().replace(" ", "_")
                elif not math.isinf(tp_px) and c >= tp_px:
                    exit_px = c * (1.0 - slip)
                    reason = "Take Profit"
                    otype = "TAKE_PROFIT"

            if exit_px is not None:
                if exit_exec != "intraday":
                    exit_time_str = "15:30 IST"
                elif (reason == "Take Profit" and o >= tp_px) or (reason != "Take Profit" and active_sl > 0 and o <= active_sl):
                    exit_time_str = "09:15 IST"
                else:
                    exit_time_str = "Intraday"
                self._close_position(ds, sym, d_str, exit_px, reason, otype, bar_high=h, exit_time=exit_time_str)
                exits += 1
                continue

            # Surviving position: update peak, breakeven, trailing SL for next bar
            entry_px = float(pos["entry_price"])
            prev_active_sl = float(pos["active_sl"])
            ref_px = h if trail_ref == "high" else c
            peak_px = max(float(pos["peak_price"]), ref_px)
            pos["peak_price"] = round(peak_px, 4)

            if be_pct > 0 and peak_px >= entry_px * (1.0 + be_pct / 100.0):
                if entry_px > active_sl:
                    active_sl = entry_px

            tsl_activated = bool(pos["tsl_activated"])
            if enable_tsl and tsl_pct > 0:
                if not tsl_activated and peak_px >= entry_px * (1.0 + tsl_act_pct / 100.0):
                    tsl_activated = True
                if tsl_activated:
                    new_trail = peak_px * (1.0 - tsl_pct / 100.0)
                    if new_trail > active_sl:
                        active_sl = new_trail

            pos["tsl_activated"] = tsl_activated
            pos["active_sl"] = round(active_sl, 4)
            pos["last_processed_date"] = d_str
            if pos["entry_date"] in sd.date_to_pos:
                pos["holding_days"] = max(0, bar_pos - sd.date_to_pos[pos["entry_date"]])

            sl_trail = pos.setdefault("sl_trail", [])
            if active_sl > 0 and (not sl_trail or abs(sl_trail[-1][1] - round(active_sl, 2)) >= 0.01):
                sl_trail.append([d_str, round(active_sl, 2)])
            if self._sync_gtt_on_sl_change(pos, prev_active_sl, active_sl, d_str):
                gtt_updates += 1

        # 3. Evaluate today's strategy signals (if Auto-Trade is ON)
        if run_auto_signals and bool(cfg.get("auto_trade", True)):
            cands = self._get_day_candidates(ds, d_idx)
            pending_syms = {o["symbol"] for o in self.orders if o["side"] == "BUY" and o["status"] == "PENDING"}
            next_d = ds.all_dates[d_idx + 1] if d_idx + 1 < len(ds.all_dates) else None

            for c_info in cands:
                sym = c_info["symbol"]
                if sym in self.open_positions or sym in pending_syms:
                    continue
                if entry_mode == "signal_close":
                    order = {
                        "order_id": self._new_order_id(),
                        "created_date": d_str,
                        "scheduled_entry_date": d_str,
                        "fill_date": None,
                        "symbol": sym,
                        "side": "BUY",
                        "order_type": "SIGNAL_CLOSE",
                        "source": "AUTO",
                        "signal_date": d_str,
                        "shares": 0,
                        "price": c_info["close"],
                        "gross_value": 0.0,
                        "charges": 0.0,
                        "charges_breakdown": {},
                        "status": "PENDING",
                        "note": "Auto signal close entry",
                        "prev_52w_high": c_info["prev_52w_high"],
                        "breakout_pct": c_info["breakout_pct"],
                    }
                    self.orders.append(order)
                    if self._fill_buy_order(ds, order, d_str, c_info["close"]):
                        fills += 1
                        new_signals += 1
                else:
                    order = {
                        "order_id": self._new_order_id(),
                        "created_date": d_str,
                        "scheduled_entry_date": next_d,
                        "fill_date": None,
                        "symbol": sym,
                        "side": "BUY",
                        "order_type": "NEXT_OPEN",
                        "source": "AUTO",
                        "signal_date": d_str,
                        "shares": 0,
                        "price": None,
                        "gross_value": 0.0,
                        "charges": 0.0,
                        "charges_breakdown": {},
                        "status": "PENDING",
                        "note": f"Auto signal — queued for {next_d or 'next session'} Open",
                        "prev_52w_high": c_info["prev_52w_high"],
                        "breakout_pct": c_info["breakout_pct"],
                    }
                    self.orders.append(order)
                    pending_syms.add(sym)
                    new_signals += 1

        # 4. Record daily MTM equity snapshot
        self.current_date = d_str
        self._record_equity_snapshot(ds, d_str)
        return {"date": d_str, "fills": fills, "exits": exits, "new_signals": new_signals, "gtt_updates": gtt_updates}

    def reset(
        self,
        mode: str = "live",
        start_date: str | None = None,
        end_date: str | None = None,
        config_updates: dict[str, Any] | None = None,
        scan_initial_day: bool = True,
        data_store: MarketDataStore | None = None,
    ) -> dict[str, Any]:
        ds = data_store or store_mod.store
        with self._lock:
            new_cfg = self._merge_config(config_updates)
            if not ds.loaded or not ds.all_dates:
                eff_start = start_date
                eff_end = end_date
            elif mode == "replay":
                req_start = start_date or ds.all_dates[max(0, len(ds.all_dates) - 60)]
                s_i = max(0, min(len(ds.all_dates) - 1, bisect.bisect_left(ds.all_dates, req_start)))
                eff_start = ds.all_dates[s_i]
                if end_date:
                    e_i = max(s_i, min(len(ds.all_dates) - 1, bisect.bisect_right(ds.all_dates, end_date) - 1))
                    eff_end = ds.all_dates[e_i]
                else:
                    eff_end = ds.all_dates[-1]
            else:
                eff_start = ds.all_dates[-1]
                eff_end = None

            self._reset_fields(mode=mode, start_date=eff_start, end_date=eff_end, config=new_cfg)
            if ds.loaded and eff_start:
                if mode == "replay" and scan_initial_day and eff_start in ds.date_to_gidx:
                    self._process_single_day(ds, ds.date_to_gidx[eff_start], run_auto_signals=True)
                else:
                    self._record_equity_snapshot(ds, eff_start)
            self.save()
            return self.get_state(data_store=ds)

    def step(
        self,
        steps: int = 1,
        to_date: str | None = None,
        data_store: MarketDataStore | None = None,
    ) -> dict[str, Any]:
        ds = data_store or store_mod.store
        if not ds.loaded or not ds.all_dates:
            return {"ok": False, "error": "No local market data loaded."}
        with self._lock:
            cur = self._ensure_current_date(ds)
            if not cur:
                return {"ok": False, "error": "No trading dates available."}
            cur_idx = bisect.bisect_right(ds.all_dates, cur) - 1
            max_idx = len(ds.all_dates) - 1
            if self.mode == "replay" and self.replay_end_date:
                max_idx = min(max_idx, max(cur_idx, bisect.bisect_right(ds.all_dates, self.replay_end_date) - 1))

            if to_date:
                target_idx = min(max_idx, bisect.bisect_right(ds.all_dates, to_date) - 1)
            else:
                target_idx = min(max_idx, cur_idx + max(1, int(steps)))

            events = []
            prev_closed_cnt = len(self.closed_trades)
            for d_idx in range(cur_idx + 1, target_idx + 1):
                events.append(self._process_single_day(ds, d_idx, run_auto_signals=True))

            new_trades = self.closed_trades[prev_closed_cnt:]
            if bool(self.config.get("verify_intraday_exits", True)) and self.config.get("exit_execution") == "intraday" and new_trades:
                self._evaluate_closed_trades_intraday_unlocked(
                    [t["trade_id"] for t in new_trades],
                    ds=ds,
                )

            self.save()
            state = self.get_state(data_store=ds)
            state["step_events"] = events
            state["days_advanced"] = len(events)
            return state

    def sync_live(self, data_store: MarketDataStore | None = None) -> dict[str, Any]:
        ds = data_store or store_mod.store
        if not ds.loaded or not ds.all_dates:
            return {"ok": False, "error": "No local market data loaded."}
        with self._lock:
            if not self.current_date:
                self.current_date = ds.all_dates[-1]
                self._process_single_day(ds, len(ds.all_dates) - 1, run_auto_signals=True)
                self.save()
                return self.get_state(data_store=ds)
            if self.mode == "replay":
                return self.step(to_date=self.replay_end_date or ds.all_dates[-1], data_store=ds)
            return self.step(to_date=ds.all_dates[-1], data_store=ds)

    def preview_manual_order(
        self,
        symbol: str,
        signal_date: str | None = None,
        data_store: MarketDataStore | None = None,
    ) -> dict[str, Any]:
        ds = data_store or store_mod.store
        sym = symbol.strip().upper()
        sd = ds.symbols.get(sym)
        if not ds.loaded or sd is None:
            return {"ok": False, "error": f"Symbol '{sym}' not found in local market data."}

        cur = self._ensure_current_date(ds) or ds.all_dates[-1]
        sig_d = signal_date or cur
        next_d = _next_trading_date_after(ds.all_dates, sig_d)
        est_px = None
        est_source = "Estimated from last close"
        if next_d and next_d in sd.date_to_pos:
            est_px = float(sd.open[sd.date_to_pos[next_d]])
            est_source = f"{next_d} Open"
        elif sig_d in sd.date_to_pos:
            est_px = float(sd.close[sd.date_to_pos[sig_d]])
            est_source = f"{sig_d} Close (est. for next Open)"
        else:
            est_px = _last_close_on_or_before(sd, cur, 0.0)

        avail_cap, target_alloc = self._target_allocation(ds, cur)
        slip = float(self.config["slippage_pct"]) / 100.0
        eff_px = est_px * (1.0 + slip) if est_px and est_px > 0 else 0.0
        shares, invested, buy_chg = self._size_position_with_charges(avail_cap, target_alloc, eff_px)
        est_sell_chg = calculate_order_charges(invested, "SELL", self.config["charges"]) if invested > 0 else calculate_order_charges(0.0, "SELL", self.config["charges"])

        sl_pct = float(self.config["stop_loss_pct"])
        tp_pct = float(self.config["take_profit_pct"])
        init_sl = eff_px * (1.0 - sl_pct / 100.0) if (eff_px > 0 and sl_pct > 0) else 0.0
        tp_px = eff_px * (1.0 + tp_pct / 100.0) if (eff_px > 0 and tp_pct > 0) else None

        can_simulate = bool(next_d and next_d <= (ds.all_dates[-1] if ds.all_dates else ""))
        already_open = sym in self.open_positions
        already_pending = any(o["symbol"] == sym and o["side"] == "BUY" and o["status"] == "PENDING" for o in self.orders)

        return {
            "ok": True,
            "symbol": sym,
            "name": sd.name,
            "signal_date": sig_d,
            "paper_current_date": cur,
            "paper_mode": self.mode,
            "scheduled_entry_date": next_d,
            "estimated_price": round(eff_px, 2),
            "price_source": est_source,
            "target_alloc": round(target_alloc, 2),
            "available_cash": round(avail_cap, 2),
            "shares": shares,
            "invested": round(invested, 2),
            "est_buy_charges": buy_chg,
            "est_sell_charges_at_entry": est_sell_chg,
            "initial_sl": round(init_sl, 2),
            "tp_price": round(tp_px, 2) if tp_px is not None else None,
            "can_simulate_from_signal": can_simulate,
            "already_open": already_open,
            "already_pending": already_pending,
            "open_count": len(self.open_positions),
            "max_open_positions": int(self.config["max_open_positions"]),
            "config_snapshot": {
                "strategy": self.config["strategy"],
                "stop_loss_pct": sl_pct,
                "take_profit_pct": tp_pct,
                "enable_trailing_sl": bool(self.config["enable_trailing_sl"]),
                "trailing_sl_pct": float(self.config["trailing_sl_pct"]),
                "trailing_activation_pct": float(self.config["trailing_activation_pct"]),
                "trail_reference": self.config["trail_reference"],
                "exit_execution": self.config["exit_execution"],
                "breakeven_trigger_pct": float(self.config["breakeven_trigger_pct"]),
            },
        }

    def place_manual_order(
        self,
        symbol: str,
        signal_date: str | None = None,
        entry_action: str = "queue",  # "queue" | "simulate_from_signal" | "replay_from_signal"
        prev_52w_high: float = 0.0,
        breakout_pct: float = 0.0,
        auto_trade_in_replay: bool = False,
        config_updates: dict[str, Any] | None = None,
        data_store: MarketDataStore | None = None,
    ) -> dict[str, Any]:
        """
        Place a manual paper BUY order for a symbol:
        - queue: queues PENDING order for next trading day Open after current paper date.
        - simulate_from_signal: fills at signal_date+1 Open and walks SL/TSL/TP through current date (or latest DB date).
        - replay_from_signal: starts fresh Replay Mode at signal_date with this order queued for step-by-step playback!
        """
        ds = data_store or store_mod.store
        if not ds.loaded or not ds.all_dates:
            return {"ok": False, "error": "No local market data loaded."}
        sym = symbol.strip().upper()
        sd = ds.symbols.get(sym)
        if sd is None:
            return {"ok": False, "error": f"Symbol '{sym}' not found in local market data."}

        with self._lock:
            if config_updates:
                self.config = self._merge_config(config_updates)
                self._invalidate_signal_cache()

            cur = self._ensure_current_date(ds) or ds.all_dates[-1]
            sig_d = signal_date or cur

            if entry_action == "replay_from_signal":
                rep_cfg = copy.deepcopy(self.config)
                rep_cfg["auto_trade"] = bool(auto_trade_in_replay)
                s_i = max(0, min(len(ds.all_dates) - 1, bisect.bisect_left(ds.all_dates, sig_d)))
                eff_sig = ds.all_dates[s_i]
                next_d = ds.all_dates[s_i + 1] if s_i + 1 < len(ds.all_dates) else None
                self._reset_fields(mode="replay", start_date=eff_sig, end_date=ds.all_dates[-1], config=rep_cfg)
                order = {
                    "order_id": self._new_order_id(),
                    "created_date": eff_sig,
                    "scheduled_entry_date": next_d,
                    "fill_date": None,
                    "symbol": sym,
                    "side": "BUY",
                    "order_type": "NEXT_OPEN",
                    "source": "MANUAL",
                    "signal_date": eff_sig,
                    "shares": 0,
                    "price": None,
                    "gross_value": 0.0,
                    "charges": 0.0,
                    "charges_breakdown": {},
                    "status": "PENDING",
                    "note": f"Manual replay order — queued for {next_d or 'next session'} Open",
                    "prev_52w_high": float(prev_52w_high or 0.0),
                    "breakout_pct": float(breakout_pct or 0.0),
                }
                self.orders.append(order)
                self._record_equity_snapshot(ds, eff_sig)
                self.save()
                st = self.get_state(data_store=ds)
                st["placed_order"] = order
                st["message"] = f"Replay started at {eff_sig}. {sym} queued for {next_d or 'next session'} Open — click Next Day to execute!"
                return st

            if sym in self.open_positions:
                return {"ok": False, "error": f"{sym} already has an OPEN paper position."}
            if any(o["symbol"] == sym and o["side"] == "BUY" and o["status"] == "PENDING" for o in self.orders):
                return {"ok": False, "error": f"{sym} already has a PENDING paper BUY order."}

            if entry_action == "simulate_from_signal":
                next_d = _next_trading_date_after(ds.all_dates, sig_d)
                if not next_d or next_d not in sd.date_to_pos:
                    return {"ok": False, "error": f"No next trading day Open data after {sig_d} for {sym}."}
                entry_idx = sd.date_to_pos[next_d]
                raw_open = float(sd.open[entry_idx])
                order = {
                    "order_id": self._new_order_id(),
                    "created_date": sig_d,
                    "scheduled_entry_date": next_d,
                    "fill_date": None,
                    "symbol": sym,
                    "side": "BUY",
                    "order_type": "NEXT_OPEN",
                    "source": "MANUAL",
                    "signal_date": sig_d,
                    "shares": 0,
                    "price": None,
                    "gross_value": 0.0,
                    "charges": 0.0,
                    "charges_breakdown": {},
                    "status": "PENDING",
                    "note": f"Manual signal entry ({sig_d})",
                    "prev_52w_high": float(prev_52w_high or 0.0),
                    "breakout_pct": float(breakout_pct or 0.0),
                }
                self.orders.append(order)
                filled = self._fill_buy_order(ds, order, next_d, raw_open)
                if not filled:
                    self.save()
                    return {"ok": False, "error": order.get("note") or "Order could not be filled."}

                # Walk this position bar-by-bar from entry date through max(current_date, next_d) up to latest DB date
                end_d = ds.all_dates[-1] if self.mode == "live" else max(cur, next_d)
                end_g = bisect.bisect_right(ds.all_dates, end_d) - 1
                start_g = bisect.bisect_left(ds.all_dates, next_d)
                cfg = self.config
                exit_exec = str(cfg["exit_execution"])
                enable_tsl = bool(cfg["enable_trailing_sl"])
                tsl_pct = float(cfg["trailing_sl_pct"])
                tsl_act_pct = float(cfg["trailing_activation_pct"])
                trail_ref = str(cfg["trail_reference"])
                be_pct = float(cfg["breakeven_trigger_pct"])
                slip = float(cfg["slippage_pct"]) / 100.0

                for g_i in range(start_g, end_g + 1):
                    if sym not in self.open_positions:
                        break
                    d_step = ds.all_dates[g_i]
                    bar = _bar_on_date(sd, d_step)
                    if bar is None:
                        continue
                    bar_pos, o, h, l, c, _ = bar
                    pos = self.open_positions[sym]
                    active_sl = float(pos["active_sl"])
                    tp_px = float(pos["tp_price"]) if pos.get("tp_price") is not None else math.inf
                    exit_px = None
                    reason = ""
                    otype = ""
                    if exit_exec == "intraday":
                        if active_sl > 0 and l <= active_sl:
                            exit_px = min(o, active_sl) * (1.0 - slip)
                            reason = _classify_sl_reason(pos)
                            otype = reason.upper().replace(" ", "_")
                        elif not math.isinf(tp_px) and h >= tp_px:
                            exit_px = max(o, tp_px) * (1.0 - slip)
                            reason = "Take Profit"
                            otype = "TAKE_PROFIT"
                    else:
                        if active_sl > 0 and c <= active_sl:
                            exit_px = c * (1.0 - slip)
                            reason = _classify_sl_reason(pos)
                            otype = reason.upper().replace(" ", "_")
                        elif not math.isinf(tp_px) and c >= tp_px:
                            exit_px = c * (1.0 - slip)
                            reason = "Take Profit"
                            otype = "TAKE_PROFIT"

                    if exit_px is not None:
                        if exit_exec != "intraday":
                            ex_time = "15:30 IST"
                        elif (reason == "Take Profit" and o >= tp_px) or (reason != "Take Profit" and active_sl > 0 and o <= active_sl):
                            ex_time = "09:15 IST"
                        else:
                            ex_time = "Intraday"
                        self._close_position(ds, sym, d_step, exit_px, reason, otype, bar_high=h, exit_time=ex_time)
                        break

                    entry_px = float(pos["entry_price"])
                    prev_active_sl = float(pos["active_sl"])
                    ref_px = h if trail_ref == "high" else c
                    peak_px = max(float(pos["peak_price"]), ref_px)
                    pos["peak_price"] = round(peak_px, 4)
                    if be_pct > 0 and peak_px >= entry_px * (1.0 + be_pct / 100.0):
                        if entry_px > active_sl:
                            active_sl = entry_px
                    tsl_activated = bool(pos["tsl_activated"])
                    if enable_tsl and tsl_pct > 0:
                        if not tsl_activated and peak_px >= entry_px * (1.0 + tsl_act_pct / 100.0):
                            tsl_activated = True
                        if tsl_activated:
                            new_trail = peak_px * (1.0 - tsl_pct / 100.0)
                            if new_trail > active_sl:
                                active_sl = new_trail
                    pos["tsl_activated"] = tsl_activated
                    pos["active_sl"] = round(active_sl, 4)
                    pos["last_processed_date"] = d_step
                    pos["holding_days"] = max(0, bar_pos - entry_idx)
                    sl_trail = pos.setdefault("sl_trail", [])
                    if active_sl > 0 and (not sl_trail or abs(sl_trail[-1][1] - round(active_sl, 2)) >= 0.01):
                        sl_trail.append([d_step, round(active_sl, 2)])
                    self._sync_gtt_on_sl_change(pos, prev_active_sl, active_sl, d_step)

                self._record_equity_snapshot(ds, max(cur, end_d if self.mode == "live" else cur))
                if (
                    bool(self.config.get("verify_intraday_exits", True))
                    and self.config.get("exit_execution") == "intraday"
                    and sym not in self.open_positions
                    and self.closed_trades
                    and self.closed_trades[-1]["symbol"] == sym
                ):
                    self._evaluate_closed_trades_intraday_unlocked([self.closed_trades[-1]["trade_id"]], ds=ds)
                self.save()
                st = self.get_state(data_store=ds)
                st["placed_order"] = order
                st["message"] = (
                    f"{sym} simulated from {sig_d} → entered {next_d} @ ₹{order['price']:.2f}"
                    + (f" (still OPEN)" if sym in self.open_positions else f" (CLOSED — {self.closed_trades[-1]['exit_reason']} on {self.closed_trades[-1]['exit_date']})")
                )
                return st

            # Default: "queue" for next market Open after current paper date
            next_d = _next_trading_date_after(ds.all_dates, max(cur, sig_d))
            order = {
                "order_id": self._new_order_id(),
                "created_date": cur,
                "scheduled_entry_date": next_d,
                "fill_date": None,
                "symbol": sym,
                "side": "BUY",
                "order_type": "NEXT_OPEN",
                "source": "MANUAL",
                "signal_date": sig_d,
                "shares": 0,
                "price": None,
                "gross_value": 0.0,
                "charges": 0.0,
                "charges_breakdown": {},
                "status": "PENDING",
                "note": f"Manual order — queued for {next_d or 'next session'} Open",
                "prev_52w_high": float(prev_52w_high or 0.0),
                "breakout_pct": float(breakout_pct or 0.0),
            }
            self.orders.append(order)
            self.save()
            st = self.get_state(data_store=ds)
            st["placed_order"] = order
            st["message"] = f"{sym} queued for {next_d or 'next trading session'} Open."
            return st

    def cancel_order(self, order_id: str, data_store: MarketDataStore | None = None) -> dict[str, Any]:
        ds = data_store or store_mod.store
        with self._lock:
            for o in self.orders:
                if o["order_id"] == order_id:
                    if o["status"] != "PENDING":
                        return {"ok": False, "error": f"Order {order_id} is already {o['status']}."}
                    o["status"] = "CANCELLED"
                    o["note"] = (o.get("note") or "") + " · Cancelled manually"
                    self.save()
                    return self.get_state(data_store=ds)
            return {"ok": False, "error": f"Order '{order_id}' not found."}

    def _evaluate_closed_trades_intraday_unlocked(
        self,
        trade_ids: list[str] | None = None,
        ds: MarketDataStore | None = None,
        fetcher: Any = None,
        force: bool = False,
        reference_date: datetime | None = None,
    ) -> dict[str, int]:
        """Evaluate closed intraday exits using real 1m/5m bars and reconcile cash/orders/GTTs."""
        target_set = set(trade_ids) if trade_ids is not None else None
        slip = float(self.config.get("slippage_pct", 0.0)) / 100.0
        tasks: list[dict[str, Any]] = []

        for t in self.closed_trades:
            if target_set is not None and t["trade_id"] not in target_set:
                continue
            if t.get("exit_reason") == "Manual Exit":
                continue
            if not force and t.get("exit_verified"):
                continue
            if t.get("exit_time") == "15:30 IST" and str(self.config.get("exit_execution")) == "close":
                continue
            sym = t["symbol"]
            ex_d = t["exit_date"]
            sd = ds.symbols.get(sym) if ds and ds.loaded else None
            bar = _bar_on_date(sd, ex_d) if sd else None
            d_open = bar[1] if bar else None
            d_high = bar[2] if bar else None
            d_low = bar[3] if bar else None
            active_sl = float(t.get("final_sl") or t.get("initial_sl") or 0.0)
            tp_px = t.get("tp_price")
            reason_hint = t.get("exit_reason") or "Stop Loss"
            tasks.append({
                "trade_id": t["trade_id"],
                "symbol": sym,
                "exit_date": ex_d,
                "active_sl": active_sl,
                "tp_price": tp_px,
                "d_open": d_open,
                "d_low": d_low,
                "d_high": d_high,
                "reason_hint": reason_hint,
            })

        if not tasks:
            return {"evaluated": 0, "verified": 0, "refined": 0}

        def _worker(task: dict[str, Any]) -> tuple[str, dict[str, Any]]:
            res = evaluate_intraday_exit(
                symbol=task["symbol"],
                exit_date=task["exit_date"],
                active_sl=task["active_sl"],
                tp_price=task["tp_price"],
                daily_open=task["d_open"],
                daily_low=task["d_low"],
                daily_high=task["d_high"],
                slip=slip,
                reason_hint=task["reason_hint"],
                fetcher=fetcher,
                reference_date=reference_date,
            )
            return task["trade_id"], res

        results: dict[str, dict[str, Any]] = {}
        max_w = min(8, len(tasks))
        if fetcher is not None or len(tasks) == 1:
            for tk in tasks:
                tid, r = _worker(tk)
                results[tid] = r
        else:
            with ThreadPoolExecutor(max_workers=max_w) as pool:
                for tid, r in pool.map(_worker, tasks):
                    results[tid] = r

        verified_cnt = 0
        refined_cnt = 0
        for t in self.closed_trades:
            ev = results.get(t["trade_id"])
            if not ev:
                continue
            t["exit_eval_note"] = ev.get("eval_note") or ""
            if ev.get("interval"):
                t["exit_bar_interval"] = ev["interval"]
            if not ev.get("verified"):
                continue

            verified_cnt += 1
            t["exit_verified"] = True
            if ev.get("exit_time"):
                t["exit_time"] = ev["exit_time"]

            new_px = ev.get("exit_price")
            new_reason = ev.get("exit_reason") or t["exit_reason"]
            old_px = float(t["exit_price"])
            if new_px is not None and (abs(float(new_px) - old_px) >= 0.01 or new_reason != t["exit_reason"]):
                refined_cnt += 1
                shares = int(t["shares"])
                invested = float(t["invested"])
                buy_chg = float(t["buy_charges"])
                old_proceeds = float(t["proceeds"])
                old_sell_chg = float(t["sell_charges"])

                new_px_f = float(new_px)
                new_proceeds = shares * new_px_f
                new_sell_chg = calculate_order_charges(new_proceeds, "SELL", self.config["charges"])
                self.cash += (new_proceeds - new_sell_chg["total"]) - (old_proceeds - old_sell_chg)

                total_charges = round(buy_chg + new_sell_chg["total"], 2)
                gross_pnl = new_proceeds - invested
                net_pnl = gross_pnl - total_charges
                ret_pct = (net_pnl / invested * 100.0) if invested > 0 else 0.0
                gross_ret_pct = (gross_pnl / invested * 100.0) if invested > 0 else 0.0
                tax_rate = (
                    float(self.config["charges"].get("ltcg_tax_pct", 12.5))
                    if t.get("tax_type") == "LTCG"
                    else float(self.config["charges"].get("stcg_tax_pct", 20.0))
                )
                est_tax = max(0.0, net_pnl) * (tax_rate / 100.0)
                post_tax_pnl = net_pnl - est_tax

                t["exit_price"] = round(new_px_f, 2)
                t["proceeds"] = round(new_proceeds, 2)
                t["sell_charges"] = new_sell_chg["total"]
                t["total_charges"] = total_charges
                t["gross_pnl"] = round(gross_pnl, 2)
                t["net_pnl"] = round(net_pnl, 2)
                t["pnl"] = round(net_pnl, 2)
                t["gross_return_pct"] = round(gross_ret_pct, 2)
                t["return_pct"] = round(ret_pct, 2)
                t["est_tax"] = round(est_tax, 2)
                t["post_tax_pnl"] = round(post_tax_pnl, 2)
                t["exit_reason"] = new_reason

                # Sync matching SELL order and triggered GTT record
                for o in self.orders:
                    if o.get("order_id") == t.get("exit_order_id"):
                        o["price"] = round(new_px_f, 2)
                        o["gross_value"] = round(new_proceeds, 2)
                        o["charges"] = new_sell_chg["total"]
                        o["charges_breakdown"] = new_sell_chg
                        o["note"] = f"{new_reason} @ ₹{new_px_f:.2f} ({t['exit_time']}) · Net ₹{net_pnl:+.2f}"
                        if o.get("gtt_id"):
                            for g in self.gtt_orders:
                                if g.get("gtt_id") == o["gtt_id"]:
                                    g["triggered_price"] = round(new_px_f, 2)
                                    g["trigger_reason"] = new_reason
                                    break
                        break

        if refined_cnt > 0 and ds is not None and self.current_date:
            self._record_equity_snapshot(ds, self.current_date)
        return {"evaluated": len(tasks), "verified": verified_cnt, "refined": refined_cnt}

    def evaluate_intraday_exits(
        self,
        trade_ids: list[str] | None = None,
        force: bool = False,
        fetcher: Any = None,
        reference_date: datetime | None = None,
        data_store: MarketDataStore | None = None,
    ) -> dict[str, Any]:
        ds = data_store or store_mod.store
        with self._lock:
            stats = self._evaluate_closed_trades_intraday_unlocked(
                trade_ids=trade_ids,
                ds=ds,
                fetcher=fetcher,
                force=force,
                reference_date=reference_date,
            )
            if stats["evaluated"] > 0:
                self.save()
            st = self.get_state(data_store=ds)
            st["intraday_eval_stats"] = stats
            st["message"] = (
                f"Evaluated {stats['evaluated']} trade(s): {stats['verified']} verified with intraday bars"
                + (f", {stats['refined']} exit price/reason refined." if stats["refined"] else ".")
            )
            return st

    def close_position_manual(self, symbol: str, data_store: MarketDataStore | None = None) -> dict[str, Any]:
        ds = data_store or store_mod.store
        sym = symbol.strip().upper()
        with self._lock:
            if sym not in self.open_positions:
                return {"ok": False, "error": f"No open position found for '{sym}'."}
            cur = self._ensure_current_date(ds)
            if not cur:
                return {"ok": False, "error": "No local market data loaded."}
            sd = ds.symbols.get(sym)
            pos = self.open_positions[sym]
            raw_px = _last_close_on_or_before(sd, cur, float(pos["entry_price"])) if sd else float(pos["entry_price"])
            slip = float(self.config["slippage_pct"]) / 100.0
            exit_px = raw_px * (1.0 - slip)
            bar = _bar_on_date(sd, cur) if sd else None
            closed_trade = self._close_position(ds, sym, cur, exit_px, "Manual Exit", "MANUAL_EXIT", bar_high=bar[2] if bar else raw_px)
            if self.mode == "live":
                try:
                    dhan_mod.dhan_engine.on_paper_manual_close(
                        sym,
                        int(pos["shares"]),
                        exit_px,
                        paper_gtt_id=pos.get("gtt_id"),
                    )
                except Exception as exc:
                    logger.warning("Dhan mirror on manual close failed: %s", exc)
            self._record_equity_snapshot(ds, cur)
            self.save()
            return self.get_state(data_store=ds)

    def get_state(self, data_store: MarketDataStore | None = None) -> dict[str, Any]:
        ds = data_store or store_mod.store
        with self._lock:
            cur = self._ensure_current_date(ds) if ds.loaded else self.current_date
            prev_d = _prev_trading_date_before(ds.all_dates, cur) if (ds.loaded and cur) else None
            next_d = _next_trading_date_after(ds.all_dates, cur) if (ds.loaded and cur) else None
            if self.mode == "replay" and self.replay_end_date and next_d and next_d > self.replay_end_date:
                next_d = None

            open_rows: list[dict[str, Any]] = []
            open_mtm_val = 0.0
            unrealized_gross = 0.0
            unrealized_net_est = 0.0
            for sym, pos in self.open_positions.items():
                sd = ds.symbols.get(sym) if ds.loaded else None
                entry_px = float(pos["entry_price"])
                ltp = _last_close_on_or_before(sd, cur, entry_px) if (sd and cur) else entry_px
                shares = int(pos["shares"])
                invested = float(pos["invested"])
                buy_chg = float(pos["buy_charges"])
                cur_val = shares * ltp
                open_mtm_val += cur_val
                g_pnl = cur_val - invested
                n_pnl = g_pnl - buy_chg
                unrealized_gross += g_pnl
                unrealized_net_est += n_pnl
                ret_pct = (n_pnl / invested * 100.0) if invested > 0 else 0.0
                active_sl = float(pos["active_sl"])
                dist_sl_pct = ((ltp - active_sl) / ltp * 100.0) if (ltp > 0 and active_sl > 0) else None
                max_gain = ((float(pos["peak_price"]) - entry_px) / entry_px * 100.0) if entry_px > 0 else 0.0
                open_rows.append({
                    **pos,
                    "ltp": round(ltp, 2),
                    "current_value": round(cur_val, 2),
                    "unrealized_gross_pnl": round(g_pnl, 2),
                    "unrealized_pnl": round(n_pnl, 2),
                    "return_pct": round(ret_pct, 2),
                    "dist_to_sl_pct": round(dist_sl_pct, 2) if dist_sl_pct is not None else None,
                    "max_gain_pct": round(max_gain, 2),
                })

            open_rows.sort(key=lambda r: r["entry_date"], reverse=True)

            total_equity = self.cash + open_mtm_val
            total_pnl_net = total_equity - self.initial_capital
            total_ret_pct = (total_pnl_net / self.initial_capital * 100.0) if self.initial_capital > 0 else 0.0

            realized_gross = sum(float(t["gross_pnl"]) for t in self.closed_trades)
            realized_net = sum(float(t["net_pnl"]) for t in self.closed_trades)
            total_charges = sum(float(o.get("charges", 0.0)) for o in self.orders if o.get("status") == "FILLED")
            buy_charges_total = sum(float(o.get("charges", 0.0)) for o in self.orders if o.get("status") == "FILLED" and o.get("side") == "BUY")
            sell_charges_total = sum(float(o.get("charges", 0.0)) for o in self.orders if o.get("status") == "FILLED" and o.get("side") == "SELL")

            wins = [t for t in self.closed_trades if t["net_pnl"] > 0]
            losses = [t for t in self.closed_trades if t["net_pnl"] <= 0]
            n_closed = len(self.closed_trades)
            win_rate = (len(wins) / n_closed * 100.0) if n_closed > 0 else 0.0
            gross_win = sum(float(t["net_pnl"]) for t in wins)
            gross_loss = abs(sum(float(t["net_pnl"]) for t in losses))
            profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (99.9 if gross_win > 0 else 0.0)
            avg_hold = float(np.mean([t["holding_days"] for t in self.closed_trades])) if self.closed_trades else 0.0

            pending_orders = [o for o in self.orders if o["status"] == "PENDING"]
            active_gtts = [g for g in self.gtt_orders if g.get("status") == "ACTIVE"]
            period_stats = compute_period_analytics(
                self.closed_trades,
                self.equity_curve,
                self.initial_capital,
                self.config["charges"],
            )
            total_tax = float(period_stats["tax_summary"]["total_tax"])
            post_tax_equity = total_equity - total_tax
            post_tax_pnl = total_pnl_net - total_tax

            return {
                "ok": True,
                "mode": self.mode,
                "config": self.config,
                "current_date": cur,
                "replay_start_date": self.replay_start_date,
                "replay_end_date": self.replay_end_date,
                "prev_date": prev_d,
                "next_date": next_d,
                "db_min_date": ds.all_dates[0] if (ds.loaded and ds.all_dates) else None,
                "db_max_date": ds.all_dates[-1] if (ds.loaded and ds.all_dates) else None,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
                "summary": {
                    "initial_capital": round(self.initial_capital, 2),
                    "total_equity": round(total_equity, 2),
                    "post_tax_equity": round(post_tax_equity, 2),
                    "cash": round(self.cash, 2),
                    "deployed": round(open_mtm_val, 2),
                    "total_pnl": round(total_pnl_net, 2),
                    "post_tax_pnl": round(post_tax_pnl, 2),
                    "total_return_pct": round(total_ret_pct, 2),
                    "post_tax_return_pct": round((post_tax_pnl / self.initial_capital * 100.0) if self.initial_capital > 0 else 0.0, 2),
                    "realized_gross_pnl": round(realized_gross, 2),
                    "realized_net_pnl": round(realized_net, 2),
                    "unrealized_gross_pnl": round(unrealized_gross, 2),
                    "unrealized_pnl": round(unrealized_net_est, 2),
                    "total_charges": round(total_charges, 2),
                    "buy_charges": round(buy_charges_total, 2),
                    "sell_charges": round(sell_charges_total, 2),
                    "total_tax": round(total_tax, 2),
                    "stcg_tax": period_stats["tax_summary"]["stcg_tax"],
                    "ltcg_tax": period_stats["tax_summary"]["ltcg_tax"],
                    "open_positions": len(open_rows),
                    "max_open_positions": int(self.config["max_open_positions"]),
                    "pending_orders": len(pending_orders),
                    "total_orders": len(self.orders),
                    "active_gtts": len(active_gtts),
                    "total_gtts": len(self.gtt_orders),
                    "gtt_pushes": len(self.gtt_push_log),
                    "closed_trades": n_closed,
                    "wins": len(wins),
                    "losses": len(losses),
                    "win_rate_pct": round(win_rate, 2),
                    "profit_factor": round(profit_factor, 2),
                    "avg_holding_days": round(avg_hold, 1),
                    "max_drawdown": round(self.max_drawdown, 2),
                    "max_drawdown_pct": round(self.max_drawdown_pct, 2),
                },
                "open_positions": open_rows,
                "orders": list(reversed(self.orders)),
                "gtt_orders": list(reversed(self.gtt_orders)),
                "gtt_push_log": list(reversed(self.gtt_push_log[-200:])),
                "closed_trades": list(reversed(self.closed_trades)),
                "equity_curve": self.equity_curve,
                "monthly": period_stats["monthly"],
                "calendar_yearly": period_stats["calendar_yearly"],
                "financial_yearly": period_stats["financial_yearly"],
                "tax_summary": period_stats["tax_summary"],
                "active_symbols": {
                    "open": sorted(self.open_positions.keys()),
                    "pending": sorted({o["symbol"] for o in pending_orders}),
                },
            }


paper_engine = PaperTradingEngine()
