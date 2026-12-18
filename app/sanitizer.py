from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

# Clean integer forward-split ratios (1:k) and reverse-split ratios (k:1)
_FORWARD_SPLIT_DIVS = (2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 50)
_REVERSE_SPLIT_MULTS = (2, 3, 4, 5, 10, 15, 20, 25, 30)
_TICK_SCALE_FACTORS = (100.0, 10.0, 5.0, 4.0, 3.0, 2.0, 0.5, 1.0 / 3.0, 0.25, 0.2, 0.1, 0.01)


@dataclass
class SanitizedEvent:
    date: str
    kind: str       # "split_adj" | "tick_repair" | "ohlc_fix"
    factor: float
    note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "kind": self.kind,
            "factor": float(self.factor),
            "note": self.note,
        }


def _snap_ratio(ratio: float, is_down: bool) -> float:
    """Snap a noisy ratio to a textbook integer split/reverse-split ratio if within 1.5%."""
    if ratio <= 0:
        return ratio
    if is_down:
        for k in _FORWARD_SPLIT_DIVS:
            target = 1.0 / k
            if abs(ratio - target) / target <= 0.015:
                return target
    else:
        for k in _REVERSE_SPLIT_MULTS:
            if abs(ratio - k) / k <= 0.015:
                return float(k)
    return ratio


def _rescale_glitch_bar(
    op: np.ndarray,
    hi: np.ndarray,
    lo: np.ndarray,
    cl: np.ndarray,
    idx: int,
    prev_c: float,
    anchor_next: float,
) -> float:
    """Repair a 1-day or 2-day feed scale glitch at idx in-place; returns applied scale factor."""
    cur_c = float(cl[idx])
    best_k = 0.0
    best_err = 999.0
    for k in _TICK_SCALE_FACTORS:
        scaled = cur_c / k
        err = abs(scaled / prev_c - 1.0)
        if err < best_err:
            best_err = err
            best_k = k

    if best_k > 0 and best_err <= 0.25:
        op[idx] /= best_k
        hi[idx] /= best_k
        lo[idx] /= best_k
        cl[idx] /= best_k
        return float(round(1.0 / best_k, 6))

    fill_px = 0.5 * (prev_c + anchor_next)
    op[idx] = fill_px
    hi[idx] = fill_px
    lo[idx] = fill_px
    cl[idx] = fill_px
    return float(round(fill_px / cur_c, 6)) if cur_c > 0 else 1.0


def sanitize_symbol_ohlcv(
    date_strs: list[str],
    op_in: np.ndarray,
    hi_in: np.ndarray,
    lo_in: np.ndarray,
    cl_in: np.ndarray,
    vo_in: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[dict[str, Any]]]:
    """
    Clean Yahoo Finance OHLCV quirks deterministically in-memory:
      1. Fix broken OHLC envelopes (high < low, or unadjusted open > 2x close & 2x prev_close).
      2. Repair isolated 1-bar / 2-bar decimal/multiplier spikes that snap right back next bar.
      3. Back-adjust unadjusted splits, bonuses, demergers, and zero-vol relisting jumps
         (walking backwards from latest price so current prices match live NSE quotes).

    Real intraday panic crashes (where open starts near prev_close and drops during the day,
    such as YESBANK 2020-03-06 or 63MOONS 2013-08-01) are intentionally preserved untouched.
    """
    n = len(cl_in)
    if n < 2:
        return op_in, hi_in, lo_in, cl_in, vo_in, []

    # Fast vectorized pre-check: ~95% of clean symbols exit immediately without copying
    with np.errstate(divide="ignore", invalid="ignore"):
        has_bad_ohlc = bool(
            np.any(~np.isfinite(cl_in))
            or np.any(cl_in <= 0)
            or np.any(hi_in < np.maximum(op_in, cl_in))
            or np.any(lo_in > np.minimum(op_in, cl_in))
            or np.any(lo_in <= 0)
        )
        if not has_bad_ohlc:
            prev = cl_in[:-1]
            denom = np.maximum(prev, 1e-6)
            o_rat_arr = op_in[1:] / denom
            c_rat_arr = cl_in[1:] / denom
            has_jump = bool(
                np.any(
                    (prev >= 2.0)
                    & ((o_rat_arr < 0.58) | (o_rat_arr > 1.75) | (c_rat_arr < 0.58) | (c_rat_arr > 1.75))
                )
            )
            if not has_jump:
                return op_in, hi_in, lo_in, cl_in, vo_in, []

    op = op_in.astype(np.float64, copy=True)
    hi = hi_in.astype(np.float64, copy=True)
    lo = lo_in.astype(np.float64, copy=True)
    cl = cl_in.astype(np.float64, copy=True)
    vo = vo_in.astype(np.float64, copy=True)
    events: list[SanitizedEvent] = []

    # Step 1: Ensure valid OHLC bounds & repair mixed-adjusted Open/High glitches
    for i in range(n):
        if not np.isfinite(cl[i]) or cl[i] <= 0:
            if i > 0 and cl[i - 1] > 0:
                op[i] = hi[i] = lo[i] = cl[i] = cl[i - 1]
        if i > 0 and cl[i - 1] > 0 and cl[i] > 0:
            if op[i] > 2.0 * cl[i] and op[i] > 2.0 * cl[i - 1]:
                raw_op = float(op[i])
                op[i] = max(cl[i], min(cl[i - 1], cl[i] * 1.05))
                hi[i] = max(op[i], cl[i])
                events.append(SanitizedEvent(
                    date=date_strs[i],
                    kind="ohlc_fix",
                    factor=float(round(cl[i] / max(raw_op, 1e-6), 4)),
                    note=f"Unadjusted open/high fixed on {date_strs[i]}",
                ))
        max_oc = max(op[i], cl[i], lo[i])
        if hi[i] < max_oc:
            hi[i] = max_oc
        min_oc = min(op[i], cl[i])
        if lo[i] > min_oc or lo[i] <= 0:
            lo[i] = min_oc

    # Step 2: Repair 1-bar & 2-bar isolated feed scale glitches (e.g. CYBERTECH 100x, VENUSREM 0.2x)
    i = 1
    while i < n - 1:
        prev_c = float(cl[i - 1])
        if prev_c >= 2.0 and cl[i] > 0:
            o_rat = float(op[i]) / prev_c
            c_rat = float(cl[i]) / prev_c
            both_up = o_rat > 1.75 and c_rat > 1.75
            both_dn = o_rat < 0.58 and c_rat < 0.58
            if both_up or both_dn:
                next_c = float(cl[i + 1])
                rev1 = next_c / prev_c if prev_c > 0 else 1.0
                if 0.72 <= rev1 <= 1.38:
                    fac = _rescale_glitch_bar(op, hi, lo, cl, i, prev_c, next_c)
                    events.append(SanitizedEvent(
                        date=date_strs[i],
                        kind="tick_repair",
                        factor=fac,
                        note=f"Bad tick repaired on {date_strs[i]} (×{fac:.3g})",
                    ))
                    i += 1
                    continue
                if i + 2 < n:
                    rev2 = float(cl[i + 2]) / prev_c
                    o2_rat = float(op[i + 1]) / prev_c
                    c2_rat = float(cl[i + 1]) / prev_c
                    if 0.72 <= rev2 <= 1.38 and (
                        (o2_rat > 1.75 and c2_rat > 1.75) or (o2_rat < 0.58 and c2_rat < 0.58)
                    ):
                        f1 = _rescale_glitch_bar(op, hi, lo, cl, i, prev_c, float(cl[i + 2]))
                        f2 = _rescale_glitch_bar(op, hi, lo, cl, i + 1, prev_c, float(cl[i + 2]))
                        events.append(SanitizedEvent(
                            date=date_strs[i],
                            kind="tick_repair",
                            factor=f1,
                            note=f"2-day bad tick repaired {date_strs[i]}–{date_strs[i + 1]} (×{f1:.3g}, ×{f2:.3g})",
                        ))
                        i += 2
                        continue
        i += 1

    # Step 3: Back-adjust unadjusted splits, demergers, and zero-volume relisting steps
    # Walk backwards from latest bar so live current NSE prices stay unchanged.
    for i in range(n - 1, 0, -1):
        prev_c = float(cl[i - 1])
        cur_c = float(cl[i])
        cur_o = float(op[i])
        if prev_c < 3.0 or cur_c < 1.0 or cur_o <= 0:
            continue

        o_rat = cur_o / prev_c
        c_rat = cur_c / prev_c

        is_split_down = o_rat < 0.55 and c_rat < 0.55
        is_jump_up = o_rat > 2.0 and c_rat > 2.0
        if not (is_split_down or is_jump_up):
            continue

        # Confirm the price level persists over the subsequent few bars (not a transient bounce)
        look_end = min(n, i + 5)
        med_after = float(np.median(cl[i:look_end]))
        if is_split_down and (med_after / prev_c) >= 0.65:
            continue
        if is_jump_up and (med_after / prev_c) <= 1.60:
            continue

        factor = float(_snap_ratio(o_rat, is_down=is_split_down))
        if factor <= 0 or abs(factor - 1.0) < 0.05:
            continue

        op[:i] *= factor
        hi[:i] *= factor
        lo[:i] *= factor
        cl[:i] *= factor
        vo[:i] /= factor

        if is_split_down:
            ratio_inv = 1.0 / factor
            if abs(ratio_inv - round(ratio_inv)) < 0.05:
                lbl = f"Split/Bonus 1:{int(round(ratio_inv))} on {date_strs[i]}"
            else:
                lbl = f"Split/Demerger (×{factor:.3g}) on {date_strs[i]}"
        else:
            lbl = f"Price/Relist Adj (×{factor:.3g}) on {date_strs[i]}"

        events.append(SanitizedEvent(
            date=date_strs[i],
            kind="split_adj",
            factor=float(round(factor, 4)),
            note=lbl,
        ))

    hi = np.maximum(hi, np.maximum(op, cl))
    lo = np.minimum(lo, np.minimum(op, cl))
    events.sort(key=lambda ev: ev.date)
    return (
        op.astype(np.float32),
        hi.astype(np.float32),
        lo.astype(np.float32),
        cl.astype(np.float32),
        vo,
        [ev.to_dict() for ev in events],
    )


def get_trade_data_note(
    events: list[dict[str, Any]],
    start_date: str,
    end_date: str,
) -> str | None:
    """Return a concise combined note if any sanitized corporate action/tick repair occurred during [start_date, end_date]."""
    if not events:
        return None
    hits = [ev["note"] for ev in events if start_date <= ev["date"] <= end_date]
    return "; ".join(hits) if hits else None
