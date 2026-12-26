"""
Deterministic 32-Pattern Fixed Weekly Playbook & Simple Delta Rebalance Engine for KXAMZNPERP.

Key Design Guarantees:
- Zero Stop-Loss (`stop_loss = None`), Zero Early Take-Profit, Zero Multi-Step Pyramiding.
- Account safety enforced strictly by hard leverage ceiling `<= 2.5x` (well below Kalshi's ~4.96x cap).
- Pure, linear, stateless pattern classification across all 32 5-day patterns (`2^5`) and 16 4-day
  half-holiday patterns (`2^4`), partitioned deterministically into:
    1. `TREND_HOLD`         (`c_count <= 1`: 12 5-day patterns, 2.5x on 5-0 / 2.0x on 4-1, full-week hold)
    2. `BLOCK_INFLECTION`   (`c_count >= 2` with `"AAA"` or (`"AA"` and `"CC"`): 10 5-day patterns + 4D `UUDD`/`DDUU`,
                             supporting `TWO_WAY_FLIP` (default) and `ONE_WAY_WAIT`)
    3. `ZIGZAG_WEEKLY_OPEN` (remaining 10 5-day alternating patterns + 4D `UDUD`/`DUDU`/`UDDU`/`DUUD`:
                             `WEEKLY_TREND_OPEN` (default) holds a single fixed weekly position from Week Open `P0`
                             in `weekly_ens_ref3_aligned` direction with `2.0x` on `3/3` and `1.0x` on `2/3` without
                             mid-week rotation/exit, with optional switch to `NO_TRADE` `0.0x`)
- Simple Delta Rebalance (`delta = target_contracts - current_contracts`) dividing target dollar notional strictly
  by the `0.02`-share `KXAMZNPERP` contract dollar price (`contract_price_usd = share_price_usd * 0.02`), with
  complete zero-division guards and atomic `DRY_RUN` Paper Perp Ledger (`0.02%` Maker fee) stored in
  `/app/data/perp_paper_ledger.json`.
"""
from __future__ import annotations

import datetime
import itertools
import json
import math
import os
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .asset_config import (
    CLIENT_ORDER_ID_PREFIX,
    PERP_DEFAULT_CONTRACT_SIZE,
    PERP_DEFAULT_MIN_QTY,
    PERP_DEFAULT_TICK_SIZE,
    PERP_EXCHANGE_MAX_LEVERAGE,
    PERP_MAKER_FEE_RATE,
    PERP_MARKET_TICKER,
    PERP_MAX_SAFE_LEVERAGE,
)

PLAYBOOK_STRATEGY_ID = "KXAMZNPERP_WEEKLY_32_PLAYBOOK_V1"

CATEGORY_TREND_HOLD = "TREND_HOLD"
CATEGORY_BLOCK_INFLECTION = "BLOCK_INFLECTION"
CATEGORY_ZIGZAG_WEEKLY_OPEN = "ZIGZAG_WEEKLY_OPEN"
# Backward-compatible Python symbol alias
CATEGORY_ZIGZAG_SKIP = CATEGORY_ZIGZAG_WEEKLY_OPEN

BLOCK_MODE_TWO_WAY_FLIP = "TWO_WAY_FLIP"
BLOCK_MODE_ONE_WAY_WAIT = "ONE_WAY_WAIT"
VALID_BLOCK_MODES = (BLOCK_MODE_TWO_WAY_FLIP, BLOCK_MODE_ONE_WAY_WAIT)

ZIGZAG_MODE_WEEKLY_TREND_OPEN = "WEEKLY_TREND_OPEN"
ZIGZAG_MODE_NO_TRADE = "NO_TRADE"
VALID_ZIGZAG_MODES = (ZIGZAG_MODE_WEEKLY_TREND_OPEN, ZIGZAG_MODE_NO_TRADE)

CATEGORY_LABELS_FA: Dict[str, str] = {
    CATEGORY_TREND_HOLD: "دسته ۱ · نگهداری یکسره روند هفتگی (TREND_HOLD)",
    CATEGORY_BLOCK_INFLECTION: "دسته ۲ · چرخش بلوکی دوفازی (BLOCK_INFLECTION)",
    CATEGORY_ZIGZAG_WEEKLY_OPEN: (
        "دسته ۳ · زیگزاگ روزانه ← ورود واحد با ترند هفتگی از اوپن هفته (۳/۳=۲.۰x ، ۲/۳=۱.۰x)"
    ),
}

BLOCK_MODE_LABELS_FA: Dict[str, str] = {
    BLOCK_MODE_TWO_WAY_FLIP: "مد دوطرفه بلوکی (Flip 2+3 · پیش‌فرض)",
    BLOCK_MODE_ONE_WAY_WAIT: "مد تک‌جهته (صبر نقد در پولبک · 0x → maj_dir)",
}

ZIGZAG_MODE_LABELS_FA: Dict[str, str] = {
    ZIGZAG_MODE_WEEKLY_TREND_OPEN: (
        "زیگزاگ روزانه ← ورود واحد با ترند هفتگی از اوپن هفته (۳/۳=۲.۰x ، ۲/۳=۱.۰x · پیش‌فرض)"
    ),
    ZIGZAG_MODE_NO_TRADE: "عدم معامله در هفته زیگزاگ (NO_TRADE · 0.0x)",
}

WEEKDAY_FA_BY_SHORT: Dict[str, str] = {
    "MON": "دوشنبه",
    "TUE": "سه‌شنبه",
    "WED": "چهارشنبه",
    "THU": "پنج‌شنبه",
    "FRI": "جمعه",
}


def _finite_pos(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f) or f <= 0.0:
            return default
        return f
    except (TypeError, ValueError):
        return default


def _finite_float(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return default
        return f
    except (TypeError, ValueError):
        return default


def normalize_block_mode(mode: Optional[str]) -> str:
    m = str(mode or BLOCK_MODE_TWO_WAY_FLIP).strip().upper()
    return m if m in VALID_BLOCK_MODES else BLOCK_MODE_TWO_WAY_FLIP


def normalize_zigzag_mode(mode: Optional[str]) -> str:
    m = str(mode or ZIGZAG_MODE_WEEKLY_TREND_OPEN).strip().upper()
    return m if m in VALID_ZIGZAG_MODES else ZIGZAG_MODE_WEEKLY_TREND_OPEN


def compute_zigzag_weekly_leverage(weekly_agree_count: int, weekly_total_members: int = 3) -> float:
    """
    Category 3 (`ZIGZAG_WEEKLY_OPEN`) fixed weekly leverage rule:
    - `3/3` weekly reference consensus (`weekly_agree_count >= 3`) -> `2.0x`
    - `2/3` weekly reference consensus (`weekly_agree_count < 3`)  -> `1.0x`
    Always clamped strictly to `<= PERP_MAX_SAFE_LEVERAGE` (`2.50x`).
    """
    tot = max(1, int(weekly_total_members or 3))
    ag = max(1, min(tot, int(weekly_agree_count if weekly_agree_count is not None else 3)))
    raw = 2.0 if ag >= 3 else 1.0
    return round(min(PERP_MAX_SAFE_LEVERAGE, max(0.0, raw)), 2)


def normalize_dir_token(raw_dir: Any) -> str:
    s = str(raw_dir or "UP").strip().upper()
    if s in ("D", "DOWN", "SHORT", "NO", "-1"):
        return "DOWN"
    return "UP"


def dir_to_sign(direction: Optional[str]) -> int:
    s = str(direction or "FLAT").strip().upper()
    if s in ("UP", "LONG", "U", "+1", "1"):
        return 1
    if s in ("DOWN", "SHORT", "D", "-1"):
        return -1
    return 0


def sign_to_position_label(sign: int) -> str:
    if sign > 0:
        return "LONG"
    if sign < 0:
        return "SHORT"
    return "FLAT"


def sign_to_persian_label(sign: int) -> str:
    if sign > 0:
        return "لانگ (خرید UP)"
    if sign < 0:
        return "شورت (فروش DOWN)"
    return "نقد / بدون پوزیشن (0x)"


def compute_contiguous_run_lengths(shape_code: str) -> List[int]:
    """
    For a shape string like `'CCAAA'` or `'CAAAC'`, return the contiguous run length
    at each index (e.g. `'CCAAA' -> [2, 2, 3, 3, 3]`, `'CAAAC' -> [1, 3, 3, 3, 1]`).
    """
    n = len(shape_code)
    if n == 0:
        return []
    lengths = [1] * n
    idx = 0
    while idx < n:
        end = idx + 1
        while end < n and shape_code[end] == shape_code[idx]:
            end += 1
        run_len = end - idx
        for k in range(idx, end):
            lengths[k] = run_len
        idx = end
    return lengths


def classify_shape_category(shape_code: str) -> str:
    """
    Pure, deterministic classification of weekly `A`/`C` shape string into 3 fixed categories:
      1. `TREND_HOLD`: `c_count <= 1` (5-0 and 4-1 in 5D weeks -> 12 patterns; 4-0 and 3-1 in 4D weeks -> 10 patterns)
      2. `BLOCK_INFLECTION`: `c_count >= 2` and (`"AAA" in shape_code` or (`"AA" in shape_code` and `"CC" in shape_code`))
         (10 5-day patterns: DDUUU, UUDDD, UUUDD, DDDUU, DUUUD, UDDDU, UUDDU, DDUUD, UDDUU, DUUDD + 4D UUDD, DDUU)
      3. `ZIGZAG_WEEKLY_OPEN`: all remaining alternating zigzag patterns
         (10 5-day patterns: UDUDU, DUDUD, UUDUD, DDUDU, UDUUD, DUDDU, UDDUD, DUUDU, UDUDD, DUDUU + 4D UDUD, DUDU, UDDU, DUUD)
    """
    clean_shape = "".join(ch for ch in str(shape_code or "").upper() if ch in ("A", "C"))
    if not clean_shape:
        return CATEGORY_ZIGZAG_WEEKLY_OPEN
    c_count = clean_shape.count("C")
    if c_count <= 1:
        return CATEGORY_TREND_HOLD
    if ("AAA" in clean_shape) or ("AA" in clean_shape and "CC" in clean_shape):
        return CATEGORY_BLOCK_INFLECTION
    return CATEGORY_ZIGZAG_WEEKLY_OPEN


def classify_weekly_pattern(
    day_signals: Sequence[Dict[str, Any]],
    *,
    weekly_tie_dir: str = "UP",
    weekly_agree_count: int = 3,
    weekly_total_members: int = 3,
    weekly_win_rate_pct: Optional[float] = None,
    week_open_p0: Optional[float] = None,
    block_mode: str = BLOCK_MODE_TWO_WAY_FLIP,
    zigzag_mode: str = ZIGZAG_MODE_WEEKLY_TREND_OPEN,
    selected_date: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Evaluate an ordered Monday..Friday list of daily `ens_ref3_aligned` signals for a trading week
    and return the complete deterministic 32-pattern playbook plan (zero stop-loss, hard cap <= 2.5x).
    """
    eff_mode = normalize_block_mode(block_mode)
    eff_zigzag_mode = normalize_zigzag_mode(zigzag_mode)
    norm_tie_dir = normalize_dir_token(weekly_tie_dir)
    weekly_sign = dir_to_sign(norm_tie_dir)
    w_tot = max(1, int(weekly_total_members or 3))
    w_agree = max(1, min(w_tot, int(weekly_agree_count if weekly_agree_count is not None else 3)))
    w_vote_label = f"{w_agree}/{w_tot}"
    w_win_clean = round(_finite_float(weekly_win_rate_pct, 0.0), 2) if weekly_win_rate_pct is not None else None
    clean_week_p0 = round(_finite_pos(week_open_p0, 0.0), 2) if _finite_pos(week_open_p0, 0.0) > 0.0 else None
    zigzag_weekly_lev = (
        compute_zigzag_weekly_leverage(w_agree, w_tot)
        if eff_zigzag_mode == ZIGZAG_MODE_WEEKLY_TREND_OPEN
        else 0.0
    )

    if not day_signals:
        return {
            "strategy_id": PLAYBOOK_STRATEGY_ID,
            "ticker": PERP_MARKET_TICKER,
            "stop_loss": None,
            "max_safe_leverage": PERP_MAX_SAFE_LEVERAGE,
            "exchange_max_leverage": PERP_EXCHANGE_MAX_LEVERAGE,
            "block_mode": eff_mode,
            "block_mode_label_fa": BLOCK_MODE_LABELS_FA[eff_mode],
            "zigzag_mode": eff_zigzag_mode,
            "zigzag_mode_label_fa": ZIGZAG_MODE_LABELS_FA[eff_zigzag_mode],
            "trading_days_count": 0,
            "up_days_count": 0,
            "down_days_count": 0,
            "tie_broken_by_weekly": False,
            "weekly_tie_dir": norm_tie_dir,
            "weekly_trend_dir": norm_tie_dir,
            "weekly_trend_sign": weekly_sign,
            "weekly_agree_count": w_agree,
            "weekly_total_members": w_tot,
            "weekly_vote_ratio_label": w_vote_label,
            "weekly_win_rate_pct": w_win_clean,
            "weekly_zigzag_leverage": zigzag_weekly_lev,
            "week_open_p0": clean_week_p0,
            "maj_dir": norm_tie_dir,
            "maj_sign": weekly_sign,
            "pattern_code": "",
            "shape_code": "",
            "a_count": 0,
            "c_count": 0,
            "category": CATEGORY_ZIGZAG_WEEKLY_OPEN,
            "category_label_fa": CATEGORY_LABELS_FA[CATEGORY_ZIGZAG_WEEKLY_OPEN],
            "command": "NO_TRADE",
            "command_label_fa": "بدون داده روزانه هفته — عدم معامله (0.0x)",
            "active_day_index": None,
            "active_day_plan": None,
            "days": [],
        }

    parsed_days: List[Dict[str, Any]] = []
    for idx, item in enumerate(day_signals):
        d_dir = normalize_dir_token(item.get("predicted_dir") or item.get("dir"))
        agree_raw = item.get("agree_count")
        tot_raw = item.get("total_members")
        tot_members = max(1, int(tot_raw)) if tot_raw is not None else 3
        agree_cnt = int(agree_raw) if agree_raw is not None else 3
        agree_cnt = max(1, min(tot_members, agree_cnt))
        dt_str = str(item.get("date") or f"D{idx + 1}")
        wd_raw = str(item.get("weekday") or "").strip().upper()[:3]
        if not wd_raw and len(dt_str) == 10:
            try:
                wd_raw = datetime.date.fromisoformat(dt_str).strftime("%a").upper()
            except ValueError:
                wd_raw = ""
        parsed_days.append(
            {
                "day_index": idx,
                "date": dt_str,
                "weekday": wd_raw or f"D{idx + 1}",
                "weekday_fa": WEEKDAY_FA_BY_SHORT.get(wd_raw, wd_raw or f"روز {idx + 1}"),
                "predicted_dir": d_dir,
                "letter": "U" if d_dir == "UP" else "D",
                "agree_count": agree_cnt,
                "total_members": tot_members,
                "vote_ratio_label": f"{agree_cnt}/{tot_members}",
                "win_rate_pct": round(_finite_float(item.get("win_rate_pct"), 0.0), 2),
                "actual_dir": str(item.get("actual_dir") or "PENDING").strip().upper(),
            }
        )

    up_days = sum(1 for d in parsed_days if d["predicted_dir"] == "UP")
    down_days = len(parsed_days) - up_days
    tie_broken_by_weekly = up_days == down_days
    if up_days > down_days:
        maj_dir = "UP"
    elif down_days > up_days:
        maj_dir = "DOWN"
    else:
        maj_dir = norm_tie_dir

    maj_sign = dir_to_sign(maj_dir)
    pattern_code = "".join(d["letter"] for d in parsed_days)
    shape_code = "".join("A" if d["predicted_dir"] == maj_dir else "C" for d in parsed_days)
    a_count = shape_code.count("A")
    c_count = shape_code.count("C")
    category = classify_shape_category(shape_code)
    run_lengths = compute_contiguous_run_lengths(shape_code)

    p0_note_suffix = f" (اوپن هفته P₀=${clean_week_p0:.2f})" if clean_week_p0 is not None else " (از اوپن اول هفته P₀)"

    day_plans: List[Dict[str, Any]] = []
    for idx, d in enumerate(parsed_days):
        role_ch = shape_code[idx]
        block_len = run_lengths[idx]

        if category == CATEGORY_TREND_HOLD:
            t_sign = maj_sign
            raw_lev = 2.5 if c_count == 0 else 2.0
            action_tag = "HOLD_WEEK_TREND"
            note_fa = (
                f"نگهداری یکسره روند {maj_dir} کل هفته ({a_count}-{c_count}) بدون خروج وسط هفته"
            )
        elif category == CATEGORY_BLOCK_INFLECTION:
            if role_ch == "A":
                t_sign = maj_sign
                raw_lev = 2.5 if d["agree_count"] >= 3 else 2.0
                action_tag = "ALIGNED_WAVE"
                note_fa = (
                    f"موج هم‌جهت با اکثریت هفته ({maj_dir}) · توافق {d['vote_ratio_label']} ➔ اهرم {raw_lev:.1f}x"
                )
            else:
                if eff_mode == BLOCK_MODE_ONE_WAY_WAIT:
                    t_sign = 0
                    raw_lev = 0.0
                    action_tag = "WAIT_PULLBACK_FLAT"
                    note_fa = "مد تک‌جهته: صبر نقد (0.0x) در روز مخالف تا شروع موج اصلی"
                else:
                    if block_len >= 2:
                        t_sign = dir_to_sign(d["predicted_dir"])
                        raw_lev = 1.5
                        action_tag = "COUNTER_BLOCK_1_5X"
                        note_fa = f"مد دوطرفه بلوکی: بلوک {block_len}روزه مخالف ({d['predicted_dir']}) ➔ اهرم محتاط 1.5x"
                    else:
                        t_sign = 0
                        raw_lev = 0.0
                        action_tag = "ISOLATED_C_FLAT"
                        note_fa = "مد دوطرفه بلوکی: تک‌روز مخالف جداافتاده (۱روزه) ➔ صبر نقد (0.0x)"
        else:
            if eff_zigzag_mode == ZIGZAG_MODE_WEEKLY_TREND_OPEN:
                t_sign = weekly_sign
                raw_lev = zigzag_weekly_lev
                action_tag = "HOLD_WEEKLY_TREND_OPEN"
                note_fa = (
                    f"زیگزاگ روزانه ← نگهداری واحد ترند هفتگی ({norm_tie_dir} · توافق {w_vote_label})"
                    f"{p0_note_suffix} با اهرم ثابت {raw_lev:.1f}x تا پایان هفته"
                )
            else:
                t_sign = 0
                raw_lev = 0.0
                action_tag = "NO_TRADE_ZIGZAG"
                note_fa = "مد انتخابی عدم معامله در زیگزاگ (NO_TRADE · 0.0x) برای کل روزهای هفته"

        clamped_lev = 0.0 if t_sign == 0 else round(min(PERP_MAX_SAFE_LEVERAGE, max(0.0, raw_lev)), 2)
        signed_lev = round(float(t_sign) * clamped_lev, 2)
        pos_lbl = sign_to_position_label(t_sign)
        day_plans.append(
            {
                **d,
                "shape_role": role_ch,
                "contiguous_block_len": block_len,
                "target_sign": t_sign,
                "target_position": pos_lbl,
                "target_position_fa": sign_to_persian_label(t_sign),
                "target_leverage": clamped_lev,
                "signed_leverage": signed_lev,
                "action_tag": action_tag,
                "note_fa": note_fa,
            }
        )

    if category == CATEGORY_ZIGZAG_WEEKLY_OPEN:
        if eff_zigzag_mode == ZIGZAG_MODE_WEEKLY_TREND_OPEN:
            cat_label_fa = CATEGORY_LABELS_FA[CATEGORY_ZIGZAG_WEEKLY_OPEN]
            command = f"WEEKLY_TREND_OPEN_{norm_tie_dir}_{zigzag_weekly_lev:.1f}X"
            command_fa = (
                f"زیگزاگ روزانه ← ورود واحد {'لانگ' if weekly_sign > 0 else 'شورت'} ({norm_tie_dir})"
                f"{p0_note_suffix} با ترند هفتگی (توافق {w_vote_label} ➔ اهرم ثابت {zigzag_weekly_lev:.1f}x) بدون چرخش یا خروج وسط هفته"
            )
        else:
            cat_label_fa = "دسته ۳ · زیگزاگ روزانه — عدم معامله انتخابی (NO_TRADE · 0.0x)"
            command = "NO_TRADE"
            command_fa = "عدم معامله کل هفته (مد انتخابی NO_TRADE · اهرم 0.0x روی تمام روزها)"
    elif category == CATEGORY_TREND_HOLD:
        cat_label_fa = CATEGORY_LABELS_FA[CATEGORY_TREND_HOLD]
        fixed_lev = 2.5 if c_count == 0 else 2.0
        command = f"HOLD_{maj_dir}_{fixed_lev:.1f}X"
        command_fa = (
            f"نگهداری یکسره {'لانگ' if maj_sign > 0 else 'شورت'} ({maj_dir}) از ابتدای هفته تا پایان هفته با اهرم ثابت {fixed_lev:.1f}x"
        )
    else:
        cat_label_fa = CATEGORY_LABELS_FA[CATEGORY_BLOCK_INFLECTION]
        command = f"BLOCK_{eff_mode}"
        command_fa = (
            "اجرای دوفازی بلوکی: موج مخالف ≥۲روزه با 1.5x و چرخش به موج اصلی 2.0x/2.5x"
            if eff_mode == BLOCK_MODE_TWO_WAY_FLIP
            else "اجرای تک‌جهته بلوکی: صبر نقد 0.0x در روزهای مخالف و ورود 2.0x/2.5x در موج اصلی"
        )

    active_idx = 0
    if selected_date:
        for idx, dp in enumerate(day_plans):
            if dp["date"] == selected_date:
                active_idx = idx
                break
        else:
            # Pick latest day <= selected_date, or last day of week
            le_indices = [i for i, dp in enumerate(day_plans) if dp["date"] <= selected_date]
            active_idx = le_indices[-1] if le_indices else (len(day_plans) - 1)

    for idx, dp in enumerate(day_plans):
        dp["is_selected_day"] = idx == active_idx

    return {
        "strategy_id": PLAYBOOK_STRATEGY_ID,
        "ticker": PERP_MARKET_TICKER,
        "stop_loss": None,
        "max_safe_leverage": PERP_MAX_SAFE_LEVERAGE,
        "exchange_max_leverage": PERP_EXCHANGE_MAX_LEVERAGE,
        "block_mode": eff_mode,
        "block_mode_label_fa": BLOCK_MODE_LABELS_FA[eff_mode],
        "zigzag_mode": eff_zigzag_mode,
        "zigzag_mode_label_fa": ZIGZAG_MODE_LABELS_FA[eff_zigzag_mode],
        "trading_days_count": len(day_plans),
        "up_days_count": up_days,
        "down_days_count": down_days,
        "tie_broken_by_weekly": tie_broken_by_weekly,
        "weekly_tie_dir": norm_tie_dir,
        "weekly_trend_dir": norm_tie_dir,
        "weekly_trend_sign": weekly_sign,
        "weekly_agree_count": w_agree,
        "weekly_total_members": w_tot,
        "weekly_vote_ratio_label": w_vote_label,
        "weekly_win_rate_pct": w_win_clean,
        "weekly_zigzag_leverage": zigzag_weekly_lev,
        "week_open_p0": clean_week_p0,
        "maj_dir": maj_dir,
        "maj_sign": maj_sign,
        "pattern_code": pattern_code,
        "shape_code": shape_code,
        "a_count": a_count,
        "c_count": c_count,
        "category": category,
        "category_label_fa": cat_label_fa,
        "command": command,
        "command_label_fa": command_fa,
        "active_day_index": active_idx,
        "active_day_plan": day_plans[active_idx],
        "days": day_plans,
    }


def evaluate_pattern_code(
    pattern_code: str,
    *,
    agree_counts: Optional[Sequence[int]] = None,
    weekly_tie_dir: str = "UP",
    weekly_agree_count: int = 3,
    weekly_total_members: int = 3,
    week_open_p0: Optional[float] = None,
    block_mode: str = BLOCK_MODE_TWO_WAY_FLIP,
    zigzag_mode: str = ZIGZAG_MODE_WEEKLY_TREND_OPEN,
) -> Dict[str, Any]:
    """Convenience pure evaluator for a compact pattern string like `'DDUUU'` or `'UDUD'`."""
    letters = [ch for ch in str(pattern_code or "").strip().upper() if ch in ("U", "D")]
    wd_names = ("MON", "TUE", "WED", "THU", "FRI")
    signals: List[Dict[str, Any]] = []
    for i, ch in enumerate(letters):
        ag = int(agree_counts[i]) if (agree_counts and i < len(agree_counts)) else 3
        signals.append(
            {
                "date": f"2026-01-{5 + i:02d}",
                "weekday": wd_names[i] if i < len(wd_names) else f"D{i + 1}",
                "predicted_dir": "UP" if ch == "U" else "DOWN",
                "agree_count": ag,
                "total_members": 3,
                "win_rate_pct": 85.0,
            }
        )
    return classify_weekly_pattern(
        signals,
        weekly_tie_dir=weekly_tie_dir,
        weekly_agree_count=weekly_agree_count,
        weekly_total_members=weekly_total_members,
        week_open_p0=week_open_p0,
        block_mode=block_mode,
        zigzag_mode=zigzag_mode,
    )


def generate_all_32_patterns_catalog(
    block_mode: str = BLOCK_MODE_TWO_WAY_FLIP,
    zigzag_mode: str = ZIGZAG_MODE_WEEKLY_TREND_OPEN,
    weekly_tie_dir: str = "UP",
    weekly_agree_count: int = 3,
) -> List[Dict[str, Any]]:
    """Generate the complete deterministic table of all 32 5-day patterns (`UUUUU` .. `DDDDD`)."""
    out: List[Dict[str, Any]] = []
    for tup in itertools.product(("U", "D"), repeat=5):
        code = "".join(tup)
        out.append(
            evaluate_pattern_code(
                code,
                weekly_tie_dir=weekly_tie_dir,
                weekly_agree_count=weekly_agree_count,
                block_mode=block_mode,
                zigzag_mode=zigzag_mode,
            )
        )
    return out


def quantize_down_to_step(value: float, step: float) -> float:
    """Quantize a non-negative float down (toward zero) to an integer multiple of `step`."""
    clean_step = _finite_pos(step, 0.0)
    clean_val = _finite_float(value, 0.0)
    if clean_step <= 0.0 or clean_val <= 0.0:
        return 0.0
    steps = math.floor((clean_val + 1e-9) / clean_step)
    if steps <= 0:
        return 0.0
    decimals = max(0, min(8, int(round(-math.log10(clean_step))) + 2)) if clean_step < 1.0 else 2
    return round(steps * clean_step, decimals)


def quantize_price_to_tick(price_usd: float, tick_size: float = PERP_DEFAULT_TICK_SIZE) -> float:
    """Quantize positive contract dollar price to `tick_size` (default `$0.0001`, 4 decimal places)."""
    p = _finite_pos(price_usd, 0.0)
    t = _finite_pos(tick_size, PERP_DEFAULT_TICK_SIZE)
    if p <= 0.0 or t <= 0.0:
        return 0.0
    ticks = max(1, int(round(p / t)))
    return round(ticks * t, 4)


def compute_perp_delta_rebalance(
    *,
    target_sign: int,
    base_budget_usd: float,
    target_leverage: float,
    share_price_usd: float,
    current_contracts: float = 0.0,
    contract_size: float = PERP_DEFAULT_CONTRACT_SIZE,
    contract_price_usd: Optional[float] = None,
    contract_step: float = PERP_DEFAULT_MIN_QTY,
    max_safe_leverage: float = PERP_MAX_SAFE_LEVERAGE,
) -> Dict[str, Any]:
    """
    Pure, linear Simple Delta Rebalance calculator for `KXAMZNPERP` with full division-by-zero guards:
      - `clamped_leverage = min(2.5x, max(0.0, target_leverage))` (0.0 when `target_sign == 0`)
      - Each `1.00` `KXAMZNPERP` contract equals `contract_size = 0.02` AMZN shares, so
        `contract_price_usd = share_price_usd * 0.02` (e.g. `$274.27 * 0.02 = $5.4854` per contract).
      - Target dollar notional (`base_budget_usd * clamped_leverage`, e.g. `$100 * 2.0x = $200`) is divided
        strictly by `contract_price_usd` (`$5.4854` -> `36.46` contracts of `0.02` shares each = `0.7292` shares),
        NEVER by the 1-share price (`$274.27`).
      - `delta_contracts = target_contracts - current_contracts`
      - If `abs(delta_contracts) < contract_step`: `action = "HOLD"` (no order placed).
      - If `delta_contracts > 0`: `side = "bid"`, `order_count = abs(delta_contracts)`.
      - If `delta_contracts < 0`: `side = "ask"`, `order_count = abs(delta_contracts)`.
    """
    clean_sign = 1 if int(target_sign) > 0 else (-1 if int(target_sign) < 0 else 0)
    cap_lev = min(PERP_MAX_SAFE_LEVERAGE, _finite_pos(max_safe_leverage, PERP_MAX_SAFE_LEVERAGE))
    raw_lev = _finite_float(target_leverage, 0.0)
    eff_lev = 0.0 if clean_sign == 0 else round(min(cap_lev, max(0.0, raw_lev)), 4)

    budget = round(max(0.0, _finite_float(base_budget_usd, 0.0)), 2)
    c_size = _finite_pos(contract_size, PERP_DEFAULT_CONTRACT_SIZE)
    c_step = _finite_pos(contract_step, PERP_DEFAULT_MIN_QTY)
    cur_cnt = round(_finite_float(current_contracts, 0.0), 4)

    explicit_c_px = _finite_pos(contract_price_usd, 0.0) if contract_price_usd is not None else 0.0
    sh_price = _finite_pos(share_price_usd, 0.0)
    if explicit_c_px > 0.0 and c_size > 0.0 and sh_price <= 0.0:
        sh_price = round(explicit_c_px / c_size, 4)

    if (sh_price <= 0.0 and explicit_c_px <= 0.0) or c_size <= 0.0 or c_step <= 0.0:
        return {
            "ok": False,
            "action": "SKIP_INVALID_PRICE",
            "reason_fa": "قیمت معتبر بزرگ‌تر از صفر برای محاسبه قرارداد پرپ در دسترس نیست (گارد تقسیم بر صفر فعال شد).",
            "ticker": PERP_MARKET_TICKER,
            "target_sign": clean_sign,
            "target_leverage": eff_lev,
            "base_budget_usd": budget,
            "share_price_usd": 0.0,
            "contract_size": c_size,
            "contract_price_usd": 0.0,
            "contract_step": c_step,
            "current_contracts": cur_cnt,
            "target_contracts": cur_cnt,
            "target_shares_equiv": 0.0,
            "target_notional_usd": 0.0,
            "effective_target_leverage": 0.0,
            "delta_contracts": 0.0,
            "should_trade": False,
            "order_side": None,
            "order_count": 0.0,
            "order_count_str": "0.00",
            "estimated_maker_fee_usd": 0.0,
        }

    eff_contract_px = round(explicit_c_px, 6) if explicit_c_px > 0.0 else round(sh_price * c_size, 6)
    if sh_price <= 0.0 and eff_contract_px > 0.0:
        sh_price = round(eff_contract_px / c_size, 4)
    if eff_contract_px <= 0.0:
        return {
            "ok": False,
            "action": "SKIP_INVALID_PRICE",
            "reason_fa": "قیمت قرارداد پرپ نامعتبر است.",
            "ticker": PERP_MARKET_TICKER,
            "target_sign": clean_sign,
            "target_leverage": eff_lev,
            "base_budget_usd": budget,
            "share_price_usd": round(sh_price, 4),
            "contract_size": c_size,
            "contract_price_usd": 0.0,
            "contract_step": c_step,
            "current_contracts": cur_cnt,
            "target_contracts": cur_cnt,
            "target_shares_equiv": 0.0,
            "target_notional_usd": 0.0,
            "effective_target_leverage": 0.0,
            "delta_contracts": 0.0,
            "should_trade": False,
            "order_side": None,
            "order_count": 0.0,
            "order_count_str": "0.00",
            "estimated_maker_fee_usd": 0.0,
        }

    desired_abs_notional = budget * eff_lev
    raw_abs_contracts = desired_abs_notional / eff_contract_px if clean_sign != 0 and budget > 0.0 else 0.0
    quant_abs_contracts = quantize_down_to_step(raw_abs_contracts, c_step)
    target_contracts = round(float(clean_sign) * quant_abs_contracts, 4) if quant_abs_contracts >= c_step else 0.0

    target_notional_usd = round(target_contracts * eff_contract_px, 2)
    eff_target_lev = round(abs(target_notional_usd) / budget, 4) if budget > 0.0 else 0.0
    raw_delta = round(target_contracts - cur_cnt, 4)

    if abs(raw_delta) < (c_step - 1e-9):
        return {
            "ok": True,
            "action": "HOLD",
            "reason_fa": "پوزیشن فعلی با پوزیشن هدف منطبق است (|delta| کوچکتر از حداقل گام قرارداد؛ بدون ارسال سفارش و بدون کارمزد).",
            "ticker": PERP_MARKET_TICKER,
            "target_sign": clean_sign,
            "target_leverage": eff_lev,
            "base_budget_usd": budget,
            "share_price_usd": round(sh_price, 4),
            "contract_size": c_size,
            "contract_price_usd": round(eff_contract_px, 4),
            "contract_step": c_step,
            "current_contracts": cur_cnt,
            "target_contracts": target_contracts,
            "target_shares_equiv": round(target_contracts * c_size, 4),
            "target_notional_usd": target_notional_usd,
            "effective_target_leverage": eff_target_lev,
            "delta_contracts": 0.0,
            "should_trade": False,
            "order_side": None,
            "order_count": 0.0,
            "order_count_str": "0.00",
            "estimated_maker_fee_usd": 0.0,
        }

    order_side = "bid" if raw_delta > 0 else "ask"
    order_count = quantize_down_to_step(abs(raw_delta), c_step)
    if order_count < c_step:
        return {
            "ok": True,
            "action": "HOLD",
            "reason_fa": "تفاضل پس از گرد کردن کوچکتر از حداقل گام قرارداد است.",
            "ticker": PERP_MARKET_TICKER,
            "target_sign": clean_sign,
            "target_leverage": eff_lev,
            "base_budget_usd": budget,
            "share_price_usd": round(sh_price, 4),
            "contract_size": c_size,
            "contract_price_usd": round(eff_contract_px, 4),
            "contract_step": c_step,
            "current_contracts": cur_cnt,
            "target_contracts": target_contracts,
            "target_shares_equiv": round(target_contracts * c_size, 4),
            "target_notional_usd": target_notional_usd,
            "effective_target_leverage": eff_target_lev,
            "delta_contracts": 0.0,
            "should_trade": False,
            "order_side": None,
            "order_count": 0.0,
            "order_count_str": "0.00",
            "estimated_maker_fee_usd": 0.0,
        }

    signed_exec_delta = round(order_count if order_side == "bid" else -order_count, 4)
    order_notional = order_count * eff_contract_px
    est_fee = round(order_notional * PERP_MAKER_FEE_RATE, 4)
    order_count_str = f"{int(round(order_count))}.00" if c_step >= 1.0 else f"{order_count:.2f}"

    return {
        "ok": True,
        "action": "REBALANCE_BID" if order_side == "bid" else "REBALANCE_ASK",
        "reason_fa": (
            f"تطبیق پوزیشن {PERP_MARKET_TICKER}: ثبت سفارش {'خرید (bid)' if order_side == 'bid' else 'فروش (ask)'} "
            f"به اندازه {order_count_str} قرارداد (از {cur_cnt:+.2f} به {round(cur_cnt + signed_exec_delta, 2):+.2f})."
        ),
        "ticker": PERP_MARKET_TICKER,
        "target_sign": clean_sign,
        "target_leverage": eff_lev,
        "base_budget_usd": budget,
        "share_price_usd": round(sh_price, 4),
        "contract_size": c_size,
        "contract_price_usd": round(eff_contract_px, 4),
        "contract_step": c_step,
        "current_contracts": cur_cnt,
        "target_contracts": round(cur_cnt + signed_exec_delta, 4),
        "target_shares_equiv": round((cur_cnt + signed_exec_delta) * c_size, 4),
        "target_notional_usd": target_notional_usd,
        "effective_target_leverage": eff_target_lev,
        "delta_contracts": signed_exec_delta,
        "should_trade": True,
        "order_side": order_side,
        "order_count": order_count,
        "order_count_str": order_count_str,
        "estimated_maker_fee_usd": est_fee,
    }


class PaperPerpLedger:
    """
    Atomic persistent `DRY_RUN` Paper Perp Position Ledger in `/app/data/perp_paper_ledger.json`.
    Tracks signed `0.02`-share contracts, average entry contract & share price, current leverage,
    unrealized & realized PnL with `0.02%` (`0.0002`) Maker fee, without touching `amzn.parquet`
    or `priority_chains.json`.
    """

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.ledger_path = self.data_dir / "perp_paper_ledger.json"
        self._lock = threading.RLock()

    @staticmethod
    def _default_state() -> Dict[str, Any]:
        return {
            "ticker": PERP_MARKET_TICKER,
            "current_contracts": 0.0,
            "contract_size": PERP_DEFAULT_CONTRACT_SIZE,
            "avg_entry_contract_price": 0.0,
            "avg_entry_share_price": 0.0,
            "active_target_sign": 0,
            "active_target_leverage": 0.0,
            "active_base_budget_usd": 100.0,
            "gross_realized_pnl_usd": 0.0,
            "total_fees_usd": 0.0,
            "realized_pnl_usd": 0.0,
            "trades_count": 0,
            "last_rebalance_date": None,
            "last_pattern_code": None,
            "last_category": None,
            "updated_at": None,
            "history": [],
        }

    def load(self) -> Dict[str, Any]:
        with self._lock:
            base = self._default_state()
            if not self.ledger_path.exists():
                return base
            try:
                with open(self.ledger_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    base.update(loaded)
            except Exception:
                return self._default_state()
            base["ticker"] = PERP_MARKET_TICKER
            return base

    def _save_atomic(self, state: Dict[str, Any]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp_name: Optional[str] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(self.data_dir),
                prefix=".perp_paper_ledger.",
                suffix=".tmp",
                delete=False,
            ) as tf:
                tmp_name = tf.name
                json.dump(state, tf, ensure_ascii=False, indent=2)
                tf.flush()
                os.fsync(tf.fileno())
            os.replace(tmp_name, self.ledger_path)
        except Exception:
            if tmp_name and os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
            raise

    def reset(self, base_budget_usd: float = 100.0) -> Dict[str, Any]:
        with self._lock:
            st = self._default_state()
            st["active_base_budget_usd"] = round(max(1.0, _finite_pos(base_budget_usd, 100.0)), 2)
            st["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
            self._save_atomic(st)
            return st

    def snapshot_with_mark(
        self,
        *,
        share_price_usd: float,
        base_budget_usd: float,
        contract_size: float = PERP_DEFAULT_CONTRACT_SIZE,
        contract_price_usd: Optional[float] = None,
    ) -> Dict[str, Any]:
        st = self.load()
        c_size = _finite_pos(contract_size, _finite_pos(st.get("contract_size"), PERP_DEFAULT_CONTRACT_SIZE))
        sh_px = _finite_pos(share_price_usd, 0.0)
        explicit_c_px = _finite_pos(contract_price_usd, 0.0) if contract_price_usd is not None else 0.0
        mark_c_px = round(explicit_c_px, 6) if explicit_c_px > 0.0 else (round(sh_px * c_size, 6) if sh_px > 0.0 else 0.0)
        if sh_px <= 0.0 and mark_c_px > 0.0 and c_size > 0.0:
            sh_px = round(mark_c_px / c_size, 2)
        cur_cnt = round(_finite_float(st.get("current_contracts"), 0.0), 4)
        avg_c_px = _finite_pos(st.get("avg_entry_contract_price"), 0.0)
        avg_sh_px = round(avg_c_px / c_size, 2) if (avg_c_px > 0.0 and c_size > 0.0) else 0.0
        budget = round(max(1.0, _finite_pos(base_budget_usd, _finite_pos(st.get("active_base_budget_usd"), 100.0))), 2)

        if abs(cur_cnt) > 1e-9 and mark_c_px > 0.0 and avg_c_px > 0.0:
            unrealized = round(cur_cnt * (mark_c_px - avg_c_px), 4)
        else:
            unrealized = 0.0

        gross_realized = round(_finite_float(st.get("gross_realized_pnl_usd"), 0.0), 4)
        fees = round(_finite_float(st.get("total_fees_usd"), 0.0), 4)
        net_realized = round(gross_realized - fees, 4)
        notional = round(abs(cur_cnt) * mark_c_px, 2) if mark_c_px > 0.0 else 0.0
        cur_lev = round(notional / budget, 3) if budget > 0.0 else 0.0
        pos_sign = 1 if cur_cnt > 1e-9 else (-1 if cur_cnt < -1e-9 else 0)

        return {
            "mode": "DRY_RUN",
            "ticker": PERP_MARKET_TICKER,
            "position_sign": pos_sign,
            "position_label": sign_to_position_label(pos_sign),
            "position_label_fa": sign_to_persian_label(pos_sign),
            "current_contracts": cur_cnt,
            "current_shares_equiv": round(cur_cnt * c_size, 4),
            "contract_size": c_size,
            "avg_entry_contract_price": round(avg_c_px, 4),
            "avg_entry_share_price": avg_sh_px,
            "mark_contract_price": round(mark_c_px, 4),
            "mark_share_price": round(sh_px, 2),
            "position_notional_usd": notional,
            "base_budget_usd": budget,
            "current_leverage": cur_lev,
            "max_safe_leverage": PERP_MAX_SAFE_LEVERAGE,
            "unrealized_pnl_usd": round(unrealized, 2),
            "gross_realized_pnl_usd": round(gross_realized, 2),
            "total_fees_usd": round(fees, 4),
            "realized_pnl_usd": round(net_realized, 2),
            "net_total_pnl_usd": round(net_realized + unrealized, 2),
            "maker_fee_rate_pct": round(PERP_MAKER_FEE_RATE * 100.0, 3),
            "active_target_sign": int(st.get("active_target_sign") or 0),
            "active_target_leverage": round(_finite_float(st.get("active_target_leverage"), 0.0), 2),
            "trades_count": int(st.get("trades_count") or 0),
            "last_rebalance_date": st.get("last_rebalance_date"),
            "last_pattern_code": st.get("last_pattern_code"),
            "last_category": st.get("last_category"),
            "updated_at": st.get("updated_at"),
            "history": list(st.get("history") or [])[:30],
        }

    def apply_paper_rebalance(
        self,
        *,
        target_date: str,
        pattern_code: str,
        category: str,
        target_sign: int,
        target_leverage: float,
        base_budget_usd: float,
        share_price_usd: float,
        contract_size: float = PERP_DEFAULT_CONTRACT_SIZE,
        contract_price_usd: Optional[float] = None,
        contract_step: float = PERP_DEFAULT_MIN_QTY,
        preserve_aligned_hold: bool = True,
    ) -> Dict[str, Any]:
        """
        Execute a `DRY_RUN` Simple Delta Rebalance step against the persistent paper ledger
        with `0.02%` Maker fee and zero stop-loss.
        """
        with self._lock:
            st = self.load()
            cur_cnt = round(_finite_float(st.get("current_contracts"), 0.0), 4)
            c_size = _finite_pos(contract_size, PERP_DEFAULT_CONTRACT_SIZE)
            c_step = _finite_pos(contract_step, PERP_DEFAULT_MIN_QTY)
            sh_px = _finite_pos(share_price_usd, 0.0)
            explicit_c_px = _finite_pos(contract_price_usd, 0.0) if contract_price_usd is not None else 0.0
            if sh_px <= 0.0 and explicit_c_px > 0.0 and c_size > 0.0:
                sh_px = round(explicit_c_px / c_size, 4)
            budget = round(max(1.0, _finite_pos(base_budget_usd, 100.0)), 2)
            clean_sign = 1 if int(target_sign) > 0 else (-1 if int(target_sign) < 0 else 0)
            eff_lev = 0.0 if clean_sign == 0 else round(min(PERP_MAX_SAFE_LEVERAGE, max(0.0, float(target_leverage))), 4)
            now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

            # Consecutive aligned day guard: if already open in the exact same target direction,
            # target leverage, and base budget, hold position untouched with $0 fee!
            if (
                preserve_aligned_hold
                and abs(cur_cnt) >= c_step
                and clean_sign != 0
                and (1 if cur_cnt > 0 else -1) == clean_sign
                and int(st.get("active_target_sign") or 0) == clean_sign
                and abs(_finite_float(st.get("active_target_leverage"), 0.0) - eff_lev) < 1e-6
                and abs(_finite_float(st.get("active_base_budget_usd"), 0.0) - budget) < 1e-2
            ):
                st["last_rebalance_date"] = target_date
                st["last_pattern_code"] = pattern_code
                st["last_category"] = category
                st["updated_at"] = now_iso
                self._save_atomic(st)
                snap = self.snapshot_with_mark(
                    share_price_usd=sh_px,
                    base_budget_usd=budget,
                    contract_size=c_size,
                    contract_price_usd=explicit_c_px if explicit_c_px > 0.0 else None,
                )
                return {
                    "ok": True,
                    "executed": False,
                    "action": "HOLD_ALIGNED",
                    "message_fa": (
                        f"روز هم‌جهت متوالی ({sign_to_position_label(clean_sign)} {eff_lev:.1f}x): "
                        f"پوزیشن باز فعلی ({cur_cnt:+.2f} قرارداد) بدون ارسال سفارش و بدون کارمزد حفظ شد."
                    ),
                    "delta_plan": {
                        "ok": True,
                        "action": "HOLD",
                        "current_contracts": cur_cnt,
                        "target_contracts": cur_cnt,
                        "delta_contracts": 0.0,
                        "should_trade": False,
                        "order_side": None,
                        "order_count": 0.0,
                        "order_count_str": "0.00",
                        "estimated_maker_fee_usd": 0.0,
                    },
                    "ledger": snap,
                }

            plan = compute_perp_delta_rebalance(
                target_sign=clean_sign,
                base_budget_usd=budget,
                target_leverage=eff_lev,
                share_price_usd=sh_px,
                current_contracts=cur_cnt,
                contract_size=c_size,
                contract_price_usd=explicit_c_px if explicit_c_px > 0.0 else None,
                contract_step=c_step,
            )

            if not plan["ok"] or not plan["should_trade"]:
                st["active_target_sign"] = clean_sign
                st["active_target_leverage"] = eff_lev
                st["active_base_budget_usd"] = budget
                st["last_rebalance_date"] = target_date
                st["last_pattern_code"] = pattern_code
                st["last_category"] = category
                st["updated_at"] = now_iso
                self._save_atomic(st)
                snap = self.snapshot_with_mark(
                    share_price_usd=sh_px,
                    base_budget_usd=budget,
                    contract_size=c_size,
                    contract_price_usd=explicit_c_px if explicit_c_px > 0.0 else None,
                )
                return {
                    "ok": plan["ok"],
                    "executed": False,
                    "action": plan["action"],
                    "message_fa": plan["reason_fa"],
                    "delta_plan": plan,
                    "ledger": snap,
                }

            delta = float(plan["delta_contracts"])
            raw_fill_c_px = explicit_c_px if explicit_c_px > 0.0 else (sh_px * c_size)
            fill_c_px = quantize_price_to_tick(raw_fill_c_px)
            avg_c_px = _finite_pos(st.get("avg_entry_contract_price"), 0.0)
            gross_realized = _finite_float(st.get("gross_realized_pnl_usd"), 0.0)
            total_fees = _finite_float(st.get("total_fees_usd"), 0.0)

            trade_notional = abs(delta) * fill_c_px
            fee_usd = round(trade_notional * PERP_MAKER_FEE_RATE, 6)
            total_fees += fee_usd
            realized_delta_gross = 0.0

            new_cnt = round(cur_cnt + delta, 4)
            if abs(cur_cnt) < 1e-9 or (cur_cnt * delta > 0):
                # Opening from flat OR adding in the same direction
                tot_abs = abs(cur_cnt) + abs(delta)
                new_avg = (
                    ((abs(cur_cnt) * avg_c_px) + (abs(delta) * fill_c_px)) / tot_abs
                    if tot_abs > 0.0
                    else 0.0
                )
            elif abs(delta) <= abs(cur_cnt) + 1e-9:
                # Partial or full close without flipping sign
                closed_qty = min(abs(cur_cnt), abs(delta))
                pos_s = 1.0 if cur_cnt > 0 else -1.0
                realized_delta_gross = pos_s * closed_qty * (fill_c_px - avg_c_px)
                gross_realized += realized_delta_gross
                if abs(new_cnt) < c_step:
                    new_cnt = 0.0
                    new_avg = 0.0
                else:
                    new_avg = avg_c_px
            else:
                # Direct flip (e.g. SHORT 1.5x -> LONG 2.5x in DDUUU TWO_WAY_FLIP)
                closed_qty = abs(cur_cnt)
                pos_s = 1.0 if cur_cnt > 0 else -1.0
                realized_delta_gross = pos_s * closed_qty * (fill_c_px - avg_c_px)
                gross_realized += realized_delta_gross
                new_avg = fill_c_px if abs(new_cnt) >= c_step else 0.0
                if abs(new_cnt) < c_step:
                    new_cnt = 0.0

            cid = f"{CLIENT_ORDER_ID_PREFIX}-perp-dry-{uuid.uuid4().hex[:12]}"
            trade_record = {
                "order_id": f"dry-{uuid.uuid4().hex[:10]}",
                "client_order_id": cid,
                "timestamp": now_iso,
                "target_date": target_date,
                "pattern_code": pattern_code,
                "category": category,
                "ticker": PERP_MARKET_TICKER,
                "side": plan["order_side"],
                "count": plan["order_count_str"],
                "delta_contracts": delta,
                "prev_contracts": cur_cnt,
                "new_contracts": new_cnt,
                "fill_contract_price": round(fill_c_px, 4),
                "fill_share_price": round(fill_c_px / c_size, 2) if c_size > 0.0 else round(sh_px, 2),
                "target_leverage": eff_lev,
                "fee_usd": round(fee_usd, 4),
                "realized_gross_delta_usd": round(realized_delta_gross, 4),
                "mode": "DRY_RUN",
                "post_only": True,
            }

            history = list(st.get("history") or [])
            history.insert(0, trade_record)

            st["current_contracts"] = new_cnt
            st["contract_size"] = c_size
            st["avg_entry_contract_price"] = round(new_avg, 6)
            st["avg_entry_share_price"] = round(new_avg / c_size, 2) if (new_avg > 0.0 and c_size > 0.0) else 0.0
            st["active_target_sign"] = clean_sign if abs(new_cnt) >= c_step else 0
            st["active_target_leverage"] = eff_lev if abs(new_cnt) >= c_step else 0.0
            st["active_base_budget_usd"] = budget
            st["gross_realized_pnl_usd"] = round(gross_realized, 6)
            st["total_fees_usd"] = round(total_fees, 6)
            st["realized_pnl_usd"] = round(gross_realized - total_fees, 4)
            st["trades_count"] = int(st.get("trades_count") or 0) + 1
            st["last_rebalance_date"] = target_date
            st["last_pattern_code"] = pattern_code
            st["last_category"] = category
            st["updated_at"] = now_iso
            st["history"] = history[:100]
            self._save_atomic(st)

            snap = self.snapshot_with_mark(
                share_price_usd=sh_px,
                base_budget_usd=budget,
                contract_size=c_size,
                contract_price_usd=explicit_c_px if explicit_c_px > 0.0 else None,
            )
            return {
                "ok": True,
                "executed": True,
                "action": plan["action"],
                "message_fa": plan["reason_fa"],
                "trade": trade_record,
                "delta_plan": plan,
                "ledger": snap,
            }
