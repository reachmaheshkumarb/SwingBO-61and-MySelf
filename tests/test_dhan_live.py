from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app.dhan_live as dhan_mod
import app.main as main_mod
from app.dhan_live import DhanProductionEngine


SAMPLE_SCRIP_CSV = "\n".join(
    [
        "SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SERIES,SEM_TRADING_SYMBOL,SEM_SMST_SECURITY_ID",
        "NSE,E,EQ,RELIANCE,2885",
        "NSE,E,EQ,INFY-EQ,1594",
        "NSE,E,EQ,TCS,11536",
        "BSE,E,EQ,RELIANCE,500325",
    ]
)


def _make_engine(tmp_path: Path):
    calls: list[tuple[str, str, dict | None]] = []

    def mock_http(method: str, path: str, payload: dict | None = None):
        calls.append((method, path, payload))
        if method == "POST" and path == "/orders":
            return 200, {"orderId": f"DH-ORD-{len(calls)}", "orderStatus": "TRADED"}
        if method == "POST" and path == "/forever/orders":
            return 200, {"orderId": f"DH-GTT-{len(calls)}", "orderStatus": "CONFIRM"}
        if method == "PUT" and path.startswith("/forever/orders/"):
            return 200, {"orderId": path.split("/")[-1], "orderStatus": "CONFIRM"}
        if method == "DELETE" and path.startswith("/forever/orders/"):
            return 200, {"orderId": path.split("/")[-1], "orderStatus": "CANCELLED"}
        if method == "GET" and path == "/fundlimit":
            return 200, {"availabelBalance": 250000.0, "utilizedAmount": 50000.0}
        if method == "GET" and path == "/positions":
            return 200, [
                {
                    "tradingSymbol": "RELIANCE",
                    "securityId": "2885",
                    "netQty": 10,
                    "productType": "CNC",
                    "realizedProfit": 0.0,
                    "unrealizedProfit": 450.0,
                }
            ]
        if method == "GET" and path == "/holdings":
            return 200, []
        if method == "GET" and path == "/orders":
            return 200, [{"orderId": "DH-ORD-1", "tradingSymbol": "RELIANCE", "orderStatus": "TRADED"}]
        if method == "GET" and path == "/forever/orders":
            return 200, [
                {
                    "orderId": "DH-GTT-2",
                    "tradingSymbol": "RELIANCE",
                    "orderStatus": "CONFIRM",
                    "triggerPrice": 2520.0,
                    "price": 2507.4,
                    "quantity": 10,
                }
            ]
        return 404, {"error": f"Unhandled {method} {path}"}

    eng = DhanProductionEngine(
        state_file=tmp_path / "dhan_live.json",
        scrip_file=tmp_path / "dhan_scrip.json",
        http_request=mock_http,
    )
    res = eng.refresh_scrip_master(csv_text=SAMPLE_SCRIP_CSV)
    assert res["ok"] is True
    return eng, calls


def test_scrip_master_and_symbol_lookup(tmp_path: Path):
    eng, _ = _make_engine(tmp_path)
    assert eng.lookup_security_id("RELIANCE") == "2885"
    assert eng.lookup_security_id("INFY") == "1594"
    assert eng.lookup_security_id("TCS") == "11536"
    assert eng.lookup_security_id("UNKNOWN") == ""


def test_dry_run_vs_disarmed_vs_live_armed_lifecycle(tmp_path: Path):
    eng, calls = _make_engine(tmp_path)
    eng.update_config(
        {
            "client_id": "1100998877",
            "access_token": "super-secret-jwt-token",
            "execution_mode": "DRY_RUN",
            "armed": False,
        }
    )

    pos = {
        "symbol": "RELIANCE",
        "shares": 10,
        "entry_price": 2500.0,
        "active_sl": 2100.0,
        "entry_order_id": "ORD-00001",
    }
    gtt = {
        "gtt_id": "GTT-00001",
        "symbol": "RELIANCE",
        "shares": 10,
        "trigger_sl": 2100.0,
    }

    # DRY_RUN simulates without hitting live HTTP POST
    dry_res = eng.on_paper_buy_filled(pos, gtt=gtt)
    assert dry_res["ok"] is True
    assert dry_res["order"]["mode"] == "DRY_RUN"
    assert len(calls) == 0

    # LIVE but armed=False must block real execution
    eng.update_config({"execution_mode": "LIVE", "armed": False})
    disarmed_res = eng.on_paper_buy_filled(
        {"symbol": "INFY", "shares": 5, "entry_price": 1500.0, "active_sl": 1300.0, "entry_order_id": "ORD-00002"}
    )
    assert disarmed_res["ok"] is False
    assert "DISARMED" in disarmed_res.get("status", "")
    assert len(calls) == 0

    # LIVE + armed=True dispatches POST /orders and POST /forever/orders immediately
    eng.update_config({"execution_mode": "LIVE", "armed": True, "max_order_value_rs": 100000})
    live_res = eng.on_paper_buy_filled(pos, gtt=gtt)
    assert live_res["ok"] is True
    assert [(m, p) for m, p, _ in calls] == [("POST", "/orders"), ("POST", "/forever/orders")]
    assert calls[0][2]["transactionType"] == "BUY"
    assert calls[0][2]["securityId"] == "2885"
    assert calls[1][2]["transactionType"] == "SELL"
    assert calls[1][2]["triggerPrice"] == 2100.0

    # TSL ratchet pushes PUT /forever/orders/{id}
    calls.clear()
    mod_res = eng.on_paper_gtt_push(gtt, action="MODIFY_TSL", prev_sl=2100.0, new_sl=2520.0)
    assert mod_res["ok"] is True
    assert len(calls) == 1
    assert calls[0][0] == "PUT"
    assert calls[0][1].startswith("/forever/orders/DH-GTT-")
    assert calls[0][2]["triggerPrice"] == 2520.0

    # Manual close cancels GTT and submits immediate MARKET SELL
    calls.clear()
    close_res = eng.on_paper_manual_close("RELIANCE", qty=10, close_px=2600.0, paper_gtt_id="GTT-00001")
    assert close_res["ok"] is True
    assert [m for m, _, _ in calls] == ["DELETE", "POST"]
    assert calls[1][1] == "/orders"
    assert calls[1][2]["transactionType"] == "SELL"


def test_guardrails_and_kill_switch_and_token_masking(tmp_path: Path):
    eng, calls = _make_engine(tmp_path)
    eng.update_config(
        {
            "client_id": "1100998877",
            "access_token": "secret-token-value-9999",
            "execution_mode": "LIVE",
            "armed": True,
            "max_order_value_rs": 10000,
            "duplicate_guard": True,
        }
    )

    # Exceeds max_order_value_rs (10 * 2500 = 25000 > 10000)
    blocked = eng.on_paper_buy_filled(
        {"symbol": "RELIANCE", "shares": 10, "entry_price": 2500.0, "active_sl": 2100.0, "entry_order_id": "ORD-1"}
    )
    assert blocked["ok"] is False
    assert len(calls) == 0

    # Valid order under limit fills, then duplicate_guard blocks second BUY for INFY
    ok_res = eng.on_paper_buy_filled(
        {"symbol": "INFY", "shares": 5, "entry_price": 1500.0, "active_sl": 1300.0, "entry_order_id": "ORD-2"},
        gtt={"gtt_id": "GTT-INFY", "symbol": "INFY", "shares": 5, "trigger_sl": 1300.0},
    )
    assert ok_res["ok"] is True
    dup_res = eng.on_paper_buy_filled(
        {"symbol": "INFY", "shares": 5, "entry_price": 1500.0, "active_sl": 1300.0, "entry_order_id": "ORD-3"}
    )
    assert dup_res["ok"] is False
    assert len(calls) == 2

    # Kill switch disarms and disables follow_paper, and masks token in state
    ks = eng.kill_switch()
    assert ks["ok"] is True
    st = eng.get_state()
    assert st["config"]["armed"] is False
    assert st["config"]["follow_paper"] is False
    assert st["config"]["token_configured"] is True
    assert "secret-token-value" not in st["config"]["access_token"]


def test_production_strategy_lock_sync_and_poll_parity(tmp_path: Path):
    eng, calls = _make_engine(tmp_path)
    eng.update_config(
        {
            "client_id": "1100998877",
            "access_token": "secret-token-123456",
            "execution_mode": "LIVE",
            "armed": True,
            "max_order_value_rs": 100000,
        }
    )

    prod_st = eng.set_production_strategy(
        {
            "strategy": "mtf_sma9_high_cross",
            "universe": "ALL_NSE",
            "layer2_filter": "inst_trend_obv",
            "preset": "opt2",
            "stop_loss_pct": 16.0,
            "trailing_sl_pct": 10.0,
            "trailing_activation_pct": 12.0,
            "max_open_positions": 25,
        }
    )
    assert prod_st["production_strategy"]["strategy"] == "mtf_sma9_high_cross"
    assert prod_st["production_strategy"]["locked_at"]

    fake_paper = SimpleNamespace(
        get_state=lambda: {
            "mode": "live",
            "config": {"strategy": "mtf_sma9_high_cross", "universe": "ALL_NSE"},
            "open_positions": [
                {
                    "symbol": "RELIANCE",
                    "shares": 10,
                    "entry_price": 2500.0,
                    "ltp": 2650.0,
                    "unrealized_pnl": 1500.0,
                    "active_sl": 2520.0,
                    "gtt_id": "GTT-00001",
                    "entry_order_id": "ORD-00001",
                }
            ],
            "gtt_orders": [
                {
                    "gtt_id": "GTT-00001",
                    "symbol": "RELIANCE",
                    "shares": 10,
                    "trigger_sl": 2520.0,
                    "status": "ACTIVE",
                    "push_count": 2,
                }
            ],
        }
    )

    sync_res = eng.sync_paper_positions_now(fake_paper)
    assert sync_res["ok"] is True
    assert sync_res["sync_result"]["new_entries"] == 1

    poll_res = eng.poll_live_status(fake_paper)
    assert poll_res["ok"] is True
    st = eng.get_state(fake_paper.get_state())
    assert st["broker_snapshot"]["fund_limit"]["availabelBalance"] == 250000.0
    assert st["broker_snapshot"]["parity_alerts"] == []
    assert len(st["parity_rows"]) == 1
    assert st["parity_rows"][0]["symbol"] == "RELIANCE"
    assert st["parity_rows"][0]["in_sync"] is True
    assert len(st["job_history"]) >= 1


def test_fastapi_dhan_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    eng, _ = _make_engine(tmp_path)
    monkeypatch.setattr(dhan_mod, "dhan_engine", eng)
    monkeypatch.setattr(main_mod, "dhan_engine", eng)

    client = TestClient(main_mod.app)

    r_state = client.get("/api/dhan/state")
    assert r_state.status_code == 200
    assert "config" in r_state.json()

    r_cfg = client.post(
        "/api/dhan/config",
        json={"config": {"client_id": "998877", "access_token": "tok-abcdef1234", "execution_mode": "DRY_RUN", "armed": False}},
    )
    assert r_cfg.status_code == 200
    assert r_cfg.json()["config"]["client_id"] == "998877"

    r_lock = client.post("/api/dhan/strategy/lock")
    assert r_lock.status_code == 200
    assert r_lock.json()["ok"] is True

    r_poll = client.post("/api/dhan/poll")
    assert r_poll.status_code == 200
    assert r_poll.json()["ok"] is True

    r_kill = client.post("/api/dhan/kill-switch")
    assert r_kill.status_code == 200
    assert r_kill.json()["ok"] is True


def test_yellow_marked_defaults_across_modules():
    from app.config import DEFAULT_CONFIG
    from app.dhan_live import _default_production_strategy
    from app.main import BacktestRequest, PipelineEvaluateRequest, ScreenerRequest
    from app.paper_trader import _default_paper_config
    from app.pipeline import STAGE2_PRESETS

    assert DEFAULT_CONFIG["strategy"] == "weekly_bo_52w"
    assert DEFAULT_CONFIG["universe"] == "ALL_NSE"
    assert DEFAULT_CONFIG["screener"]["min_market_cap_cr"] == 500.0
    s1 = DEFAULT_CONFIG["strategy_backtest_defaults"]["weekly_bo_52w"]
    assert s1["universe"] == "ALL_NSE"
    assert s1["preset"] == "opt2_dyn5_comp"
    assert s1["layer2_filter"] == "inst_trend_obv"
    assert s1["min_market_cap_cr"] == 500.0
    assert s1["signal_timing"] == "week_end"
    assert s1["entry_price_mode"] == "next_open"
    assert s1["exit_execution"] == "intraday"
    assert s1["sizing_mode"] == "equity_pct"
    assert s1["equity_pct_per_stock"] == 2.0
    assert s1["max_open_positions"] == 25
    assert s1["stop_loss_pct"] == 16.0
    assert s1["trailing_sl_pct"] == 10.0
    assert s1["trailing_activation_pct"] == 12.0

    p_cfg = _default_paper_config()
    assert p_cfg["strategy"] == "weekly_bo_52w"
    assert p_cfg["universe"] == "ALL_NSE"
    assert p_cfg["preset"] == "opt2_dyn5_comp"
    assert p_cfg["layer2_filter"] == "inst_trend_obv"
    assert p_cfg["min_market_cap_cr"] == 500.0

    prod = _default_production_strategy()
    assert prod["strategy"] == "weekly_bo_52w"
    assert prod["universe"] == "ALL_NSE"
    assert prod["preset"] == "opt2_dyn5_comp"
    assert prod["layer2_filter"] == "inst_trend_obv"

    assert STAGE2_PRESETS["opt2_dyn5_comp"]["layer2_default"] == "inst_trend_obv"
    for req_cls in (ScreenerRequest, BacktestRequest, PipelineEvaluateRequest):
        r = req_cls()
        assert r.universe == "ALL_NSE"
        assert r.strategy == "weekly_bo_52w"
        assert r.layer2_filter == "inst_trend_obv"
    assert ScreenerRequest().min_market_cap_cr == 500.0
    assert BacktestRequest().min_market_cap_cr == 500.0

