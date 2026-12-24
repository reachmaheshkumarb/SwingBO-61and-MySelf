from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app.config as cfg
import app.store as store_mod
import app.universe as uni_mod
from app.backtester import run_backtest
from app.screener import run_screener
from app.store import MarketDataStore


def _make_synthetic_dataset(tmp_dir: Path) -> tuple[Path, Path, Path]:
    """Create 9 years (~470 weeks) of synthetic Mon-Fri OHLCV data for test symbols."""
    dates = pd.bdate_range("2018-01-01", "2026-12-11", freq="B")
    n = len(dates)

    rows = []
    # 1. BREAKOUT: steady uptrend from 100 to 200, flat consolidation 195-200 for 60 weeks,
    # then sharp breakout on the final week up to 220 -> then drops/rallies for backtest.
    # Let's make an explicit breakout at bar n-15 (Friday), then rally to +30% (Take Profit test)
    px = np.linspace(80.0, 190.0, n)
    # Consolidate last 300 days around 195-200
    px[-300:-20] = 195.0 + 3.0 * np.sin(np.linspace(0, 12, 280))
    # Prior 52W max high will be ~199; break out cleanly in last 20 days
    px[-20:-15] = 201.0
    px[-15:-10] = 212.0  # breakout week!
    px[-10:] = np.linspace(220.0, 285.0, 10)  # rallies > 25% TP

    for i, d in enumerate(dates):
        c = float(px[i])
        rows.append({
            "symbol": "BREAKOUT",
            "date": d,
            "open": c * 0.995,
            "high": c * 1.01,
            "low": c * 0.99,
            "close": c,
            "volume": 100000 + (i % 50) * 1000,
        })

    # 2. SMALLMCAP: exact same price action as BREAKOUT, but Market Cap = 250 Cr (< 300 Cr)
    for i, d in enumerate(dates):
        c = float(px[i])
        rows.append({
            "symbol": "SMALLMCAP",
            "date": d,
            "open": c * 0.995,
            "high": c * 1.01,
            "low": c * 0.99,
            "close": c,
            "volume": 100000,
        })

    # 3. SHORT_HIST: only 250 weeks (~5 years) -> fails Weekly SMA(400)
    for i, d in enumerate(dates[-1250:]):
        c = 150.0 + i * 0.1
        rows.append({
            "symbol": "SHORT_HIST",
            "date": d,
            "open": c,
            "high": c * 1.01,
            "low": c * 0.99,
            "close": c,
            "volume": 50000,
        })

    # 4. DOWNTREND: falling price -> fails SMAs & 52W high
    for i, d in enumerate(dates):
        c = max(20.0, 300.0 - i * 0.08)
        rows.append({
            "symbol": "DOWNTREND",
            "date": d,
            "open": c,
            "high": c * 1.01,
            "low": c * 0.99,
            "close": c,
            "volume": 40000,
        })

    # 5. TSL_RUNNER: breaks out around 202, rallies to 232 (+15%, below +25% TP), then pulls back to 195 -> triggers 10% TSL
    px5 = np.linspace(80.0, 190.0, n)
    px5[-300:-30] = 192.0
    px5[-30:-20] = np.linspace(202.0, 232.0, 10)  # +15% gain (above entry, below 25% TP)
    px5[-20:] = np.linspace(230.0, 195.0, 20)     # drops ~16% from peak -> triggers 10% TSL above initial SL!
    for i, d in enumerate(dates):
        c = float(px5[i])
        rows.append({
            "symbol": "TSL_RUNNER",
            "date": d,
            "open": c * 0.998,
            "high": c * 1.008,
            "low": c * 0.992,
            "close": c,
            "volume": 120000,
        })

    # 6. SL_LOSER: breaks out to 205 on week-end, then gaps/drops -12% -> triggers 8% Stop Loss
    px6 = np.linspace(80.0, 190.0, n)
    px6[-300:-20] = 192.0
    px6[-20:-15] = 205.0
    px6[-15:] = np.linspace(200.0, 170.0, 15)
    for i, d in enumerate(dates):
        c = float(px6[i])
        rows.append({
            "symbol": "SL_LOSER",
            "date": d,
            "open": c * 0.998,
            "high": c * 1.005,
            "low": c * 0.995,
            "close": c,
            "volume": 90000,
        })

    df_ohlcv = pd.DataFrame(rows)
    ohlcv_path = tmp_dir / "ohlcv.parquet"
    df_ohlcv.to_parquet(ohlcv_path, index=False)

    df_meta = pd.DataFrame([
        {"symbol": "BREAKOUT", "name": "Breakout Ltd", "sector": "IT", "market_cap_cr": 1500.0},
        {"symbol": "SMALLMCAP", "name": "Small Cap Ltd", "sector": "IT", "market_cap_cr": 250.0},
        {"symbol": "SHORT_HIST", "name": "Short Hist Ltd", "sector": "Auto", "market_cap_cr": 5000.0},
        {"symbol": "DOWNTREND", "name": "Downtrend Ltd", "sector": "Metal", "market_cap_cr": 2000.0},
        {"symbol": "TSL_RUNNER", "name": "TSL Runner Ltd", "sector": "Pharma", "market_cap_cr": 3000.0},
        {"symbol": "SL_LOSER", "name": "SL Loser Ltd", "sector": "Energy", "market_cap_cr": 2500.0},
    ])
    meta_path = tmp_dir / "metadata.parquet"
    df_meta.to_parquet(meta_path, index=False)

    uni_path = tmp_dir / "universes.json"
    uni_path.write_text(
        json.dumps({
            "updated_at": "2026-12-11T00:00:00",
            "universes": {
                "NIFTY_500": ["BREAKOUT", "SMALLMCAP", "SHORT_HIST", "DOWNTREND", "TSL_RUNNER", "SL_LOSER"]
            },
            "symbol_info": {},
            "sources": {"NIFTY_500": "test"},
        }),
        encoding="utf-8",
    )
    return ohlcv_path, meta_path, uni_path


@pytest.fixture()
def test_env(monkeypatch, tmp_path):
    ohlcv_path, meta_path, uni_path = _make_synthetic_dataset(tmp_path)
    cache_meta_path = tmp_path / "cache_meta.json"
    cache_meta_path.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(store_mod, "OHLCV_FILE", ohlcv_path)
    monkeypatch.setattr(store_mod, "METADATA_FILE", meta_path)
    monkeypatch.setattr(store_mod, "CACHE_META_FILE", cache_meta_path)
    monkeypatch.setattr(uni_mod, "UNIVERSES_FILE", uni_path)

    ds = MarketDataStore()
    ds.reload()
    return ds


def test_screener_filters_all_six_conditions(test_env):
    ds = test_env
    # Scan on the breakout week-end around n-15
    target_date = ds.symbols["BREAKOUT"].date_strs[-16]
    res = run_screener(
        universe_key="NIFTY_500",
        scan_date=target_date,
        min_market_cap_cr=300.0,
        data_store=ds,
    )
    assert res["ok"] is True
    assert res["prev_date"] == ds.all_dates[ds.all_dates.index(target_date) - 1]
    assert res["next_date"] == ds.all_dates[ds.all_dates.index(target_date) + 1]
    syms = {r["symbol"] for r in res["results"]}
    assert "BREAKOUT" in syms
    assert "SMALLMCAP" not in syms  # < 300 Cr
    assert "SHORT_HIST" not in syms  # < 400 weeks
    assert "DOWNTREND" not in syms   # below SMAs & 52W high


def test_live_weekly_sma_matches_completed_week_end(test_env):
    sd = test_env.symbols["BREAKOUT"]
    wk_end_indices = np.flatnonzero(sd.is_week_end)
    w_sma_200_completed = pd.Series(sd.w_close).rolling(200, min_periods=200).mean().to_numpy()
    w_sma_400_completed = pd.Series(sd.w_close).rolling(400, min_periods=400).mean().to_numpy()

    for d_idx in wk_end_indices:
        w_idx = sd.week_ids[d_idx]
        if not np.isnan(w_sma_200_completed[w_idx]):
            assert np.isclose(sd.w_sma_200_live[d_idx], w_sma_200_completed[w_idx], rtol=1e-4)
        if not np.isnan(w_sma_400_completed[w_idx]):
            assert np.isclose(sd.w_sma_400_live[d_idx], w_sma_400_completed[w_idx], rtol=1e-4)


def test_backtest_tp_tsl_and_capital_limits(test_env):
    ds = test_env
    start_d = ds.symbols["BREAKOUT"].date_strs[-35]
    res = run_backtest(
        {
            "universe": "NIFTY_500",
            "start_date": start_d,
            "max_capital": 100000.0,
            "per_stock_capital": 10000.0,
            "sizing_mode": "fixed",
            "stop_loss_pct": 8.0,
            "take_profit_pct": 25.0,
            "enable_trailing_sl": True,
            "trailing_sl_pct": 10.0,
            "trailing_activation_pct": 0.0,
            "signal_timing": "week_end",
            "entry_price_mode": "next_open",
            "exit_execution": "intraday",
        },
        data_store=ds,
    )
    assert res["ok"] is True
    assert res["elapsed_ms"] < 500.0
    trades = res["trades"]
    assert len(trades) >= 2

    for t in trades:
        assert t["invested"] <= 10000.0
        assert t["breakout_date"] <= t["entry_date"]
        assert len(t["sl_trail"]) >= 2
        assert t["sl_trail"][0][0] == t["entry_date"]
        assert t["sl_trail"][-1][0] == t["exit_date"]

    reasons = {t["symbol"]: t["exit_reason"] for t in trades}
    assert reasons.get("BREAKOUT") == "Take Profit"
    assert reasons.get("TSL_RUNNER") == "Trailing SL"
    assert reasons.get("SL_LOSER") == "Stop Loss"


def test_subsecond_backtest_benchmark_500_stocks(monkeypatch, tmp_path):
    """Benchmark 500 stocks x 1,500 trading days backtest speed (< 1.0s)."""
    n_syms = 500
    n_dates = 1500
    ds = MarketDataStore()
    dates = pd.bdate_range("2020-01-01", periods=n_dates, freq="B")
    ds.all_dates = [d.strftime("%Y-%m-%d") for d in dates]
    ds.date_to_gidx = {d: i for i, d in enumerate(ds.all_dates)}
    ds.symbol_list = [f"SYM{i:03d}" for i in range(n_syms)]
    ds.sym_to_idx = {s: i for i, s in enumerate(ds.symbol_list)}

    rng = np.random.default_rng(42)
    base = 100.0 + np.cumsum(rng.normal(0.05, 1.5, size=(n_syms, n_dates)), axis=1)
    base = np.maximum(base, 10.0).astype(np.float32)

    ds.mat_open = base
    ds.mat_high = (base * 1.015).astype(np.float32)
    ds.mat_low = (base * 0.985).astype(np.float32)
    ds.mat_close = base
    ds.mat_vol = np.full((n_syms, n_dates), 100000.0, dtype=np.float32)
    ds.mat_is_week_end = np.zeros((n_syms, n_dates), dtype=bool)
    ds.mat_is_week_end[:, 4::5] = True
    ds.mat_default_pass_no_mcap = rng.random((n_syms, n_dates)) < 0.02
    ds.mat_prev_52w_high = (base * 0.98).astype(np.float32)
    ds.mat_breakout_pct = np.full((n_syms, n_dates), 2.0, dtype=np.float32)
    ds.mcap_vec = np.full(n_syms, 1000.0, dtype=np.float64)
    ds.loaded = True

    t0 = time.perf_counter()
    res = run_backtest(
        {
            "universe": "ALL_DOWNLOADED",
            "max_capital": 100000.0,
            "per_stock_capital": 10000.0,
            "sizing_mode": "fixed",
            "stop_loss_pct": 8.0,
            "take_profit_pct": 25.0,
            "enable_trailing_sl": True,
            "trailing_sl_pct": 10.0,
            "trailing_activation_pct": 0.0,
        },
        data_store=ds,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert res["ok"] is True
    assert elapsed_ms < 1000.0, f"Backtest took {elapsed_ms:.1f} ms (expected < 1000 ms)"
    print(f"\n[Benchmark] 500 stocks x 1500 days backtest: {elapsed_ms:.1f} ms, trades={len(res['trades'])}")


def test_fastapi_endpoints(monkeypatch, test_env):
    import app.main as main_mod

    monkeypatch.setattr(main_mod, "store", test_env)
    monkeypatch.setattr(store_mod, "store", test_env)

    client = TestClient(main_mod.app)

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "Swing BO 61" in r_home.text

    r_chart_page = client.get("/chart/BREAKOUT?breakout_date=2026-11-20")
    assert r_chart_page.status_code == 200
    assert "fullChartDiv" in r_chart_page.text

    r_plotly = client.get("/static/plotly.min.js")
    assert r_plotly.status_code == 200
    assert len(r_plotly.content) > 100000

    r_status = client.get("/api/status")
    assert r_status.status_code == 200
    assert r_status.json()["store"]["loaded"] is True

    r_scr = client.post("/api/screen", json={"universe": "NIFTY_500", "scan_date": test_env.symbols["BREAKOUT"].date_strs[-16]})
    assert r_scr.status_code == 200
    assert r_scr.json()["passed_count"] >= 1

    r_bt = client.post("/api/backtest", json={"universe": "NIFTY_500", "max_capital": 100000, "per_stock_capital": 10000})
    assert r_bt.status_code == 200
    assert r_bt.json()["ok"] is True

    r_cd = client.get("/api/chart-data/BREAKOUT?timeframe=daily&breakout_date=2026-11-20")
    assert r_cd.status_code == 200
    payload = r_cd.json()
    assert payload["symbol"] == "BREAKOUT"
    assert len(payload["dates"]) > 50

    r_cd_m = client.get("/api/chart-data/BREAKOUT?strategy=mtf_sma9_high_cross&timeframe=monthly")
    assert r_cd_m.status_code == 200
    assert "m_sma_high" in r_cd_m.json()

    r_js = client.get("/static/chart_renderer.js")
    assert r_js.status_code == 200
    assert "renderSwingChart" in r_js.text


def test_strategy2_mtf_sma9_high_crossover_and_entry_growth(monkeypatch, tmp_path):
    """Verify Strategy 2: D/W/M Close crossed above SMA(High, 9), MCap >= 500, Close < 1000, plus next-day open growth %."""
    # Construct 14 months of Mon-Fri data where stock trends down/flat below 9-SMA(High),
    # then cleanly crosses above Daily, Weekly, AND Monthly 9-SMA(High) on a specific day!
    dates = pd.bdate_range("2025-01-01", "2026-04-20", freq="B")
    n = len(dates)

    # Keep price depressed around 180 for first 12 months (2025-01 .. 2026-03), then jump on 2026-04-06
    px = np.full(n, 220.0)
    # Earlier months higher (230 -> 175) so 9-month and 9-week SMA(High) sit around ~195
    px[: int(n * 0.6)] = 230.0
    px[int(n * 0.6) : -10] = 175.0
    # Cross day at index -10: jumps from 175 to 235 (above D, W, M 9-SMA of High!)
    px[-10:] = np.linspace(235.0, 258.5, 10)  # +10% after entry open

    rows = []
    for i, d in enumerate(dates):
        c = float(px[i])
        rows.append({"symbol": "MTF_PASS", "date": d, "open": c, "high": c + 2.0, "low": c - 2.0, "close": c, "volume": 100000})
        # Same price action * 6 (> 1000 price -> fails Close < 1000)
        rows.append({"symbol": "MTF_HIGHPX", "date": d, "open": c * 6, "high": (c + 2.0) * 6, "low": (c - 2.0) * 6, "close": c * 6, "volume": 100000})
        # Same price action, MCap = 400 (< 500 Cr -> fails MCap >= 500)
        rows.append({"symbol": "MTF_LOWMCAP", "date": d, "open": c, "high": c + 2.0, "low": c - 2.0, "close": c, "volume": 100000})

    ohlcv_p = tmp_path / "ohlcv.parquet"
    pd.DataFrame(rows).to_parquet(ohlcv_p, index=False)

    meta_p = tmp_path / "metadata.parquet"
    pd.DataFrame([
        {"symbol": "MTF_PASS", "name": "MTF Pass Ltd", "sector": "IT", "market_cap_cr": 1200.0},
        {"symbol": "MTF_HIGHPX", "name": "MTF High Price", "sector": "IT", "market_cap_cr": 1200.0},
        {"symbol": "MTF_LOWMCAP", "name": "MTF Low MCap", "sector": "IT", "market_cap_cr": 400.0},
    ]).to_parquet(meta_p, index=False)

    uni_p = tmp_path / "universes.json"
    uni_p.write_text(json.dumps({"universes": {"NIFTY_500": ["MTF_PASS", "MTF_HIGHPX", "MTF_LOWMCAP"]}}), encoding="utf-8")
    cm_p = tmp_path / "cache_meta.json"
    cm_p.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(store_mod, "OHLCV_FILE", ohlcv_p)
    monkeypatch.setattr(store_mod, "METADATA_FILE", meta_p)
    monkeypatch.setattr(store_mod, "CACHE_META_FILE", cm_p)
    monkeypatch.setattr(uni_mod, "UNIVERSES_FILE", uni_p)

    ds = MarketDataStore()
    ds.reload()

    cross_date = ds.symbols["MTF_PASS"].date_strs[-10]
    res = run_screener(
        universe_key="NIFTY_500",
        strategy="mtf_sma9_high_cross",
        scan_date=cross_date,
        min_market_cap_cr=500.0,
        max_close_price=1000.0,
        data_store=ds,
    )
    assert res["ok"] is True
    syms = {r["symbol"]: r for r in res["results"]}
    assert "MTF_PASS" in syms
    assert "MTF_HIGHPX" not in syms
    assert "MTF_LOWMCAP" not in syms

    # Verify next-day open entry & growth % calculation
    row = syms["MTF_PASS"]
    assert row["entry_date"] == ds.symbols["MTF_PASS"].date_strs[-9]
    assert row["entry_price"] == round(float(ds.symbols["MTF_PASS"].open[-9]), 2)
    assert row["growth_pct"] > 5.0

    # Verify Strategy 2 backtest runs cleanly and enters MTF_PASS
    bt = run_backtest(
        {
            "universe": "NIFTY_500",
            "strategy": "mtf_sma9_high_cross",
            "max_capital": 100000.0,
            "per_stock_capital": 10000.0,
            "min_market_cap_cr": 500.0,
            "max_close_price": 1000.0,
            "stop_loss_pct": 8.0,
            "take_profit_pct": 25.0,
            "enable_trailing_sl": True,
            "trailing_sl_pct": 10.0,
        },
        data_store=ds,
    )
    assert bt["ok"] is True
    assert bt["strategy"] == "mtf_sma9_high_cross"
    assert any(t["symbol"] == "MTF_PASS" for t in bt["trades"])


def test_max_open_positions_limit():
    """Verify max_open_positions caps concurrent running stocks even when cash allows more."""
    n_syms = 30
    n_dates = 20
    ds = MarketDataStore()
    dates = pd.bdate_range("2026-01-01", periods=n_dates, freq="B")
    ds.all_dates = [d.strftime("%Y-%m-%d") for d in dates]
    ds.date_to_gidx = {d: i for i, d in enumerate(ds.all_dates)}
    ds.symbol_list = [f"S{i:02d}" for i in range(n_syms)]
    ds.sym_to_idx = {s: i for i, s in enumerate(ds.symbol_list)}

    ds.mat_open = np.full((n_syms, n_dates), 100.0, dtype=np.float32)
    ds.mat_high = np.full((n_syms, n_dates), 101.0, dtype=np.float32)
    ds.mat_low = np.full((n_syms, n_dates), 99.0, dtype=np.float32)
    ds.mat_close = np.full((n_syms, n_dates), 100.0, dtype=np.float32)
    ds.mat_vol = np.full((n_syms, n_dates), 100000.0, dtype=np.float32)
    ds.mat_is_week_end = np.ones((n_syms, n_dates), dtype=bool)
    ds.mat_default_pass_no_mcap = np.ones((n_syms, n_dates), dtype=bool)
    ds.mat_prev_52w_high = np.full((n_syms, n_dates), 95.0, dtype=np.float32)
    ds.mat_breakout_pct = np.full((n_syms, n_dates), 5.0, dtype=np.float32)
    ds.mcap_vec = np.full(n_syms, 1000.0, dtype=np.float64)
    ds.loaded = True

    res = run_backtest(
        {
            "universe": "ALL_DOWNLOADED",
            "max_capital": 500000.0,
            "per_stock_capital": 10000.0,
            "max_open_positions": 20,
            "reinvest_profits": True,
            "stop_loss_pct": 10.0,
            "take_profit_pct": 50.0,
        },
        data_store=ds,
    )
    assert res["ok"] is True
    assert max(p["open_positions"] for p in res["equity_curve"]) == 20
    assert res["summary"]["open_positions"] == 20
    assert res["summary"]["total_trades"] == 20


def test_no_dust_trades_when_cash_below_per_stock_capital():
    """Ensure leftover cash < per_stock_capital (e.g. ₹63) never opens tiny undersized trades."""
    n_syms = 5
    n_dates = 10
    ds = MarketDataStore()
    dates = pd.bdate_range("2026-01-01", periods=n_dates, freq="B")
    ds.all_dates = [d.strftime("%Y-%m-%d") for d in dates]
    ds.date_to_gidx = {d: i for i, d in enumerate(ds.all_dates)}
    ds.symbol_list = [f"D{i}" for i in range(n_syms)]
    ds.sym_to_idx = {s: i for i, s in enumerate(ds.symbol_list)}

    # Stock price 330 -> 10000 // 330 = 30 shares = 9900 invested (leaves ₹100 cash!)
    # Remaining ₹100 MUST NOT buy 10 shares of a ₹10 stock!
    op = np.full((n_syms, n_dates), 330.0, dtype=np.float32)
    op[4, :] = 10.0  # cheap stock that would fit in ₹100 leftover cash
    cl = op.copy()
    ds.mat_open = op
    ds.mat_high = cl + 1.0
    ds.mat_low = cl - 1.0
    ds.mat_close = cl
    ds.mat_vol = np.full((n_syms, n_dates), 100000.0, dtype=np.float32)
    ds.mat_is_week_end = np.ones((n_syms, n_dates), dtype=bool)
    ds.mat_default_pass_no_mcap = np.ones((n_syms, n_dates), dtype=bool)
    ds.mat_prev_52w_high = np.full((n_syms, n_dates), 5.0, dtype=np.float32)
    ds.mat_breakout_pct = np.full((n_syms, n_dates), 5.0, dtype=np.float32)
    ds.mcap_vec = np.full(n_syms, 1000.0, dtype=np.float64)
    ds.loaded = True

    res = run_backtest(
        {
            "universe": "ALL_DOWNLOADED",
            "max_capital": 40000.0,  # fits exactly 4 x ₹10,000 slices, leaving ₹400 dust
            "per_stock_capital": 10000.0,
            "max_open_positions": 10,
            "reinvest_profits": True,
            "stop_loss_pct": 10.0,
            "take_profit_pct": 50.0,
        },
        data_store=ds,
    )
    assert res["ok"] is True
    assert len(res["trades"]) == 4
    for t in res["trades"]:
        assert t["invested"] >= 9000.0


def test_screener_date_range_and_exit_simulation(test_env):
    """Verify date-range screener (Weekly/Monthly) returns holding_days, status, gain %, and max gain %."""
    ds = test_env
    s_date = ds.symbols["BREAKOUT"].date_strs[-25]
    e_date = ds.symbols["BREAKOUT"].date_strs[-1]
    res = run_screener(
        universe_key="NIFTY_500",
        strategy="weekly_bo_52w",
        start_date=s_date,
        end_date=e_date,
        apply_exits=True,
        stop_loss_pct=8.0,
        take_profit_pct=25.0,
        enable_trailing_sl=True,
        trailing_sl_pct=10.0,
        exit_execution="intraday",
        data_store=ds,
    )
    assert res["ok"] is True
    assert res["passed_count"] >= 2
    assert res["total_trades"] == res["passed_count"]
    assert res["passed_trades"] + res["failed_trades"] <= res["total_trades"]
    for row in res["results"]:
        assert "holding_days" in row
        assert "status" in row
        assert "max_gain_pct" in row
        assert "exit_reason" in row


def test_dynamic_equity_pct_compounding_scales_position_size():
    """Verify equity_pct sizing scales allocation above base per_stock_capital as equity grows."""
    n_syms = 3
    n_dates = 15
    ds = MarketDataStore()
    dates = pd.bdate_range("2026-01-01", periods=n_dates, freq="B")
    ds.all_dates = [d.strftime("%Y-%m-%d") for d in dates]
    ds.date_to_gidx = {d: i for i, d in enumerate(ds.all_dates)}
    ds.symbol_list = ["WIN1", "NEXT1", "NEXT2"]
    ds.sym_to_idx = {s: i for i, s in enumerate(ds.symbol_list)}

    op = np.full((n_syms, n_dates), 100.0, dtype=np.float32)
    # WIN1 doubles from 100 -> 200 on bar 3, hits TP=50% on bar 3 so equity jumps ~105k->150k+
    op[0, 3:] = 200.0
    cl = op.copy()
    ds.mat_open = op
    ds.mat_high = cl + 1.0
    ds.mat_low = cl - 1.0
    ds.mat_close = cl
    ds.mat_vol = np.full((n_syms, n_dates), 100000.0, dtype=np.float32)
    ds.mat_is_week_end = np.ones((n_syms, n_dates), dtype=bool)
    pass_mat = np.zeros((n_syms, n_dates), dtype=bool)
    pass_mat[0, 0] = True
    pass_mat[1, 5] = True
    ds.mat_default_pass_no_mcap = pass_mat
    ds.mat_prev_52w_high = np.full((n_syms, n_dates), 90.0, dtype=np.float32)
    ds.mat_breakout_pct = np.full((n_syms, n_dates), 10.0, dtype=np.float32)
    ds.mcap_vec = np.full(n_syms, 1000.0, dtype=np.float64)
    ds.loaded = True

    res = run_backtest(
        {
            "universe": "ALL_DOWNLOADED",
            "max_capital": 100000.0,
            "per_stock_capital": 10000.0,
            "sizing_mode": "equity_pct",
            "equity_pct_per_stock": 20.0,  # 20% of equity (20k initially, then ~22k+ after WIN1 closes!)
            "max_open_positions": 10,
            "reinvest_profits": True,
            "stop_loss_pct": 10.0,
            "take_profit_pct": 50.0,
        },
        data_store=ds,
    )
    assert res["ok"] is True
    by_sym = {t["symbol"]: t for t in res["trades"]}
    assert by_sym["WIN1"]["invested"] == 20000.0
    assert by_sym["NEXT1"]["invested"] > 20000.0


def test_sanitizer_fixes_splits_and_bad_ticks_while_preserving_real_crashes():
    from app.sanitizer import get_trade_data_note, sanitize_symbol_ohlcv

    # 1. Unadjusted 1:5 stock split (e.g. BANSALWIRE pattern: 334 -> 323.05 -> 64.61)
    dates = [f"2026-10-{d:02d}" for d in range(1, 9)]
    op = np.array([334.0, 338.0, 330.0, 323.0, 64.61, 64.80, 65.50, 66.00], dtype=np.float32)
    hi = np.array([349.9, 342.0, 335.0, 327.7, 67.04, 66.20, 66.80, 67.10], dtype=np.float32)
    lo = np.array([334.0, 332.0, 325.0, 321.0, 64.61, 64.20, 64.90, 65.10], dtype=np.float32)
    cl = np.array([340.35, 335.0, 328.0, 323.05, 65.14, 64.80, 66.10, 66.50], dtype=np.float32)
    vo = np.array([10000, 11000, 9000, 12000, 60000, 55000, 50000, 52000], dtype=np.float64)

    sop, shi, slo, scl, svo, evs = sanitize_symbol_ohlcv(dates, op, hi, lo, cl, vo)
    assert len(evs) == 1
    assert evs[0]["kind"] == "split_adj"
    assert abs(evs[0]["factor"] - 0.2) < 1e-4
    assert abs(float(sop[0]) - 66.80) < 0.05
    assert abs(float(scl[3]) - 64.61) < 0.05
    assert abs(float(scl[4]) - 65.14) < 0.05
    assert get_trade_data_note(evs, "2026-10-01", "2026-10-08") is not None

    # 2. Isolated 1-day 100x tick spike (CYBERTECH pattern)
    op2 = np.array([185.0, 188.0, 19248.93, 179.83, 176.0], dtype=np.float32)
    hi2 = np.array([190.0, 191.0, 19248.93, 181.94, 180.0], dtype=np.float32)
    lo2 = np.array([184.0, 186.0, 18002.53, 171.22, 174.0], dtype=np.float32)
    cl2 = np.array([187.0, 189.5, 18023.62, 171.22, 178.6], dtype=np.float32)
    vo2 = np.full(5, 50000.0, dtype=np.float64)
    _, _, _, scl2, _, evs2 = sanitize_symbol_ohlcv(dates[:5], op2, hi2, lo2, cl2, vo2)
    assert len(evs2) == 1
    assert evs2[0]["kind"] == "tick_repair"
    assert 170.0 < float(scl2[2]) < 190.0

    # 3. Genuine intraday panic crash (YESBANK pattern: open near prev_close, crashes intraday)
    op3 = np.array([35.0, 29.4, 33.15, 20.5, 22.0], dtype=np.float32)
    hi3 = np.array([36.0, 38.0, 33.15, 22.0, 23.0], dtype=np.float32)
    lo3 = np.array([34.0, 28.0, 5.65, 15.0, 19.0], dtype=np.float32)
    cl3 = np.array([35.5, 36.8, 16.15, 21.25, 22.5], dtype=np.float32)
    _, _, _, scl3, _, evs3 = sanitize_symbol_ohlcv(dates[:5], op3, hi3, lo3, cl3, vo2)
    assert evs3 == []
    assert abs(float(scl3[2]) - 16.15) < 1e-4


def test_screener_max_open_positions_cap():
    from app.screener import _apply_max_open_positions

    cands = [
        {"symbol": "A", "date": "2026-09-18", "entry_date": "2026-09-21", "exit_date": "2026-12-18", "status": "OPEN", "breakout_pct": 5.0},
        {"symbol": "B", "date": "2026-09-18", "entry_date": "2026-09-21", "exit_date": "2026-10-10", "status": "CLOSED", "breakout_pct": 4.0},
        {"symbol": "C", "date": "2026-09-18", "entry_date": "2026-09-21", "exit_date": "2026-12-18", "status": "OPEN", "breakout_pct": 2.0},
        # Enters after B closes on 2026-10-10, so slot frees up on 2026-10-12
        {"symbol": "D", "date": "2026-10-09", "entry_date": "2026-10-12", "exit_date": "2026-12-18", "status": "OPEN", "breakout_pct": 3.0},
    ]
    admitted, skipped = _apply_max_open_positions(cands, max_open=2)
    assert skipped == 1
    assert [r["symbol"] for r in admitted] == ["A", "B", "D"]
    assert sum(1 for r in admitted if r["status"] == "OPEN") == 2


def test_layer2_institutional_masks_and_backtest_integration():
    from app.layer2 import compute_layer2_masks_1d, evaluate_layer2_matrix

    # 80-bar steady uptrend ending with a 2x green volume bar + bullish FVG
    n = 80
    op = np.linspace(100.0, 140.0, n, dtype=np.float32)
    cl = op + 1.5
    hi = cl + 0.5
    lo = op - 0.5
    vo = np.full(n, 10000.0, dtype=np.float64)
    # Bullish FVG at n-4 and 2.5x green volume surge at n-2
    lo[n - 4] = hi[n - 6] + 2.0
    hi[n - 4] = lo[n - 4] + 3.0
    op[n - 4] = lo[n - 4] + 0.2
    cl[n - 4] = hi[n - 4] - 0.2
    vo[n - 4] = 18000.0
    vo[n - 2] = 25000.0

    m = compute_layer2_masks_1d(op, hi, lo, cl, vo)
    assert bool(m["near_52h"][-1]) is True
    assert bool(m["sma50_up"][-1]) is True
    assert bool(m["obv_rising"][-1]) is True
    assert bool(m["inst_vol_10d"][-1]) is True
    assert bool(m["fvg_15d"][-1]) is True

    # Verify evaluate_layer2_matrix combines matrices cleanly without mutating inputs
    ds = MarketDataStore()
    ds.all_dates = [f"2026-01-{i+1:02d}" for i in range(5)]
    ds.symbol_list = ["S1", "S2"]
    ds.mat_l2_near_52h = np.array([[True, True, False, True, True], [False, True, True, False, False]], dtype=bool)
    ds.mat_l2_sma50_up = np.array([[True, False, True, True, True], [True, True, False, True, False]], dtype=bool)
    ds.mat_l2_inst_vol_10d = np.array([[False, True, True, True, True], [True, True, True, True, True]], dtype=bool)
    ds.mat_l2_obv_rising = np.ones((2, 5), dtype=bool)
    ds.mat_l2_fvg_15d = np.ones((2, 5), dtype=bool)

    out = evaluate_layer2_matrix(ds, "inst_vol_10d")
    assert out is not None
    assert out[0, 3] is np.bool_(True)
    assert out[0, 0] is np.bool_(False)
    assert out[1, 0] is np.bool_(False)


def test_screener_mtm_drawdown_and_layer2_chart_details(test_env):
    from app.layer2 import compute_layer2_chart_details

    sd = test_env.symbols["SL_LOSER"]
    s_date = sd.date_strs[-25]
    e_date = sd.date_strs[-1]
    res = run_screener(
        universe_key="NIFTY_500",
        strategy="weekly_bo_52w",
        start_date=s_date,
        end_date=e_date,
        apply_exits=True,
        stop_loss_pct=8.0,
        max_capital=100000.0,
        per_stock_capital=10000.0,
        data_store=test_env,
    )
    assert res["ok"] is True
    assert "max_drawdown" in res and "max_drawdown_pct" in res
    assert res["max_drawdown"] >= 0.0 and res["max_drawdown_pct"] >= 0.0

    l2_det = compute_layer2_chart_details(sd, 0, len(sd.close), breakout_date=s_date)
    assert l2_det["snapshot"] is not None
    assert len(l2_det["sma_50"]) == len(sd.close)
    assert len(l2_det["inst_vol_flags"]) == len(sd.close)





