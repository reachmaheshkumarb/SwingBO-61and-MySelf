from __future__ import annotations

import copy
import csv
import io
import json
import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import requests

from app.config import DATA_DIR, DEFAULT_CONFIG

logger = logging.getLogger(__name__)

DHAN_BASE_URL = "https://api.dhan.co/v2"
DHAN_SCRIP_MASTER_URL = "https://images.dhan.co/api-data/api-scrip-master.csv"
DHAN_STATE_FILE = DATA_DIR / "dhan_live.json"
DHAN_SCRIP_FILE = DATA_DIR / "dhan_scrip_master.json"


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _nse_market_status() -> str:
    now = datetime.now()
    if now.weekday() >= 5:
        return "CLOSED (Weekend)"
    mins = now.hour * 60 + now.minute
    if mins < 9 * 60:
        return "PRE_MARKET"
    if mins < 9 * 60 + 15:
        return "PRE_OPEN"
    if mins <= 15 * 60 + 30:
        return "OPEN (Live NSE)"
    return "CLOSED (Post-Market)"


def _default_production_strategy() -> dict[str, Any]:
    strat = str(DEFAULT_CONFIG.get("strategy", "weekly_bo_52w"))
    s_def = DEFAULT_CONFIG["strategy_backtest_defaults"].get(
        strat,
        DEFAULT_CONFIG["strategy_backtest_defaults"]["weekly_bo_52w"],
    )
    lbl = (
        "Strategy 1: 52W Weekly Breakout (200/400 SMA)"
        if strat == "weekly_bo_52w"
        else "Strategy 2: MTF 9-SMA(High) Crossover (D/W/M)"
    )
    return {
        "strategy": strat,
        "strategy_label": lbl,
        "universe": str(s_def.get("universe", "ALL_NSE")),
        "preset": str(s_def.get("preset", "opt2_dyn5_comp")),
        "sizing_mode": str(s_def.get("sizing_mode", "equity_pct")),
        "per_stock_capital": float(s_def.get("per_stock_capital", 10000.0)),
        "equity_pct_per_stock": float(s_def.get("equity_pct_per_stock", 2.0)),
        "max_open_positions": int(s_def.get("max_open_positions", 25)),
        "stop_loss_pct": float(s_def.get("stop_loss_pct", 16.0)),
        "take_profit_pct": float(s_def.get("take_profit_pct", 15000.0)),
        "trailing_sl_pct": float(s_def.get("trailing_sl_pct", 10.0)),
        "trailing_activation_pct": float(s_def.get("trailing_activation_pct", 12.0)),
        "trail_reference": str(s_def.get("trail_reference", "high")),
        "breakeven_trigger_pct": float(s_def.get("breakeven_trigger_pct", 0.0)),
        "exit_execution": str(s_def.get("exit_execution", "intraday")),
        "layer2_filter": str(s_def.get("layer2_filter", "inst_trend_obv")),
        "locked_at": _now_iso(),
    }


def _default_dhan_config() -> dict[str, Any]:
    return {
        "client_id": os.environ.get("DHAN_CLIENT_ID", ""),
        "access_token": os.environ.get("DHAN_ACCESS_TOKEN", ""),
        "execution_mode": "DRY_RUN",  # "DRY_RUN" or "LIVE"
        "armed": False,               # Explicit arm gate required for LIVE real-money API calls
        "follow_paper": True,         # Automatically mirror live paper entries & GTT TSL pushes
        "product_type": "CNC",
        "order_type": "MARKET",
        "gtt_limit_slippage_pct": 0.5,
        "max_order_value_rs": 50000.0,
        "max_daily_orders": 15,
        "duplicate_guard": True,
        "poll_interval_sec": 60,
        "job_enabled": True,
    }


class DhanProductionEngine:
    """
    Production execution & live tracking bridge from PaperTradingEngine to DhanHQ v2:
      - Immediate BUY (POST /v2/orders) + immediate Forever/GTT Sell SL (POST /v2/forever/orders)
      - Immediate Forever/GTT modification on TSL/Breakeven ratchet (PUT /v2/forever/orders/{id})
      - Immediate Forever/GTT cancel + MARKET SELL on manual exit
      - Active Production Strategy Registry + Background Live Tracker Job
    """

    def __init__(
        self,
        state_file: Path | None = None,
        scrip_file: Path | None = None,
        http_request: Callable[..., tuple[int, Any]] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._state_file = Path(state_file) if state_file is not None else DHAN_STATE_FILE
        self._scrip_file = Path(scrip_file) if scrip_file is not None else DHAN_SCRIP_FILE
        self._http_request = http_request
        self._scrip_map: dict[str, str] = {}

        self.config: dict[str, Any] = _default_dhan_config()
        self.production_strategy: dict[str, Any] = _default_production_strategy()
        self.orders: list[dict[str, Any]] = []
        self.forever_orders: dict[str, dict[str, Any]] = {}  # paper_gtt_id -> mirrored Dhan GTT record
        self.push_log: list[dict[str, Any]] = []
        self.job_history: list[dict[str, Any]] = []
        self.broker_snapshot: dict[str, Any] = {
            "connected": False,
            "last_synced_at": None,
            "fund_limit": {},
            "positions": [],
            "holdings": [],
            "forever_orders": [],
            "open_orders": [],
            "parity_alerts": [],
            "error": None,
        }
        self.job_state: dict[str, Any] = {
            "running": False,
            "run_count": 0,
            "last_run_at": None,
            "last_status": "idle",
            "last_message": "Not started",
            "market_status": _nse_market_status(),
        }
        self._job_stop_event = threading.Event()
        self._job_thread: threading.Thread | None = None

        self._load_scrip_cache()
        self.load()

    def _load_scrip_cache(self) -> None:
        if not self._scrip_file.exists():
            return
        try:
            raw = json.loads(self._scrip_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._scrip_map = {str(k).upper(): str(v) for k, v in raw.items()}
        except Exception as exc:
            logger.warning("Could not load Dhan scrip cache: %s", exc)

    def refresh_scrip_master(self, csv_text: str | None = None) -> dict[str, Any]:
        """Download or parse compact Dhan api-scrip-master.csv for NSE_EQ Equity security IDs."""
        try:
            if csv_text is None:
                resp = requests.get(DHAN_SCRIP_MASTER_URL, timeout=25)
                resp.raise_for_status()
                csv_text = resp.text

            reader = csv.DictReader(io.StringIO(csv_text))
            mapping: dict[str, str] = {}
            for row in reader:
                exch = (row.get("SEM_EXM_EXCH_ID") or row.get("EXCH_ID") or "").strip().upper()
                seg = (row.get("SEM_SEGMENT") or row.get("SEGMENT") or "").strip().upper()
                series = (row.get("SEM_SERIES") or row.get("SERIES") or "").strip().upper()
                inst = (row.get("SEM_INSTRUMENT_NAME") or row.get("INSTRUMENT") or "").strip().upper()
                sym = (row.get("SEM_TRADING_SYMBOL") or row.get("UNDERLYING_SYMBOL") or "").strip().upper()
                sec_id = (row.get("SEM_SMST_SECURITY_ID") or row.get("SECURITY_ID") or "").strip()
                if not sym or not sec_id:
                    continue
                if sym.endswith("-EQ"):
                    sym = sym[:-3]
                if exch == "NSE" and (seg == "E" or inst == "EQUITY") and series in ("", "EQ", "BE", "BZ"):
                    if sym not in mapping or series == "EQ":
                        mapping[sym] = sec_id

            with self._lock:
                self._scrip_map = mapping
                self._scrip_file.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._scrip_file.with_suffix(".tmp")
                tmp.write_text(json.dumps(mapping), encoding="utf-8")
                os.replace(tmp, self._scrip_file)
            return {"ok": True, "count": len(mapping)}
        except Exception as exc:
            logger.warning("Dhan scrip master refresh failed: %s", exc)
            return {"ok": False, "error": str(exc), "count": len(self._scrip_map)}

    def lookup_security_id(self, symbol: str) -> str:
        sym = symbol.strip().upper()
        with self._lock:
            return self._scrip_map.get(sym, "")

    def save(self) -> None:
        with self._lock:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "config": self.config,
                "production_strategy": self.production_strategy,
                "orders": self.orders[-500:],
                "forever_orders": self.forever_orders,
                "push_log": self.push_log[-500:],
                "job_history": self.job_history[-150:],
                "broker_snapshot": self.broker_snapshot,
            }
            tmp = self._state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp, self._state_file)

    def load(self) -> None:
        with self._lock:
            if not self._state_file.exists():
                return
            try:
                raw = json.loads(self._state_file.read_text(encoding="utf-8"))
                cfg = _default_dhan_config()
                for k, v in (raw.get("config") or {}).items():
                    cfg[k] = v
                if not cfg.get("client_id") and os.environ.get("DHAN_CLIENT_ID"):
                    cfg["client_id"] = os.environ["DHAN_CLIENT_ID"]
                if not cfg.get("access_token") and os.environ.get("DHAN_ACCESS_TOKEN"):
                    cfg["access_token"] = os.environ["DHAN_ACCESS_TOKEN"]
                self.config = cfg
                if isinstance(raw.get("production_strategy"), dict):
                    self.production_strategy.update(raw["production_strategy"])
                self.orders = list(raw.get("orders") or [])
                self.forever_orders = dict(raw.get("forever_orders") or {})
                self.push_log = list(raw.get("push_log") or [])
                self.job_history = list(raw.get("job_history") or [])
                if isinstance(raw.get("broker_snapshot"), dict):
                    self.broker_snapshot.update(raw["broker_snapshot"])
            except Exception as exc:
                logger.warning("Failed to load dhan_live state: %s", exc)

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, Any]:
        if self._http_request is not None:
            return self._http_request(method, path, payload)

        token = str(self.config.get("access_token") or "").strip()
        if not token:
            return 401, {"errorMessage": "Dhan Access Token not configured."}
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "access-token": token,
        }
        url = f"{DHAN_BASE_URL}{path}"
        try:
            resp = requests.request(method.upper(), url, headers=headers, json=payload, timeout=12)
            try:
                body = resp.json()
            except Exception:
                body = {"raw": resp.text[:400]}
            return resp.status_code, body
        except Exception as exc:
            return 599, {"errorMessage": str(exc)}

    def update_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            for k, v in (updates or {}).items():
                if v is None:
                    continue
                if k == "access_token" and isinstance(v, str) and v.startswith("••••"):
                    continue
                self.config[k] = v
            self.save()
        return self.get_state()

    def set_production_strategy(self, paper_cfg: dict[str, Any]) -> dict[str, Any]:
        """Lock the active Strategy / Option / Layer 2 configuration as the Production Strategy."""
        with self._lock:
            strat = str(paper_cfg.get("strategy") or self.production_strategy["strategy"])
            lbl = (
                "Strategy 1: 52W Weekly Breakout (200/400 SMA)"
                if strat == "weekly_bo_52w"
                else "Strategy 2: MTF 9-SMA(High) Crossover (D/W/M)"
            )
            self.production_strategy = {
                "strategy": strat,
                "strategy_label": lbl,
                "universe": str(paper_cfg.get("universe") or self.production_strategy["universe"]),
                "preset": str(paper_cfg.get("preset") or self.production_strategy.get("preset", "custom")),
                "sizing_mode": str(paper_cfg.get("sizing_mode") or "fixed"),
                "per_stock_capital": float(paper_cfg.get("per_stock_capital") or 10000.0),
                "equity_pct_per_stock": float(paper_cfg.get("equity_pct_per_stock") or 2.0),
                "max_open_positions": int(paper_cfg.get("max_open_positions") or 25),
                "stop_loss_pct": float(paper_cfg.get("stop_loss_pct") or 14.0),
                "take_profit_pct": float(paper_cfg.get("take_profit_pct") or 15000.0),
                "trailing_sl_pct": float(paper_cfg.get("trailing_sl_pct") or 6.0),
                "trailing_activation_pct": float(paper_cfg.get("trailing_activation_pct") or 8.0),
                "trail_reference": str(paper_cfg.get("trail_reference") or "high"),
                "breakeven_trigger_pct": float(paper_cfg.get("breakeven_trigger_pct") or 0.0),
                "exit_execution": str(paper_cfg.get("exit_execution") or "intraday"),
                "layer2_filter": str(paper_cfg.get("layer2_filter") or "inst_trend_obv"),
                "locked_at": _now_iso(),
            }
            self.save()
        return self.get_state()

    def kill_switch(self) -> dict[str, Any]:
        """Emergency Disarm: halts LIVE execution & disables follow_paper immediately."""
        with self._lock:
            self.config["armed"] = False
            self.config["follow_paper"] = False
            self.push_log.append({
                "ts": _now_iso(),
                "symbol": "SYSTEM",
                "action": "KILL_SWITCH",
                "mode": self.config.get("execution_mode", "DRY_RUN"),
                "status": "DISARMED",
                "detail": "Emergency kill-switch activated: armed=False, follow_paper=False",
            })
            self.save()
        return self.get_state()

    def _is_live_armed(self) -> bool:
        return str(self.config.get("execution_mode", "DRY_RUN")).upper() == "LIVE" and bool(self.config.get("armed", False))

    def _check_buy_guardrails(self, symbol: str, qty: int, price: float, mode_lbl: str = "DRY_RUN") -> str | None:
        today = datetime.now().strftime("%Y-%m-%d")
        todays = [
            o for o in self.orders
            if o.get("mode") == mode_lbl and str(o.get("ts", "")).startswith(today) and o.get("status") not in ("REJECTED", "FAILED")
        ]
        max_ord = int(self.config.get("max_daily_orders", 15))
        if max_ord > 0 and len(todays) >= max_ord:
            return f"Max daily orders limit ({max_ord}) reached"
        max_val = float(self.config.get("max_order_value_rs", 50000.0))
        if max_val > 0 and qty * price > max_val:
            return f"Order value ₹{qty * price:,.0f} exceeds cap ₹{max_val:,.0f}"
        if self.config.get("duplicate_guard", True):
            if any(
                o.get("symbol") == symbol
                and o.get("side") == "BUY"
                and o.get("mode") == mode_lbl
                and str(o.get("ts", "")).startswith(today)
                and o.get("status") in ("TRADED", "PENDING", "TRANSIT", "DRY_RUN_FILLED")
                for o in self.orders
            ):
                return f"Duplicate guard: {symbol} already bought today on Dhan ({mode_lbl})"
        return None

    def _ensure_sec_id(self, symbol: str) -> str:
        sid = self.lookup_security_id(symbol)
        if sid:
            return sid
        if not self._scrip_map and self._http_request is None and not os.environ.get("PYTEST_CURRENT_TEST"):
            self.refresh_scrip_master()
            sid = self.lookup_security_id(symbol)
        return sid

    def on_paper_buy_filled(
        self,
        pos: dict[str, Any],
        gtt: dict[str, Any] | None = None,
        force_mirror: bool = False,
    ) -> dict[str, Any]:
        """
        Immediately mirror a filled Paper BUY position + its protective Forever/GTT SL to Dhan.
        Executes BUY first, then places Dhan Forever Order (SELL SL) immediately in the same call.
        """
        with self._lock:
            if not force_mirror and not bool(self.config.get("follow_paper", True)):
                return {"ok": False, "skipped": True, "reason": "follow_paper disabled"}

            sym = str(pos["symbol"]).upper()
            qty = int(pos["shares"])
            entry_px = float(pos["entry_price"])
            exec_mode = str(self.config.get("execution_mode") or "DRY_RUN").upper()
            if exec_mode == "LIVE" and not bool(self.config.get("armed", False)):
                msg = "Execution mode is LIVE but Armed is OFF — blocked for safety."
                self.push_log.append({
                    "ts": _now_iso(),
                    "symbol": sym,
                    "action": "BUY_BLOCKED",
                    "mode": "LIVE",
                    "status": "BLOCKED_DISARMED",
                    "detail": msg,
                })
                self.save()
                return {"ok": False, "status": "BLOCKED_DISARMED", "error": msg}

            live_armed = self._is_live_armed()
            mode_lbl = "LIVE" if live_armed else "DRY_RUN"

            err_guard = self._check_buy_guardrails(sym, qty, entry_px, mode_lbl=mode_lbl)
            if err_guard:
                rec = {
                    "id": f"DHN-{len(self.orders) + 1:05d}",
                    "ts": _now_iso(),
                    "symbol": sym,
                    "side": "BUY",
                    "qty": qty,
                    "price": round(entry_px, 2),
                    "mode": mode_lbl,
                    "status": "REJECTED",
                    "dhan_order_id": None,
                    "paper_order_id": pos.get("entry_order_id"),
                    "note": err_guard,
                }
                self.orders.append(rec)
                self.save()
                return {"ok": False, "order": rec, "error": err_guard}

            sec_id = self._ensure_sec_id(sym)
            client_id = str(self.config.get("client_id") or "").strip()
            product_type = str(self.config.get("product_type") or "CNC")
            order_type = str(self.config.get("order_type") or "MARKET")

            buy_status = "DRY_RUN_FILLED"
            dhan_order_id = f"DRY-ORD-{len(self.orders) + 1:05d}"
            buy_note = f"Dry-run mirrored paper entry @ ₹{entry_px:.2f} (not sent to real broker)"

            if live_armed:
                if not client_id or not sec_id:
                    buy_status = "FAILED"
                    dhan_order_id = None
                    buy_note = "Missing Dhan Client ID or NSE_EQ securityId in scrip master"
                else:
                    payload = {
                        "dhanClientId": client_id,
                        "correlationId": str(pos.get("entry_order_id") or sym)[:25],
                        "transactionType": "BUY",
                        "exchangeSegment": "NSE_EQ",
                        "productType": product_type,
                        "orderType": order_type,
                        "validity": "DAY",
                        "securityId": sec_id,
                        "quantity": qty,
                        "disclosedQuantity": 0,
                        "price": round(entry_px, 2) if order_type == "LIMIT" else 0,
                        "triggerPrice": 0,
                    }
                    code, body = self._request("POST", "/orders", payload)
                    if 200 <= code < 300 and isinstance(body, dict) and body.get("orderId"):
                        dhan_order_id = str(body["orderId"])
                        buy_status = str(body.get("orderStatus") or "TRANSIT").upper()
                        buy_note = f"LIVE Dhan Order placed (ID {dhan_order_id})"
                    else:
                        buy_status = "FAILED"
                        dhan_order_id = None
                        buy_note = f"Dhan API HTTP {code}: {(body or {}).get('errorMessage') or str(body)[:160]}"

            buy_rec = {
                "id": f"DHN-{len(self.orders) + 1:05d}",
                "ts": _now_iso(),
                "symbol": sym,
                "security_id": sec_id,
                "side": "BUY",
                "qty": qty,
                "price": round(entry_px, 2),
                "mode": mode_lbl,
                "status": buy_status,
                "dhan_order_id": dhan_order_id,
                "paper_order_id": pos.get("entry_order_id"),
                "note": buy_note,
            }
            self.orders.append(buy_rec)

            gtt_res = None
            if buy_status not in ("FAILED", "REJECTED") and gtt is not None:
                gtt_res = self.on_paper_gtt_push(
                    gtt=gtt,
                    action="CREATE_GTT",
                    prev_sl=None,
                    new_sl=float(gtt.get("trigger_sl") or pos.get("active_sl") or 0.0),
                    force_mirror=force_mirror,
                )
            self.save()
            return {"ok": buy_status not in ("FAILED", "REJECTED"), "order": buy_rec, "gtt": gtt_res}

    def on_paper_gtt_push(
        self,
        gtt: dict[str, Any],
        action: str,
        prev_sl: float | None,
        new_sl: float,
        force_mirror: bool = False,
    ) -> dict[str, Any]:
        """Immediately mirror a Paper GTT create / TSL ratchet modify / cancel to Dhan Forever Orders."""
        with self._lock:
            if not force_mirror and not bool(self.config.get("follow_paper", True)):
                return {"ok": False, "skipped": True, "reason": "follow_paper disabled"}

            sym = str(gtt["symbol"]).upper()
            paper_gid = str(gtt["gtt_id"])
            qty = int(gtt["shares"])
            trig_px = round(float(new_sl), 2)
            slip_pct = float(self.config.get("gtt_limit_slippage_pct", 0.5)) / 100.0
            limit_px = round(max(0.05, trig_px * (1.0 - slip_pct)), 2)

            live_armed = self._is_live_armed()
            mode_lbl = "LIVE" if live_armed else "DRY_RUN"
            existing = self.forever_orders.get(paper_gid)
            sec_id = self._ensure_sec_id(sym)
            client_id = str(self.config.get("client_id") or "").strip()
            product_type = str(self.config.get("product_type") or "CNC")

            status = "DRY_RUN_ACTIVE"
            dhan_gid = existing.get("dhan_forever_id") if existing else f"DRY-GTT-{len(self.forever_orders) + 1:05d}"
            note = f"Dry-run GTT {action} @ trigger ₹{trig_px:.2f} (limit ₹{limit_px:.2f})"

            if action == "CANCEL_GTT":
                status = "CANCELLED"
                if live_armed and existing and existing.get("dhan_forever_id") and not str(existing["dhan_forever_id"]).startswith("DRY-"):
                    code, body = self._request("DELETE", f"/forever/orders/{existing['dhan_forever_id']}")
                    note = f"LIVE GTT cancelled (HTTP {code})" if 200 <= code < 300 else f"Cancel HTTP {code}: {body}"
                else:
                    note = "GTT cancelled"
            elif live_armed:
                if not client_id or not sec_id:
                    status = "FAILED"
                    note = "Missing Dhan Client ID or NSE_EQ securityId"
                elif existing and existing.get("dhan_forever_id") and not str(existing["dhan_forever_id"]).startswith("DRY-"):
                    # Modify existing Dhan Forever Order immediately via PUT /v2/forever/orders/{id}
                    dhan_gid = str(existing["dhan_forever_id"])
                    mod_payload = {
                        "dhanClientId": client_id,
                        "orderType": "LIMIT",
                        "legName": "NA",
                        "quantity": qty,
                        "price": limit_px,
                        "triggerPrice": trig_px,
                        "disclosedQuantity": 0,
                        "validity": "DAY",
                    }
                    code, body = self._request("PUT", f"/forever/orders/{dhan_gid}", mod_payload)
                    if 200 <= code < 300:
                        status = "ACTIVE"
                        note = f"LIVE Forever GTT {dhan_gid} updated: SL ₹{trig_px:.2f} (limit ₹{limit_px:.2f})"
                    else:
                        status = "MODIFY_FAILED"
                        note = f"PUT Forever GTT HTTP {code}: {(body or {}).get('errorMessage') or str(body)[:140]}"
                else:
                    # Place new Dhan Forever Order immediately via POST /v2/forever/orders
                    create_payload = {
                        "dhanClientId": client_id,
                        "correlationId": paper_gid,
                        "orderFlag": "SINGLE",
                        "transactionType": "SELL",
                        "exchangeSegment": "NSE_EQ",
                        "productType": product_type,
                        "orderType": "LIMIT",
                        "validity": "DAY",
                        "securityId": sec_id,
                        "quantity": qty,
                        "disclosedQuantity": 0,
                        "price": limit_px,
                        "triggerPrice": trig_px,
                    }
                    code, body = self._request("POST", "/forever/orders", create_payload)
                    if 200 <= code < 300 and isinstance(body, dict) and body.get("orderId"):
                        dhan_gid = str(body["orderId"])
                        status = "ACTIVE"
                        note = f"LIVE Forever GTT {dhan_gid} created @ SL ₹{trig_px:.2f}"
                    else:
                        status = "CREATE_FAILED"
                        dhan_gid = None
                        note = f"POST Forever GTT HTTP {code}: {(body or {}).get('errorMessage') or str(body)[:140]}"

            mirrored = {
                "paper_gtt_id": paper_gid,
                "dhan_forever_id": dhan_gid,
                "symbol": sym,
                "security_id": sec_id,
                "qty": qty,
                "trigger_price": trig_px,
                "limit_price": limit_px,
                "mode": mode_lbl,
                "status": status,
                "pushes": int((existing or {}).get("pushes", 0)) + 1,
                "updated_at": _now_iso(),
                "note": note,
            }
            self.forever_orders[paper_gid] = mirrored
            self.push_log.append({
                "ts": _now_iso(),
                "symbol": sym,
                "action": action,
                "paper_gtt_id": paper_gid,
                "dhan_forever_id": dhan_gid,
                "prev_sl": prev_sl,
                "new_sl": trig_px,
                "mode": mode_lbl,
                "status": status,
                "detail": note,
            })
            self.save()
            return {"ok": "FAILED" not in status, "gtt": mirrored}

    def on_paper_manual_close(self, sym: str, qty: int, close_px: float, paper_gtt_id: str | None = None) -> dict[str, Any]:
        """Cancel active Forever GTT and place immediate MARKET SELL on manual close."""
        with self._lock:
            if not bool(self.config.get("follow_paper", True)):
                return {"ok": False, "skipped": True}
            sym_u = sym.strip().upper()
            if paper_gtt_id and paper_gid_in(paper_gtt_id, self.forever_orders):
                g_rec = self.forever_orders[paper_gtt_id]
                self.on_paper_gtt_push(
                    {"gtt_id": paper_gtt_id, "symbol": sym_u, "shares": qty},
                    action="CANCEL_GTT",
                    prev_sl=g_rec.get("trigger_price"),
                    new_sl=g_rec.get("trigger_price") or close_px,
                )

            live_armed = self._is_live_armed()
            mode_lbl = "LIVE" if live_armed else "DRY_RUN"
            sec_id = self._ensure_sec_id(sym_u)
            client_id = str(self.config.get("client_id") or "").strip()
            status = "DRY_RUN_FILLED"
            dhan_order_id = f"DRY-SELL-{len(self.orders) + 1:05d}"
            note = f"Dry-run manual MARKET SELL @ ₹{close_px:.2f}"

            if live_armed and client_id and sec_id:
                payload = {
                    "dhanClientId": client_id,
                    "transactionType": "SELL",
                    "exchangeSegment": "NSE_EQ",
                    "productType": str(self.config.get("product_type") or "CNC"),
                    "orderType": "MARKET",
                    "validity": "DAY",
                    "securityId": sec_id,
                    "quantity": int(qty),
                    "disclosedQuantity": 0,
                    "price": 0,
                    "triggerPrice": 0,
                }
                code, body = self._request("POST", "/orders", payload)
                if 200 <= code < 300 and isinstance(body, dict) and body.get("orderId"):
                    dhan_order_id = str(body["orderId"])
                    status = str(body.get("orderStatus") or "TRANSIT").upper()
                    note = f"LIVE MARKET SELL placed (ID {dhan_order_id})"
                else:
                    status = "FAILED"
                    dhan_order_id = None
                    note = f"SELL HTTP {code}: {(body or {}).get('errorMessage') or str(body)[:140]}"

            rec = {
                "id": f"DHN-{len(self.orders) + 1:05d}",
                "ts": _now_iso(),
                "symbol": sym_u,
                "security_id": sec_id,
                "side": "SELL",
                "qty": int(qty),
                "price": round(float(close_px), 2),
                "mode": mode_lbl,
                "status": status,
                "dhan_order_id": dhan_order_id,
                "note": note,
            }
            self.orders.append(rec)
            self.save()
            return {"ok": status != "FAILED", "order": rec}

    def sync_paper_positions_now(self, paper_engine_obj: Any) -> dict[str, Any]:
        """Mirror any active Paper Open Positions + GTTs that haven't been pushed to Dhan yet."""
        st = paper_engine_obj.get_state()
        open_pos = st.get("open_positions") or []
        gtts_by_id = {g["gtt_id"]: g for g in (st.get("gtt_orders") or [])}

        synced = 0
        gtt_updated = 0
        errors: list[str] = []

        live_armed = self._is_live_armed()
        for pos in open_pos:
            gid = pos.get("gtt_id")
            gtt_obj = gtts_by_id.get(gid) if gid else None
            already_bought = any(
                o.get("paper_order_id") == pos.get("entry_order_id")
                and o.get("status") not in ("FAILED", "REJECTED")
                and (not live_armed or o.get("mode") == "LIVE")
                for o in self.orders
            )
            if not already_bought:
                res = self.on_paper_buy_filled(pos, gtt=gtt_obj, force_mirror=True)
                if res.get("ok"):
                    synced += 1
                elif res.get("error"):
                    errors.append(f"{pos['symbol']}: {res['error']}")
            elif gtt_obj:
                cur_mir = self.forever_orders.get(gid)
                needs_live_upgrade = live_armed and (not cur_mir or cur_mir.get("mode") != "LIVE")
                if not cur_mir or needs_live_upgrade or abs(float(cur_mir.get("trigger_price") or 0) - float(gtt_obj.get("trigger_sl") or 0)) >= 0.01:
                    r_g = self.on_paper_gtt_push(
                        gtt_obj,
                        action="SYNC_PUSH",
                        prev_sl=cur_mir.get("trigger_price") if cur_mir else None,
                        new_sl=float(gtt_obj.get("trigger_sl") or 0.0),
                        force_mirror=True,
                    )
                    if r_g.get("ok"):
                        gtt_updated += 1

        out = self.get_state(paper_state=st)
        out["sync_result"] = {"new_entries": synced, "gtt_updates": gtt_updated, "errors": errors}
        out["message"] = f"Mirrored {synced} new position(s) & pushed {gtt_updated} GTT update(s) to Dhan ({self.config['execution_mode']})."
        return out

    def poll_live_status(self, paper_engine_obj: Any | None = None) -> dict[str, Any]:
        """Run a Live Tracker Job cycle: fetch Dhan fundlimit/positions/holdings/orders/forever-GTT & check parity."""
        now_ts = _now_iso()
        mkt = _nse_market_status()
        has_token = bool(str(self.config.get("access_token") or "").strip())

        snap: dict[str, Any] = {
            "connected": False,
            "last_synced_at": now_ts,
            "fund_limit": {},
            "positions": [],
            "holdings": [],
            "forever_orders": [],
            "open_orders": [],
            "parity_alerts": [],
            "error": None,
        }

        if has_token and (str(self.config.get("execution_mode")).upper() == "LIVE" or self._http_request is not None):
            c_f, b_f = self._request("GET", "/fundlimit")
            c_p, b_p = self._request("GET", "/positions")
            c_h, b_h = self._request("GET", "/holdings")
            c_o, b_o = self._request("GET", "/orders")
            c_g, b_g = self._request("GET", "/forever/orders")

            if 200 <= c_f < 300:
                snap["connected"] = True
                snap["fund_limit"] = b_f if isinstance(b_f, dict) else {}
            else:
                snap["error"] = f"Dhan API auth/network HTTP {c_f}"

            if 200 <= c_p < 300 and isinstance(b_p, list):
                snap["positions"] = b_p
            if 200 <= c_h < 300 and isinstance(b_h, list):
                snap["holdings"] = b_h
            if 200 <= c_o < 300 and isinstance(b_o, list):
                snap["open_orders"] = b_o
            if 200 <= c_g < 300 and isinstance(b_g, list):
                snap["forever_orders"] = b_g

                # Sync triggered Dhan Forever orders status into mirrored forever_orders
                by_dhan_id = {str(x.get("orderId")): x for x in b_g if x.get("orderId")}
                with self._lock:
                    for mir in self.forever_orders.values():
                        d_item = by_dhan_id.get(str(mir.get("dhan_forever_id")))
                        if d_item and d_item.get("orderStatus"):
                            mir["status"] = str(d_item["orderStatus"]).upper()
        else:
            snap["error"] = "DRY_RUN / Token not set (tracking Paper Live + Mirrored Dry-Run state)"

        # Reconcile Paper Live vs Dhan Broker Holdings/Positions + GTT triggers
        alerts: list[str] = []
        if paper_engine_obj is not None:
            p_st = paper_engine_obj.get_state()
            paper_open = {p["symbol"]: p for p in (p_st.get("open_positions") or [])}
            if snap["connected"]:
                dhan_qty: dict[str, int] = {}
                for h in snap["holdings"]:
                    s = str(h.get("tradingSymbol") or "").replace("-EQ", "").upper()
                    dhan_qty[s] = dhan_qty.get(s, 0) + int(h.get("totalQty") or 0)
                for p in snap["positions"]:
                    s = str(p.get("tradingSymbol") or "").replace("-EQ", "").upper()
                    dhan_qty[s] = dhan_qty.get(s, 0) + int(p.get("netQty") or 0)

                for sym, p in paper_open.items():
                    if sym not in dhan_qty or dhan_qty[sym] < int(p["shares"]):
                        alerts.append(f"{sym}: Paper OPEN ({p['shares']} sh) vs Dhan qty ({dhan_qty.get(sym, 0)} sh)")
                dhan_gtt_syms = {
                    str(g.get("tradingSymbol") or "").replace("-EQ", "").upper()
                    for g in snap["forever_orders"]
                    if str(g.get("orderStatus", "")).upper() in ("PENDING", "ACTIVE", "CONFIRM")
                }
                for sym in paper_open:
                    if sym not in dhan_gtt_syms:
                        alerts.append(f"{sym}: Missing active Dhan Forever GTT")
            else:
                for sym, p in paper_open.items():
                    gid = p.get("gtt_id")
                    mir = self.forever_orders.get(gid) if gid else None
                    if not mir:
                        alerts.append(f"{sym}: Paper position not yet mirrored to Dhan queue")

        snap["parity_alerts"] = alerts
        with self._lock:
            self.broker_snapshot = snap
            self.job_state["run_count"] = int(self.job_state.get("run_count", 0)) + 1
            self.job_state["last_run_at"] = now_ts
            self.job_state["market_status"] = mkt
            self.job_state["last_status"] = "ok" if (snap["connected"] or not has_token) else "warn"
            self.job_state["last_message"] = (
                f"{'Dhan Connected' if snap['connected'] else 'Dry-Run Monitor'} · {len(alerts)} parity alert(s)"
            )
            self.job_history.append({
                "ts": now_ts,
                "market": mkt,
                "mode": self.config.get("execution_mode", "DRY_RUN"),
                "connected": snap["connected"],
                "strategy": self.production_strategy.get("strategy"),
                "preset": self.production_strategy.get("preset"),
                "mirrored_gtts": len([g for g in self.forever_orders.values() if "ACTIVE" in str(g.get("status", ""))]),
                "parity_alerts": len(alerts),
                "message": self.job_state["last_message"],
            })
            self.save()
        return self.get_state(paper_state=paper_engine_obj.get_state() if paper_engine_obj is not None else None)

    def start_background_job(self, paper_engine_provider: Callable[[], Any]) -> None:
        with self._lock:
            if self._job_thread is not None and self._job_thread.is_alive():
                return
            self._job_stop_event.clear()
            self.job_state["running"] = True

            def _loop() -> None:
                while not self._job_stop_event.is_set():
                    wait_sec = max(10, int(self.config.get("poll_interval_sec", 60)))
                    if bool(self.config.get("job_enabled", True)):
                        try:
                            self.poll_live_status(paper_engine_provider())
                        except Exception as exc:
                            logger.debug("LiveTrackerJob cycle error: %s", exc)
                    if self._job_stop_event.wait(wait_sec):
                        break
                with self._lock:
                    self.job_state["running"] = False

            self._job_thread = threading.Thread(target=_loop, name="DhanLiveTrackerJob", daemon=True)
            self._job_thread.start()

    def stop_background_job(self) -> None:
        self._job_stop_event.set()
        if self._job_thread is not None and self._job_thread.is_alive():
            self._job_thread.join(timeout=2.0)

    def get_state(self, paper_state: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            safe_cfg = dict(self.config)
            tok = str(safe_cfg.get("access_token") or "")
            safe_cfg["token_configured"] = bool(tok)
            safe_cfg["access_token"] = f"••••{tok[-4:]}" if len(tok) >= 4 else ("••••" if tok else "")

            # Build combined Paper vs Dhan live parity table
            parity_rows: list[dict[str, Any]] = []
            if paper_state:
                gtts_by_id = {g["gtt_id"]: g for g in (paper_state.get("gtt_orders") or [])}
                for pos in (paper_state.get("open_positions") or []):
                    gid = pos.get("gtt_id")
                    mir = self.forever_orders.get(gid) if gid else None
                    g_obj = gtts_by_id.get(gid) if gid else None
                    paper_sl = float(pos.get("active_sl") or 0.0)
                    dhan_sl = float(mir.get("trigger_price") or 0.0) if mir else None
                    in_sync = mir is not None and (abs(paper_sl - (dhan_sl or 0.0)) < 0.05)
                    parity_rows.append({
                        "symbol": pos["symbol"],
                        "qty": pos["shares"],
                        "entry_price": pos["entry_price"],
                        "ltp": pos.get("ltp"),
                        "unrealized_pnl": pos.get("unrealized_pnl"),
                        "paper_sl": paper_sl,
                        "paper_gtt_id": gid,
                        "dhan_gtt_id": mir.get("dhan_forever_id") if mir else None,
                        "dhan_trigger_sl": dhan_sl,
                        "dhan_status": mir.get("status") if mir else "NOT_MIRRORED",
                        "in_sync": in_sync,
                        "gtt_pushes": g_obj.get("push_count", 0) if g_obj else 0,
                    })

            return {
                "ok": True,
                "config": safe_cfg,
                "live_armed": self._is_live_armed(),
                "scrip_master_count": len(self._scrip_map),
                "production_strategy": self.production_strategy,
                "orders": list(reversed(self.orders[-200:])),
                "forever_orders": list(reversed(list(self.forever_orders.values()))),
                "push_log": list(reversed(self.push_log[-200:])),
                "job_state": self.job_state,
                "job_history": list(reversed(self.job_history[-100:])),
                "broker_snapshot": self.broker_snapshot,
                "parity_rows": parity_rows,
            }


def paper_gid_in(gid: str, d: dict[str, Any]) -> bool:
    return gid in d


dhan_engine = DhanProductionEngine()
