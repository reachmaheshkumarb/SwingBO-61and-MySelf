from __future__ import annotations

import io
import json
import logging
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import requests

from app.config import DATA_DIR, FALLBACK_EQUITY_CSV, UNIVERSE_DEFS, UNIVERSES_FILE

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/csv,application/json,text/plain,*/*",
}


def _clean_symbols(raw: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for s in raw:
        sym = str(s).strip().upper()
        if not sym or sym == "NAN" or "NIFTY" in sym and " " in sym:
            continue
        if sym.endswith(".NS"):
            sym = sym[:-3]
        if sym not in seen:
            seen.add(sym)
            out.append(sym)
    return sorted(out)


def _fetch_from_nse_lib(nse_index: str) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """Fetch index constituents (and optional metadata) using the installed `nse` package."""
    from nse import NSE

    meta: dict[str, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory() as tmpdir:
        with NSE(download_folder=tmpdir, timeout=15) as client:
            resp = client.listEquityStocksByIndex(index=nse_index)
    rows = resp.get("data", []) if isinstance(resp, dict) else []
    symbols: list[str] = []
    for row in rows:
        sym = str(row.get("symbol", "")).strip().upper()
        # Skip the index summary row itself (NSE includes index name as symbol in row 0)
        if not sym or sym == nse_index.upper() or row.get("priority") == 1:
            continue
        symbols.append(sym)
        row_meta = row.get("meta", {}) or {}
        company_name = row_meta.get("companyName") or row.get("symbol")
        industry = row_meta.get("industry") or ""
        # NSE ffmc is Free Float Market Cap in INR; store if helpful as fallback
        meta[sym] = {
            "name": str(company_name or sym),
            "sector": str(industry or ""),
        }
    return _clean_symbols(symbols), meta


def _fetch_from_csv_url(url: str) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """Fetch constituents from NiftyIndices CSV or NSE EQUITY_L.csv."""
    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    df = pd.read_csv(io.StringIO(resp.text))
    return _parse_constituents_df(df)


def _parse_constituents_df(df: pd.DataFrame) -> tuple[list[str], dict[str, dict[str, Any]]]:
    cols = {c.strip().upper(): c for c in df.columns}
    sym_col = cols.get("SYMBOL")
    if not sym_col:
        return [], {}

    # If EQUITY_L.csv, keep only Cash EQ / BE / SM? Filter cash EQ series (and BE/BZ if desired; EQ is primary)
    if "SERIES" in cols:
        series_col = cols["SERIES"]
        df = df[df[series_col].astype(str).str.strip().str.upper().isin(["EQ", "BE"])]

    name_col = cols.get("COMPANY NAME") or cols.get("NAME OF COMPANY")
    ind_col = cols.get("INDUSTRY")

    meta: dict[str, dict[str, Any]] = {}
    symbols: list[str] = []
    for _, row in df.iterrows():
        sym = str(row[sym_col]).strip().upper()
        if not sym or sym == "NAN":
            continue
        symbols.append(sym)
        meta[sym] = {
            "name": str(row[name_col]).strip() if name_col and pd.notna(row[name_col]) else sym,
            "sector": str(row[ind_col]).strip() if ind_col and pd.notna(row[ind_col]) else "",
        }
    return _clean_symbols(symbols), meta


def fetch_universe(universe_key: str) -> tuple[list[str], dict[str, dict[str, Any]], str]:
    """Fetch symbol list for a universe from NSE / NiftyIndices / fallback."""
    spec = UNIVERSE_DEFS.get(universe_key)
    if not spec:
        raise ValueError(f"Unknown universe: {universe_key}")

    errors: list[str] = []

    # 1. Try NSE API first if nse_index is defined
    if spec.get("nse_index"):
        try:
            syms, meta = _fetch_from_nse_lib(spec["nse_index"])
            if syms:
                return syms, meta, "nse_api"
        except Exception as exc:
            errors.append(f"nse_api: {exc}")

    # 2. Try CSV URL (NiftyIndices or NSE EQUITY_L.csv)
    if spec.get("csv_url"):
        try:
            syms, meta = _fetch_from_csv_url(spec["csv_url"])
            if syms:
                return syms, meta, "csv_url"
        except Exception as exc:
            errors.append(f"csv_url: {exc}")

    # 3. For ALL_NSE, try local fallback EQUITY_L.csv if present
    if universe_key == "ALL_NSE" and FALLBACK_EQUITY_CSV.exists():
        try:
            df = pd.read_csv(FALLBACK_EQUITY_CSV)
            syms, meta = _parse_constituents_df(df)
            if syms:
                return syms, meta, "local_equity_l"
        except Exception as exc:
            errors.append(f"local_csv: {exc}")

    raise RuntimeError(f"Could not fetch universe {universe_key}: {'; '.join(errors)}")


def refresh_all_universes(selected_keys: list[str] | None = None) -> dict[str, Any]:
    """Fetch and persist universes to data/universes.json."""
    existing = load_universes_raw()
    universes: dict[str, list[str]] = existing.get("universes", {})
    symbol_info: dict[str, dict[str, Any]] = existing.get("symbol_info", {})
    sources: dict[str, str] = existing.get("sources", {})

    keys = selected_keys or list(UNIVERSE_DEFS.keys())
    errors: dict[str, str] = {}
    for key in keys:
        try:
            syms, meta, src = fetch_universe(key)
            universes[key] = syms
            sources[key] = src
            for sym, info in meta.items():
                cur = symbol_info.get(sym, {})
                if info.get("name") and (not cur.get("name") or cur.get("name") == sym):
                    cur["name"] = info["name"]
                if info.get("sector") and not cur.get("sector"):
                    cur["sector"] = info["sector"]
                symbol_info[sym] = cur
        except Exception as exc:
            logger.warning("Failed to fetch universe %s: %s", key, exc)
            errors[key] = str(exc)

    payload = {
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "universes": universes,
        "symbol_info": symbol_info,
        "sources": sources,
        "errors": errors,
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UNIVERSES_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def load_universes_raw() -> dict[str, Any]:
    if UNIVERSES_FILE.exists():
        try:
            return json.loads(UNIVERSES_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"updated_at": None, "universes": {}, "symbol_info": {}, "sources": {}}


def get_universe_summary() -> list[dict[str, Any]]:
    raw = load_universes_raw()
    universes = raw.get("universes", {})
    sources = raw.get("sources", {})
    out: list[dict[str, Any]] = []
    for key, spec in UNIVERSE_DEFS.items():
        syms = universes.get(key, [])
        out.append({
            "key": key,
            "label": spec["label"],
            "count": len(syms),
            "source": sources.get(key, ""),
        })
    return out


def get_universe_symbols(universe_key: str) -> list[str]:
    raw = load_universes_raw()
    syms = raw.get("universes", {}).get(universe_key, [])
    if syms:
        return syms
    # Lazy-fetch single universe if missing locally
    try:
        updated = refresh_all_universes([universe_key])
        return updated.get("universes", {}).get(universe_key, [])
    except Exception:
        return []
