from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app.paper_trader as pt_mod
import app.store as store_mod
import app.universe as uni_mod
from app.config import DEFAULT_PAPER_CHARGES
from app.paper_trader import (
    PaperTradingEngine,
    calculate_order_charges,
    compute_period_analytics,
)
from app.store import MarketDataStore


def _make_paper_store(tmp_path: Path, monkeypatch) -> MarketDataStore:
    """Create a controlled synthetic dataset covering Dec 2026 replay, same-day exit, TSL runner & STCG/LTCG."""
    dates = pd.bdate_range("2025-01-01", "2026-12-18", freq="B")
    rows = []

    # 1. SAMEDAY_SL: signals on 2026-12-11, enters 2026-12-14 Open (100), drops to Close 80 on 2026-12-14 -> closes SAME DAY on SL!
    for d in dates:
        ds = d.strftime("%Y-%m-%d")
        if ds == "2026-12-14":
            o, h, l, c = 100.0, 101.0, 79.0, 80.0
        elif ds > "2026-12-14":
            o, h, l, c = 80.0, 82.0, 78.0, 81.0
        elif ds == "2026-12-11":
            o, h, l, c = 90.0, 99.0, 89.0, 98.0
        else:
            o, h, l, c = 90.0, 91.0, 89.0, 90.0
        rows.append({"symbol": "SAMEDAY_SL", "date": d, "open": o, "high": h, "low": l, "close": c, "volume": 100000})

    # 2. TSL_WIN: signals on 2026-12-11, enters 2026-12-14 Open (611.80), spikes High to 718 (+17.36%) on Dec 16, closes 645.10 on Dec 18 -> TSL 10%@12% triggers!
    for d in dates:
        ds = d.strftime("%Y-%m-%d")
        if ds == "2026-12-11":
            o, h, l, c = 590.0, 610.0, 588.0, 608.0
        elif ds == "2026-12-14":
            o, h, l, c = 611.8, 630.0, 610.0, 628.0
        elif ds == "2026-12-15":
            o, h, l, c = 630.0, 680.0, 628.0, 675.0
        elif ds == "2026-12-16":
            o, h, l, c = 676.0, 718.0, 670.0, 710.0  # +17.36% peak -> 10% TSL = 646.20
        elif ds == "2026-12-17":
            o, h, l, c = 705.0, 710.0, 660.0, 665.0
        elif ds == "2026-12-18":
            o, h, l, c = 660.0, 662.0, 640.0, 645.1  # Close 645.10 <= 646.20 -> Trailing SL!
        else:
            o, h, l, c = 580.0, 585.0, 575.0, 580.0
        rows.append({"symbol": "TSL_WIN", "date": d, "open": o, "high": h, "low": l, "close": c, "volume": 150000})

    # 3. AUTO_MTF: cleanly crosses D/W/M 9-SMA(High) on 2026-12-11 (-6) for Auto-Trade replay test
    n = len(dates)
    px = np.full(n, 220.0)
    px[: int(n * 0.6)] = 230.0
    px[int(n * 0.6) : -6] = 175.0
    px[-6:] = np.array([232.0, 235.0, 240.0, 250.0, 260.0, 270.0])  # Dec 11, Dec 14..18
    for i, d in enumerate(dates):
        c = float(px[i])
        rows.append({"symbol": "AUTO_MTF", "date": d, "open": c - 1.0, "high": c + 2.0, "low": c - 2.0, "close": c, "volume": 200000})

    ohlcv_p = tmp_path / "ohlcv.parquet"
    pd.DataFrame(rows).to_parquet(ohlcv_p, index=False)

    meta_p = tmp_path / "metadata.parquet"
    pd.DataFrame([
        {"symbol": "SAMEDAY_SL", "name": "SameDay SL Ltd", "sector": "IT", "market_cap_cr": 1500.0},
        {"symbol": "TSL_WIN", "name": "TSL Winner Ltd", "sector": "Engg", "market_cap_cr": 7491.1},
        {"symbol": "AUTO_MTF", "name": "Auto MTF Ltd", "sector": "Auto", "market_cap_cr": 3000.0},
    ]).to_parquet(meta_p, index=False)

    uni_p = tmp_path / "universes.json"
    uni_p.write_text(
        json.dumps({"universes": {"NIFTY_500": ["SAMEDAY_SL", "TSL_WIN", "AUTO_MTF"]}}),
        encoding="utf-8",
    )
    cm_p = tmp_path / "cache_meta.json"
    cm_p.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(store_mod, "OHLCV_FILE", ohlcv_p)
    monkeypatch.setattr(store_mod, "METADATA_FILE", meta_p)
    monkeypatch.setattr(store_mod, "CACHE_META_FILE", cm_p)
    monkeypatch.setattr(uni_mod, "UNIVERSES_FILE", uni_p)

    ds = MarketDataStore()
    ds.reload()
    return ds


def test_indian_nse_delivery_charges_calculation():
    buy = calculate_order_charges(10000.0, "BUY", DEFAULT_PAPER_CHARGES)
    assert buy["brokerage"] == 0.0
    assert buy["stt"] == 10.0          # 0.1%
    assert buy["stamp_duty"] == 1.5    # 0.015%
    assert buy["dp_charge"] == 0.0
    assert buy["exchange_txn"] == 0.3
    assert buy["sebi"] == 0.01
    assert buy["total"] == round(buy["brokerage"] + buy["stt"] + buy["exchange_txn"] + buy["sebi"] + buy["stamp_duty"] + buy["gst"] + buy["dp_charge"], 2)

    sell = calculate_order_charges(10000.0, "SELL", DEFAULT_PAPER_CHARGES)
    assert sell["brokerage"] == 0.0
    assert sell["stt"] == 10.0
    assert sell["stamp_duty"] == 0.0
    assert sell["dp_charge"] == 15.34
    assert sell["total"] > buy["total"]

    # Flat / capped brokerage mode
    custom_cfg = {**DEFAULT_PAPER_CHARGES, "brokerage_pct": 0.5, "brokerage_cap": 20.0}
    capped = calculate_order_charges(10000.0, "BUY", custom_cfg)
    assert capped["brokerage"] == 20.0  # 0.5% = 50 capped to 20


def test_indian_fy_tax_offset_and_ltcg_exemption():
    trades = [
        # FY 2025-26: STCG loss -20,000 offsets LTCG gain +160,000 -> net LTCG 140,000 -> exempt 125,000 -> taxable 15,000 * 12.5% = 1,875
        {"exit_date": "2026-02-10", "gross_pnl": -19900, "total_charges": 100, "net_pnl": -20000, "tax_type": "STCG"},
        {"exit_date": "2026-03-15", "gross_pnl": 160200, "total_charges": 200, "net_pnl": 160000, "tax_type": "LTCG"},
        # FY 2026-27: STCG gain +50,000 * 20% = 10,000
        {"exit_date": "2026-04-05", "gross_pnl": 50100, "total_charges": 100, "net_pnl": 50000, "tax_type": "STCG"},
    ]
    eq_curve = [
        {"date": "2026-02-10", "equity": 80000},
        {"date": "2026-03-15", "equity": 240000},
        {"date": "2026-04-05", "equity": 290000},
    ]
    stats = compute_period_analytics(trades, eq_curve, 100000.0, DEFAULT_PAPER_CHARGES)
    fy_map = {r["period"]: r for r in stats["financial_yearly"]}
    assert "FY 2025-26" in fy_map
    assert "FY 2026-27" in fy_map
    assert fy_map["FY 2025-26"]["stcg_tax"] == 0.0
    assert fy_map["FY 2025-26"]["ltcg_exemption_used"] == 125000.0
    assert fy_map["FY 2025-26"]["ltcg_tax"] == 1875.0
    assert fy_map["FY 2026-27"]["stcg_tax"] == 10000.0
    assert stats["tax_summary"]["total_tax"] == 11875.0
    assert len(stats["monthly"]) == 3


def test_replay_same_day_entry_and_exit_sl(tmp_path, monkeypatch):
    """Exact user example: signal on Dec 11 -> queued -> entered Dec 14 Open -> closed Dec 14 SL!"""
    ds = _make_paper_store(tmp_path, monkeypatch)
    eng = PaperTradingEngine(state_file=tmp_path / "paper.json")
    eng.reset(
        mode="replay",
        start_date="2026-12-11",
        end_date="2026-12-18",
        scan_initial_day=False,
        config_updates={
            "auto_trade": False,
            "max_capital": 100000.0,
            "per_stock_capital": 10000.0,
            "stop_loss_pct": 16.0,
            "take_profit_pct": 500.0,
            "enable_trailing_sl": True,
            "trailing_sl_pct": 10.0,
            "trailing_activation_pct": 12.0,
            "exit_execution": "close",
        },
        data_store=ds,
    )

    st = eng.place_manual_order("SAMEDAY_SL", signal_date="2026-12-11", entry_action="queue", data_store=ds)
    assert st["summary"]["pending_orders"] == 1
    assert st["orders"][0]["scheduled_entry_date"] == "2026-12-14"

    # Step 1 day: Dec 11 -> Dec 14
    st2 = eng.step(steps=1, data_store=ds)
    assert st2["current_date"] == "2026-12-14"
    assert st2["summary"]["open_positions"] == 0
    assert st2["summary"]["closed_trades"] == 1
    tr = st2["closed_trades"][0]
    assert tr["symbol"] == "SAMEDAY_SL"
    assert tr["signal_date"] == "2026-12-11"
    assert tr["entry_date"] == "2026-12-14"
    assert tr["entry_price"] == 100.0
    assert tr["exit_date"] == "2026-12-14"
    assert tr["exit_price"] == 80.0
    assert tr["exit_reason"] == "Stop Loss"
    assert tr["holding_days"] == 0
    assert tr["total_charges"] > 0
    assert tr["net_pnl"] < tr["gross_pnl"]


def test_replay_tsl_win_matches_option2_logic_and_persists(tmp_path, monkeypatch):
    """Signal 2026-12-11 -> Entered 2026-12-14 @ 611.80 -> Peak 718 (+17.36%) -> Closed 2026-12-18 @ 645.10 TSL."""
    ds = _make_paper_store(tmp_path, monkeypatch)
    state_file = tmp_path / "paper_tsl.json"
    eng = PaperTradingEngine(state_file=state_file)
    eng.reset(
        mode="replay",
        start_date="2026-12-11",
        end_date="2026-12-18",
        scan_initial_day=False,
        config_updates={
            "auto_trade": False,
            "max_capital": 100000.0,
            "per_stock_capital": 10000.0,
            "stop_loss_pct": 16.0,
            "take_profit_pct": 500.0,
            "enable_trailing_sl": True,
            "trailing_sl_pct": 10.0,
            "trailing_activation_pct": 12.0,
            "trail_reference": "high",
            "exit_execution": "close",
        },
        data_store=ds,
    )
    eng.place_manual_order("TSL_WIN", signal_date="2026-12-11", entry_action="queue", data_store=ds)
    st = eng.step(to_date="2026-12-18", data_store=ds)
    assert st["summary"]["closed_trades"] == 1
    tr = st["closed_trades"][0]
    assert tr["entry_date"] == "2026-12-14"
    assert abs(tr["entry_price"] - 611.8) < 0.01
    assert tr["exit_date"] == "2026-12-18"
    assert abs(tr["exit_price"] - 645.1) < 0.01
    assert tr["exit_reason"] == "Trailing SL"
    assert tr["holding_days"] == 4
    assert abs(tr["max_gain_pct"] - 17.36) < 0.1
    assert tr["est_tax"] > 0

    # Reload from JSON and verify persistence
    eng2 = PaperTradingEngine(state_file=state_file)
    st2 = eng2.get_state(data_store=ds)
    assert st2["summary"]["closed_trades"] == 1
    assert st2["summary"]["total_charges"] == st["summary"]["total_charges"]


def test_auto_trade_replay_and_manual_simulate_cancel_close(tmp_path, monkeypatch):
    ds = _make_paper_store(tmp_path, monkeypatch)
    eng = PaperTradingEngine(state_file=tmp_path / "paper_auto.json")
    st = eng.reset(
        mode="replay",
        start_date="2026-12-11",
        end_date="2026-12-18",
        scan_initial_day=True,
        config_updates={
            "universe": "NIFTY_500",
            "strategy": "mtf_sma9_high_cross",
            "auto_trade": True,
            "min_market_cap_cr": 500.0,
            "max_close_price": 1000.0,
            "max_capital": 100000.0,
            "per_stock_capital": 10000.0,
            "stop_loss_pct": 16.0,
            "take_profit_pct": 500.0,
            "enable_trailing_sl": True,
            "trailing_sl_pct": 10.0,
            "trailing_activation_pct": 12.0,
            "exit_execution": "close",
            "layer2_filter": "none",
        },
        data_store=ds,
    )
    # AUTO_MTF crosses on 2026-12-11 (bar -5) -> should be auto-queued as PENDING
    assert any(o["symbol"] == "AUTO_MTF" and o["status"] == "PENDING" for o in st["orders"])

    st_step = eng.step(steps=1, data_store=ds)
    assert "AUTO_MTF" in [p["symbol"] for p in st_step["open_positions"]]

    # Manual close
    st_closed = eng.close_position_manual("AUTO_MTF", data_store=ds)
    assert "AUTO_MTF" not in [p["symbol"] for p in st_closed["open_positions"]]
    assert any(t["symbol"] == "AUTO_MTF" and t["exit_reason"] == "Manual Exit" for t in st_closed["closed_trades"])

    # Manual simulate_from_signal on TSL_WIN (close first if auto-trade already opened it)
    if "TSL_WIN" in [p["symbol"] for p in st_closed["open_positions"]]:
        eng.close_position_manual("TSL_WIN", data_store=ds)
    st_sim = eng.place_manual_order("TSL_WIN", signal_date="2026-12-11", entry_action="simulate_from_signal", data_store=ds)
    assert st_sim["ok"] is True
    assert any(t["symbol"] == "TSL_WIN" for t in st_sim["closed_trades"] + st_sim["open_positions"])

    # Manual queue & cancel
    if "SAMEDAY_SL" in [p["symbol"] for p in st_sim["open_positions"]]:
        eng.close_position_manual("SAMEDAY_SL", data_store=ds)
    st_q = eng.place_manual_order("SAMEDAY_SL", signal_date="2026-12-18", entry_action="queue", data_store=ds)
    oid = next(o["order_id"] for o in st_q["orders"] if o["symbol"] == "SAMEDAY_SL" and o["status"] == "PENDING")
    st_c = eng.cancel_order(oid, data_store=ds)
    assert any(o["order_id"] == oid and o["status"] == "CANCELLED" for o in st_c["orders"])


def test_paper_trading_api_endpoints(tmp_path, monkeypatch):
    import app.main as main_mod

    ds = _make_paper_store(tmp_path, monkeypatch)
    eng = PaperTradingEngine(state_file=tmp_path / "paper_api.json")
    monkeypatch.setattr(main_mod, "store", ds)
    monkeypatch.setattr(store_mod, "store", ds)
    monkeypatch.setattr(main_mod, "paper_engine", eng)
    monkeypatch.setattr(pt_mod, "paper_engine", eng)

    client = TestClient(main_mod.app)

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "Paper Trading" in r_home.text
    assert "paperOrderModal" in r_home.text

    r_state = client.get("/api/paper/state")
    assert r_state.status_code == 200
    assert r_state.json()["ok"] is True

    r_reset = client.post("/api/paper/reset", json={"mode": "replay", "start_date": "2026-12-11", "scan_initial_day": False, "config": {"auto_trade": False, "exit_execution": "close", "stop_loss_pct": 16.0}})
    assert r_reset.status_code == 200
    assert r_reset.json()["mode"] == "replay"

    r_pv = client.get("/api/paper/preview-order/SAMEDAY_SL?signal_date=2026-12-11")
    assert r_pv.status_code == 200
    assert r_pv.json()["scheduled_entry_date"] == "2026-12-14"
    assert r_pv.json()["estimated_price"] == 100.0

    r_ord = client.post("/api/paper/order/manual", json={"symbol": "SAMEDAY_SL", "signal_date": "2026-12-11", "entry_action": "queue"})
    assert r_ord.status_code == 200
    assert r_ord.json()["summary"]["pending_orders"] == 1

    r_step = client.post("/api/paper/step", json={"steps": 1})
    assert r_step.status_code == 200
    assert r_step.json()["summary"]["closed_trades"] == 1
    assert r_step.json()["closed_trades"][0]["exit_reason"] == "Stop Loss"

    r_rep = client.post("/api/paper/order/manual", json={"symbol": "TSL_WIN", "signal_date": "2026-12-11", "entry_action": "replay_from_signal"})
    assert r_rep.status_code == 200
    assert r_rep.json()["current_date"] == "2026-12-11"
    assert r_rep.json()["summary"]["pending_orders"] == 1


def test_gtt_exact_intraday_tsl_exit_and_push_updates(tmp_path, monkeypatch):
    """Verify GTT order is placed on entry, pushed on TSL ratchet, and exits at exact TSL level intraday."""
    import app.main as main_mod
    from app.config import DEFAULT_CONFIG

    s2_def = DEFAULT_CONFIG["strategy_backtest_defaults"]["mtf_sma9_high_cross"]
    assert s2_def["exit_execution"] == "intraday"
    assert s2_def["take_profit_pct"] == 15000.0
    assert s2_def["equity_pct_per_stock"] == 2.0

    ds = _make_paper_store(tmp_path, monkeypatch)
    eng = PaperTradingEngine(state_file=tmp_path / "paper_gtt.json")
    eng.reset(
        mode="replay",
        start_date="2026-12-11",
        end_date="2026-12-18",
        scan_initial_day=False,
        config_updates={
            "auto_trade": False,
            "max_capital": 100000.0,
            "per_stock_capital": 10000.0,
            "stop_loss_pct": 16.0,
            "take_profit_pct": 15000.0,
            "enable_trailing_sl": True,
            "trailing_sl_pct": 10.0,
            "trailing_activation_pct": 12.0,
            "trail_reference": "high",
            "exit_execution": "intraday",
            "gtt_enabled": True,
        },
        data_store=ds,
    )

    eng.place_manual_order("TSL_WIN", signal_date="2026-12-11", entry_action="queue", data_store=ds)
    # Enter on 2026-12-14 @ 611.80 -> Initial GTT placed (trigger_sl = 611.8 * 0.84 = 513.91)
    st_enter = eng.step(steps=1, data_store=ds)
    assert st_enter["summary"]["active_gtts"] == 1
    gtt = st_enter["gtt_orders"][0]
    assert gtt["symbol"] == "TSL_WIN"
    assert gtt["status"] == "ACTIVE"
    assert gtt["push_count"] >= 1
    assert abs(gtt["trigger_sl"] - round(611.8 * 0.84, 2)) < 0.05

    # Advance through peak 718 (Dec 16): TSL becomes 718 * 0.9 = 646.20, GTT receives push update
    st_peak = eng.step(to_date="2026-12-17", data_store=ds)
    assert st_peak["summary"]["active_gtts"] == 1
    gtt_mid = st_peak["gtt_orders"][0]
    assert abs(gtt_mid["trigger_sl"] - 646.20) < 0.05
    assert any(p["action"] == "MODIFY_TSL" and abs(p["new_sl"] - 646.20) < 0.05 for p in st_peak["gtt_push_log"])

    # Dec 18: Open 660, Low 640 <= 646.20, Close 645.10 -> Intraday GTT exits at EXACT TSL 646.20 (NOT Close 645.10!)
    st_exit = eng.step(steps=1, data_store=ds)
    assert st_exit["summary"]["active_gtts"] == 0
    assert st_exit["summary"]["closed_trades"] == 1
    tr = st_exit["closed_trades"][0]
    assert tr["exit_reason"] == "Trailing SL"
    assert abs(tr["exit_price"] - 646.20) < 0.02
    assert tr["exit_time"] == "Intraday"
    gtt_done = st_exit["gtt_orders"][0]
    assert gtt_done["status"] == "TRIGGERED"
    assert abs(gtt_done["triggered_price"] - 646.20) < 0.02

    # Verify /api/paper/gtt/push endpoint with live manual position
    monkeypatch.setattr(main_mod, "store", ds)
    monkeypatch.setattr(store_mod, "store", ds)
    monkeypatch.setattr(main_mod, "paper_engine", eng)
    monkeypatch.setattr(pt_mod, "paper_engine", eng)
    client = TestClient(main_mod.app)
    r_push = client.post("/api/paper/gtt/push")
    assert r_push.status_code == 200
    assert r_push.json()["ok"] is True


def test_intraday_exit_evaluator_clock_time_tiebreak_and_reconciliation(tmp_path, monkeypatch):
    """Verify exact HH:MM IST timestamps, chronological SL-vs-TP tiebreak, sparse fallback, and API."""
    from datetime import datetime
    import app.main as main_mod
    from app.intraday import evaluate_intraday_exit

    # 1. Chronological TP-before-SL tiebreak on a single day:
    # Daily Open=105, High=130, Low=90. Real 5m bars hit TP=125 at 09:35 BEFORE dropping to SL=95 at 14:15!
    bars_tp_first = pd.DataFrame(
        [
            {"Open": 105.0, "High": 112.0, "Low": 104.0, "Close": 110.0, "Volume": 1000},
            {"Open": 110.0, "High": 127.0, "Low": 109.0, "Close": 126.0, "Volume": 1500},  # 09:35 IST hits TP 125
            {"Open": 125.0, "High": 125.0, "Low": 92.0, "Close": 93.0, "Volume": 2000},   # 14:15 IST hits SL 95
        ],
        index=pd.to_datetime([
            "2026-12-14 09:15:00+05:30",
            "2026-12-14 09:35:00+05:30",
            "2026-12-14 14:15:00+05:30",
        ]),
    )
    ev1 = evaluate_intraday_exit(
        symbol="TEST",
        exit_date="2026-12-14",
        active_sl=95.0,
        tp_price=125.0,
        daily_open=105.0,
        daily_low=90.0,
        daily_high=130.0,
        fetcher=lambda _s, _d, iv: bars_tp_first if iv == "5m" else pd.DataFrame(),
        reference_date=datetime(2026, 12, 20),
    )
    assert ev1["verified"] is True
    assert ev1["exit_reason"] == "Take Profit"
    assert ev1["exit_price"] == 125.0
    assert ev1["exit_time"] == "09:35 IST (5m)"

    # 2. Sparse tick fallback when daily low <= SL but 1m feed missed the tick
    bars_sparse = pd.DataFrame(
        [
            {"Open": 660.0, "High": 665.0, "Low": 655.0, "Close": 656.0, "Volume": 500},
            {"Open": 655.0, "High": 656.0, "Low": 648.5, "Close": 650.0, "Volume": 800},  # 14:53 IST min low 648.5 > 646.2
        ],
        index=pd.to_datetime(["2026-12-17 10:15:00+05:30", "2026-12-17 14:53:00+05:30"]),
    )
    ev_sparse = evaluate_intraday_exit(
        symbol="AJAXENGG",
        exit_date="2026-12-17",
        active_sl=646.20,
        daily_open=676.0,
        daily_low=645.75,
        daily_high=685.0,
        reason_hint="Trailing SL",
        fetcher=lambda _s, _d, iv: bars_sparse if iv == "1m" else pd.DataFrame(),
        reference_date=datetime(2026, 12, 20),
    )
    assert ev_sparse["verified"] is True
    assert ev_sparse["exact_hit"] is False
    assert ev_sparse["exit_time"] == "~14:53 IST (1m)"
    assert ev_sparse["exit_price"] == 646.20

    # 3. End-to-end paper reconciliation with TSL_WIN hitting exact SL @ 11:25 IST on 2026-12-18
    ds = _make_paper_store(tmp_path, monkeypatch)
    eng = PaperTradingEngine(state_file=tmp_path / "paper_intraday_eval.json")
    eng.reset(
        mode="replay",
        start_date="2026-12-11",
        end_date="2026-12-18",
        scan_initial_day=False,
        config_updates={
            "auto_trade": False,
            "max_capital": 100000.0,
            "per_stock_capital": 10000.0,
            "stop_loss_pct": 16.0,
            "take_profit_pct": 15000.0,
            "enable_trailing_sl": True,
            "trailing_sl_pct": 10.0,
            "trailing_activation_pct": 12.0,
            "trail_reference": "high",
            "exit_execution": "intraday",
            "verify_intraday_exits": False,  # evaluate explicitly below with mock fetcher
        },
        data_store=ds,
    )
    eng.place_manual_order("TSL_WIN", signal_date="2026-12-11", entry_action="queue", data_store=ds)
    eng.step(to_date="2026-12-18", data_store=ds)

    tsl_bars = pd.DataFrame(
        [
            {"Open": 660.0, "High": 662.0, "Low": 652.0, "Close": 654.0, "Volume": 1000},
            {"Open": 654.0, "High": 654.5, "Low": 644.0, "Close": 645.1, "Volume": 2000},  # 11:25 IST crosses 646.20
        ],
        index=pd.to_datetime(["2026-12-18 09:20:00+05:30", "2026-12-18 11:25:00+05:30"]),
    )
    st_eval = eng.evaluate_intraday_exits(
        fetcher=lambda _s, _d, iv: tsl_bars if iv == "1m" else pd.DataFrame(),
        reference_date=datetime(2026, 12, 20),
        data_store=ds,
    )
    assert st_eval["intraday_eval_stats"]["verified"] == 1
    tr = st_eval["closed_trades"][0]
    assert tr["exit_verified"] is True
    assert tr["exit_time"] == "11:25 IST (1m)"
    assert abs(tr["exit_price"] - 646.20) < 0.02

    # 4. API endpoint check
    monkeypatch.setattr(main_mod, "store", ds)
    monkeypatch.setattr(store_mod, "store", ds)
    monkeypatch.setattr(main_mod, "paper_engine", eng)
    monkeypatch.setattr(pt_mod, "paper_engine", eng)
    client = TestClient(main_mod.app)
    r_eval = client.post("/api/paper/evaluate-intraday-exits", json={})
    assert r_eval.status_code == 200
    assert r_eval.json()["ok"] is True


def test_store_incremental_delta_and_stage_pipeline_endpoints(tmp_path, monkeypatch):
    """Verify ultra-fast store incremental delta update and /pipeline + /api/pipeline/evaluate 4-stage filtering."""
    import app.main as main_mod
    from app.pipeline import evaluate_pipeline

    ds = _make_paper_store(tmp_path, monkeypatch)
    old_max = ds.all_dates[-1]
    assert old_max == "2026-12-18"

    # Simulate Flash Sync pulling 1 new day (2026-12-21) for existing symbols without full reload
    delta_df = pd.DataFrame([
        {"symbol": "AUTO_MTF", "date": "2026-12-21", "open": 271.0, "high": 278.0, "low": 270.0, "close": 276.0, "volume": 250000},
        {"symbol": "TSL_WIN", "date": "2026-12-21", "open": 646.0, "high": 655.0, "low": 644.0, "close": 652.0, "volume": 160000},
    ])
    summary = ds.apply_incremental_delta(delta_df, cache_meta={"max_date": "2026-12-21"})
    assert summary["loaded"] is True
    assert ds.all_dates[-1] == "2026-12-21"
    assert ds.symbols["AUTO_MTF"].date_strs[-1] == "2026-12-21"
    assert float(ds.symbols["AUTO_MTF"].close[-1]) == 276.0
    g_last = ds.date_to_gidx["2026-12-21"]
    r_auto = ds.sym_to_idx["AUTO_MTF"]
    assert float(ds.mat_close[r_auto, g_last]) == 276.0

    # Evaluate 4-stage pipeline on 2026-12-11 (where AUTO_MTF crosses Strategy 2 & SAMEDAY_SL has price/crossover)
    pipe = evaluate_pipeline(
        universe_key="NIFTY_500",
        as_of_date="2026-12-11",
        strategy="mtf_sma9_high_cross",
        preset="opt2_dyn5_comp",
        layer2_filter="inst_trend_obv",
        data_store=ds,
    )
    assert pipe["ok"] is True
    assert pipe["as_of_date"] == "2026-12-11"
    assert pipe["summary"]["stage0_total"] == 3
    assert len(pipe["stage0_sectors"]) == 3
    assert any(x["symbol"] == "AUTO_MTF" for x in pipe["stage1_passed"])
    assert any(x["symbol"] == "AUTO_MTF" for x in pipe["stage2_passed"])

    # API test for /pipeline page and /api/pipeline/evaluate
    monkeypatch.setattr(main_mod, "store", ds)
    monkeypatch.setattr(store_mod, "store", ds)
    client = TestClient(main_mod.app)

    r_page = client.get("/pipeline")
    assert r_page.status_code == 200
    assert "Stage Funnel Terminal" in r_page.text

    r_api = client.post("/api/pipeline/evaluate", json={
        "universe": "NIFTY_500",
        "as_of_date": "2026-12-11",
        "strategy": "mtf_sma9_high_cross",
        "preset": "opt2_dyn5_comp",
        "layer2_filter": "none",
    })
    assert r_api.status_code == 200
    body = r_api.json()
    assert body["ok"] is True
    assert body["summary"]["stage3_passed_count"] == body["summary"]["stage2_passed_count"]

    # Partial day consistency: only AUTO_MTF gets a 2026-12-22 bar, while TSL_WIN stops on 2026-12-21
    # Stage Funnel (as_of_date=2026-12-22) must use the same full D/W/M crossover matrix as Screener (no false positives)
    from app.screener import run_screener
    partial_df = pd.DataFrame([
        {"symbol": "AUTO_MTF", "date": "2026-12-22", "open": 276.0, "high": 282.0, "low": 275.0, "close": 280.0, "volume": 240000},
    ])
    ds.apply_incremental_delta(partial_df, cache_meta={"max_date": "2026-12-22"})
    pipe_p = evaluate_pipeline(
        universe_key="NIFTY_500",
        as_of_date="2026-12-22",
        strategy="mtf_sma9_high_cross",
        preset="opt2_dyn5_comp",
        layer2_filter="inst_trend_obv",
        data_store=ds,
    )
    scr_p = run_screener(
        universe_key="NIFTY_500",
        strategy="mtf_sma9_high_cross",
        start_date="2026-12-22",
        end_date="2026-12-22",
        min_market_cap_cr=500.0,
        max_close_price=1000.0,
        layer2_filter="inst_trend_obv",
        data_store=ds,
    )
    assert [x["symbol"] for x in pipe_p["stage3_passed"]] == [x["symbol"] for x in scr_p["results"]]
    assert pipe_p["summary"]["is_partial_day"] is True
