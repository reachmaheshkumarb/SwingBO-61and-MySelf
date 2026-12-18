from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from typing import Any, Callable

import numpy as np
import pandas as pd
import yfinance as yf

from app.config import CACHE_META_FILE, DATA_DIR, METADATA_FILE, OHLCV_FILE, UNIVERSE_DEFS
from app.universe import get_universe_symbols, load_universes_raw, refresh_all_universes

logger = logging.getLogger(__name__)

# Suppress noisy yfinance loggers
logging.getLogger("yfinance").setLevel(logging.CRITICAL)


class DownloadManager:
    """Manages bulk download and local Parquet persistence of NSE OHLCV & Market Cap data."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self.state: dict[str, Any] = {
            "running": False,
            "phase": "idle",
            "message": "Ready",
            "universe": "",
            "total_symbols": 0,
            "completed_symbols": 0,
            "ohlcv_rows": 0,
            "mcap_found": 0,
            "progress_pct": 0.0,
            "started_at": None,
            "finished_at": None,
            "elapsed_sec": 0.0,
            "error": None,
        }

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self.state)
            if st["running"] and st["started_at"]:
                st["elapsed_sec"] = round(time.time() - st["started_at"], 1)
            return st

    def _update(self, **kwargs: Any) -> None:
        with self._lock:
            self.state.update(kwargs)
            if self.state["running"] and self.state["started_at"]:
                self.state["elapsed_sec"] = round(time.time() - self.state["started_at"], 1)

    def cancel(self) -> None:
        self._cancel_event.set()

    def start_download(
        self,
        universe_key: str = "NIFTY_500",
        history_years: int = 15,
        mode: str = "full",  # "full" or "incremental"
        on_complete: Callable[[], None] | None = None,
    ) -> bool:
        with self._lock:
            if self.state["running"]:
                return False
            self._cancel_event.clear()
            self.state = {
                "running": True,
                "phase": "universes",
                "message": f"Fetching {UNIVERSE_DEFS.get(universe_key, {}).get('label', universe_key)} symbol list...",
                "universe": universe_key,
                "total_symbols": 0,
                "completed_symbols": 0,
                "ohlcv_rows": 0,
                "mcap_found": 0,
                "progress_pct": 2.0,
                "started_at": time.time(),
                "finished_at": None,
                "elapsed_sec": 0.0,
                "error": None,
            }

        thread = threading.Thread(
            target=self._run_worker,
            args=(universe_key, history_years, mode, on_complete),
            daemon=True,
        )
        thread.start()
        return True

    def _run_worker(
        self,
        universe_key: str,
        history_years: int,
        mode: str,
        on_complete: Callable[[], None] | None,
    ) -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            # 1. Refresh all universe lists so user can switch between Nifty 50/500/All anytime
            self._update(
                phase="universes",
                message="Refreshing NSE & Nifty index universe lists...",
                progress_pct=5.0,
            )
            refresh_all_universes()
            symbols = get_universe_symbols(universe_key)
            if not symbols:
                raise RuntimeError(f"No symbols found for universe '{universe_key}'. Check internet connectivity.")

            total = len(symbols)
            period = "max" if history_years >= 25 else f"{max(8, int(history_years))}y"

            # Inspect existing local Parquet to download ONLY missing symbols or missing dates
            sym_max_date: dict[str, pd.Timestamp] = {}
            sym_counts: dict[str, int] = {}
            if OHLCV_FILE.exists():
                try:
                    idx_df = pd.read_parquet(OHLCV_FILE, columns=["symbol", "date"])
                    if not idx_df.empty:
                        idx_df["symbol"] = idx_df["symbol"].astype(str).str.upper()
                        idx_df["date"] = pd.to_datetime(idx_df["date"]).dt.normalize()
                        grp = idx_df.groupby("symbol")["date"].agg(["max", "count"])
                        for s, row in grp.iterrows():
                            sym_max_date[str(s)] = row["max"]
                            sym_counts[str(s)] = int(row["count"])
                except Exception as exc:
                    logger.warning("Could not inspect existing ohlcv.parquet: %s", exc)

            target_latest = _expected_latest_nse_date()
            missing_syms: list[str] = []
            stale_by_start: dict[str, list[str]] = {}
            up_to_date_count = 0

            for s in symbols:
                last_dt = sym_max_date.get(s)
                cnt = sym_counts.get(s, 0)
                if last_dt is None or cnt < 5:
                    missing_syms.append(s)
                elif last_dt < target_latest:
                    # Overlap 4 days to ensure no holiday gaps or split adjustments are missed
                    start_str = (last_dt - timedelta(days=4)).strftime("%Y-%m-%d")
                    stale_by_start.setdefault(start_str, []).append(s)
                else:
                    up_to_date_count += 1

            if mode == "incremental" and not sym_max_date:
                # Fallback if incremental clicked with empty DB
                missing_syms = list(symbols)

            total_to_fetch = len(missing_syms) + sum(len(v) for v in stale_by_start.values())
            self._update(
                phase="ohlcv",
                total_symbols=total,
                completed_symbols=up_to_date_count,
                message=(
                    f"Optimal sync: {up_to_date_count} up-to-date (skipped), "
                    f"{len(missing_syms)} new, {total_to_fetch - len(missing_syms)} incremental..."
                ),
                progress_pct=8.0,
            )

            new_frames: list[pd.DataFrame] = []
            full_replace_syms: set[str] = set(missing_syms)
            fetched_done = up_to_date_count
            chunk_size = 60

            # 2a. Download full history ONLY for missing symbols
            if missing_syms:
                miss_chunks = [missing_syms[i : i + chunk_size] for i in range(0, len(missing_syms), chunk_size)]
                for idx, chunk in enumerate(miss_chunks):
                    if self._cancel_event.is_set():
                        raise InterruptedError("Download cancelled by user.")
                    df_batch = self._download_yf_chunk([f"{s}.NS" for s in chunk], period=period)
                    if df_batch is not None and not df_batch.empty:
                        new_frames.append(df_batch)
                    fetched_done += len(chunk)
                    pct = 8.0 + 57.0 * (fetched_done / max(total, 1))
                    self._update(
                        completed_symbols=fetched_done,
                        progress_pct=round(pct, 1),
                        message=f"Fetching new stocks batch {idx + 1}/{len(miss_chunks)} ({fetched_done}/{total})...",
                    )

            # 2b. Download ONLY missing date ranges for stale symbols
            for start_str, grp_syms in sorted(stale_by_start.items()):
                grp_chunks = [grp_syms[i : i + chunk_size] for i in range(0, len(grp_syms), chunk_size)]
                for idx, chunk in enumerate(grp_chunks):
                    if self._cancel_event.is_set():
                        raise InterruptedError("Download cancelled by user.")
                    df_batch = self._download_yf_chunk([f"{s}.NS" for s in chunk], start=start_str)
                    if df_batch is not None and not df_batch.empty:
                        new_frames.append(df_batch)
                    fetched_done += len(chunk)
                    pct = 8.0 + 57.0 * (fetched_done / max(total, 1))
                    self._update(
                        completed_symbols=fetched_done,
                        progress_pct=round(pct, 1),
                        message=f"Fetching missing days from {start_str} ({fetched_done}/{total})...",
                    )

            if not new_frames and not OHLCV_FILE.exists():
                raise RuntimeError("No OHLCV data returned from Yahoo Finance. Check network connection.")

            self._update(
                phase="persisting_ohlcv",
                message="Merging & compressing OHLCV data to local Parquet...",
                progress_pct=67.0,
            )

            merged_ohlcv, split_syms = self._merge_and_save_ohlcv(new_frames, full_replace_syms=full_replace_syms)
            if split_syms:
                # Re-download full split-adjusted history ONLY for symbols that had a split/bonus
                self._update(
                    phase="ohlcv",
                    message=f"Detected split/bonus on {len(split_syms)} stocks; refreshing full adjusted history...",
                    progress_pct=68.5,
                )
                split_frames: list[pd.DataFrame] = []
                s_list = sorted(split_syms)
                for i in range(0, len(s_list), chunk_size):
                    chunk = s_list[i : i + chunk_size]
                    df_b = self._download_yf_chunk([f"{s}.NS" for s in chunk], period=period)
                    if df_b is not None and not df_b.empty:
                        split_frames.append(df_b)
                if split_frames:
                    merged_ohlcv, _ = self._merge_and_save_ohlcv(split_frames, full_replace_syms=split_syms)

            ohlcv_rows = len(merged_ohlcv)

            # 3. Download Market Cap (₹ Crores) ONLY for missing or stale (>7d) symbols
            self._update(
                phase="market_cap",
                completed_symbols=0,
                ohlcv_rows=ohlcv_rows,
                message=f"Checking cached Market Cap for {total} stocks...",
                progress_pct=70.0,
            )
            mcap_map, mcap_updated_map = self._fetch_market_caps_parallel(symbols)

            # 4. Merge & persist metadata
            self._update(
                phase="persisting_meta",
                message="Saving metadata & rebuilding ultra-fast backtest cache...",
                progress_pct=93.0,
            )
            mcap_count = self._save_metadata(symbols, mcap_map, mcap_updated_map, merged_ohlcv)

            cache_meta = {
                "last_download_at": datetime.now().isoformat(timespec="seconds"),
                "last_universe": universe_key,
                "history_years": history_years,
                "total_symbols_in_db": int(merged_ohlcv["symbol"].nunique()) if not merged_ohlcv.empty else 0,
                "total_ohlcv_rows": ohlcv_rows,
                "min_date": str(merged_ohlcv["date"].min())[:10] if not merged_ohlcv.empty else None,
                "max_date": str(merged_ohlcv["date"].max())[:10] if not merged_ohlcv.empty else None,
            }
            CACHE_META_FILE.write_text(json.dumps(cache_meta, indent=2), encoding="utf-8")

            if on_complete is not None:
                on_complete()

            self._update(
                running=False,
                phase="done",
                completed_symbols=total,
                ohlcv_rows=ohlcv_rows,
                mcap_found=mcap_count,
                progress_pct=100.0,
                finished_at=datetime.now().isoformat(timespec="seconds"),
                message=(
                    f"Ready! Persisted {ohlcv_rows:,} daily bars across "
                    f"{cache_meta['total_symbols_in_db']} stocks ({mcap_count} with Market Cap)."
                ),
            )
        except Exception as exc:
            logger.exception("Download failed")
            self._update(
                running=False,
                phase="error",
                error=str(exc),
                message=f"Download failed: {exc}",
            )

    def _download_yf_chunk(
        self,
        yf_tickers: list[str],
        period: str | None = None,
        start: str | None = None,
    ) -> pd.DataFrame | None:
        for attempt in range(2):
            try:
                dl_kwargs: dict[str, Any] = {
                    "tickers": yf_tickers,
                    "interval": "1d",
                    "group_by": "ticker",
                    "auto_adjust": True,
                    "threads": True,
                    "progress": False,
                }
                if start:
                    dl_kwargs["start"] = start
                else:
                    dl_kwargs["period"] = period or "15y"

                raw = yf.download(**dl_kwargs)
                if raw is None or raw.empty:
                    continue

                records: list[pd.DataFrame] = []
                if isinstance(raw.columns, pd.MultiIndex):
                    # yfinance >= 0.2.50: level 0 is ticker when group_by='ticker'
                    level0 = raw.columns.get_level_values(0).unique()
                    for tkr in level0:
                        sub = raw[tkr].dropna(subset=["Close"])
                        if sub.empty:
                            continue
                        sym = str(tkr).replace(".NS", "").upper()
                        df_sym = pd.DataFrame({
                            "symbol": sym,
                            "date": pd.to_datetime(sub.index).tz_localize(None),
                            "open": pd.to_numeric(sub["Open"], errors="coerce").astype("float32"),
                            "high": pd.to_numeric(sub["High"], errors="coerce").astype("float32"),
                            "low": pd.to_numeric(sub["Low"], errors="coerce").astype("float32"),
                            "close": pd.to_numeric(sub["Close"], errors="coerce").astype("float32"),
                            "volume": pd.to_numeric(sub["Volume"], errors="coerce").fillna(0).astype("int64"),
                        })
                        df_sym = df_sym.dropna(subset=["open", "high", "low", "close"])
                        if not df_sym.empty:
                            records.append(df_sym)
                else:
                    # Single ticker fallback
                    sym = yf_tickers[0].replace(".NS", "").upper()
                    sub = raw.dropna(subset=["Close"])
                    if not sub.empty:
                        df_sym = pd.DataFrame({
                            "symbol": sym,
                            "date": pd.to_datetime(sub.index).tz_localize(None),
                            "open": pd.to_numeric(sub["Open"], errors="coerce").astype("float32"),
                            "high": pd.to_numeric(sub["High"], errors="coerce").astype("float32"),
                            "low": pd.to_numeric(sub["Low"], errors="coerce").astype("float32"),
                            "close": pd.to_numeric(sub["Close"], errors="coerce").astype("float32"),
                            "volume": pd.to_numeric(sub["Volume"], errors="coerce").fillna(0).astype("int64"),
                        }).dropna(subset=["open", "high", "low", "close"])
                        records.append(df_sym)

                if records:
                    return pd.concat(records, ignore_index=True)
                return None
            except Exception as exc:
                logger.warning("Chunk download attempt %d error: %s", attempt + 1, exc)
                time.sleep(1.0)
        return None

    def _merge_and_save_ohlcv(
        self,
        new_frames: list[pd.DataFrame],
        full_replace_syms: set[str] | None = None,
    ) -> tuple[pd.DataFrame, set[str]]:
        new_df = pd.concat(new_frames, ignore_index=True) if new_frames else pd.DataFrame()
        split_syms: set[str] = set()

        if not new_df.empty:
            new_df["date"] = pd.to_datetime(new_df["date"]).dt.normalize()

        if OHLCV_FILE.exists():
            try:
                old_df = pd.read_parquet(OHLCV_FILE)
                if new_df.empty:
                    return old_df, split_syms

                replace_set = full_replace_syms or set()
                if replace_set:
                    kept_old = old_df[~old_df["symbol"].isin(replace_set)]
                else:
                    kept_old = old_df

                # Detect split/bonus adjustments on overlapping dates for incrementally updated symbols
                inc_df = new_df[~new_df["symbol"].isin(replace_set)] if replace_set else new_df
                if not inc_df.empty and not kept_old.empty:
                    overlap = kept_old.merge(
                        inc_df[["symbol", "date", "close"]],
                        on=["symbol", "date"],
                        suffixes=("_old", "_new"),
                    )
                    if not overlap.empty:
                        ratio = (overlap["close_new"] - overlap["close_old"]).abs() / overlap["close_old"].clip(lower=1e-4)
                        split_syms = set(overlap.loc[ratio > 0.02, "symbol"].astype(str).unique())

                combined = pd.concat([kept_old, new_df], ignore_index=True)
            except Exception:
                combined = new_df
        else:
            combined = new_df

        if not combined.empty:
            combined["date"] = pd.to_datetime(combined["date"]).dt.normalize()
            combined = combined.drop_duplicates(subset=["symbol", "date"], keep="last")
            combined = combined.sort_values(["symbol", "date"]).reset_index(drop=True)
            combined.to_parquet(OHLCV_FILE, index=False, compression="snappy")
        return combined, split_syms

    def _fetch_one_mcap(self, sym: str) -> tuple[str, float | None]:
        if self._cancel_event.is_set():
            return sym, None
        try:
            t = yf.Ticker(f"{sym}.NS")
            mcap = None
            try:
                fi = t.fast_info
                mcap = fi.get("marketCap") or fi.get("market_cap")
            except Exception:
                mcap = None
            if not mcap:
                try:
                    info = t.info or {}
                    mcap = info.get("marketCap")
                except Exception:
                    mcap = None
            if mcap and float(mcap) > 0:
                return sym, round(float(mcap) / 1e7, 2)  # Convert INR to ₹ Crores
        except Exception:
            pass
        return sym, None

    def _fetch_market_caps_parallel(self, symbols: list[str]) -> tuple[dict[str, float], dict[str, str]]:
        # Load existing market caps; skip re-fetching if present and updated within last 7 days
        existing_mcap: dict[str, float] = {}
        existing_ts: dict[str, str] = {}
        now_dt = datetime.now()
        fresh_cutoff = now_dt - timedelta(days=7)

        if METADATA_FILE.exists():
            try:
                old_meta = pd.read_parquet(METADATA_FILE)
                for _, r in old_meta.iterrows():
                    sym = str(r["symbol"]).upper()
                    if pd.notna(r.get("market_cap_cr")):
                        existing_mcap[sym] = float(r["market_cap_cr"])
                    ts_val = r.get("mcap_updated_at") or r.get("updated_at")
                    if ts_val and pd.notna(ts_val):
                        existing_ts[sym] = str(ts_val)
            except Exception:
                pass

        to_fetch: list[str] = []
        for sym in symbols:
            if sym not in existing_mcap:
                to_fetch.append(sym)
                continue
            ts_str = existing_ts.get(sym)
            if not ts_str:
                to_fetch.append(sym)
                continue
            try:
                if datetime.fromisoformat(ts_str) < fresh_cutoff:
                    to_fetch.append(sym)
            except Exception:
                to_fetch.append(sym)

        results: dict[str, float] = dict(existing_mcap)
        updated_map: dict[str, str] = dict(existing_ts)
        if not to_fetch:
            self._update(
                completed_symbols=len(symbols),
                mcap_found=len(results),
                progress_pct=92.0,
                message=f"All {len(symbols)} Market Caps already cached (<7d old) — skipped.",
            )
            return results, updated_map

        total = len(to_fetch)
        done = 0
        found = 0
        now_iso = now_dt.isoformat(timespec="seconds")

        with ThreadPoolExecutor(max_workers=20) as pool:
            futures = {pool.submit(self._fetch_one_mcap, sym): sym for sym in to_fetch}
            for fut in as_completed(futures):
                if self._cancel_event.is_set():
                    break
                sym, val = fut.result()
                done += 1
                if val is not None:
                    results[sym] = val
                    updated_map[sym] = now_iso
                    found += 1
                if done % 25 == 0 or done == total:
                    pct = 70.0 + 22.0 * (done / total)
                    self._update(
                        completed_symbols=done,
                        mcap_found=found,
                        progress_pct=round(pct, 1),
                        message=f"Fetching missing/stale Market Cap: {done}/{total} ({found} fetched)...",
                    )
        return results, updated_map

    def _save_metadata(
        self,
        symbols: list[str],
        mcap_map: dict[str, float],
        mcap_updated_map: dict[str, str],
        ohlcv: pd.DataFrame,
    ) -> int:
        raw_uni = load_universes_raw()
        uni_info = raw_uni.get("symbol_info", {})

        existing_meta: dict[str, dict[str, Any]] = {}
        if METADATA_FILE.exists():
            try:
                df_old = pd.read_parquet(METADATA_FILE)
                for _, row in df_old.iterrows():
                    existing_meta[str(row["symbol"])] = row.to_dict()
            except Exception:
                pass

        latest_prices: dict[str, float] = {}
        if not ohlcv.empty:
            last_rows = ohlcv.groupby("symbol", sort=False).last()
            for sym, row in last_rows.iterrows():
                latest_prices[str(sym)] = float(row["close"])

        all_syms = sorted(set(existing_meta.keys()) | set(symbols) | set(latest_prices.keys()))
        now_str = datetime.now().isoformat(timespec="seconds")
        rows: list[dict[str, Any]] = []
        mcap_count = 0
        for sym in all_syms:
            prev = existing_meta.get(sym, {})
            u_meta = uni_info.get(sym, {})
            mcap = mcap_map.get(sym, prev.get("market_cap_cr"))
            if mcap is not None and not pd.isna(mcap):
                mcap_count += 1
            rows.append({
                "symbol": sym,
                "name": u_meta.get("name") or prev.get("name") or sym,
                "sector": u_meta.get("sector") or prev.get("sector") or "",
                "market_cap_cr": float(mcap) if mcap is not None and not pd.isna(mcap) else np.nan,
                "last_price": latest_prices.get(sym, prev.get("last_price", np.nan)),
                "mcap_updated_at": mcap_updated_map.get(sym, prev.get("mcap_updated_at", "")),
                "updated_at": now_str if sym in symbols else prev.get("updated_at", now_str),
            })

        df_meta = pd.DataFrame(rows)
        df_meta.to_parquet(METADATA_FILE, index=False, compression="snappy")
        return mcap_count


def _expected_latest_nse_date() -> pd.Timestamp:
    """Return latest expected NSE EOD trading date based on current local time."""
    now = datetime.now()
    d = pd.Timestamp(now.date())
    # If weekday before 15:45 IST, expect previous trading weekday
    if d.weekday() < 5 and (now.hour, now.minute) < (15, 45):
        d -= timedelta(days=1)
    while d.weekday() >= 5:  # Sat=5, Sun=6
        d -= timedelta(days=1)
    return d


download_manager = DownloadManager()
