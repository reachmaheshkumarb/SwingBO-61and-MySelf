from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import numpy as np
import plotly
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.backtester import run_backtest
from app.config import DEFAULT_CONFIG, HOST, PORT, UNIVERSE_DEFS
from app.downloader import download_manager
from app.screener import run_screener
from app.store import (
    compute_live_period_sma,
    compute_live_weekly_sma,
    rolling_max_prev_1d,
    rolling_mean_1d,
    store,
)
from app.universe import get_universe_summary, refresh_all_universes

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
PLOTLY_JS_PATH = Path(plotly.__file__).resolve().parent / "package_data" / "plotly.min.js"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logger.info("Loading local market data cache...")
    summary = store.reload()
    if summary["loaded"]:
        logger.info(
            "Loaded %d stocks (%s to %s) in %.1f ms",
            summary["symbols_count"],
            summary["min_date"],
            summary["max_date"],
            summary["load_time_ms"],
        )
    else:
        logger.info("No local cache yet. Ready for bulk download.")
    yield


app = FastAPI(title="Swing BO 61 — NSE Screener & Backtester", lifespan=lifespan)


@app.middleware("http")
async def disable_app_asset_cache(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path != "/static/plotly.min.js" and (
        path == "/" or path.startswith("/chart/") or path.startswith("/static/")
    ):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


@app.get("/static/plotly.min.js")
def serve_plotly_js() -> FileResponse:
    if not PLOTLY_JS_PATH.exists():
        raise HTTPException(status_code=404, detail="plotly.min.js not found")
    return FileResponse(PLOTLY_JS_PATH, media_type="application/javascript")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class DownloadRequest(BaseModel):
    universe: str = "NIFTY_500"
    history_years: int = 15
    mode: str = "full"  # "full" or "incremental"


class ScreenerRequest(BaseModel):
    universe: str = "NIFTY_500"
    strategy: str = "weekly_bo_52w"
    scan_date: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    breakout_weeks: int = 52
    min_market_cap_cr: float = 300.0
    daily_sma_fast: int = 200
    daily_sma_slow: int = 400
    weekly_sma_fast: int = 200
    weekly_sma_slow: int = 400
    include_missing_mcap: bool = False
    require_week_end: bool = False
    daily_sma_high_period: int = 9
    weekly_sma_high_period: int = 9
    monthly_sma_high_period: int = 9
    max_close_price: float = 1000.0
    layer2_filter: str = "none"
    apply_exits: bool = True
    stop_loss_pct: float = 8.0
    take_profit_pct: float = 500.0
    enable_trailing_sl: bool = True
    trailing_sl_pct: float = 10.0
    trailing_activation_pct: float = 15.0
    trail_reference: str = "high"
    exit_execution: str = "close"
    breakeven_trigger_pct: float = 10.0
    max_open_positions: int = 0
    layer2_filter: str = "none"
    max_capital: float = 100000.0
    per_stock_capital: float = 10000.0


class BacktestRequest(BaseModel):
    universe: str = "NIFTY_500"
    strategy: str = "weekly_bo_52w"
    start_date: str | None = None
    end_date: str | None = None
    max_capital: float = 100000.0
    per_stock_capital: float = 10000.0
    sizing_mode: str = "fixed"
    equity_pct_per_stock: float = 5.0
    max_open_positions: int = 20
    reinvest_profits: bool = True
    stop_loss_pct: float = 8.0
    take_profit_pct: float = 25.0
    enable_trailing_sl: bool = True
    trailing_sl_pct: float = 10.0
    trailing_activation_pct: float = 0.0
    trail_reference: str = "high"
    breakeven_trigger_pct: float = 0.0
    signal_timing: str = "week_end"
    entry_price_mode: str = "next_open"
    exit_execution: str = "intraday"
    fresh_breakout_only: bool = False
    apply_market_cap_filter: bool = True
    include_missing_mcap: bool = False
    min_market_breadth_pct: float = 0.0
    slippage_pct: float = 0.0
    rank_by: str = "breakout_pct"
    breakout_weeks: int = 52
    min_market_cap_cr: float = 300.0
    daily_sma_fast: int = 200
    daily_sma_slow: int = 400
    weekly_sma_fast: int = 200
    weekly_sma_slow: int = 400
    daily_sma_high_period: int = 9
    weekly_sma_high_period: int = 9
    monthly_sma_high_period: int = 9
    max_close_price: float = 1000.0
    layer2_filter: str = "none"


@app.get("/", response_class=HTMLResponse)
def index_page() -> HTMLResponse:
    return HTMLResponse((STATIC_DIR / "index.html").read_text(encoding="utf-8"))


@app.get("/chart/{symbol}", response_class=HTMLResponse)
def maximized_chart_page(symbol: str) -> HTMLResponse:
    return HTMLResponse((STATIC_DIR / "chart.html").read_text(encoding="utf-8"))


@app.get("/api/status")
def api_status() -> dict[str, Any]:
    return {
        "store": store.get_summary(),
        "universes": get_universe_summary(),
        "universe_defs": UNIVERSE_DEFS,
        "defaults": DEFAULT_CONFIG,
        "download": download_manager.get_status(),
    }


@app.post("/api/universes/refresh")
def api_refresh_universes() -> dict[str, Any]:
    res = refresh_all_universes()
    return {
        "ok": True,
        "updated_at": res.get("updated_at"),
        "universes": get_universe_summary(),
        "errors": res.get("errors", {}),
    }


@app.post("/api/download/start")
def api_download_start(req: DownloadRequest) -> dict[str, Any]:
    started = download_manager.start_download(
        universe_key=req.universe,
        history_years=req.history_years,
        mode=req.mode,
        on_complete=store.reload,
    )
    if not started:
        return {"ok": False, "message": "A download is already in progress."}
    return {"ok": True, "status": download_manager.get_status()}


@app.post("/api/download/cancel")
def api_download_cancel() -> dict[str, Any]:
    download_manager.cancel()
    return {"ok": True}


@app.get("/api/download/status")
def api_download_status() -> dict[str, Any]:
    return {
        "download": download_manager.get_status(),
        "store": store.get_summary(),
    }


@app.post("/api/screen")
def api_screen(req: ScreenerRequest) -> dict[str, Any]:
    return run_screener(
        universe_key=req.universe,
        strategy=req.strategy,
        scan_date=req.scan_date,
        start_date=req.start_date,
        end_date=req.end_date,
        breakout_weeks=req.breakout_weeks,
        min_market_cap_cr=req.min_market_cap_cr,
        daily_sma_fast=req.daily_sma_fast,
        daily_sma_slow=req.daily_sma_slow,
        weekly_sma_fast=req.weekly_sma_fast,
        weekly_sma_slow=req.weekly_sma_slow,
        include_missing_mcap=req.include_missing_mcap,
        require_week_end=req.require_week_end,
        daily_sma_high_period=req.daily_sma_high_period,
        weekly_sma_high_period=req.weekly_sma_high_period,
        monthly_sma_high_period=req.monthly_sma_high_period,
        max_close_price=req.max_close_price,
        apply_exits=req.apply_exits,
        stop_loss_pct=req.stop_loss_pct,
        take_profit_pct=req.take_profit_pct,
        enable_trailing_sl=req.enable_trailing_sl,
        trailing_sl_pct=req.trailing_sl_pct,
        trailing_activation_pct=req.trailing_activation_pct,
        trail_reference=req.trail_reference,
        exit_execution=req.exit_execution,
        breakeven_trigger_pct=req.breakeven_trigger_pct,
        max_open_positions=req.max_open_positions,
        layer2_filter=req.layer2_filter,
        max_capital=req.max_capital,
        per_stock_capital=req.per_stock_capital,
    )


@app.post("/api/backtest")
def api_backtest(req: BacktestRequest) -> dict[str, Any]:
    return run_backtest(req.model_dump())


def _clean_float_list(arr: np.ndarray, start: int, end: int) -> list[float | None]:
    sub = arr[start:end]
    return [None if np.isnan(x) else round(float(x), 2) for x in sub]


@app.get("/api/chart-data/{symbol}")
def api_chart_data(
    symbol: str,
    strategy: str = "weekly_bo_52w",
    timeframe: str = Query("daily", pattern="^(daily|weekly|monthly)$"),
    breakout_date: str | None = None,
    exit_date: str | None = None,
    bars_before: int = 160,
    bars_after: int = 80,
    all_history: bool = False,
    breakout_weeks: int = 52,
    daily_sma_fast: int = 200,
    daily_sma_slow: int = 400,
    weekly_sma_fast: int = 200,
    weekly_sma_slow: int = 400,
    daily_sma_high_period: int = 9,
    weekly_sma_high_period: int = 9,
    monthly_sma_high_period: int = 9,
) -> dict[str, Any]:
    sym = symbol.strip().upper()
    sd = store.symbols.get(sym)
    if sd is None:
        raise HTTPException(status_code=404, detail=f"Symbol '{sym}' not found in local data.")

    d_sma_h = np.array([], dtype=np.float32)
    w_sma_h = np.array([], dtype=np.float32)
    m_sma_h = np.array([], dtype=np.float32)

    if timeframe == "monthly":
        dates = sd.m_dates_str
        op = sd.m_open
        hi = sd.m_high
        lo = sd.m_low
        cl = sd.m_close
        vol = sd.m_volume
        n_m = len(dates)
        p52 = np.full(n_m, np.nan, dtype=np.float32)
        d_f = np.full(n_m, np.nan, dtype=np.float32)
        d_s = np.full(n_m, np.nan, dtype=np.float32)
        w_f = np.full(n_m, np.nan, dtype=np.float32)
        w_s = np.full(n_m, np.nan, dtype=np.float32)
        m_sma_h = rolling_mean_1d(sd.m_high, monthly_sma_high_period)
        d_sma_h = np.full(n_m, np.nan, dtype=np.float32)
        w_sma_h = np.full(n_m, np.nan, dtype=np.float32)
    elif timeframe == "weekly":
        dates = sd.w_dates_str
        op = sd.w_open
        hi = sd.w_high
        lo = sd.w_low
        cl = sd.w_close
        vol = sd.w_volume
        p52 = rolling_max_prev_1d(sd.w_high, breakout_weeks)
        w_f = rolling_mean_1d(sd.w_close, weekly_sma_fast)
        w_s = rolling_mean_1d(sd.w_close, weekly_sma_slow)
        d_f = np.full(len(dates), np.nan, dtype=np.float32)
        d_s = np.full(len(dates), np.nan, dtype=np.float32)
        w_sma_h = rolling_mean_1d(sd.w_high, weekly_sma_high_period)
        d_sma_h = np.full(len(dates), np.nan, dtype=np.float32)
        m_sma_h = np.full(len(dates), np.nan, dtype=np.float32)
    else:
        dates = sd.date_strs
        op = sd.open
        hi = sd.high
        lo = sd.low
        cl = sd.close
        vol = sd.volume
        if (
            breakout_weeks == 52
            and daily_sma_fast == 200
            and daily_sma_slow == 400
            and weekly_sma_fast == 200
            and weekly_sma_slow == 400
        ):
            p52 = sd.prev_52w_high
            d_f = sd.d_sma_200
            d_s = sd.d_sma_400
            w_f = sd.w_sma_200_live
            w_s = sd.w_sma_400_live
        else:
            p52 = rolling_max_prev_1d(sd.w_high, breakout_weeks)[sd.week_ids]
            d_f = rolling_mean_1d(sd.close, daily_sma_fast)
            d_s = rolling_mean_1d(sd.close, daily_sma_slow)
            w_f = compute_live_weekly_sma(sd.close, sd.week_ids, sd.w_close, weekly_sma_fast)
            w_s = compute_live_weekly_sma(sd.close, sd.week_ids, sd.w_close, weekly_sma_slow)

        if daily_sma_high_period == 9 and weekly_sma_high_period == 9 and monthly_sma_high_period == 9:
            d_sma_h = sd.d_sma_high_9
            w_sma_h = sd.w_sma_high_9_live
            m_sma_h = sd.m_sma_high_9_live
        else:
            d_sma_h = rolling_mean_1d(sd.high, daily_sma_high_period)
            w_sma_h = compute_live_period_sma(sd.running_w_high, sd.week_ids, sd.w_high, weekly_sma_high_period)
            m_sma_h = compute_live_period_sma(sd.running_m_high, sd.month_ids, sd.m_high, monthly_sma_high_period)

    n = len(dates)
    if all_history or not breakout_date:
        start_i = max(0, n - 500) if not all_history else 0
        end_i = n
    else:
        import bisect

        bo_i = bisect.bisect_left(dates, breakout_date)
        bo_i = min(max(bo_i, 0), n - 1)
        ex_i = bisect.bisect_left(dates, exit_date) if exit_date else bo_i
        ex_i = min(max(ex_i, bo_i), n - 1)
        divisor = 20 if timeframe == "monthly" else (5 if timeframe == "weekly" else 1)
        before_cnt = max(40, bars_before // divisor)
        after_cnt = max(18, bars_after // divisor)
        start_i = max(0, bo_i - before_cnt)
        end_i = min(n, ex_i + after_cnt)

    layer2_payload = None
    if timeframe == "daily":
        from app.layer2 import compute_layer2_chart_details

        layer2_payload = compute_layer2_chart_details(sd, start_i, end_i, breakout_date=breakout_date)

    return {
        "symbol": sym,
        "name": sd.name,
        "sector": sd.sector,
        "strategy": strategy,
        "market_cap_cr": None if np.isnan(sd.market_cap_cr) else round(float(sd.market_cap_cr), 1),
        "timeframe": timeframe,
        "dates": dates[start_i:end_i],
        "open": _clean_float_list(op, start_i, end_i),
        "high": _clean_float_list(hi, start_i, end_i),
        "low": _clean_float_list(lo, start_i, end_i),
        "close": _clean_float_list(cl, start_i, end_i),
        "volume": [int(v) for v in vol[start_i:end_i]],
        "prev_52w_high": _clean_float_list(p52, start_i, end_i),
        "d_sma_fast": _clean_float_list(d_f, start_i, end_i),
        "d_sma_slow": _clean_float_list(d_s, start_i, end_i),
        "w_sma_fast": _clean_float_list(w_f, start_i, end_i),
        "w_sma_slow": _clean_float_list(w_s, start_i, end_i),
        "d_sma_high": _clean_float_list(d_sma_h, start_i, end_i),
        "w_sma_high": _clean_float_list(w_sma_h, start_i, end_i),
        "m_sma_high": _clean_float_list(m_sma_h, start_i, end_i),
        "sanitized_events": sd.sanitized_events,
        "layer2": layer2_payload,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=HOST, port=PORT, reload=False)
