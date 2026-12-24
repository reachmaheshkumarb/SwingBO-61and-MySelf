from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

UNIVERSES_FILE = DATA_DIR / "universes.json"
METADATA_FILE = DATA_DIR / "metadata.parquet"
OHLCV_FILE = DATA_DIR / "ohlcv.parquet"
CACHE_META_FILE = DATA_DIR / "cache_meta.json"
PAPER_TRADING_FILE = DATA_DIR / "paper_trading.json"
FALLBACK_EQUITY_CSV = BASE_DIR.parent / "EQUITY_L.csv"

# Universe definitions: key -> (Display Name, NSE Index Name, NiftyIndices CSV URL)
UNIVERSE_DEFS: dict[str, dict[str, str]] = {
    "NIFTY_50": {
        "label": "Nifty 50",
        "nse_index": "NIFTY 50",
        "csv_url": "https://www.niftyindices.com/IndexConstituent/ind_nifty50list.csv",
    },
    "NIFTY_100": {
        "label": "Nifty 100",
        "nse_index": "NIFTY 100",
        "csv_url": "https://www.niftyindices.com/IndexConstituent/ind_nifty100list.csv",
    },
    "NIFTY_200": {
        "label": "Nifty 200",
        "nse_index": "NIFTY 200",
        "csv_url": "https://www.niftyindices.com/IndexConstituent/ind_nifty200list.csv",
    },
    "NIFTY_500": {
        "label": "Nifty 500",
        "nse_index": "NIFTY 500",
        "csv_url": "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv",
    },
    "NIFTY_MIDCAP_150": {
        "label": "Nifty Midcap 150",
        "nse_index": "NIFTY MIDCAP 150",
        "csv_url": "https://www.niftyindices.com/IndexConstituent/ind_niftymidcap150list.csv",
    },
    "NIFTY_SMALLCAP_250": {
        "label": "Nifty Smallcap 250",
        "nse_index": "NIFTY SMALLCAP 250",
        "csv_url": "https://www.niftyindices.com/IndexConstituent/ind_niftysmallcap250list.csv",
    },
    "NIFTY_TOTAL_MARKET": {
        "label": "Nifty Total Market (750)",
        "nse_index": "NIFTY TOTAL MARKET",
        "csv_url": "https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv",
    },
    "FNO_STOCKS": {
        "label": "NSE F&O Stocks",
        "nse_index": "SECURITIES IN F&O",
        "csv_url": "",
    },
    "ALL_NSE": {
        "label": "All NSE Stocks (Cash EQ)",
        "nse_index": "",
        "csv_url": "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
    },
}

DEFAULT_CONFIG = {
    "universe": "ALL_NSE",
    "strategy": "weekly_bo_52w",
    "history_years": 15,
    "screener": {
        "breakout_weeks": 52,
        "min_market_cap_cr": 500.0,
        "daily_sma_fast": 200,
        "daily_sma_slow": 400,
        "weekly_sma_fast": 200,
        "weekly_sma_slow": 400,
        "include_missing_mcap": False,
    },
    "mtf_sma_cross": {
        "daily_sma_high_period": 9,
        "weekly_sma_high_period": 9,
        "monthly_sma_high_period": 9,
        "min_market_cap_cr": 500.0,
        "max_close_price": 1000.0,
        "include_missing_mcap": False,
    },
    "backtest": {
        "max_capital": 100000.0,
        "per_stock_capital": 10000.0,
        "sizing_mode": "equity_pct",
        "equity_pct_per_stock": 2.0,
        "max_open_positions": 25,
        "reinvest_profits": True,
        "stop_loss_pct": 16.0,
        "take_profit_pct": 15000.0,
        "enable_trailing_sl": True,
        "trailing_sl_pct": 10.0,
        "trailing_activation_pct": 12.0,
        "trail_reference": "high",  # "high" or "close"
        "breakeven_trigger_pct": 0.0,
        "signal_timing": "week_end",  # "week_end" or "daily_live"
        "entry_price_mode": "next_open",  # "next_open" or "signal_close"
        "exit_execution": "intraday",  # "intraday" or "close"
        "fresh_breakout_only": False,
        "apply_market_cap_filter": True,
        "slippage_pct": 0.0,
        "rank_by": "breakout_pct",  # "breakout_pct", "volume_ratio", "market_cap"
        "layer2_filter": "inst_trend_obv",
    },
    "strategy_backtest_defaults": {
        "weekly_bo_52w": {
            "universe": "ALL_NSE",
            "date_range_years": 10,
            "preset": "opt2_dyn5_comp",
            "max_capital": 100000.0,
            "per_stock_capital": 10000.0,
            "sizing_mode": "equity_pct",  # "fixed" or "equity_pct"
            "equity_pct_per_stock": 2.0,
            "max_open_positions": 25,
            "reinvest_profits": True,
            "slippage_pct": 0.0,
            "rank_by": "breakout_pct",
            "stop_loss_pct": 16.0,
            "take_profit_pct": 15000.0,
            "enable_trailing_sl": True,
            "trailing_sl_pct": 10.0,
            "trailing_activation_pct": 12.0,
            "trail_reference": "high",
            "breakeven_trigger_pct": 0.0,
            "signal_timing": "week_end",
            "entry_price_mode": "next_open",
            "exit_execution": "intraday",
            "fresh_breakout_only": False,
            "apply_market_cap_filter": True,
            "min_market_breadth_pct": 0.0,
            "min_market_cap_cr": 500.0,
            "layer2_filter": "inst_trend_obv",
        },
        "mtf_sma9_high_cross": {
            "universe": "ALL_NSE",
            "date_range_years": 10,
            "preset": "opt2_dyn5_comp",
            "max_capital": 100000.0,
            "per_stock_capital": 10000.0,
            "sizing_mode": "equity_pct",  # "fixed" or "equity_pct"
            "equity_pct_per_stock": 2.0,
            "max_open_positions": 25,
            "reinvest_profits": True,
            "slippage_pct": 0.0,
            "rank_by": "breakout_pct",
            "stop_loss_pct": 16.0,
            "take_profit_pct": 15000.0,
            "enable_trailing_sl": True,
            "trailing_sl_pct": 10.0,
            "trailing_activation_pct": 12.0,
            "trail_reference": "high",
            "breakeven_trigger_pct": 0.0,
            "signal_timing": "daily_live",
            "entry_price_mode": "next_open",
            "exit_execution": "intraday",
            "fresh_breakout_only": False,
            "apply_market_cap_filter": True,
            "min_market_breadth_pct": 0.0,
            "min_market_cap_cr": 500.0,
            "layer2_filter": "inst_trend_obv",
        },
    },
}

DEFAULT_PAPER_CHARGES = {
    "brokerage_pct": 0.0,         # % per order (0% for Zerodha CNC delivery)
    "brokerage_cap": 0.0,         # max ₹ brokerage per order if % > 0 (0 = no cap)
    "brokerage_flat": 0.0,        # flat ₹ per order (used if > 0 instead of %)
    "stt_buy_pct": 0.1,           # NSE delivery STT on buy
    "stt_sell_pct": 0.1,          # NSE delivery STT on sell
    "exchange_txn_pct": 0.00297,  # NSE cash transaction charge
    "sebi_pct": 0.0001,           # ₹10 / crore
    "stamp_duty_buy_pct": 0.015,  # Stamp duty (buy side only)
    "gst_pct": 18.0,              # GST on (brokerage + exchange txn + SEBI)
    "dp_charge_sell": 15.34,      # ₹13 + 18% GST per sell scrip (DP charge)
    "stcg_tax_pct": 20.0,         # STCG tax rate (<= 365 calendar days)
    "ltcg_tax_pct": 12.5,         # LTCG tax rate (> 365 calendar days)
    "ltcg_exemption": 125000.0,   # Annual ₹ LTCG exemption per FY
    "apply_ltcg_exemption": True,
}

HOST = os.environ.get("SWING_BO_HOST", "127.0.0.1")
PORT = int(os.environ.get("SWING_BO_PORT", "8050"))
