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
    "strategy": "mtf_sma9_high_cross",
    "history_years": 15,
    "screener": {
        "breakout_weeks": 52,
        "min_market_cap_cr": 300.0,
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
        "max_open_positions": 20,
        "reinvest_profits": True,
        "stop_loss_pct": 8.0,
        "take_profit_pct": 25.0,
        "enable_trailing_sl": True,
        "trailing_sl_pct": 10.0,
        "trailing_activation_pct": 0.0,
        "trail_reference": "high",  # "high" or "close"
        "breakeven_trigger_pct": 0.0,
        "signal_timing": "week_end",  # "week_end" or "daily_live"
        "entry_price_mode": "next_open",  # "next_open" or "signal_close"
        "exit_execution": "intraday",  # "intraday" or "close"
        "fresh_breakout_only": False,
        "apply_market_cap_filter": True,
        "slippage_pct": 0.0,
        "rank_by": "breakout_pct",  # "breakout_pct", "volume_ratio", "market_cap"
    },
    "strategy_backtest_defaults": {
        "weekly_bo_52w": {
            "universe": "NIFTY_500",
            "date_range_years": 3,
            "max_capital": 100000.0,
            "per_stock_capital": 10000.0,
            "sizing_mode": "fixed",  # "fixed" or "equity_pct"
            "equity_pct_per_stock": 5.0,
            "max_open_positions": 20,
            "reinvest_profits": True,
            "slippage_pct": 0.0,
            "rank_by": "breakout_pct",
            "stop_loss_pct": 8.0,
            "take_profit_pct": 25.0,
            "enable_trailing_sl": True,
            "trailing_sl_pct": 10.0,
            "trailing_activation_pct": 0.0,
            "trail_reference": "high",
            "breakeven_trigger_pct": 0.0,
            "signal_timing": "week_end",
            "entry_price_mode": "next_open",
            "exit_execution": "intraday",
            "fresh_breakout_only": False,
            "apply_market_cap_filter": True,
            "min_market_breadth_pct": 0.0,
        },
        "mtf_sma9_high_cross": {
            "universe": "ALL_NSE",
            "date_range_years": 1,  # Option #1 (1Y Fixed ₹10k) default
            "preset": "opt1_fixed_1y",
            "max_capital": 100000.0,
            "per_stock_capital": 10000.0,
            "sizing_mode": "fixed",  # "fixed" or "equity_pct"
            "equity_pct_per_stock": 5.0,
            "max_open_positions": 30,
            "reinvest_profits": True,
            "slippage_pct": 0.0,
            "rank_by": "breakout_pct",
            "stop_loss_pct": 14.0,
            "take_profit_pct": 500.0,
            "enable_trailing_sl": True,
            "trailing_sl_pct": 6.0,
            "trailing_activation_pct": 8.0,
            "trail_reference": "high",
            "breakeven_trigger_pct": 0.0,
            "signal_timing": "daily_live",
            "entry_price_mode": "next_open",
            "exit_execution": "close",
            "fresh_breakout_only": False,
            "apply_market_cap_filter": True,
            "min_market_breadth_pct": 0.0,
        },
    },
}

HOST = os.environ.get("SWING_BO_HOST", "127.0.0.1")
PORT = int(os.environ.get("SWING_BO_PORT", "8050"))
