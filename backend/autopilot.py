"""
100% Autonomous Background AutoPilot Scheduler & Position Report Journal for AMZN-FILTER-PRIORITY (KXAMZNPERP).

Zero External Coupling · Strict Walk-Forward (`Date < Target` / `Week_End_Date < Target`) ·
Atomic Persistent Storage on `/app/data` (`autopilot_config.json`, `paper_perp_ledger.json` & `daily_position_reports.json`).
"""
from __future__ import annotations

import asyncio
import datetime
import io
import json
import math
import os
import re
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .asset_config import (
    ACTIVE_EXECUTION_TICKER,
    ALLOWED_SERIES_PREFIXES,
    CLIENT_ORDER_ID_PREFIX,
    DAILY_SERIES_TICKER,
    DEFAULT_ATR_14D_USD,
    MAX_ATR_14D_USD,
    MIN_ATR_14D_USD,
    PERP_DEFAULT_CONTRACT_SIZE,
    PERP_DEFAULT_MIN_QTY,
    PERP_MAKER_FEE_RATE,
    PERP_MARKET_TICKER,
    PERP_MAX_SAFE_LEVERAGE,
    PRICE_DECIMALS,
    WEEKLY_SERIES_TICKER,
    assert_silver_ticker_isolation,
    has_amzn_afp_client_order_id,
    is_amzn_perp_ticker,
    is_forbidden_foreign_client_order_id,
    is_silver_series_ticker,
)
from .engine import DuckDBEngine
from .kalshi_client import (
    DEFAULT_MAX_ASK_CENTS,
    DEFAULT_MAX_SPREAD_CENTS,
    DEFAULT_MIN_ASK_CENTS,
    DEFAULT_MIN_EV_PER_DOLLAR,
    DEFAULT_MIN_NET_EDGE_CENTS,
    DUAL_P1_FALLBACK_MAX_ASK_CENTS,
    DUAL_P1_FALLBACK_MIN_ASK_CENTS,
    DUAL_P2_CANCEL_AFTER_ET,
    DUAL_PULLBACK_BADGE_FA,
    DUAL_PULLBACK_STRATEGY_ID,
    STRATEGY4_BADGE_FA,
    STRATEGY4_ID,
    KalshiTradingManager,
    compute_fee_adjusted_edge_and_kelly,
    compute_kalshi_maker_fee_dollars,
    compute_kalshi_taker_fee_dollars,
    compute_live_p0_board_metrics,
    compute_strategy4_exit_plan,
    evaluate_strike_on_twins,
    extract_ny_settlement_date_and_time,
)
from .perp_playbook import (
    BLOCK_MODE_TWO_WAY_FLIP,
    PLAYBOOK_STRATEGY_ID,
    VALID_BLOCK_MODES,
    VALID_ZIGZAG_MODES,
    ZIGZAG_MODE_WEEKLY_TREND_OPEN,
    PaperPerpLedger,
    classify_weekly_pattern,
    compute_perp_delta_rebalance,
    normalize_block_mode,
    normalize_zigzag_mode,
    sign_to_position_label,
)
from .price_updater import is_us_cme_holiday_candidate
from .smart_narrowing import SmartNarrowingEngine
from .storage import StorageManager

NY_TZ = ZoneInfo("America/New_York")
LOCKED_TONIGHT_TARGET_DATE = "2026-12-22"
PERP_AUTOPILOT_BADGE_FA = (
    "⚡ پلی‌بوک ۳۲ پترن ثابت هفتگی KXAMZNPERP (بدون استاپ‌لاس · سقف ۲.۵x · ۰.۰۲ سهم)"
)

CONSENSUS_LEVEL_RANK: Dict[str, int] = {
    "ANY": 0,
    "CONTRARIAN": 0,
    "CAUTIOUS": 1,
    "STRONG": 2,
    "FULL": 3,
}

STATUS_LABELS_FA: Dict[str, str] = {
    "OPEN": "پوزیشن باز (در جریان)",
    "FREEROLL_RUNNER": "اصل سرمایه بازگشته · Runner آزاد تا تسویه ۱۷:۰۰",
    "TP_HIT": "نقدشده با حد سود (Auto-TP ✓)",
    "SETTLED_WIN": "تسویه‌شده ۱۷:۰۰ · برنده ✓",
    "SETTLED_LOSS": "تسویه‌شده ۱۷:۰۰ · بازنده ✕",
    "WAITING_FOR_WINDOW": "در انتظار شروع پنجره ورود روز هدف (ET)",
    "WAITING_FOR_EDGE": "در حال رصد مظنه ATM و پولبک...",
    "WAITING_PULLBACK_ANTI_CHASE": "مسدود ضدتعقیب (Anti-Chase) · منتظر پولبک ≤ ۶۳¢",
    "MARKET_DATA_UNAVAILABLE": "دیتای مظنه زنده کالشی موقتاً در دسترس نیست",
    "SKIPPED_LOW_CONSENSUS": "ردشده (توافق کمتر از حد نصاب)",
    "SKIPPED_NO_EDGE": "ردشده (عدم استرایک معتبر ATM تا پایان پنجره)",
    "SKIPPED_ANTI_CHASE": "ردشده (قفل ضدتعقیب Anti-Chase · عدم پولبک تا ۱۵:۴۵)",
    "T2_SKIPPED_ANTI_CHASE": "قسط دوم ردشده (قفل ضدتعقیب Anti-Chase تا ۱۵:۴۵)",
}

TERMINAL_LOCKED_STATUSES = {
    "OPEN",
    "FREEROLL_RUNNER",
    "TP_HIT",
    "SETTLED_WIN",
    "SETTLED_LOSS",
    "SKIPPED_LOW_CONSENSUS",
    "SKIPPED_NO_EDGE",
    "SKIPPED_ANTI_CHASE",
    "T2_SKIPPED_ANTI_CHASE",
}

CLOSED_POSITION_STATUSES = {"TP_HIT", "SETTLED_WIN", "SETTLED_LOSS"}
EXECUTED_POSITION_STATUSES = {"OPEN", "FREEROLL_RUNNER", "TP_HIT", "SETTLED_WIN", "SETTLED_LOSS"}
SKIPPED_POSITION_STATUSES = {
    "SKIPPED_LOW_CONSENSUS",
    "SKIPPED_NO_EDGE",
    "SKIPPED_ANTI_CHASE",
    "T2_SKIPPED_ANTI_CHASE",
}
WAITING_POSITION_STATUSES = {"WAITING_FOR_EDGE", "WAITING_PULLBACK_ANTI_CHASE"}

MIN_TWO_TRANCHE_BUDGET_USD = 18.0

# Phase 2.5 Native Kalshi P0-Implied-Cent Timing Gate Thresholds
P0_GIFT_BOOST_MIN_CENTS = 18.0
P0_GIFT_BOOST_MAX_CENTS = 38.0
P0_LONDON_PULLBACK_MAX_CENTS = 53.0
P0_COMEX_DIRECT_MAX_CENTS = 60.0
P0_ANTI_CHASE_LOCK_CENTS = 68.0
P0_ANTI_CHASE_UNLOCK_CENTS = 63.0

DEFAULT_AUTOPILOT_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "execution_mode": "DRY_RUN",
    "daily_enabled": True,
    "weekly_enabled": True,
    "daily_chain_id": "ens_ref3_aligned",
    "weekly_chain_id": "weekly_ens_ref3_aligned",
    "entry_window_start_et": "20:00",
    "entry_window_cutoff_et": "15:45",
    "poll_interval_sec": 60,
    "min_consensus_level": "CAUTIOUS",
    "min_net_edge_cents": DEFAULT_MIN_NET_EDGE_CENTS,
    "min_ev_per_dollar": DEFAULT_MIN_EV_PER_DOLLAR,
    "min_ask_cents": DEFAULT_MIN_ASK_CENTS,
    "max_ask_cents": DEFAULT_MAX_ASK_CENTS,
    "max_spread_cents": DEFAULT_MAX_SPREAD_CENTS,
    "max_budget_usd": 50.0,
    "weekly_max_budget_usd": 100.0,
    "consensus_sizing_enabled": True,
    "maker_first_enabled": True,
    "auto_tp_enabled": False,
    "runner_tp_cents": None,
    "auto_sync_sheets": False,
    "anchor_two_tranche_enabled": True,
    "tranche1_weight": 0.60,
    "anti_chase_max_atr": 0.60,
    "gift_boost_atr": 0.25,
    "phase2_anchor_migrated": True,
    "dual_pullback_v1_migrated": True,
    "perp_enabled": True,
    "perp_block_mode": BLOCK_MODE_TWO_WAY_FLIP,
    "perp_zigzag_mode": ZIGZAG_MODE_WEEKLY_TREND_OPEN,
    "perp_base_budget_usd": 100.0,
}

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _format_leg2_pullback_status_label(lg: Dict[str, Any]) -> str:
    """Format live Leg 2 resting pullback order status (`RESTING @ 45¢ تا 11:30 ET` / `FILLED در پولبک` / `CANCELED 11:30`)."""
    ord_st = str(lg.get("order_status") or "").strip().upper()
    leg_st = str(lg.get("leg_status") or "").strip().upper()
    price_c = int(round(float(lg.get("entry_price_cents") or 45)))
    cancel_et = str(lg.get("cancel_after_et") or DUAL_P2_CANCEL_AFTER_ET).strip() or DUAL_P2_CANCEL_AFTER_ET
    req_cnt = int(lg.get("requested_contracts") or lg.get("raw_contracts") or lg.get("contracts") or 0)
    fill_cnt = int(lg.get("filled_contracts") if lg.get("filled_contracts") is not None else (0 if leg_st == "RESTING" else req_cnt))

    if ord_st == "CANCELED" or leg_st == "CANCELED":
        return f"CANCELED {cancel_et}"
    if ord_st == "PARTIAL" or leg_st == "PARTIAL":
        return f"PARTIAL ({fill_cnt}/{req_cnt}) · RESTING @ {price_c}¢ تا {cancel_et} ET"
    if ord_st == "RESTING" or leg_st == "RESTING":
        return f"RESTING @ {price_c}¢ تا {cancel_et} ET"
    if fill_cnt > 0:
        return f"FILLED در پولبک ({fill_cnt}× @ {price_c}¢)"
    return "FILLED در پولبک"


def _clean_num(val: Any, default: float = 0.0, digits: int = PRICE_DECIMALS) -> float:
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return default
        return round(f, digits)
    except (TypeError, ValueError):
        return default


def _clean_opt_num(val: Any, digits: int = PRICE_DECIMALS) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return round(f, digits)
    except (TypeError, ValueError):
        return None


def _parse_hhmm_minutes(val: str, field_label: str) -> Tuple[str, int]:
    s = str(val or "").strip()
    m = _HHMM_RE.match(s)
    if not m:
        raise ValueError(f"فرمت ساعت '{field_label}' باید به شکل HH:MM (۰۰:۰۰ تا ۲۳:۵۹) باشد.")
    hh, mm = int(m.group(1)), int(m.group(2))
    return f"{hh:02d}:{mm:02d}", hh * 60 + mm


def _is_ny_clock_in_window(
    ny_dt: datetime.datetime,
    start_mins: int,
    cutoff_mins: int,
) -> bool:
    """
    Return True when `ny_dt` falls inside the configured ET entry window:
    - Same-day (`start_mins < cutoff_mins`): Mon–Fri and `start_mins <= now_mins <= cutoff_mins`.
    - Overnight `T-1 -> T` (`start_mins > cutoff_mins`, `start >= 18:00`):
      evening `T-1` leg (`now_mins >= start_mins` on Sun–Thu) or daytime `T` leg (`now_mins <= cutoff_mins` on Mon–Fri).
    """
    now_mins = ny_dt.hour * 60 + ny_dt.minute
    wd = ny_dt.weekday()
    if start_mins < cutoff_mins:
        return (wd < 5) and (start_mins <= now_mins <= cutoff_mins)
    if start_mins > cutoff_mins:
        is_t_minus_1_evening = (wd in (6, 0, 1, 2, 3)) and (now_mins >= start_mins)
        is_t_daytime = (0 <= wd <= 4) and (now_mins <= cutoff_mins)
        return is_t_minus_1_evening or is_t_daytime
    return False


def _format_et_str(dt_utc: datetime.datetime) -> str:
    ny = dt_utc.astimezone(NY_TZ)
    tz_abbr = ny.tzname() or "ET"
    return f"{ny.strftime('%Y-%m-%d %H:%M:%S')} {tz_abbr}"


def _atomic_write_json(target_path: Path, data: Any) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(target_path.parent),
            prefix=f".{target_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_name = tf.name
            json.dump(data, tf, ensure_ascii=False, indent=2)
            tf.flush()
            os.fsync(tf.fileno())
        os.replace(tmp_name, target_path)
    except Exception:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


class AutoPilotScheduler:
    """
    Zero-Click Background AutoPilot Scheduler & Unified Daily/Weekly Position Journal.
    """

    def __init__(
        self,
        storage: StorageManager,
        engine: DuckDBEngine,
        smart_engine: SmartNarrowingEngine,
        kalshi_manager: KalshiTradingManager,
        sync_profile_fn: Optional[Callable[[str], Dict[str, Any]]] = None,
        price_updater: Optional[Any] = None,
    ) -> None:
        self.storage = storage
        self.engine = engine
        self.smart_engine = smart_engine
        self.kalshi_manager = kalshi_manager
        self.sync_profile_fn = sync_profile_fn
        self.price_updater = price_updater

        self.data_dir = storage.data_dir
        self.config_file = self.data_dir / "autopilot_config.json"
        self.reports_file = self.data_dir / "daily_position_reports.json"
        self.anchors_file = self.data_dir / "daily_anchors.json"
        self.live_perp_state_file = self.data_dir / "live_perp_target_state.json"
        self.perp_ledger = PaperPerpLedger(self.data_dir)

        self._file_lock = threading.RLock()
        self._cycle_thread_lock = threading.RLock()
        self._cycle_async_lock = asyncio.Lock()

        self._bg_task: Optional[asyncio.Task] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._scheduler_running: bool = False

        # Runtime telemetry
        self._last_check_utc: Optional[str] = None
        self._last_check_et: Optional[str] = None
        self._last_cycle_summary: Optional[Dict[str, Any]] = None
        self._last_auto_sync_et_date: Optional[str] = None
        self._last_phase2_telemetry: Optional[Dict[str, Any]] = None
        self._last_perp_telemetry: Optional[Dict[str, Any]] = None
        self._recent_events: List[Dict[str, Any]] = []

        # Ensure safe default files exist atomically & perform one-time non-destructive migrations
        self._ensure_initialized()

    def _load_live_perp_target_state(self) -> Dict[str, Any]:
        with self._file_lock:
            if self.live_perp_state_file.exists():
                try:
                    with open(self.live_perp_state_file, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        return loaded
                except Exception:
                    pass
            return {}

    def _save_live_perp_target_state(self, state: Dict[str, Any]) -> None:
        with self._file_lock:
            _atomic_write_json(self.live_perp_state_file, state)

    def _ensure_initialized(self) -> None:
        with self._file_lock:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            if not self.config_file.exists():
                _atomic_write_json(self.config_file, dict(DEFAULT_AUTOPILOT_CONFIG))
            else:
                try:
                    with open(self.config_file, "r", encoding="utf-8") as f:
                        existing_cfg = json.load(f)
                    if isinstance(existing_cfg, dict):
                        migrated = dict(existing_cfg)
                        cfg_dirty = False
                        if not migrated.get("phase2_anchor_migrated"):
                            old_start = str(migrated.get("entry_window_start_et") or "").strip()
                            if old_start == "08:35":
                                migrated["entry_window_start_et"] = "20:00"
                            migrated["anchor_two_tranche_enabled"] = True
                            migrated.setdefault("tranche1_weight", 0.60)
                            migrated.setdefault("anti_chase_max_atr", 0.60)
                            migrated.setdefault("gift_boost_atr", 0.25)
                            migrated["phase2_anchor_migrated"] = True
                            cfg_dirty = True
                        if not migrated.get("dual_pullback_v1_migrated"):
                            migrated["auto_tp_enabled"] = False
                            migrated["dual_pullback_v1_migrated"] = True
                            cfg_dirty = True
                        if cfg_dirty:
                            _atomic_write_json(self.config_file, migrated)
                except Exception:
                    pass
            if not self.reports_file.exists():
                _atomic_write_json(self.reports_file, [])
            if not self.anchors_file.exists():
                _atomic_write_json(self.anchors_file, {})

    def _push_event(
        self,
        level: str,
        message: str,
        now_utc: Optional[datetime.datetime] = None,
        timeframe: Optional[str] = None,
        target_date: Optional[str] = None,
        event_ticker: Optional[str] = None,
    ) -> None:
        dt = now_utc or datetime.datetime.now(datetime.timezone.utc)
        entry = {
            "timestamp_utc": dt.isoformat(),
            "timestamp_et": _format_et_str(dt),
            "level": level,
            "timeframe": timeframe,
            "target_date": target_date,
            "event_ticker": event_ticker,
            "message": message,
        }
        with self._file_lock:
            self._recent_events.insert(0, entry)
            if len(self._recent_events) > 60:
                self._recent_events = self._recent_events[:60]

    # ---- Atomic Config Load / Validate / Save ----
    def get_config(self) -> Dict[str, Any]:
        with self._file_lock:
            raw: Dict[str, Any] = {}
            if self.config_file.exists():
                try:
                    with open(self.config_file, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        raw = loaded
                except Exception:
                    raw = {}
            merged = {**DEFAULT_AUTOPILOT_CONFIG, **raw}
            return self._normalize_config_dict(merged, enforce_live_key_check=False)

    def _normalize_config_dict(
        self,
        candidate: Dict[str, Any],
        enforce_live_key_check: bool = True,
    ) -> Dict[str, Any]:
        mode_raw = str(candidate.get("execution_mode") or "DRY_RUN").strip().upper().replace("-", "_")
        if mode_raw not in ("DRY_RUN", "LIVE"):
            raise ValueError("حالت اجرای اتوپایلوت باید 'DRY_RUN' یا 'LIVE' باشد.")

        if enforce_live_key_check and mode_raw == "LIVE":
            k_status = self.kalshi_manager.get_public_status()
            if not k_status.get("connected"):
                raise ValueError(
                    "برای فعال‌سازی حالت واقعی (LIVE) در اتوپایلوت، ابتدا باید کلید معتبر Kalshi API را در تنظیمات حساب متصل کنید."
                )

        start_hm, start_mins = _parse_hhmm_minutes(
            str(candidate.get("entry_window_start_et") or "20:00"),
            "شروع پنجره ورود (ET)",
        )
        cutoff_hm, cutoff_mins = _parse_hhmm_minutes(
            str(candidate.get("entry_window_cutoff_et") or "15:45"),
            "پایان پنجره ورود (ET)",
        )
        if start_mins == cutoff_mins:
            raise ValueError(
                f"ساعت شروع پنجره ورود ({start_hm} ET) و پایان پنجره ({cutoff_hm} ET) نمی‌توانند یکسان باشند."
            )
        if start_mins > cutoff_mins and start_mins < 18 * 60:
            raise ValueError(
                f"برای پنجره شبِ قبل (T-1 → T) ساعت شروع ({start_hm} ET) باید از ۱۸:۰۰ ET به بعد باشد؛ "
                f"برای پنجره همان روز ساعت شروع باید قبل از پایان ({cutoff_hm} ET) باشد."
            )

        min_cons = str(candidate.get("min_consensus_level") or "CAUTIOUS").strip().upper()
        if min_cons not in CONSENSUS_LEVEL_RANK or min_cons == "CONTRARIAN":
            raise ValueError(
                "سطح حداقل توافق معتبر نیست (گزینه‌های مجاز: ANY، CAUTIOUS، STRONG، FULL)."
            )

        try:
            poll_sec = int(candidate.get("poll_interval_sec") or 60)
        except (TypeError, ValueError):
            raise ValueError("بازه بررسی اتوپایلوت (ثانیه) باید عدد صحیح معتبر باشد.")
        if poll_sec < 5 or poll_sec > 3600:
            raise ValueError("بازه بررسی اتوپایلوت باید بین ۵ تا ۳۶۰۰ ثانیه باشد.")

        try:
            min_edge = float(
                candidate.get("min_net_edge_cents")
                if candidate.get("min_net_edge_cents") is not None
                else DEFAULT_MIN_NET_EDGE_CENTS
            )
        except (TypeError, ValueError):
            raise ValueError("حداقل برتری خالص (Min Net Edge ¢) باید عدد معتبر باشد.")
        if math.isnan(min_edge) or math.isinf(min_edge) or min_edge < 0.0 or min_edge > 95.0:
            raise ValueError("حداقل برتری خالص (Min Net Edge ¢) باید بین ۰ تا ۹۵ سنت باشد.")

        try:
            min_ev = float(
                candidate.get("min_ev_per_dollar")
                if candidate.get("min_ev_per_dollar") is not None
                else DEFAULT_MIN_EV_PER_DOLLAR
            )
        except (TypeError, ValueError):
            raise ValueError("حداقل بازده مورد انتظار به ازای دلار (Min EV/$) باید عدد معتبر باشد.")
        if math.isnan(min_ev) or math.isinf(min_ev) or min_ev < 0.0 or min_ev > 10.0:
            raise ValueError("حداقل بازده مورد انتظار به ازای دلار (Min EV/$) باید بین ۰.۰۰ تا ۱۰.۰۰ باشد.")

        try:
            min_ask_c = int(
                candidate.get("min_ask_cents")
                if candidate.get("min_ask_cents") is not None
                else DEFAULT_MIN_ASK_CENTS
            )
            max_ask_c = int(
                candidate.get("max_ask_cents")
                if candidate.get("max_ask_cents") is not None
                else DEFAULT_MAX_ASK_CENTS
            )
            max_spread_c = int(
                candidate.get("max_spread_cents")
                if candidate.get("max_spread_cents") is not None
                else DEFAULT_MAX_SPREAD_CENTS
            )
        except (TypeError, ValueError):
            raise ValueError("محدوده قیمت خرید و اسپرد باید عدد صحیح سنتی باشند.")
        if not (1 <= min_ask_c <= max_ask_c <= 98):
            raise ValueError("بازه قیمت ورود (Ask Clamp) باید بین ۱ تا ۹۸ سنت و min_ask <= max_ask باشد.")
        if not (1 <= max_spread_c <= 50):
            raise ValueError("حداکثر اسپرد مجاز باید بین ۱ تا ۵۰ سنت باشد.")

        raw_runner_tp = candidate.get("runner_tp_cents")
        runner_tp_val: Optional[int] = None
        if raw_runner_tp is not None and str(raw_runner_tp).strip() != "":
            try:
                rtp = int(raw_runner_tp)
            except (TypeError, ValueError):
                raise ValueError("حد سود اختیاری پله سوم (Runner TP) باید عدد صحیح بین ۹۰ تا ۹۸ سنت باشد.")
            if rtp > 0:
                if not (90 <= rtp <= 98):
                    raise ValueError("حد سود اختیاری پله سوم (Runner TP) باید بین ۹۰ تا ۹۸ سنت باشد.")
                runner_tp_val = rtp

        try:
            max_budget = float(
                candidate.get("max_budget_usd")
                if candidate.get("max_budget_usd") is not None
                else (
                    candidate.get("daily_max_budget_usd")
                    if candidate.get("daily_max_budget_usd") is not None
                    else 50.0
                )
            )
        except (TypeError, ValueError):
            raise ValueError("سقف بودجه دلاری روزانه سبد باید عدد معتبر باشد.")
        if math.isnan(max_budget) or math.isinf(max_budget) or max_budget < 1.0 or max_budget > 100000.0:
            raise ValueError("سقف بودجه دلاری روزانه سبد باید حداقل ۱ دلار باشد.")

        try:
            weekly_max_budget = float(
                candidate.get("weekly_max_budget_usd")
                if candidate.get("weekly_max_budget_usd") is not None
                else 100.0
            )
        except (TypeError, ValueError):
            raise ValueError("سقف بودجه دلاری هفتگی (KXAMZNPERP) باید عدد معتبر باشد.")
        if (
            math.isnan(weekly_max_budget)
            or math.isinf(weekly_max_budget)
            or weekly_max_budget < 1.0
            or weekly_max_budget > 100000.0
        ):
            raise ValueError("سقف بودجه دلاری هفتگی (KXAMZNPERP) باید حداقل ۱ دلار باشد.")

        try:
            t1_weight = float(
                candidate.get("tranche1_weight")
                if candidate.get("tranche1_weight") is not None
                else 0.60
            )
        except (TypeError, ValueError):
            raise ValueError("وزن قسط اول (tranche1_weight) باید عدد بین ۰.۱۰ تا ۰.۹۰ باشد.")
        if math.isnan(t1_weight) or math.isinf(t1_weight) or not (0.10 <= t1_weight <= 0.90):
            raise ValueError("وزن قسط اول (tranche1_weight) باید بین ۰.۱۰ تا ۰.۹۰ باشد.")

        try:
            anti_chase_atr = float(
                candidate.get("anti_chase_max_atr")
                if candidate.get("anti_chase_max_atr") is not None
                else 0.60
            )
        except (TypeError, ValueError):
            raise ValueError("آستانه ضدتعقیب (anti_chase_max_atr) باید عدد معتبر باشد.")
        if math.isnan(anti_chase_atr) or math.isinf(anti_chase_atr) or not (0.10 <= anti_chase_atr <= 5.0):
            raise ValueError("آستانه ضدتعقیب (anti_chase_max_atr) باید بین ۰.۱۰ تا ۵.۰۰ ATR باشد.")

        try:
            gift_atr = float(
                candidate.get("gift_boost_atr")
                if candidate.get("gift_boost_atr") is not None
                else 0.25
            )
        except (TypeError, ValueError):
            raise ValueError("آستانه جهش هدیه (gift_boost_atr) باید عدد معتبر باشد.")
        if math.isnan(gift_atr) or math.isinf(gift_atr) or not (0.05 <= gift_atr <= 3.0):
            raise ValueError("آستانه جهش هدیه (gift_boost_atr) باید بین ۰.۰۵ تا ۳.۰۰ ATR باشد.")

        raw_perp_mode = candidate.get("perp_block_mode")
        if raw_perp_mode is not None and str(raw_perp_mode).strip() != "":
            clean_pm = str(raw_perp_mode).strip().upper()
            if clean_pm not in VALID_BLOCK_MODES:
                raise ValueError(
                    "مد بلوکی پلی‌بوک پرپ (perp_block_mode) باید 'TWO_WAY_FLIP' یا 'ONE_WAY_WAIT' باشد."
                )
            perp_block_mode = clean_pm
        else:
            perp_block_mode = BLOCK_MODE_TWO_WAY_FLIP

        raw_zigzag_mode = candidate.get("perp_zigzag_mode")
        if raw_zigzag_mode is not None and str(raw_zigzag_mode).strip() != "":
            clean_zm = str(raw_zigzag_mode).strip().upper()
            if clean_zm not in VALID_ZIGZAG_MODES:
                raise ValueError(
                    "مد دسته ۳ زیگزاگ پلی‌بوک پرپ (perp_zigzag_mode) باید 'WEEKLY_TREND_OPEN' یا 'NO_TRADE' باشد."
                )
            perp_zigzag_mode = clean_zm
        else:
            perp_zigzag_mode = ZIGZAG_MODE_WEEKLY_TREND_OPEN

        try:
            perp_base_budget = float(
                candidate.get("perp_base_budget_usd")
                if candidate.get("perp_base_budget_usd") is not None
                else 100.0
            )
        except (TypeError, ValueError):
            raise ValueError("بودجه پایه مارجین پرپ (KXAMZNPERP) باید عدد معتبر باشد.")
        if (
            math.isnan(perp_base_budget)
            or math.isinf(perp_base_budget)
            or perp_base_budget < 1.0
            or perp_base_budget > 100000.0
        ):
            raise ValueError("بودجه پایه مارجین پرپ (KXAMZNPERP) باید بین ۱ تا ۱۰۰,۰۰۰ دلار باشد.")

        daily_cid = str(candidate.get("daily_chain_id") or "ens_ref3_aligned").strip() or "ens_ref3_aligned"
        weekly_cid = (
            str(candidate.get("weekly_chain_id") or "weekly_ens_ref3_aligned").strip()
            or "weekly_ens_ref3_aligned"
        )
        cs_flag = bool(
            candidate["consensus_sizing_enabled"]
            if candidate.get("consensus_sizing_enabled") is not None
            else candidate.get("smart_sizing_enabled", True)
        )

        return {
            "enabled": bool(candidate.get("enabled", False)),
            "execution_mode": mode_raw,
            "daily_enabled": bool(candidate.get("daily_enabled", True)),
            "weekly_enabled": bool(candidate.get("weekly_enabled", True)),
            "daily_chain_id": daily_cid,
            "weekly_chain_id": weekly_cid,
            "entry_window_start_et": start_hm,
            "entry_window_cutoff_et": cutoff_hm,
            "poll_interval_sec": poll_sec,
            "min_consensus_level": min_cons,
            "min_net_edge_cents": round(min_edge, 2),
            "min_ev_per_dollar": round(min_ev, 4),
            "min_ask_cents": min_ask_c,
            "max_ask_cents": max_ask_c,
            "max_spread_cents": max_spread_c,
            "max_budget_usd": round(max_budget, 2),
            "weekly_max_budget_usd": round(weekly_max_budget, 2),
            "consensus_sizing_enabled": cs_flag,
            "maker_first_enabled": bool(candidate.get("maker_first_enabled", True)),
            "auto_tp_enabled": bool(candidate.get("auto_tp_enabled", False)),
            "runner_tp_cents": runner_tp_val,
            "auto_sync_sheets": bool(candidate.get("auto_sync_sheets", False)),
            "anchor_two_tranche_enabled": bool(candidate.get("anchor_two_tranche_enabled", True)),
            "tranche1_weight": round(t1_weight, 4),
            "anti_chase_max_atr": round(anti_chase_atr, 4),
            "gift_boost_atr": round(gift_atr, 4),
            "phase2_anchor_migrated": bool(candidate.get("phase2_anchor_migrated", True)),
            "dual_pullback_v1_migrated": bool(candidate.get("dual_pullback_v1_migrated", True)),
            "perp_enabled": bool(candidate.get("perp_enabled", True)),
            "perp_block_mode": perp_block_mode,
            "perp_zigzag_mode": perp_zigzag_mode,
            "perp_base_budget_usd": round(perp_base_budget, 2),
        }

    def save_config(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        with self._file_lock:
            current = self.get_config()
            patch = dict(updates)
            if "smart_sizing_enabled" in patch and patch.get("consensus_sizing_enabled") is None:
                patch["consensus_sizing_enabled"] = patch["smart_sizing_enabled"]
            merged = {
                **current,
                **{k: v for k, v in patch.items() if v is not None or k == "runner_tp_cents"},
                "phase2_anchor_migrated": True,
                "dual_pullback_v1_migrated": True,
            }
            validated = self._normalize_config_dict(merged, enforce_live_key_check=True)
            _atomic_write_json(self.config_file, validated)
            state_txt = (
                f"روشن ({validated['execution_mode']})"
                if validated["enabled"]
                else "خاموش"
            )
            _, s_m = _parse_hhmm_minutes(validated["entry_window_start_et"], "start")
            _, c_m = _parse_hhmm_minutes(validated["entry_window_cutoff_et"], "cutoff")
            win_lbl = (
                f"{validated['entry_window_start_et']} (T-1) تا {validated['entry_window_cutoff_et']} (T) ET"
                if s_m > c_m
                else f"{validated['entry_window_start_et']} تا {validated['entry_window_cutoff_et']} ET"
            )
            self._push_event(
                "INFO",
                f"تنظیمات اتوپایلوت ذخیره شد · وضعیت: {state_txt} · پنجره ورود: {win_lbl}.",
            )
            return validated

    # ---- Atomic Reports Journal & Daily Anchors (`daily_anchors.json`) Load / Save ----
    def _load_reports(self) -> List[Dict[str, Any]]:
        with self._file_lock:
            if not self.reports_file.exists():
                return []
            try:
                with open(self.reports_file, "r", encoding="utf-8") as f:
                    items = json.load(f)
                return items if isinstance(items, list) else []
            except Exception:
                return []

    def _save_reports(self, items: List[Dict[str, Any]]) -> None:
        with self._file_lock:
            _atomic_write_json(self.reports_file, items)

    def _load_anchors(self) -> Dict[str, Dict[str, Any]]:
        with self._file_lock:
            if not self.anchors_file.exists():
                return {}
            try:
                with open(self.anchors_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

    def _save_anchors(self, anchors: Dict[str, Dict[str, Any]]) -> None:
        with self._file_lock:
            _atomic_write_json(self.anchors_file, anchors)

    def compute_atr_14d(
        self,
        profile_id: str,
        pq_path: Path,
        target_date: Optional[str] = None,
    ) -> float:
        """
        Compute 14-day Silver ATR (`atr_14d`) as the mean of `abs(daily_price_change)` across
        the last 14 settled daily rows strictly before `target_date` from the local Parquet dataset.
        Clamped strictly to `[MIN_ATR_14D_USD, MAX_ATR_14D_USD]` (`[0.15, 5.00]` USD) with safe default `0.65` USD (2 decimals).
        """
        try:
            idx = self.smart_engine._get_indexed(profile_id, pq_path, timeframe="daily")
            chg_col = idx.num_by_col.get(91, [None] * idx.total_daily)
            valid_abs_changes: List[float] = []
            clean_target = (target_date or "").strip()

            for s_bit, pos in enumerate(idx.settled_positions):
                d_str = idx.settled_dates[s_bit]
                if clean_target and d_str >= clean_target:
                    continue
                raw_chg = chg_col[pos]
                if raw_chg is None:
                    op_v = idx.settled_opens[s_bit]
                    cl_v = idx.settled_closes[s_bit]
                    if op_v is not None and cl_v is not None:
                        raw_chg = float(cl_v) - float(op_v)
                if raw_chg is None:
                    continue
                f_chg = float(raw_chg)
                if math.isnan(f_chg) or math.isinf(f_chg):
                    continue
                valid_abs_changes.append(abs(f_chg))

            tail_14 = valid_abs_changes[-14:]
            if not tail_14:
                return DEFAULT_ATR_14D_USD
            raw_mean = sum(tail_14) / float(len(tail_14))
            if math.isnan(raw_mean) or math.isinf(raw_mean) or raw_mean <= 0.0:
                return DEFAULT_ATR_14D_USD
            return round(max(MIN_ATR_14D_USD, min(MAX_ATR_14D_USD, raw_mean)), PRICE_DECIMALS)
        except Exception:
            return DEFAULT_ATR_14D_USD

    compute_live_p0_board_metrics = staticmethod(compute_live_p0_board_metrics)

    def _resolve_or_lock_daily_anchor_p0(
        self,
        *,
        target_date: str,
        event_ticker: str,
        series_ticker: str,
        dt_now: datetime.datetime,
        live_markets: Optional[List[Dict[str, Any]]] = None,
        live_implied_spot: Optional[float] = None,
        predicted_dir: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Phase 2 / 2.5 Daily Anchor `$P_0$` + `anchor_ticker` Lock (`/app/data/daily_anchors.json`):
          - Once `T-1 18:05 ET` passes for `target_date`, captures the Silver reference price /
            50¢ strike crossing (`anchor_price_p0`) AND nearest directional `T`-strike
            (`anchor_ticker`, `anchor_strike_val`, `anchor_initial_ask_cents`) once in
            `/app/data/daily_anchors.json` and reuses that fixed `$P_0$` on all subsequent ticks.
          - If a legacy/existing anchor record lacks `anchor_ticker`, automatically binds the nearest
            `T`-strike to `anchor_price_p0` without altering `anchor_price_p0`.
          - On mid-session / mid-day boot (`> T-1 18:30 ET`) when no prior `$P_0$` exists for `target_date`,
            first queries `T-1 18:00 ET` session opening price with a strict 3-second timeout, and on
            unavailability falls back without crashing to current implied ATM with label `FALLBACK_LIVE_ATM`.
        """
        clean_date = (target_date or "").strip()
        if not clean_date:
            return None

        def _extract_anchor_strike_binding(ref_p0_val: float) -> Dict[str, Any]:
            if not live_markets or ref_p0_val <= 0:
                return {}
            m_info = compute_live_p0_board_metrics(
                live_markets,
                predicted_dir=predicted_dir or "UP",
                anchor_price_p0=ref_p0_val,
            )
            out_bind: Dict[str, Any] = {}
            if m_info.get("anchor_ticker"):
                out_bind["anchor_ticker"] = m_info["anchor_ticker"]
            if m_info.get("anchor_strike_val") is not None:
                out_bind["anchor_strike_val"] = m_info["anchor_strike_val"]
            if predicted_dir and m_info.get("anchor_dir_ask_cents") is not None:
                out_bind["anchor_initial_ask_cents"] = m_info["anchor_dir_ask_cents"]
            elif m_info.get("anchor_dir_ask_cents") is not None:
                out_bind.setdefault("anchor_initial_ask_cents", m_info["anchor_dir_ask_cents"])
            return out_bind

        with self._file_lock:
            anchors = self._load_anchors()
            existing = anchors.get(clean_date)
            if isinstance(existing, dict):
                ex_p0 = _clean_opt_num(existing.get("anchor_price_p0"), PRICE_DECIMALS)
                if ex_p0 is not None and ex_p0 > 0:
                    need_tkr = not existing.get("anchor_ticker")
                    need_ask = existing.get("anchor_initial_ask_cents") is None and bool(predicted_dir)
                    if (need_tkr or need_ask) and live_markets:
                        bind_patch = _extract_anchor_strike_binding(ex_p0)
                        updated = False
                        if need_tkr and bind_patch.get("anchor_ticker"):
                            existing["anchor_ticker"] = bind_patch["anchor_ticker"]
                            existing["anchor_strike_val"] = bind_patch.get("anchor_strike_val")
                            updated = True
                        if existing.get("anchor_initial_ask_cents") is None and bind_patch.get("anchor_initial_ask_cents") is not None:
                            existing["anchor_initial_ask_cents"] = bind_patch["anchor_initial_ask_cents"]
                            updated = True
                        if updated:
                            anchors[clean_date] = existing
                            self._save_anchors(anchors)
                    return existing

        spot_est = _clean_opt_num(live_implied_spot, PRICE_DECIMALS)
        if (spot_est is None or spot_est <= 0) and live_markets:
            tradable = [m for m in live_markets if m.get("is_tradable", True)]
            spot_est = _clean_opt_num(
                self.kalshi_manager._estimate_implied_spot_from_markets(tradable or live_markets),
                PRICE_DECIMALS,
            )

        try:
            t_date_obj = datetime.date.fromisoformat(clean_date)
        except ValueError:
            return None

        t_minus_1 = t_date_obj - datetime.timedelta(days=1)
        anchor_1805_et = datetime.datetime(
            t_minus_1.year, t_minus_1.month, t_minus_1.day, 18, 5, 0, tzinfo=NY_TZ
        )
        early_live_1830_et = datetime.datetime(
            t_minus_1.year, t_minus_1.month, t_minus_1.day, 18, 30, 0, tzinfo=NY_TZ
        )
        now_et_dt = dt_now.astimezone(NY_TZ)

        # Before T-1 18:05 ET: do not lock daily_anchors.json yet
        if now_et_dt < anchor_1805_et:
            if spot_est is not None and spot_est > 0:
                preview_bind = _extract_anchor_strike_binding(spot_est)
                return {
                    "target_date": clean_date,
                    "event_ticker": event_ticker,
                    "series_ticker": series_ticker,
                    "anchor_price_p0": spot_est,
                    "anchor_ticker": preview_bind.get("anchor_ticker"),
                    "anchor_strike_val": preview_bind.get("anchor_strike_val"),
                    "anchor_initial_ask_cents": preview_bind.get("anchor_initial_ask_cents"),
                    "anchor_source": "PRE_1805_PREVIEW",
                    "locked": False,
                    "captured_at_utc": dt_now.isoformat(),
                    "captured_at_et": _format_et_str(dt_now),
                }
            return None

        chosen_p0: Optional[float] = None
        chosen_source = "LIVE_1805_ATM"

        if now_et_dt <= early_live_1830_et:
            if spot_est is not None and spot_est > 0:
                chosen_p0 = spot_est
                chosen_source = "LIVE_1805_ATM"
        else:
            # Mid-session / mid-day boot with no prior P0: try 3-second T-1 18:00 ET open recovery first
            recovered = self.kalshi_manager.fetch_event_session_open_implied_spot(
                series_ticker=series_ticker,
                event_ticker=event_ticker,
                target_date=clean_date,
                markets=live_markets,
                timeout_sec=3.0,
            )
            rec_clean = _clean_opt_num(recovered, PRICE_DECIMALS)
            if rec_clean is not None and rec_clean > 0:
                chosen_p0 = rec_clean
                chosen_source = "T1_1800_SESSION_OPEN"
            elif spot_est is not None and spot_est > 0:
                chosen_p0 = spot_est
                chosen_source = "FALLBACK_LIVE_ATM"

        if chosen_p0 is None or chosen_p0 <= 0:
            return None

        p0_rounded = round(float(chosen_p0), PRICE_DECIMALS)
        strike_bind = _extract_anchor_strike_binding(p0_rounded)
        entry: Dict[str, Any] = {
            "target_date": clean_date,
            "event_ticker": event_ticker,
            "series_ticker": series_ticker,
            "anchor_price_p0": p0_rounded,
            "anchor_ticker": strike_bind.get("anchor_ticker"),
            "anchor_strike_val": strike_bind.get("anchor_strike_val"),
            "anchor_initial_ask_cents": strike_bind.get("anchor_initial_ask_cents"),
            "anchor_source": chosen_source,
            "locked": True,
            "captured_at_utc": dt_now.isoformat(),
            "captured_at_et": _format_et_str(dt_now),
        }
        with self._file_lock:
            anchors_latest = self._load_anchors()
            already = anchors_latest.get(clean_date)
            if isinstance(already, dict) and (_clean_opt_num(already.get("anchor_price_p0"), 2) or 0) > 0:
                return already
            anchors_latest[clean_date] = entry
            self._save_anchors(anchors_latest)

        tkr_note = f" · استرایک لنگر: {entry['anchor_ticker']}" if entry.get("anchor_ticker") else ""
        self._push_event(
            "INFO",
            f"لنگر مرجع روزانه P₀ برای {clean_date} ({event_ticker}) روی ${entry['anchor_price_p0']:,.2f}"
            f"{tkr_note} [{chosen_source}] در daily_anchors.json قفل شد.",
            now_utc=dt_now,
            timeframe="daily",
            target_date=clean_date,
            event_ticker=event_ticker,
        )
        return entry

    # ---- Background FastAPI Lifespan Loop ----
    async def start_background_loop(self) -> None:
        if self._bg_task is not None and not self._bg_task.done():
            return
        self._stop_event = asyncio.Event()
        self._scheduler_running = True
        self._bg_task = asyncio.create_task(self._background_loop(), name="amzn-fp-autopilot-loop")

    async def stop_background_loop(self) -> None:
        self._scheduler_running = False
        if self._stop_event is not None:
            self._stop_event.set()
        if self._bg_task is not None:
            self._bg_task.cancel()
            try:
                await self._bg_task
            except (asyncio.CancelledError, Exception):
                pass
            self._bg_task = None

    async def _background_loop(self) -> None:
        # Short initial delay so container healthcheck responds immediately on boot
        if self._stop_event is None:
            return
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
            return
        except asyncio.TimeoutError:
            pass

        while self._scheduler_running and self._stop_event is not None and not self._stop_event.is_set():
            try:
                await self.run_once_async(ignore_time_window=False, trigger_source="SCHEDULER")
            except Exception as exc:
                self._push_event("ERROR", f"خطا در تیک پس‌زمینه اتوپایلوت: {exc}")

            cfg = self.get_config()
            wait_sec = max(5.0, float(cfg.get("poll_interval_sec") or 60))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=wait_sec)
                break
            except asyncio.TimeoutError:
                continue

    async def run_once(
        self,
        force_window: bool = False,
        *,
        ignore_time_window: Optional[bool] = None,
        reset_day_lock: bool = False,
        now_utc: Optional[datetime.datetime] = None,
        trigger_source: str = "RUN_NOW",
    ) -> Dict[str, Any]:
        eff_ignore = bool(force_window) if ignore_time_window is None else bool(ignore_time_window)
        return await self.run_once_async(
            ignore_time_window=eff_ignore,
            reset_day_lock=reset_day_lock,
            now_utc=now_utc,
            trigger_source=trigger_source,
        )

    async def run_once_async(
        self,
        *,
        ignore_time_window: bool = False,
        reset_day_lock: bool = False,
        now_utc: Optional[datetime.datetime] = None,
        trigger_source: str = "SCHEDULER",
    ) -> Dict[str, Any]:
        async with self._cycle_async_lock:
            return await asyncio.to_thread(
                self.run_once_sync,
                ignore_time_window=ignore_time_window,
                reset_day_lock=reset_day_lock,
                now_utc=now_utc,
                trigger_source=trigger_source,
            )

    async def reconcile_open_positions_async(
        self,
        now_utc: Optional[datetime.datetime] = None,
    ) -> Dict[str, Any]:
        async with self._cycle_async_lock:
            return await asyncio.to_thread(self.reconcile_open_positions, now_utc=now_utc)

    # ---- Helpers for Dataset & Chain Resolution ----
    def _resolve_active_profile_and_parquet(self) -> Tuple[Dict[str, Any], Path]:
        prof = self.storage.get_profile(None)
        pq_path = self.storage.parquet_path(prof["id"])
        if not pq_path.exists():
            raise FileNotFoundError(f"فایل Parquet برای پروفایل '{prof['id']}' یافت نشد.")
        return prof, pq_path

    def _build_combined_settled_closes_map(self, profile_id: str, pq_path: Path) -> Dict[str, float]:
        settled_map: Dict[str, float] = {}
        try:
            settled_map.update(self.smart_engine.get_settled_closes_map(profile_id, pq_path))
        except Exception:
            pass
        try:
            w_idx = self.smart_engine._get_indexed(profile_id, pq_path, timeframe="weekly")
            for sb, d_str in enumerate(w_idx.settled_dates):
                cl_v = w_idx.settled_closes[sb]
                if d_str and cl_v is not None and cl_v > 0:
                    settled_map.setdefault(d_str, round(float(cl_v), 2))
        except Exception:
            pass
        return settled_map

    def _resolve_chain_for_autopilot(
        self,
        *,
        profile_id: str,
        pq_path: Path,
        timeframe: str,
        configured_chain_id: str,
        target_date: str,
    ) -> Tuple[Dict[str, Any], Optional[str], Dict[str, Any], Optional[Dict[str, Any]]]:
        chains_state = self.storage.load_chains_state(timeframe=timeframe)
        leaderboard_top1_meta: Optional[Dict[str, Any]] = None

        req_cid = self.storage.resolve_chain_alias(configured_chain_id, timeframe=timeframe) or configured_chain_id
        if configured_chain_id == "auto_top1_ensemble":
            lb = self.smart_engine.compute_ensemble_leaderboard(
                profile_id=profile_id,
                parquet_path=pq_path,
                chains_for_tf=chains_state["chains"],
                timeframe=timeframe,
                target_date=target_date,
                include_self=False,
            )
            ensembles = lb.get("ensembles") or []
            if ensembles:
                top1 = ensembles[0]
                req_cid = str(top1["chain_id"])
                leaderboard_top1_meta = {
                    "selected_chain_id": req_cid,
                    "selected_name": top1.get("name"),
                    "composite_score": top1.get("composite_score"),
                    "w3_win_rate": top1.get("w3_win_rate"),
                    "tp1_hit_pct": top1.get("tp1_hit_pct"),
                }
            else:
                req_cid = "weekly_ens_ref3_aligned" if timeframe == "weekly" else "ens_ref3_aligned"

        found = next((c for c in chains_state["all_chains"] if c["id"] == req_cid), None)
        target_ch = found or chains_state["active_chain"]
        ens_id = str(target_ch["id"]) if target_ch.get("is_ensemble") else None
        return target_ch, ens_id, chains_state, leaderboard_top1_meta

    def _extract_member_votes_snapshot(self, auto_res: Dict[str, Any]) -> List[Dict[str, Any]]:
        members: List[Dict[str, Any]] = []
        if auto_res.get("is_ensemble") and isinstance(auto_res.get("ensemble"), dict):
            for m in auto_res["ensemble"].get("members") or []:
                members.append(
                    {
                        "chain_id": m.get("chain_id"),
                        "short_label": m.get("short_label"),
                        "name": m.get("name"),
                        "predicted_dir": m.get("predicted_dir"),
                        "confidence_pct": _clean_num(m.get("confidence_pct"), 0.0, 2),
                        "up_count": int(m.get("up_count") or 0),
                        "down_count": int(m.get("down_count") or 0),
                        "final_count": int(m.get("final_count") or 0),
                        "is_aligned": bool(m.get("is_aligned", True)),
                        "pool_status": m.get("pool_status") or "INCLUDED",
                    }
                )
        elif isinstance(auto_res.get("formula_consensus"), dict):
            pred = auto_res.get("predicted_dir")
            for f in auto_res["formula_consensus"].get("formulas") or []:
                is_al = f.get("predicted_dir") == pred
                members.append(
                    {
                        "chain_id": f.get("chain_id"),
                        "short_label": f.get("short_label"),
                        "name": f.get("name"),
                        "predicted_dir": f.get("predicted_dir"),
                        "confidence_pct": _clean_num(f.get("confidence_pct"), 0.0, 2),
                        "up_count": int(f.get("up_count") or 0),
                        "down_count": int(f.get("down_count") or 0),
                        "final_count": int(f.get("final_count") or 0),
                        "is_aligned": is_al,
                        "pool_status": "REFERENCE_ALIGNED" if is_al else "REFERENCE_OPPOSING",
                    }
                )
        return members

    @staticmethod
    def _compact_target_level(lvl: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not isinstance(lvl, dict) or lvl.get("price") is None:
            return None
        out = {
            "price": _clean_num(lvl.get("price"), 0.0, 2),
            "delta": _clean_num(lvl.get("delta"), 0.0, 2),
            "pct": _clean_num(lvl.get("pct"), 0.0, 3),
            "ref_date": lvl.get("ref_date"),
        }
        if "adverse_count" in lvl:
            out["adverse_count"] = int(lvl.get("adverse_count") or 0)
            out["is_pure_fallback"] = bool(lvl.get("is_pure_fallback", False))
        return out

    # ---- Step A: Reconcile & Settle Open Positions (Runs on Every Tick & Manual Reconcile) ----
    def reconcile_open_positions(
        self,
        now_utc: Optional[datetime.datetime] = None,
    ) -> Dict[str, Any]:
        with self._cycle_thread_lock:
            dt_now = now_utc or datetime.datetime.now(datetime.timezone.utc)
            now_iso = dt_now.isoformat()
            now_et_dt = dt_now.astimezone(NY_TZ)
            now_et_str = _format_et_str(dt_now)

            settled_map: Dict[str, float] = {}
            prefixes = list(ALLOWED_SERIES_PREFIXES)
            try:
                prof, pq_path = self._resolve_active_profile_and_parquet()
                settled_map = self._build_combined_settled_closes_map(prof["id"], pq_path)
                cand_prefixes = [
                    str(prof.get("kalshi_daily_series") or DAILY_SERIES_TICKER),
                    str(prof.get("kalshi_weekly_series") or WEEKLY_SERIES_TICKER),
                    PERP_MARKET_TICKER,
                ]
                prefixes = [p for p in cand_prefixes if is_silver_series_ticker(p, extra_allowed_prefixes=[p])] or list(ALLOWED_SERIES_PREFIXES)
            except Exception:
                pass

            # Reconcile paper trades file against settled Excel / Kalshi outcomes first
            try:
                self.kalshi_manager.reconcile_paper_trades_settlement(settled_close_by_date=settled_map)
            except Exception:
                pass

            reports = self._load_reports()
            if not reports:
                return {"checked_open_reports": 0, "updated_reports": 0, "closed_now": 0}

            live_resting_ids: Optional[set[str]] = None
            live_resting_orders_cache: Optional[List[Dict[str, Any]]] = None
            live_positions_by_ticker: Dict[str, Dict[str, Any]] = {}
            perp_quote_cache: Optional[Dict[str, Any]] = None
            perp_live_acct_cache: Optional[Dict[str, Any]] = None

            checked_open = 0
            updated_cnt = 0
            closed_now_cnt = 0
            paper_trades = self.kalshi_manager._load_paper_trades()
            paper_by_id = {str(t.get("order_id")): t for t in paper_trades if t.get("order_id")}
            paper_changed = False

            for rep in reports:
                if rep.get("status") not in ("OPEN", "FREEROLL_RUNNER"):
                    continue
                legs = rep.get("legs") or []
                if not legs:
                    continue
                rep_ev_check = str(rep.get("event_ticker") or legs[0].get("ticker") or "").strip().upper()
                if rep_ev_check and not is_silver_series_ticker(rep_ev_check, extra_allowed_prefixes=prefixes):
                    continue
                checked_open += 1
                rep_changed = False
                exec_mode = str(rep.get("execution_mode") or "DRY_RUN").upper()
                t_date = str(rep.get("target_date") or "")

                if is_amzn_perp_ticker(rep_ev_check) or rep.get("strategy_id") == PLAYBOOK_STRATEGY_ID:
                    if perp_quote_cache is None:
                        fb_px = max(settled_map.values()) if settled_map else 0.0
                        if settled_map:
                            latest_d = max(settled_map.keys())
                            fb_px = float(settled_map[latest_d] or 0.0)
                        perp_quote_cache = self.kalshi_manager.fetch_perp_market_snapshot(
                            fallback_share_price=fb_px,
                            fallback_source="EXCEL_PARQUET_P0" if fb_px > 0 else "UNAVAILABLE",
                            force_refresh=False,
                        )
                    sh_now = float((perp_quote_cache or {}).get("share_price_usd") or 0.0)
                    c_sz = float((perp_quote_cache or {}).get("contract_size") or PERP_DEFAULT_CONTRACT_SIZE)
                    c_px_now = float((perp_quote_cache or {}).get("contract_mark_price") or (sh_now * c_sz))
                    if exec_mode == "DRY_RUN":
                        p_snap = self.perp_ledger.snapshot_with_mark(
                            share_price_usd=sh_now,
                            base_budget_usd=float(self.get_config().get("perp_base_budget_usd") or 100.0),
                            contract_size=c_sz,
                            contract_price_usd=c_px_now if c_px_now > 0 else None,
                        )
                        unrl_p = _clean_num(p_snap.get("unrealized_pnl_usd"), 0.0, 2)
                        notional_p = _clean_num(p_snap.get("notional_usd"), 0.0, 2)
                    else:
                        if perp_live_acct_cache is None:
                            perp_live_acct_cache = self.kalshi_manager.fetch_perp_account_state()
                        unrl_p = _clean_num((perp_live_acct_cache or {}).get("unrealized_pnl_usd"), 0.0, 2)
                        live_cnt_abs = abs(float((perp_live_acct_cache or {}).get("current_contracts") or 0.0))
                        notional_p = round(live_cnt_abs * c_px_now, 2) if c_px_now > 0 else _clean_num(rep.get("open_exposure_usd"), 0.0, 2)
                    if rep.get("unrealized_pnl_usd") != unrl_p or rep.get("open_exposure_usd") != notional_p:
                        rep["unrealized_pnl_usd"] = unrl_p
                        rep["net_pnl_usd"] = round(_clean_num(rep.get("realized_pnl_usd"), 0.0, 2) + unrl_p, 2)
                        rep["open_exposure_usd"] = notional_p
                        cost_b = max(0.01, _clean_num(rep.get("total_cost_usd"), 0.0, 2))
                        rep["roi_pct"] = round((rep["net_pnl_usd"] / cost_b) * 100.0, 2)
                        rep["updated_at_utc"] = now_iso
                        rep["updated_at_et"] = now_et_str
                        updated_cnt += 1
                    continue

                if exec_mode == "LIVE" and live_resting_ids is None:
                    try:
                        pf = self.kalshi_manager.fetch_portfolio_blotter(
                            settled_close_by_date=settled_map,
                            silver_series_prefixes=prefixes,
                        )
                        if pf.get("connected") and not pf.get("live_error"):
                            live_resting_orders_cache = list(pf.get("resting_orders") or [])
                            live_resting_ids = {
                                str(o.get("order_id")) for o in live_resting_orders_cache if o.get("order_id")
                            }
                            live_positions_by_ticker = {
                                str(p.get("ticker")): p for p in (pf.get("positions") or []) if p.get("ticker")
                            }
                        else:
                            live_resting_ids = set()
                            live_resting_orders_cache = []
                    except Exception:
                        live_resting_ids = set()
                        live_resting_orders_cache = []

                def _is_before_leg_cancel_cutoff(cancel_et_val: str) -> bool:
                    if not cancel_et_val or not t_date:
                        return False
                    try:
                        _, exp_m = _parse_hhmm_minutes(cancel_et_val, "cancel_after_et")
                        td_d = datetime.date.fromisoformat(t_date)
                        c_dt = datetime.datetime(
                            td_d.year,
                            td_d.month,
                            td_d.day,
                            exp_m // 60,
                            exp_m % 60,
                            0,
                            tzinfo=NY_TZ,
                        )
                        return now_et_dt < c_dt
                    except Exception:
                        return False

                def _try_adopt_live_replacement_pullback_order(
                    lg_item: Dict[str, Any],
                    side_str: str,
                    cancel_et_val: str,
                    force_fresh: bool = False,
                ) -> bool:
                    nonlocal live_resting_orders_cache
                    rep_ev_tkr = str(rep.get("event_ticker") or "").strip().upper()
                    if not rep_ev_tkr and legs:
                        t0 = str(legs[0].get("ticker") or "").strip()
                        if "-" in t0:
                            rep_ev_tkr = t0.rsplit("-", 1)[0].upper()
                    if not rep_ev_tkr:
                        return False

                    old_oid = str(lg_item.get("order_id") or "").strip()
                    old_tkr = str(lg_item.get("ticker") or "").strip()
                    excl_oids: set[str] = {old_oid} if old_oid else set()
                    excl_tkrs: set[str] = set()
                    leg1_strike_ref: Optional[float] = None

                    for other_lg in legs:
                        if other_lg is lg_item:
                            continue
                        for ok_k in ("order_id", "maker_order_id", "taker_order_id"):
                            ov = str(other_lg.get(ok_k) or "").strip()
                            if ov:
                                excl_oids.add(ov)
                        ot = str(other_lg.get("ticker") or "").strip().upper()
                        if ot:
                            excl_tkrs.add(ot)
                        if leg1_strike_ref is None and other_lg.get("floor_strike") is not None:
                            leg1_strike_ref = _clean_opt_num(other_lg.get("floor_strike"), 2)
                        elif leg1_strike_ref is None and ot:
                            m_ot = re.search(r"-T(\d+(?:\.\d+)?)$", ot)
                            if m_ot:
                                leg1_strike_ref = round(float(m_ot.group(1)), 2)

                    cands = self.kalshi_manager.find_live_resting_buy_orders_for_event(
                        event_ticker=rep_ev_tkr,
                        side=side_str,
                        exclude_order_ids=excl_oids,
                        exclude_tickers=excl_tkrs,
                        preloaded_resting_orders=(None if force_fresh else live_resting_orders_cache),
                    )
                    if not cands:
                        return False

                    is_yes_side = side_str == "YES"

                    def _repl_sort_key(co: Dict[str, Any]) -> Tuple[int, float, int]:
                        ck = co.get("strike_val")
                        rem_v = int(co.get("remaining_count") or 0)
                        if leg1_strike_ref is not None and ck is not None:
                            is_safer = (ck < leg1_strike_ref - 1e-9) if is_yes_side else (ck > leg1_strike_ref + 1e-9)
                            return (0 if is_safer else 1, round(abs(ck - leg1_strike_ref), 4), -rem_v)
                        return (0, 0.0, -rem_v)

                    cands.sort(key=_repl_sort_key)
                    chosen = cands[0]

                    new_oid = str(chosen["order_id"]).strip()
                    new_tkr = str(chosen["ticker"]).strip()
                    new_rem = max(1, int(chosen.get("remaining_count") or 0))
                    new_fill = max(0, int(chosen.get("fill_count") or 0))
                    new_total = max(new_rem + new_fill, int(chosen.get("initial_count") or 0))
                    new_lim_c = max(1, min(99, int(round(float(chosen["price_cents"])))))

                    new_st_type = "greater"
                    new_fl_val: Optional[float] = chosen.get("strike_val")
                    new_cp_val: Optional[float] = None
                    new_st_disp = f"> ${new_fl_val:,.2f}" if new_fl_val is not None else new_tkr
                    new_bid: Optional[float] = None
                    try:
                        m_r = self.kalshi_manager._cached_public_get(
                            cache_key=f"mkt_single:{new_tkr}",
                            endpoint_path=f"/markets/{new_tkr}",
                            force_refresh=True,
                        )
                        m_o = m_r.get("market") if isinstance(m_r.get("market"), dict) else m_r
                        if isinstance(m_o, dict) and m_o:
                            s_p = new_tkr.split("-", 1)[0] if "-" in new_tkr else ""
                            nm_new = self.kalshi_manager._normalize_market_dict(m_o, series_ticker=s_p)
                            new_st_type = str(nm_new.get("strike_type") or "greater")
                            if nm_new.get("floor_strike") is not None:
                                new_fl_val = _clean_opt_num(nm_new.get("floor_strike"), 2)
                            new_cp_val = _clean_opt_num(nm_new.get("cap_strike"), 2)
                            if nm_new.get("strike_display"):
                                new_st_disp = str(nm_new["strike_display"])
                            new_bid = (
                                nm_new.get("yes_bid_cents") if is_yes_side else nm_new.get("no_bid_cents")
                            )
                    except Exception:
                        pass

                    p_d_new = round(new_lim_c / 100.0, 4)
                    f_fill_new = round(compute_kalshi_maker_fee_dollars(new_fill, p_d_new), 2) if new_fill > 0 else 0.0
                    c_fill_new = round(new_fill * p_d_new + f_fill_new, 2) if new_fill > 0 else 0.0
                    c_rem_new = round(
                        new_rem * p_d_new + compute_kalshi_maker_fee_dollars(new_rem, p_d_new),
                        2,
                    )
                    new_ord_st = "PARTIAL" if new_fill > 0 else "RESTING"
                    new_leg_st = "PARTIAL" if new_fill > 0 else "RESTING"
                    disp_cnt_new = new_fill if new_fill > 0 else new_total
                    eff_exp_et = cancel_et_val or DUAL_P2_CANCEL_AFTER_ET
                    w_pct = int(lg_item.get("weight_pct") or 40)

                    lg_item["order_id"] = new_oid
                    lg_item["ticker"] = new_tkr
                    lg_item["strike_type"] = new_st_type
                    lg_item["floor_strike"] = new_fl_val
                    lg_item["cap_strike"] = new_cp_val
                    lg_item["strike_display"] = new_st_disp
                    lg_item["raw_contracts"] = new_total
                    lg_item["requested_contracts"] = new_total
                    lg_item["contracts"] = disp_cnt_new
                    lg_item["filled_contracts"] = new_fill
                    lg_item["maker_filled_contracts"] = new_fill
                    lg_item["taker_filled_contracts"] = 0
                    lg_item["remaining_contracts"] = new_rem
                    lg_item["canceled_contracts"] = 0
                    lg_item["runner_contracts"] = disp_cnt_new
                    lg_item["entry_price_cents"] = new_lim_c
                    lg_item["fee_dollars"] = f_fill_new
                    lg_item["total_cost_usd"] = c_fill_new
                    lg_item["committed_cost_usd"] = c_rem_new
                    lg_item["max_payout_usd"] = round(float(disp_cnt_new), 2)
                    lg_item["auto_tp_cents"] = None
                    lg_item["tp_sell_contracts"] = 0
                    lg_item["freeroll_sell_count"] = 0
                    lg_item["hold_to_settlement"] = True
                    lg_item["cancel_after_et"] = eff_exp_et
                    lg_item["payout_usd"] = None
                    lg_item["realized_pnl_usd"] = None
                    lg_item["unrealized_pnl_usd"] = (
                        round(new_fill * (float(new_bid) / 100.0) - c_fill_new, 2)
                        if (new_fill > 0 and new_bid is not None)
                        else 0.0
                    )
                    if new_bid is not None:
                        lg_item["current_bid_cents"] = _clean_num(new_bid, 0.0, 2)
                    lg_item["exited_at"] = None
                    lg_item["order_status"] = new_ord_st
                    lg_item["leg_status"] = new_leg_st
                    lg_item["role_label"] = (
                        f"پله ۲ · لیمیت پولبک امن ({w_pct}% · Limit {new_lim_c}¢ · انقضا {eff_exp_et} ET · بدون TP)"
                    )
                    lg_item["bucket_label"] = f"Pullback Limit {new_lim_c}¢ ({new_tkr})"
                    lg_item["order_status_label"] = _format_leg2_pullback_status_label(lg_item)

                    rep["tranche_stage"] = "CYCLE_COMPLETE"
                    rep["is_locked_final"] = True
                    rep.setdefault("decision_log", []).append(
                        f"[{now_et_str}] همگام‌سازی خودکار سفارش جابه‌جاشده پله ۲ پیش از {eff_exp_et} ET: "
                        f"سفارش لغوشده قبلی ({old_tkr} · {old_oid}) با سفارش استراحت‌کننده فعال کالشی "
                        f"({new_total}× Buy {side_str} {new_tkr} @ {new_lim_c}¢ · {new_oid}) جایگزین شد "
                        f"(انقضای خودکار {eff_exp_et} ET فعال)."
                    )
                    return True

                for lg in legs:
                    l_status = str(lg.get("leg_status") or "OPEN").upper()
                    if l_status in ("TP_HIT", "SETTLED_WIN", "SETTLED_LOSS"):
                        continue

                    tkr = str(lg.get("ticker") or "").strip()
                    side = str(lg.get("side") or "YES").upper()
                    is_pullback_leg = bool(
                        lg.get("cancel_after_et") or str(lg.get("role") or "").lower() == "pullback_limit"
                    )
                    if l_status == "CANCELED":
                        cancel_et_pre = str(lg.get("cancel_after_et") or DUAL_P2_CANCEL_AFTER_ET).strip()
                        pre_settled = bool(t_date and t_date in settled_map and settled_map[t_date] > 0)
                        if (
                            exec_mode == "LIVE"
                            and is_pullback_leg
                            and int(lg.get("filled_contracts") or 0) == 0
                            and not pre_settled
                            and _is_before_leg_cancel_cutoff(cancel_et_pre)
                        ):
                            if _try_adopt_live_replacement_pullback_order(
                                lg,
                                side_str=side,
                                cancel_et_val=cancel_et_pre,
                                force_fresh=False,
                            ):
                                rep_changed = True
                        continue

                    ord_status = str(
                        lg.get("order_status")
                        or ("RESTING" if l_status == "RESTING" else ("PARTIAL" if l_status == "PARTIAL" else "FILLED"))
                    ).upper()

                    norm_mkt: Optional[Dict[str, Any]] = None
                    cur_bid: Optional[float] = None
                    cur_ask: Optional[float] = None
                    mkt_result = ""
                    mkt_exp_val: Optional[float] = None
                    mkt_is_tradable = True

                    if tkr:
                        try:
                            m_raw = self.kalshi_manager._cached_public_get(
                                cache_key=f"mkt_single:{tkr}",
                                endpoint_path=f"/markets/{tkr}",
                                force_refresh=True,
                            )
                            m_obj = m_raw.get("market") if isinstance(m_raw.get("market"), dict) else m_raw
                            if isinstance(m_obj, dict) and m_obj:
                                s_pref = tkr.split("-", 1)[0] if "-" in tkr else ""
                                norm_mkt = self.kalshi_manager._normalize_market_dict(m_obj, series_ticker=s_pref)
                                cur_bid = (
                                    norm_mkt.get("yes_bid_cents")
                                    if side == "YES"
                                    else norm_mkt.get("no_bid_cents")
                                )
                                cur_ask = (
                                    norm_mkt.get("yes_ask_cents")
                                    if side == "YES"
                                    else norm_mkt.get("no_ask_cents")
                                )
                                mkt_result = str(norm_mkt.get("result") or "").strip().lower()
                                mkt_is_tradable = bool(norm_mkt.get("is_tradable", True))
                                raw_exp = norm_mkt.get("expiration_value")
                                if raw_exp is not None and str(raw_exp).strip() != "":
                                    m_num = re.search(r"[-+]?\d+(?:\.\d+)?", str(raw_exp).replace(",", ""))
                                    if m_num:
                                        mkt_exp_val = _clean_opt_num(m_num.group(0), 2)
                        except Exception:
                            pass

                        if (cur_bid is None or (is_pullback_leg and cur_ask is None)) and mkt_is_tradable and mkt_result not in ("yes", "no"):
                            try:
                                ob = self.kalshi_manager.fetch_orderbook(tkr, force_refresh=True)
                                if cur_bid is None:
                                    cur_bid = (
                                        ob.get("best_yes_bid_cents")
                                        if side == "YES"
                                        else ob.get("best_no_bid_cents")
                                    )
                                if cur_ask is None:
                                    cur_ask = (
                                        ob.get("best_yes_ask_cents")
                                        if side == "YES"
                                        else ob.get("best_no_ask_cents")
                                    )
                            except Exception:
                                pass

                    if cur_bid is not None:
                        cur_bid = _clean_num(cur_bid, 0.0, 2)
                        if lg.get("current_bid_cents") != cur_bid:
                            lg["current_bid_cents"] = cur_bid
                            rep_changed = True

                    # 0) DUAL_ATM_PULLBACK_V1 Leg 2: Resting / Partial Sync + 11:30 ET Auto-Expiry (Zero Auto-TP, $0.00 Unfilled Cost)
                    if is_pullback_leg and (l_status in ("RESTING", "PARTIAL") or ord_status in ("RESTING", "PARTIAL")):
                        oid = str(lg.get("order_id") or "").strip()
                        req_cnt = max(
                            1,
                            int(
                                lg.get("requested_contracts")
                                or lg.get("raw_contracts")
                                or lg.get("contracts")
                                or 1
                            ),
                        )
                        prev_filled = max(
                            0,
                            int(
                                lg["filled_contracts"]
                                if lg.get("filled_contracts") is not None
                                else (0 if l_status == "RESTING" else int(lg.get("contracts") or 0))
                            ),
                        )
                        limit_p = max(1, int(round(float(lg.get("entry_price_cents") or 45))))
                        p2_d = round(limit_p / 100.0, 4)
                        cancel_et_str = str(lg.get("cancel_after_et") or DUAL_P2_CANCEL_AFTER_ET).strip()
                        is_past_cancel_after = False
                        if cancel_et_str and t_date:
                            try:
                                _, exp_mins = _parse_hhmm_minutes(cancel_et_str, "cancel_after_et")
                                td_obj = datetime.date.fromisoformat(t_date)
                                cancel_dt = datetime.datetime(
                                    td_obj.year,
                                    td_obj.month,
                                    td_obj.day,
                                    exp_mins // 60,
                                    exp_mins % 60,
                                    0,
                                    tzinfo=NY_TZ,
                                )
                                is_past_cancel_after = now_et_dt >= cancel_dt
                            except Exception:
                                is_past_cancel_after = False

                        market_settled_now = (mkt_result in ("yes", "no")) or bool(
                            t_date and t_date in settled_map and settled_map[t_date] > 0
                        )

                        # 0.A) Sync LIVE order status from Kalshi or check DRY-RUN pullback fill before 11:30 ET
                        if exec_mode == "LIVE" and oid and not oid.startswith("paper-"):
                            try:
                                st_live = self.kalshi_manager.fetch_order_status(oid, market_ticker=tkr)
                                live_fill = min(req_cnt, max(prev_filled, int(st_live.get("fill_count") or 0)))
                                live_rem = max(0, int(st_live.get("remaining_count") or 0))
                                st_low = str(st_live.get("status") or "").lower()
                                if (
                                    live_fill != prev_filled
                                    or st_low in ("executed", "canceled", "cancelled")
                                    or (live_rem == 0 and st_low != "")
                                ):
                                    prev_filled = live_fill
                                    if (
                                        st_low == "executed"
                                        or live_fill >= req_cnt
                                        or (live_fill > 0 and live_rem == 0 and st_low not in ("resting", "open"))
                                    ):
                                        f_mkr = round(compute_kalshi_maker_fee_dollars(live_fill, p2_d), 2)
                                        c_mkr = round(live_fill * p2_d + f_mkr, 2)
                                        lg["requested_contracts"] = req_cnt
                                        lg["filled_contracts"] = live_fill
                                        lg["maker_filled_contracts"] = live_fill
                                        lg["remaining_contracts"] = 0
                                        lg["canceled_contracts"] = max(0, req_cnt - live_fill)
                                        lg["contracts"] = live_fill
                                        lg["runner_contracts"] = live_fill
                                        lg["fee_dollars"] = f_mkr
                                        lg["total_cost_usd"] = c_mkr
                                        lg["committed_cost_usd"] = 0.0
                                        lg["max_payout_usd"] = round(float(live_fill), 2)
                                        lg["auto_tp_cents"] = None
                                        lg["tp_sell_contracts"] = 0
                                        lg["hold_to_settlement"] = True
                                        lg["order_status"] = "FILLED"
                                        lg["leg_status"] = "OPEN"
                                        lg["order_status_label"] = _format_leg2_pullback_status_label(lg)
                                        l_status = "OPEN"
                                        ord_status = "FILLED"
                                        rep.setdefault("decision_log", []).append(
                                            f"[{now_et_str}] سفارش لیمیت پولبک پله ۲ ({tkr}) در کالشی پر شد "
                                            f"({live_fill}× @ {limit_p}¢ · هزینه ${c_mkr:.2f} · بدون TP تا تسویه ۱۷:۰۰)."
                                        )
                                        rep_changed = True
                                    elif live_fill == 0 and (
                                        st_low in ("canceled", "cancelled") or (live_rem == 0 and st_low != "")
                                    ):
                                        if not is_past_cancel_after and not market_settled_now:
                                            if _try_adopt_live_replacement_pullback_order(
                                                lg,
                                                side_str=side,
                                                cancel_et_val=cancel_et_str,
                                                force_fresh=True,
                                            ):
                                                rep_changed = True
                                                continue
                                        lg["requested_contracts"] = req_cnt
                                        lg["filled_contracts"] = 0
                                        lg["remaining_contracts"] = 0
                                        lg["canceled_contracts"] = req_cnt
                                        lg["contracts"] = 0
                                        lg["runner_contracts"] = 0
                                        lg["fee_dollars"] = 0.0
                                        lg["total_cost_usd"] = 0.0
                                        lg["committed_cost_usd"] = 0.0
                                        lg["max_payout_usd"] = 0.0
                                        lg["payout_usd"] = 0.0
                                        lg["realized_pnl_usd"] = 0.0
                                        lg["unrealized_pnl_usd"] = 0.0
                                        lg["order_status"] = "CANCELED"
                                        lg["leg_status"] = "CANCELED"
                                        lg["order_status_label"] = _format_leg2_pullback_status_label(lg)
                                        lg["exited_at"] = now_iso
                                        rep_changed = True
                                        continue
                                    elif live_fill > 0 and live_rem > 0:
                                        f_mkr = round(compute_kalshi_maker_fee_dollars(live_fill, p2_d), 2)
                                        c_mkr = round(live_fill * p2_d + f_mkr, 2)
                                        rem_c = round(
                                            live_rem * p2_d + compute_kalshi_maker_fee_dollars(live_rem, p2_d),
                                            2,
                                        )
                                        lg["requested_contracts"] = req_cnt
                                        lg["filled_contracts"] = live_fill
                                        lg["maker_filled_contracts"] = live_fill
                                        lg["remaining_contracts"] = live_rem
                                        lg["contracts"] = live_fill
                                        lg["runner_contracts"] = live_fill
                                        lg["fee_dollars"] = f_mkr
                                        lg["total_cost_usd"] = c_mkr
                                        lg["committed_cost_usd"] = rem_c
                                        lg["max_payout_usd"] = round(float(live_fill), 2)
                                        lg["order_status"] = "PARTIAL"
                                        lg["leg_status"] = "PARTIAL"
                                        lg["order_status_label"] = _format_leg2_pullback_status_label(lg)
                                        l_status = "PARTIAL"
                                        ord_status = "PARTIAL"
                                        rep_changed = True
                            except Exception:
                                pass
                        elif exec_mode == "DRY_RUN" and not market_settled_now and not is_past_cancel_after:
                            if cur_ask is not None and float(cur_ask) <= float(limit_p) + 1e-9:
                                f_mkr = round(compute_kalshi_maker_fee_dollars(req_cnt, p2_d), 2)
                                c_mkr = round(req_cnt * p2_d + f_mkr, 2)
                                lg["requested_contracts"] = req_cnt
                                lg["filled_contracts"] = req_cnt
                                lg["maker_filled_contracts"] = req_cnt
                                lg["remaining_contracts"] = 0
                                lg["canceled_contracts"] = 0
                                lg["contracts"] = req_cnt
                                lg["runner_contracts"] = req_cnt
                                lg["fee_dollars"] = f_mkr
                                lg["total_cost_usd"] = c_mkr
                                lg["committed_cost_usd"] = 0.0
                                lg["max_payout_usd"] = round(float(req_cnt), 2)
                                lg["auto_tp_cents"] = None
                                lg["tp_sell_contracts"] = 0
                                lg["hold_to_settlement"] = True
                                lg["order_status"] = "FILLED"
                                lg["leg_status"] = "OPEN"
                                lg["order_status_label"] = _format_leg2_pullback_status_label(lg)
                                l_status = "OPEN"
                                ord_status = "FILLED"
                                if oid in paper_by_id:
                                    pt = paper_by_id[oid]
                                    pt["status"] = "open"
                                    pt["order_status"] = "FILLED"
                                    pt["filled_count"] = req_cnt
                                    pt["remaining_count"] = 0
                                    pt["fee_dollars"] = f_mkr
                                    pt["total_cost_usd"] = c_mkr
                                    pt["committed_cost_usd"] = 0.0
                                    paper_changed = True
                                rep.setdefault("decision_log", []).append(
                                    f"[{now_et_str}] سفارش لیمیت پولبک پله ۲ ({tkr}) در پولبک بازار "
                                    f"({float(cur_ask):.0f}¢ ≤ {limit_p}¢) پر شد ({req_cnt}× · هزینه ${c_mkr:.2f} · بدون TP)."
                                )
                                rep_changed = True

                        # 0.B) 11:30 ET Auto-Expiry (or Market Settled While Still RESTING/PARTIAL)
                        if (
                            l_status in ("RESTING", "PARTIAL") or ord_status in ("RESTING", "PARTIAL")
                        ) and (is_past_cancel_after or market_settled_now):
                            if not is_silver_series_ticker(
                                tkr, extra_allowed_prefixes=prefixes
                            ) or is_forbidden_foreign_client_order_id(str(lg.get("client_order_id") or "")):
                                continue
                            c_info = self.kalshi_manager.safe_cancel_order_and_read_fills(
                                oid,
                                market_ticker=tkr,
                                previous_filled=prev_filled,
                            )
                            if c_info["cancel_ok"] or market_settled_now:
                                final_k = min(req_cnt, max(0, int(c_info["final_filled_count"])))
                                unfilled_k = max(0, req_cnt - final_k)
                                exp_lbl = cancel_et_str or DUAL_P2_CANCEL_AFTER_ET

                                if oid in paper_by_id:
                                    pt = paper_by_id[oid]
                                    if final_k == 0:
                                        pt["status"] = "canceled"
                                        pt["outcome"] = "CANCELED"
                                        pt["order_status"] = "CANCELED"
                                        pt["filled_count"] = 0
                                        pt["remaining_count"] = 0
                                        pt["fee_dollars"] = 0.0
                                        pt["total_cost_usd"] = 0.0
                                        pt["committed_cost_usd"] = 0.0
                                        pt["payout_usd"] = 0.0
                                        pt["pnl_usd"] = 0.0
                                    else:
                                        f_mkr = round(compute_kalshi_maker_fee_dollars(final_k, p2_d), 2)
                                        c_mkr = round(final_k * p2_d + f_mkr, 2)
                                        pt["status"] = "open"
                                        pt["order_status"] = "FILLED"
                                        pt["count"] = final_k
                                        pt["filled_count"] = final_k
                                        pt["remaining_count"] = 0
                                        pt["fee_dollars"] = f_mkr
                                        pt["total_cost_usd"] = c_mkr
                                        pt["committed_cost_usd"] = 0.0
                                    paper_changed = True

                                if final_k == 0:
                                    lg["requested_contracts"] = req_cnt
                                    lg["filled_contracts"] = 0
                                    lg["remaining_contracts"] = 0
                                    lg["canceled_contracts"] = req_cnt
                                    lg["contracts"] = 0
                                    lg["runner_contracts"] = 0
                                    lg["fee_dollars"] = 0.0
                                    lg["total_cost_usd"] = 0.0
                                    lg["committed_cost_usd"] = 0.0
                                    lg["max_payout_usd"] = 0.0
                                    lg["payout_usd"] = 0.0
                                    lg["realized_pnl_usd"] = 0.0
                                    lg["unrealized_pnl_usd"] = 0.0
                                    lg["order_status"] = "CANCELED"
                                    lg["leg_status"] = "CANCELED"
                                    lg["order_status_label"] = _format_leg2_pullback_status_label(lg)
                                    lg["exited_at"] = now_iso
                                    rep.setdefault("decision_log", []).append(
                                        f"[{now_et_str}] انقضای خودکار ساعت {exp_lbl} ET پله ۲ ({tkr}): "
                                        f"سفارش لیمیت {limit_p}¢ پر نشد و لغو گردید "
                                        "(۰ قرارداد پرشده · هزینه و زیان بخش لغوشده: $0.00)."
                                    )
                                    rep_changed = True
                                    continue
                                else:
                                    f_mkr = round(compute_kalshi_maker_fee_dollars(final_k, p2_d), 2)
                                    c_mkr = round(final_k * p2_d + f_mkr, 2)
                                    lg["requested_contracts"] = req_cnt
                                    lg["filled_contracts"] = final_k
                                    lg["maker_filled_contracts"] = final_k
                                    lg["remaining_contracts"] = 0
                                    lg["canceled_contracts"] = unfilled_k
                                    lg["contracts"] = final_k
                                    lg["runner_contracts"] = final_k
                                    lg["fee_dollars"] = f_mkr
                                    lg["total_cost_usd"] = c_mkr
                                    lg["committed_cost_usd"] = 0.0
                                    lg["max_payout_usd"] = round(float(final_k), 2)
                                    lg["auto_tp_cents"] = None
                                    lg["tp_sell_contracts"] = 0
                                    lg["hold_to_settlement"] = True
                                    lg["order_status"] = "FILLED"
                                    lg["leg_status"] = "OPEN"
                                    lg["order_status_label"] = _format_leg2_pullback_status_label(lg)
                                    l_status = "OPEN"
                                    ord_status = "FILLED"
                                    rep.setdefault("decision_log", []).append(
                                        f"[{now_et_str}] انقضای ساعت {exp_lbl} ET پله ۲ ({tkr}): "
                                        f"{final_k} قرارداد پرشده تایید شد (${c_mkr:.2f}) و "
                                        f"{unfilled_k} قرارداد پرنشده با هزینه $0.00 لغو گردید."
                                    )
                                    rep_changed = True

                        # If still RESTING with 0 fills before 11:30 ET: keep cost/fee/PnL strictly at $0.00!
                        cur_filled_after_sync = int(
                            lg["filled_contracts"]
                            if lg.get("filled_contracts") is not None
                            else (0 if l_status == "RESTING" else int(lg.get("contracts") or 0))
                        )
                        if cur_filled_after_sync == 0:
                            if (
                                lg.get("unrealized_pnl_usd") != 0.0
                                or lg.get("total_cost_usd") != 0.0
                                or lg.get("fee_dollars") != 0.0
                            ):
                                lg["unrealized_pnl_usd"] = 0.0
                                lg["total_cost_usd"] = 0.0
                                lg["fee_dollars"] = 0.0
                                rep_changed = True
                            new_lbl = _format_leg2_pullback_status_label(lg)
                            if lg.get("order_status_label") != new_lbl:
                                lg["order_status_label"] = new_lbl
                                rep_changed = True
                            continue

                    cnt = (
                        int(lg["filled_contracts"])
                        if lg.get("filled_contracts") is not None
                        else max(1, int(lg.get("contracts") or 1))
                    )
                    if cnt <= 0:
                        continue
                    cost_usd = _clean_num(lg.get("total_cost_usd"), 0.0, 2)
                    tp_cents = lg.get("auto_tp_cents")
                    raw_tp_sell = lg.get("tp_sell_contracts")
                    if raw_tp_sell is not None:
                        tp_sell_cnt = min(cnt, max(0, int(raw_tp_sell)))
                    else:
                        tp_sell_cnt = cnt if tp_cents is not None else 0
                    runner_cnt = max(0, cnt - tp_sell_cnt)
                    freeroll_already_hit = bool(lg.get("freeroll_tp_filled", False))

                    # 1) Check Legacy Auto-TP / Free-Roll Hit (only for legacy records with `auto_tp_cents` set)
                    tp_triggered = False
                    if (
                        not freeroll_already_hit
                        and tp_sell_cnt >= 1
                        and tp_cents is not None
                        and int(tp_cents) > int(lg.get("entry_price_cents") or 0)
                    ):
                        tp_int = int(tp_cents)
                        if exec_mode == "DRY_RUN":
                            if mkt_result not in ("yes", "no") and cur_bid is not None and cur_bid >= float(tp_int):
                                tp_triggered = True
                        elif exec_mode == "LIVE":
                            tp_oid = str(lg.get("auto_tp_order_id") or "")
                            live_pos = live_positions_by_ticker.get(tkr)
                            live_rem_qty = abs(int(round(float(live_pos.get("contracts") or 0)))) if live_pos else 0
                            pos_matches_after_tp = (tkr not in live_positions_by_ticker) or (live_rem_qty <= runner_cnt)
                            if tp_oid and live_resting_ids is not None:
                                if tp_oid not in live_resting_ids and mkt_result not in ("yes", "no"):
                                    order_confirmed: Optional[bool] = None
                                    try:
                                        ord_st = self.kalshi_manager.fetch_order_status(tp_oid, market_ticker=tkr)
                                        st_str = str(ord_st.get("status") or "").lower()
                                        f_cnt = int(ord_st.get("fill_count") or 0)
                                        if f_cnt >= tp_sell_cnt or st_str == "executed":
                                            order_confirmed = True
                                        elif st_str in ("canceled", "cancelled") and f_cnt == 0:
                                            order_confirmed = False
                                    except Exception:
                                        order_confirmed = None
                                    if order_confirmed is True or (order_confirmed is None and pos_matches_after_tp):
                                        tp_triggered = True
                            elif mkt_result not in ("yes", "no") and cur_bid is not None and cur_bid >= float(tp_int):
                                if pos_matches_after_tp and live_resting_ids is not None:
                                    tp_triggered = True

                        if tp_triggered:
                            exit_p_dollars = round(tp_int / 100.0, 4)
                            if runner_cnt == 0:
                                # Full-leg Auto-TP exit
                                exit_fee = compute_kalshi_maker_fee_dollars(cnt, exit_p_dollars)
                                gross_payout = round(cnt * exit_p_dollars, 2)
                                net_payout = round(gross_payout - exit_fee, 2)
                                realized_pnl = round(net_payout - cost_usd, 2)

                                lg["leg_status"] = "TP_HIT"
                                lg["exit_price_cents"] = float(tp_int)
                                lg["exit_fee_usd"] = round(exit_fee, 2)
                                lg["payout_usd"] = net_payout
                                lg["realized_pnl_usd"] = realized_pnl
                                lg["unrealized_pnl_usd"] = 0.0
                                lg["exited_at"] = now_iso
                                rep.setdefault("decision_log", []).append(
                                    f"[{now_et_str}] حد سود خودکار (Auto-TP) پایه {tkr} در قیمت {tp_int}¢ کامل نقد شد "
                                    f"({cnt} قرارداد · سود خالص پایه: ${realized_pnl:+.2f})."
                                )
                                rep_changed = True

                                p_oid = str(lg.get("order_id") or "")
                                if exec_mode == "DRY_RUN" and p_oid in paper_by_id:
                                    pt = paper_by_id[p_oid]
                                    if pt.get("status") in ("open", "resting"):
                                        pt["status"] = "settled"
                                        pt["outcome"] = "WIN" if realized_pnl >= 0 else "LOSS"
                                        pt["payout_usd"] = net_payout
                                        pt["pnl_usd"] = realized_pnl
                                        pt["settled_source"] = f"auto_tp_hit:{tp_int}c"
                                        pt["settled_at"] = now_iso
                                        paper_changed = True
                                continue
                            else:
                                # Partial Free-Roll TP hit: recover basket principal & keep `runner_cnt` free to 17:00 ET
                                partial_fee = compute_kalshi_maker_fee_dollars(tp_sell_cnt, exit_p_dollars)
                                partial_net_payout = round(round(tp_sell_cnt * exit_p_dollars, 2) - partial_fee, 2)
                                sold_cost_share = round(cost_usd * (tp_sell_cnt / cnt), 2)

                                lg["freeroll_tp_filled"] = True
                                lg["freeroll_tp_payout_usd"] = partial_net_payout
                                lg["freeroll_tp_fee_usd"] = round(partial_fee, 2)
                                lg["exit_price_cents"] = float(tp_int)
                                lg["exit_fee_usd"] = round(partial_fee, 2)
                                lg["realized_pnl_usd"] = round(partial_net_payout - sold_cost_share, 2)
                                lg["leg_status"] = "FREEROLL_RUNNER"
                                freeroll_already_hit = True
                                rep.setdefault("decision_log", []).append(
                                    f"[{now_et_str}] خروج Free-Roll پله ۱ ({tkr}) در {tp_int}¢ انجام شد: "
                                    f"{tp_sell_cnt} قرارداد نقد شد (${partial_net_payout:.2f} بازگشت سرمایه) و "
                                    f"{runner_cnt} قرارداد Runner بدون ریسک تا تسویه ۱۷:۰۰ نگهداری می‌شود."
                                )
                                rep_changed = True

                    # 2) Check 17:00 ET Settlement (strictly on filled contracts `cnt`, $0.00 exit fee)
                    won_yes: Optional[bool] = None
                    settle_gold_price: Optional[float] = mkt_exp_val

                    if mkt_result in ("yes", "no"):
                        won_yes = mkt_result == "yes"
                        if settle_gold_price is None and t_date in settled_map:
                            settle_gold_price = settled_map[t_date]
                    elif t_date and t_date in settled_map and settled_map[t_date] > 0:
                        settle_gold_price = round(float(settled_map[t_date]), 2)
                        st_type = str(lg.get("strike_type") or "greater").lower()
                        fl = lg.get("floor_strike")
                        cp = lg.get("cap_strike")
                        if fl is not None or cp is not None:
                            yw, _, _, _ = evaluate_strike_on_twins(
                                strike_type=st_type,
                                floor_strike=float(fl) if fl is not None else None,
                                cap_strike=float(cp) if cp is not None else None,
                                projected_closes=[settle_gold_price],
                            )
                            won_yes = bool(yw == 1)

                    if won_yes is not None:
                        user_won = (won_yes and side == "YES") or ((not won_yes) and side == "NO")
                        if freeroll_already_hit and runner_cnt > 0:
                            locked_payout = _clean_num(lg.get("freeroll_tp_payout_usd"), 0.0, 2)
                            locked_fee = _clean_num(lg.get("freeroll_tp_fee_usd"), 0.0, 2)
                            runner_payout = round(float(runner_cnt) if user_won else 0.0, 2)
                            payout = round(locked_payout + runner_payout, 2)
                            realized_pnl = round(payout - cost_usd, 2)
                            lg["leg_status"] = "SETTLED_WIN" if (user_won or realized_pnl >= 0) else "SETTLED_LOSS"
                            lg["exit_price_cents"] = 100.0 if user_won else float(lg.get("exit_price_cents") or 0.0)
                            lg["exit_fee_usd"] = locked_fee
                        else:
                            payout = round(float(cnt) if user_won else 0.0, 2)
                            realized_pnl = round(payout - cost_usd, 2)
                            lg["leg_status"] = "SETTLED_WIN" if user_won else "SETTLED_LOSS"
                            lg["exit_price_cents"] = 100.0 if user_won else 0.0
                            lg["exit_fee_usd"] = 0.0

                        lg["contracts"] = cnt
                        lg["payout_usd"] = payout
                        lg["realized_pnl_usd"] = realized_pnl
                        lg["unrealized_pnl_usd"] = 0.0
                        lg["settlement_gold_price"] = settle_gold_price
                        lg["exited_at"] = now_iso
                        if is_pullback_leg:
                            lg["order_status"] = "FILLED"
                            lg["order_status_label"] = _format_leg2_pullback_status_label(lg)
                        gold_px_txt = f" (تسویه آمازون AMZN: ${settle_gold_price:,.2f})" if settle_gold_price else ""
                        rep.setdefault("decision_log", []).append(
                            f"[{now_et_str}] تسویه نهایی ۱۷:۰۰ پایه {tkr} ({cnt} قرارداد پرشده · کارمزد خروج $0.00){gold_px_txt}: "
                            f"{'برنده ✓' if user_won else 'بازنده ✕'} (PnL پایه: ${realized_pnl:+.2f})."
                        )
                        rep_changed = True

                        p_oid = str(lg.get("order_id") or "")
                        if exec_mode == "DRY_RUN" and p_oid in paper_by_id:
                            pt = paper_by_id[p_oid]
                            if pt.get("status") in ("open", "resting"):
                                pt["status"] = "settled"
                                pt["outcome"] = "WIN" if realized_pnl >= 0 else "LOSS"
                                pt["payout_usd"] = payout
                                pt["pnl_usd"] = realized_pnl
                                pt["settled_source"] = (
                                    f"kalshi_finalized:{settle_gold_price or mkt_result}"
                                    if mkt_result in ("yes", "no")
                                    else f"excel_close:{settle_gold_price}"
                                )
                                pt["settled_at"] = now_iso
                                paper_changed = True
                        continue

                    # 3) Still OPEN / PARTIAL / FREEROLL_RUNNER -> update mark-to-market unrealized_pnl_usd on FILLED contracts only
                    if cur_bid is not None:
                        if freeroll_already_hit and runner_cnt > 0:
                            sold_cost_share = round(cost_usd * (tp_sell_cnt / cnt), 2)
                            rem_cost_share = round(cost_usd - sold_cost_share, 2)
                            mark_val = round(runner_cnt * (cur_bid / 100.0), 2)
                            unrl = round(mark_val - rem_cost_share, 2)
                        else:
                            mark_val = round(cnt * (cur_bid / 100.0), 2)
                            unrl = round(mark_val - cost_usd, 2)
                    else:
                        unrl = _clean_num(lg.get("unrealized_pnl_usd"), 0.0, 2)
                    if lg.get("unrealized_pnl_usd") != unrl:
                        lg["unrealized_pnl_usd"] = unrl
                        rep_changed = True

                # Recompute parent report aggregates
                was_closed = self._recompute_report_aggregates(rep, dt_now)
                if was_closed:
                    closed_now_cnt += 1
                    rep_changed = True
                    self._push_event(
                        "INFO",
                        f"پوزیشن {rep.get('event_ticker')} ({rep.get('target_date')}) بسته شد: "
                        f"{rep.get('status_label_fa')} · PnL=${_clean_num(rep.get('realized_pnl_usd')):+,.2f} "
                        f"({_clean_num(rep.get('roi_pct')):+.1f}%).",
                        now_utc=dt_now,
                        timeframe=rep.get("timeframe"),
                        target_date=rep.get("target_date"),
                        event_ticker=rep.get("event_ticker"),
                    )

                if rep_changed:
                    rep["updated_at_utc"] = now_iso
                    rep["updated_at_et"] = now_et_str
                    updated_cnt += 1

            if paper_changed:
                self.kalshi_manager._save_paper_trades(paper_trades)
            if updated_cnt > 0:
                self._save_reports(reports)

            return {
                "checked_open_reports": checked_open,
                "updated_reports": updated_cnt,
                "closed_now": closed_now_cnt,
            }

    @staticmethod
    def _recompute_report_aggregates(rep: Dict[str, Any], dt_now: datetime.datetime) -> bool:
        legs = rep.get("legs") or []
        if not legs:
            return False

        def _leg_filled_contracts(lg_item: Dict[str, Any]) -> int:
            if lg_item.get("filled_contracts") is not None:
                return max(0, int(lg_item.get("filled_contracts") or 0))
            if str(lg_item.get("leg_status") or "").upper() == "CANCELED":
                return 0
            return max(0, int(lg_item.get("contracts") or 0))

        total_contracts = sum(_leg_filled_contracts(lg) for lg in legs)
        resting_contracts = sum(
            max(0, int(lg.get("remaining_contracts") or 0))
            for lg in legs
            if str(lg.get("leg_status") or "").upper() in ("RESTING", "PARTIAL")
        )
        committed_resting_cost = round(
            sum(
                _clean_num(lg.get("committed_cost_usd"), 0.0, 2)
                for lg in legs
                if str(lg.get("leg_status") or "").upper() in ("RESTING", "PARTIAL")
            ),
            2,
        )
        total_cost = round(sum(_clean_num(lg.get("total_cost_usd"), 0.0, 2) for lg in legs), 2)
        total_fee = round(
            sum(
                _clean_num(lg.get("fee_dollars"), 0.0, 2) + _clean_num(lg.get("exit_fee_usd"), 0.0, 2)
                for lg in legs
            ),
            2,
        )
        open_legs = [
            lg
            for lg in legs
            if str(lg.get("leg_status") or "OPEN").upper() in ("OPEN", "RESTING", "PARTIAL", "FREEROLL_RUNNER")
        ]
        closed_legs = [
            lg
            for lg in legs
            if str(lg.get("leg_status") or "").upper() in ("TP_HIT", "SETTLED_WIN", "SETTLED_LOSS")
        ]

        locked_proceeds_on_open = sum(
            _clean_num(lg.get("freeroll_tp_payout_usd"), 0.0, 2)
            for lg in open_legs
            if lg.get("freeroll_tp_filled")
        )
        raw_open_cost = sum(_clean_num(lg.get("total_cost_usd"), 0.0, 2) for lg in open_legs)
        open_exp = round(max(0.0, raw_open_cost - locked_proceeds_on_open), 2)
        unrealized = round(sum(_clean_num(lg.get("unrealized_pnl_usd"), 0.0, 2) for lg in open_legs), 2)
        partial_realized_open = sum(
            _clean_num(lg.get("realized_pnl_usd"), 0.0, 2)
            for lg in open_legs
            if lg.get("freeroll_tp_filled") and lg.get("realized_pnl_usd") is not None
        )
        realized_sum = round(
            sum(_clean_num(lg.get("realized_pnl_usd"), 0.0, 2) for lg in closed_legs) + partial_realized_open,
            2,
        )

        rep["total_contracts"] = total_contracts
        rep["resting_contracts"] = resting_contracts
        rep["committed_resting_cost_usd"] = committed_resting_cost
        rep["total_cost_usd"] = total_cost
        rep["total_fee_usd"] = total_fee
        rep["open_exposure_usd"] = open_exp
        rep["unrealized_pnl_usd"] = unrealized

        settle_prices = [
            lg.get("settlement_gold_price")
            for lg in legs
            if lg.get("settlement_gold_price") is not None
        ]
        if settle_prices:
            rep["settlement_gold_price"] = _clean_opt_num(settle_prices[-1], 2)

        prev_status = str(rep.get("status") or "OPEN")
        if len(open_legs) == 0 and len(closed_legs) > 0:
            rep["realized_pnl_usd"] = realized_sum
            rep["net_pnl_usd"] = realized_sum
            rep["roi_pct"] = round((realized_sum / total_cost) * 100.0, 2) if total_cost > 0 else 0.0
            all_tp = all(str(lg.get("leg_status")).upper() == "TP_HIT" for lg in closed_legs)
            any_tp = any(
                str(lg.get("leg_status")).upper() == "TP_HIT" or bool(lg.get("freeroll_tp_filled"))
                for lg in closed_legs
            )
            if all_tp:
                new_status = "TP_HIT"
                reason_fa = "نقدشده کامل توسط حد سود هوشمند (Auto-TP ✓)"
            elif realized_sum >= 0:
                new_status = "SETTLED_WIN"
                reason_fa = (
                    "تسویه برنده ساعت ۱۷:۰۰ (به همراه بازگشت اصل سرمایه با خروج Free-Roll ✓)"
                    if any_tp
                    else "تسویه برنده قرارداد در ساعت ۱۷:۰۰ نیویورک ✓"
                )
            else:
                new_status = "SETTLED_LOSS"
                reason_fa = "تسویه بازنده قرارداد در ساعت ۱۷:۰۰ نیویورک"

            rep["status"] = new_status
            rep["status_label_fa"] = STATUS_LABELS_FA[new_status]
            rep["exit_reason_fa"] = reason_fa
            rep["is_locked_final"] = True
            if not rep.get("closed_at_utc"):
                rep["closed_at_utc"] = dt_now.isoformat()
                rep["closed_at_et"] = _format_et_str(dt_now)
            return prev_status in ("OPEN", "FREEROLL_RUNNER")
        else:
            has_any_realized = bool(closed_legs) or any(lg.get("freeroll_tp_filled") for lg in open_legs)
            rep["realized_pnl_usd"] = realized_sum if has_any_realized else None
            net_now = round(realized_sum + unrealized, 2)
            rep["net_pnl_usd"] = net_now
            rep["roi_pct"] = round((net_now / total_cost) * 100.0, 2) if total_cost > 0 else 0.0
            if any(bool(lg.get("freeroll_tp_filled")) for lg in legs):
                rep["status"] = "FREEROLL_RUNNER"
                rep["status_label_fa"] = STATUS_LABELS_FA["FREEROLL_RUNNER"]
                rep["exit_reason_fa"] = "اصل سرمایه با Free-Roll نقد شد · Runner آزاد تا تسویه ۱۷:۰۰"
            return False

    # ---- Step B: Discover Active Open Kalshi Event & Matched PENDING Dataset Target ----
    def _compute_target_entry_window_et(
        self,
        *,
        timeframe: str,
        target_date: str,
        cfg: Dict[str, Any],
        settlement_date: Optional[str] = None,
        prof: Optional[Dict[str, Any]] = None,
        pq_path: Optional[Path] = None,
    ) -> Tuple[datetime.datetime, datetime.datetime]:
        """
        Build full timezone-aware `America/New_York` entry window datetimes `(start_dt, cutoff_dt)`
        anchored strictly on `target_date` for DAILY contracts (and `[week_start_date, settlement_date]`
        for WEEKLY contracts) so T-1 evening sessions never evaluate as past T's 15:45 ET cutoff.
        """
        _, start_mins = _parse_hhmm_minutes(cfg["entry_window_start_et"], "start")
        _, cutoff_mins = _parse_hhmm_minutes(cfg["entry_window_cutoff_et"], "cutoff")
        sh, sm = divmod(start_mins, 60)
        ch, cm = divmod(cutoff_mins, 60)

        tf = "weekly" if str(timeframe or "daily").strip().lower() == "weekly" else "daily"
        t_date = datetime.date.fromisoformat(str(target_date).strip())

        if tf == "weekly":
            start_d = t_date - datetime.timedelta(days=t_date.weekday())
            end_d = t_date
            if settlement_date:
                try:
                    end_d = datetime.date.fromisoformat(str(settlement_date).strip())
                except ValueError:
                    end_d = t_date
            if prof is not None and pq_path is not None:
                try:
                    audit = self.engine.get_dataset_audit(prof["id"], pq_path)
                    wk_row = next(
                        (
                            w
                            for w in (audit.get("weekly_dates") or [])
                            if str(w.get("date") or "") == str(target_date).strip()
                        ),
                        None,
                    )
                    if wk_row:
                        ws_raw = str(wk_row.get("week_start_date") or "").strip()
                        we_raw = str(wk_row.get("week_end_date") or "").strip()
                        if ws_raw:
                            start_d = datetime.date.fromisoformat(ws_raw)
                        if not settlement_date and we_raw:
                            end_d = datetime.date.fromisoformat(we_raw)
                except Exception:
                    pass
            if start_d > end_d:
                start_d = end_d
        else:
            start_d = t_date
            end_d = t_date

        eff_start_d = (
            start_d - datetime.timedelta(days=1)
            if start_mins > cutoff_mins
            else start_d
        )
        target_window_start_dt = datetime.datetime(
            eff_start_d.year, eff_start_d.month, eff_start_d.day, sh, sm, 0, tzinfo=NY_TZ
        )
        target_window_cutoff_dt = datetime.datetime(
            end_d.year, end_d.month, end_d.day, ch, cm, 0, tzinfo=NY_TZ
        )
        return target_window_start_dt, target_window_cutoff_dt

    def _discover_open_event_and_pending_target(
        self,
        *,
        prof: Dict[str, Any],
        pq_path: Path,
        timeframe: str,
        now_utc: datetime.datetime,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str], Optional[str]]:
        """
        Find the live open Kalshi event for `timeframe` (`KXSILVERD` for daily, `KXSILVERW` for weekly)
        and match it strictly to an unsettled `PENDING` row in the Parquet dataset.
        Uses the shared `kalshi_manager` public cache (with automatic last-good board fallback on HTTP 429).
        Never runs on settled events or mismatched dates.
        Returns `(open_event_dict, matched_pending_target_date, skip_note)`.
        """
        tf = "weekly" if timeframe == "weekly" else "daily"
        raw_d = str(prof.get("kalshi_daily_series") or DAILY_SERIES_TICKER).strip().upper()
        raw_w = str(prof.get("kalshi_weekly_series") or WEEKLY_SERIES_TICKER).strip().upper()
        d_series = raw_d if is_silver_series_ticker(raw_d, extra_allowed_prefixes=[raw_d]) else DAILY_SERIES_TICKER
        w_series = raw_w if is_silver_series_ticker(raw_w, extra_allowed_prefixes=[raw_w]) else WEEKLY_SERIES_TICKER
        audit = self.engine.get_dataset_audit(prof["id"], pq_path)

        series_to_check = [w_series] if tf == "weekly" else [d_series, w_series]
        open_events_by_tkr: Dict[str, Dict[str, Any]] = {}
        fetch_errors: List[str] = []

        for s_tkr in series_to_check:
            if not s_tkr:
                continue
            try:
                res = self.kalshi_manager._cached_public_get(
                    cache_key=f"mkts_open:{s_tkr}",
                    endpoint_path="/markets",
                    params={"series_ticker": s_tkr, "status": "open", "limit": 200},
                    force_refresh=False,
                )
            except Exception as exc:
                fetch_errors.append(f"{s_tkr}: {exc}")
                continue

            for raw_m in res.get("markets") or []:
                nm = self.kalshi_manager._normalize_market_dict(raw_m, series_ticker=s_tkr)
                if not nm.get("is_tradable"):
                    continue
                ev_tkr = nm.get("event_ticker") or ""
                if not ev_tkr:
                    continue
                if ev_tkr not in open_events_by_tkr:
                    open_events_by_tkr[ev_tkr] = {
                        "event_ticker": ev_tkr,
                        "series_ticker": s_tkr,
                        "settlement_date": nm.get("settlement_date"),
                        "settlement_time_et": nm.get("settlement_time_et"),
                        "markets": [],
                    }
                open_events_by_tkr[ev_tkr]["markets"].append(nm)

            # Enrich settlement_date & settlement_time_et (including early holiday closes like 13:45 EST) from /events
            try:
                ev_res = self.kalshi_manager._cached_public_get(
                    cache_key=f"events:{s_tkr}",
                    endpoint_path="/events",
                    params={"series_ticker": s_tkr, "limit": 25},
                    force_refresh=False,
                )
                for ev in ev_res.get("events") or []:
                    ev_tkr = str(ev.get("event_ticker") or "")
                    if ev_tkr in open_events_by_tkr:
                        ny_d, ny_t = extract_ny_settlement_date_and_time(ev, event_ticker=ev_tkr)
                        if ny_d:
                            open_events_by_tkr[ev_tkr]["settlement_date"] = ny_d
                        if ny_t:
                            open_events_by_tkr[ev_tkr]["settlement_time_et"] = ny_t
            except Exception:
                pass

        if not open_events_by_tkr:
            if fetch_errors:
                return (
                    None,
                    None,
                    f"MARKET_DATA_UNAVAILABLE: خطای موقت در دریافت تابلوی کالشی ({' | '.join(fetch_errors)})",
                )
            return None, None, f"هیچ رویداد باز فعالی در کالشی برای افق {tf.upper()} یافت نشد."

        candidates = sorted(
            open_events_by_tkr.values(),
            key=lambda e: (e.get("settlement_date") or "9999-99-99", e["event_ticker"]),
        )

        if tf == "daily":
            pending_daily_dates = {
                str(d["date"])
                for d in (audit.get("dates") or [])
                if str(d.get("actual_dir") or "").upper() == "PENDING"
            }
            # Prefer KXSILVERD exact PENDING match first, then Friday final-24h KXSILVERW
            ordered_daily = sorted(
                candidates,
                key=lambda e: (
                    0 if e["series_ticker"] == d_series else 1,
                    e.get("settlement_date") or "9999-99-99",
                ),
            )
            for ev in ordered_daily:
                sd = str(ev.get("settlement_date") or "")
                if not sd or sd not in pending_daily_dates:
                    continue
                if ev["series_ticker"] == w_series:
                    ok_24h, _ = KalshiTradingManager.is_weekly_contract_allowed_in_daily_mode(
                        sd, sd, now_utc=now_utc
                    )
                    if not ok_24h:
                        continue
                return ev, sd, None
            return (
                None,
                None,
                "رویداد باز روزانه منطبق با تاریخ PENDING دیتاست (یا در پنجره ۲۴ساعته مجاز) یافت نشد.",
            )

        # WEEKLY mode: match open KXSILVERW settlement_date to PENDING weekly row (`week_start_date <= sd <= week_end_date`)
        pending_weeks = [
            w
            for w in (audit.get("weekly_dates") or [])
            if str(w.get("actual_dir") or "").upper() == "PENDING"
        ]
        for ev in candidates:
            if ev["series_ticker"] != w_series:
                continue
            sd = str(ev.get("settlement_date") or "")
            if not sd:
                continue
            exact_w = next((w for w in pending_weeks if str(w.get("date")) == sd), None)
            if exact_w:
                return ev, str(exact_w["date"]), None
            range_w = next(
                (
                    w
                    for w in pending_weeks
                    if str(w.get("week_start_date") or "") <= sd <= str(w.get("week_end_date") or "")
                ),
                None,
            )
            if range_w:
                return ev, str(range_w["date"]), None

        return None, None, f"رویداد باز هفتگی {w_series} منطبق با هفته PENDING دیتاست یافت نشد."

    def _resolve_perp_session_window(
        self,
        *,
        dt_now: datetime.datetime,
        audit: Optional[Dict[str, Any]] = None,
        ignore_time_window: bool = False,
        poll_interval_sec: int = 60,
    ) -> Dict[str, Any]:
        """
        Deterministic `KXAMZNPERP` trading & evaluation window resolver in `America/New_York` (`ET`):
        - `KXAMZNPERP` trades Sunday `18:00 ET` through Friday `17:00 ET`.
        - Evaluation runs after `18:05 ET` Sunday–Thursday (for next trading day), at `09:35 ET` morning
          check Monday–Friday, and across periodic open-session ticks (`00:00..16:59 ET` Mon–Fri, `18:05..23:59 ET` Sun–Thu).
        - Strictly sends ZERO orders on full US market holidays, Saturday, Sunday `< 18:00 ET`, Friday `>= 17:00 ET`,
          or during the daily `17:00..18:04 ET` close/reopen stabilization buffer.
        """
        now_et_dt = dt_now.astimezone(NY_TZ)
        wd = now_et_dt.weekday()  # 0=Mon .. 4=Fri, 5=Sat, 6=Sun
        mins = now_et_dt.hour * 60 + now_et_dt.minute

        audit_dates_list: List[Dict[str, Any]] = list((audit or {}).get("dates") or [])
        audit_by_date: Dict[str, Dict[str, Any]] = {str(r.get("date")): r for r in audit_dates_list if r.get("date")}
        min_audit_d = str((audit or {}).get("min_date") or (audit_dates_list[0]["date"] if audit_dates_list else ""))
        max_audit_d = str((audit or {}).get("max_date") or (audit_dates_list[-1]["date"] if audit_dates_list else ""))

        def _is_full_market_holiday(d_obj: datetime.date) -> bool:
            if d_obj.weekday() >= 5:
                return False
            d_iso = d_obj.isoformat()
            if audit_by_date:
                row_meta = audit_by_date.get(d_iso)
                if row_meta is not None:
                    act_d = str(row_meta.get("actual_dir") or "").strip().upper()
                    if act_d in ("UP", "DOWN"):
                        return False
                    return bool(is_us_cme_holiday_candidate(d_obj))
                if min_audit_d and max_audit_d and (min_audit_d <= d_iso <= max_audit_d):
                    return True
            return bool(is_us_cme_holiday_candidate(d_obj))

        market_open = False
        in_eval_window = False
        skip_action: Optional[str] = None
        if wd == 5:
            active_date_obj = now_et_dt.date() + datetime.timedelta(days=2)
            window_slot = "WEEKEND_CLOSED_SATURDAY"
            skip_action = "MARKET_CLOSED_WEEKEND"
            reason_fa = "بازار پرپ KXAMZNPERP در روز شنبه بسته است (بازگشایی یکشنبه ۱۸:۰۰ ET)."
        elif wd == 6 and mins < 18 * 60:
            active_date_obj = now_et_dt.date() + datetime.timedelta(days=1)
            window_slot = "WEEKEND_PRE_1800_ET"
            skip_action = "MARKET_CLOSED_WEEKEND"
            reason_fa = "بازار پرپ KXAMZNPERP تا ساعت ۱۸:۰۰ ET یکشنبه بسته است."
        elif wd == 4 and mins >= 17 * 60:
            active_date_obj = now_et_dt.date() + datetime.timedelta(days=3)
            window_slot = "WEEKEND_CLOSED_FRI_1700_ET"
            skip_action = "MARKET_CLOSED_WEEKEND"
            reason_fa = "سشن هفتگی KXAMZNPERP در ساعت ۱۷:۰۰ ET جمعه پایان یافته است (بازگشایی یکشنبه ۱۸:۰۰ ET)."
        elif wd == 6 and mins < 18 * 60 + 5:
            market_open = True
            active_date_obj = now_et_dt.date() + datetime.timedelta(days=1)
            window_slot = "OPEN_STABILIZATION_1800_1805_ET"
            skip_action = "WAITING_FOR_1805_ET"
            reason_fa = "سشن یکشنبه ۱۸:۰۰ ET باز شد؛ در انتظار تثبیت مظنه تا ۱۸:۰۵ ET."
        elif wd in (0, 1, 2, 3) and (17 * 60 <= mins < 18 * 60 + 5):
            market_open = bool(mins >= 18 * 60)
            active_date_obj = now_et_dt.date() + datetime.timedelta(days=1)
            window_slot = "DAILY_ROLLOVER_1700_1805_ET"
            skip_action = "WAITING_FOR_1805_ET"
            reason_fa = "وقفه تسویه روزانه ۱۷:۰۰ تا بازگشایی سشن جدید ۱۸:۰۵ ET."
        elif wd in (6, 0, 1, 2, 3) and mins >= 18 * 60 + 5:
            market_open = True
            in_eval_window = True
            active_date_obj = now_et_dt.date() + datetime.timedelta(days=1)
            window_slot = "EVENING_OPEN_1805_ET" if mins < 19 * 60 else "EVENING_PERIODIC_MONITOR_ET"
            reason_fa = f"سشن شبانه پس از ۱۸:۰۵ ET فعال برای روز معاملاتی {active_date_obj.isoformat()}."
        else:
            market_open = True
            in_eval_window = True
            active_date_obj = now_et_dt.date()
            window_slot = "MORNING_CHECK_0935_ET" if (9 * 60 + 35 <= mins < 10 * 60 + 15) else "PERIODIC_MONITOR_ET"
            reason_fa = (
                "پنجره بررسی صبح بازار ۰۹:۳۵ ET فعال است."
                if window_slot == "MORNING_CHECK_0935_ET"
                else "چرخه نظارتی دوره‌ای سشن روزانه KXAMZNPERP فعال است."
            )

        is_holiday = _is_full_market_holiday(active_date_obj)
        if is_holiday:
            in_eval_window = False
            skip_action = "SKIP_MARKET_HOLIDAY"
            reason_fa = (
                f"روز تعطیل کامل بورس آمریکا ({active_date_obj.isoformat()})؛ "
                f"هیچ سفارشی روی {PERP_MARKET_TICKER} ارسال نمی‌شود."
            )

        active_date_iso = active_date_obj.isoformat()
        can_evaluate = bool(ignore_time_window or (market_open and in_eval_window and not is_holiday))
        eval_target_date = active_date_iso
        if ignore_time_window and (not market_open or is_holiday or (audit_by_date and active_date_iso not in audit_by_date)):
            if not is_holiday and (not audit_by_date or active_date_iso in audit_by_date):
                eval_target_date = active_date_iso
            else:
                eval_target_date = str(
                    (audit or {}).get("first_pending_date")
                    or (audit or {}).get("last_settled_date")
                    or active_date_iso
                )

        if in_eval_window and not is_holiday:
            next_dt_utc = dt_now + datetime.timedelta(seconds=max(5, int(poll_interval_sec or 60)))
        else:
            next_dt_utc = dt_now + datetime.timedelta(seconds=max(5, int(poll_interval_sec or 60)))
            for off_d in range(0, 8):
                cand_d = now_et_dt.date() + datetime.timedelta(days=off_d)
                if cand_d.weekday() not in (6, 0, 1, 2, 3):
                    continue
                cand_et = datetime.datetime(cand_d.year, cand_d.month, cand_d.day, 18, 5, 0, tzinfo=NY_TZ)
                if cand_et <= now_et_dt:
                    continue
                nxt_td = cand_d + datetime.timedelta(days=1)
                if _is_full_market_holiday(nxt_td):
                    continue
                next_dt_utc = cand_et.astimezone(datetime.timezone.utc)
                break

        return {
            "market_open": market_open,
            "in_eval_window": in_eval_window,
            "is_holiday": is_holiday,
            "can_evaluate": can_evaluate,
            "window_slot": window_slot,
            "skip_action": skip_action or "HOLD",
            "active_date": active_date_iso,
            "eval_target_date": eval_target_date,
            "reason_fa": reason_fa,
            "next_check_utc": next_dt_utc.isoformat(),
            "next_check_et": _format_et_str(next_dt_utc),
        }

    # ---- Full Synchronous Cycle (`run_once_sync` · 100% Unified on `KXAMZNPERP`) ----
    def run_once_sync(
        self,
        *,
        ignore_time_window: bool = False,
        reset_day_lock: bool = False,
        now_utc: Optional[datetime.datetime] = None,
        trigger_source: str = "SCHEDULER",
    ) -> Dict[str, Any]:
        with self._cycle_thread_lock:
            dt_now = now_utc or datetime.datetime.now(datetime.timezone.utc)
            now_iso = dt_now.isoformat()
            now_et_dt = dt_now.astimezone(NY_TZ)
            now_et_str = _format_et_str(dt_now)
            today_et_date = now_et_dt.strftime("%Y-%m-%d")

            cfg = self.get_config()
            poll_sec = max(5, int(cfg.get("poll_interval_sec") or 60))
            is_manual_run_now = trigger_source == "RUN_NOW"
            should_evaluate_entries = bool(cfg["enabled"]) or is_manual_run_now

            # Step 0: Autonomous 17:00 NY AMZN candle sync (17:05 / 17:20 / 18:00 ET slots + PRE_AUTOPILOT catch-up)
            price_sync_summary: Optional[Dict[str, Any]] = None
            if self.price_updater is not None:
                try:
                    ps_res = self.price_updater.maybe_run_scheduled_or_pre_autopilot(
                        now_utc=dt_now,
                        is_pre_autopilot=should_evaluate_entries,
                    )
                    if ps_res is not None:
                        price_sync_summary = ps_res
                        if ps_res.get("updated"):
                            self._push_event(
                                "INFO",
                                str(
                                    ps_res.get("message")
                                    or f"آپدیت خودکار قیمت AMZN انجام شد (تسویه تا {ps_res.get('latest_settled_date')})."
                                ),
                                now_utc=dt_now,
                            )
                except Exception as exc:
                    self._push_event(
                        "WARN",
                        f"هشدار در آپدیت خودکار قیمت روزانه AMZN (ادامه با دیتاست فعلی): {exc}",
                        now_utc=dt_now,
                    )

            # Step A: Always monitor & mark-to-market open positions
            reconcile_summary = self.reconcile_open_positions(now_utc=dt_now)
            self._finalize_expired_waiting_reports(dt_now, cfg=cfg)

            audit_opt: Optional[Dict[str, Any]] = None
            prof_opt: Optional[Dict[str, Any]] = None
            pq_opt: Optional[Path] = None
            try:
                prof_opt, pq_opt = self._resolve_active_profile_and_parquet()
                audit_opt = self.engine.get_dataset_audit(prof_opt["id"], pq_opt)
            except FileNotFoundError:
                prof_opt = None
                pq_opt = None

            sess = self._resolve_perp_session_window(
                dt_now=dt_now,
                audit=audit_opt,
                ignore_time_window=ignore_time_window,
                poll_interval_sec=poll_sec,
            )

            timeframe_outcomes: Dict[str, Any] = {}

            if not should_evaluate_entries:
                summary = {
                    "timestamp_utc": now_iso,
                    "timestamp_et": now_et_str,
                    "trigger_source": trigger_source,
                    "active_ticker": PERP_MARKET_TICKER,
                    "in_entry_window": bool(sess["in_eval_window"] and not sess["is_holiday"]),
                    "session_window": sess,
                    "price_sync": price_sync_summary,
                    "reconcile": reconcile_summary,
                    "entry_evaluated": False,
                    "reason": "اتوپایلوت KXAMZNPERP خاموش است (فقط پایش و همگام‌سازی انجام شد).",
                    "timeframes": timeframe_outcomes,
                }
                self._last_check_utc = now_iso
                self._last_check_et = now_et_str
                self._last_cycle_summary = summary
                return summary

            if prof_opt is None or pq_opt is None:
                summary = {
                    "timestamp_utc": now_iso,
                    "timestamp_et": now_et_str,
                    "trigger_source": trigger_source,
                    "active_ticker": PERP_MARKET_TICKER,
                    "in_entry_window": bool(sess["in_eval_window"] and not sess["is_holiday"]),
                    "session_window": sess,
                    "price_sync": price_sync_summary,
                    "reconcile": reconcile_summary,
                    "entry_evaluated": False,
                    "reason": "دیتابیس آمازون (AMZN) هنوز خالی است؛ لطفاً ابتدا فایل اکسل آمازون (.xlsx) را بارگذاری نمایید.",
                    "timeframes": timeframe_outcomes,
                }
                self._last_check_utc = now_iso
                self._last_check_et = now_et_str
                self._last_cycle_summary = summary
                return summary

            # Optional once-per-ET-day Read-Only Google Sheet sync (only when spreadsheet_url is configured!)
            if (
                cfg["auto_sync_sheets"]
                and self.sync_profile_fn is not None
                and bool(str(prof_opt.get("spreadsheet_url") or "").strip())
                and sess["can_evaluate"]
                and self._last_auto_sync_et_date != today_et_date
            ):
                self._last_auto_sync_et_date = today_et_date
                try:
                    sync_res = self.sync_profile_fn(prof_opt["id"])
                    if sync_res.get("synced"):
                        self._push_event(
                            "INFO",
                            f"همگام‌سازی خودکار Read-Only شیت اکسل برای روز {today_et_date} انجام شد.",
                            now_utc=dt_now,
                        )
                except Exception as exc:
                    self._push_event(
                        "WARN",
                        f"همگام‌سازی خودکار شیت رد شد (ادامه با آخرین Parquet معتبر): {exc}",
                        now_utc=dt_now,
                    )

            if not sess["can_evaluate"]:
                perp_skip = {
                    "ticker": PERP_MARKET_TICKER,
                    "action": sess["skip_action"],
                    "executed": False,
                    "active_date": sess["active_date"],
                    "window_slot": sess["window_slot"],
                    "is_holiday": sess["is_holiday"],
                    "market_open": sess["market_open"],
                    "message": sess["reason_fa"],
                }
                timeframe_outcomes["perp"] = perp_skip
                self._last_perp_telemetry = {
                    **(self._last_perp_telemetry or {}),
                    "active_date": sess["active_date"],
                    "window_slot": sess["window_slot"],
                    "market_open": sess["market_open"],
                    "in_eval_window": sess["in_eval_window"],
                    "is_holiday": sess["is_holiday"],
                    "last_scheduler_action": sess["skip_action"],
                    "last_scheduler_message_fa": sess["reason_fa"],
                    "last_scheduler_at_et": now_et_str,
                    "next_check_utc": sess["next_check_utc"],
                    "next_check_et": sess["next_check_et"],
                }
                summary = {
                    "timestamp_utc": now_iso,
                    "timestamp_et": now_et_str,
                    "trigger_source": trigger_source,
                    "active_ticker": PERP_MARKET_TICKER,
                    "in_entry_window": False,
                    "ignore_time_window": ignore_time_window,
                    "session_window": sess,
                    "price_sync": price_sync_summary,
                    "reconcile": reconcile_summary,
                    "entry_evaluated": False,
                    "reason": sess["reason_fa"],
                    "timeframes": timeframe_outcomes,
                }
                self._last_check_utc = now_iso
                self._last_check_et = now_et_str
                self._last_cycle_summary = summary
                return summary

            any_entry_evaluated = False
            try:
                perp_mode = str(cfg.get("execution_mode") or "DRY_RUN").strip().upper()
                perp_res = self.execute_perp_delta_rebalance(
                    profile_id=prof_opt["id"],
                    target_date=sess["eval_target_date"],
                    mode=perp_mode,
                    confirm_live=(perp_mode == "LIVE"),
                    preserve_aligned_hold=(not reset_day_lock),
                    trigger_source=trigger_source,
                    now_utc=dt_now,
                )
                pb_res = perp_res.get("playbook") or {}
                act_day_res = pb_res.get("active_day_plan") or {}
                d_plan_res = perp_res.get("delta_plan") or {}
                snap_res = perp_res.get("snapshot") or {}
                q_res = snap_res.get("quote") or {}
                cur_cnt_after = (
                    float(((snap_res.get("live_account") or {}).get("current_contracts")) or 0.0)
                    if perp_mode == "LIVE"
                    else float(((snap_res.get("paper_ledger") or {}).get("current_contracts")) or 0.0)
                )
                timeframe_outcomes["perp"] = {
                    "ticker": PERP_MARKET_TICKER,
                    "action": perp_res.get("action"),
                    "executed": bool(perp_res.get("executed")),
                    "active_date": act_day_res.get("date") or sess["eval_target_date"],
                    "window_slot": sess["window_slot"],
                    "pattern_code": pb_res.get("pattern_code"),
                    "category": pb_res.get("category"),
                    "category_label_fa": pb_res.get("category_label_fa"),
                    "target_position": act_day_res.get("target_position"),
                    "target_leverage": act_day_res.get("target_leverage"),
                    "current_contracts": cur_cnt_after,
                    "target_contracts": d_plan_res.get("target_contracts", act_day_res.get("target_contracts")),
                    "delta_contracts": d_plan_res.get("delta_contracts"),
                    "canceled_resting_ids": perp_res.get("canceled_resting_ids") or [],
                    "report_id": perp_res.get("report_id"),
                    "message": perp_res.get("message_fa"),
                }
                self._last_perp_telemetry = {
                    "ticker": PERP_MARKET_TICKER,
                    "strategy_id": PLAYBOOK_STRATEGY_ID,
                    "active_date": act_day_res.get("date") or sess["eval_target_date"],
                    "week_monday": snap_res.get("week_monday"),
                    "week_friday": snap_res.get("week_friday"),
                    "week_open_p0": snap_res.get("week_open_p0"),
                    "pattern_code": pb_res.get("pattern_code"),
                    "category": pb_res.get("category"),
                    "category_label_fa": pb_res.get("category_label_fa"),
                    "command": pb_res.get("command"),
                    "command_label_fa": pb_res.get("command_label_fa"),
                    "weekly_trend_dir": pb_res.get("weekly_trend_dir") or pb_res.get("weekly_tie_dir"),
                    "weekly_vote_ratio_label": pb_res.get("weekly_vote_ratio_label"),
                    "target_sign": act_day_res.get("target_sign"),
                    "target_position": act_day_res.get("target_position"),
                    "target_position_fa": act_day_res.get("target_position_fa"),
                    "target_leverage": act_day_res.get("target_leverage"),
                    "current_contracts": cur_cnt_after,
                    "target_contracts": d_plan_res.get("target_contracts", act_day_res.get("target_contracts")),
                    "delta_contracts": d_plan_res.get("delta_contracts"),
                    "share_price_usd": q_res.get("share_price_usd"),
                    "contract_price_usd": q_res.get("contract_mark_price"),
                    "base_budget_usd": snap_res.get("base_budget_usd"),
                    "block_mode": snap_res.get("block_mode"),
                    "zigzag_mode": snap_res.get("zigzag_mode"),
                    "window_slot": sess["window_slot"],
                    "market_open": sess["market_open"],
                    "in_eval_window": sess["in_eval_window"],
                    "is_holiday": sess["is_holiday"],
                    "last_scheduler_action": perp_res.get("action"),
                    "last_scheduler_executed": bool(perp_res.get("executed")),
                    "last_scheduler_message_fa": perp_res.get("message_fa"),
                    "last_scheduler_at_et": now_et_str,
                    "next_check_utc": sess["next_check_utc"],
                    "next_check_et": sess["next_check_et"],
                }
                any_entry_evaluated = True
            except Exception as exc:
                perp_err = f"خطا در تطبیق پوزیشن {PERP_MARKET_TICKER}: {exc}"
                timeframe_outcomes["perp"] = {
                    "ticker": PERP_MARKET_TICKER,
                    "action": "ERROR",
                    "executed": False,
                    "message": perp_err,
                }
                self._last_perp_telemetry = {
                    **(self._last_perp_telemetry or {}),
                    "last_scheduler_action": "ERROR",
                    "last_scheduler_executed": False,
                    "last_scheduler_message_fa": perp_err,
                    "last_scheduler_at_et": now_et_str,
                    "next_check_utc": sess["next_check_utc"],
                    "next_check_et": sess["next_check_et"],
                }
                self._push_event("ERROR", perp_err, now_utc=dt_now, timeframe="perp", event_ticker=PERP_MARKET_TICKER)

            summary = {
                "timestamp_utc": now_iso,
                "timestamp_et": now_et_str,
                "trigger_source": trigger_source,
                "active_ticker": PERP_MARKET_TICKER,
                "in_entry_window": bool(sess["in_eval_window"] and not sess["is_holiday"]),
                "ignore_time_window": ignore_time_window,
                "session_window": sess,
                "price_sync": price_sync_summary,
                "reconcile": reconcile_summary,
                "entry_evaluated": any_entry_evaluated,
                "timeframes": timeframe_outcomes,
            }
            if not any_entry_evaluated and timeframe_outcomes.get("perp", {}).get("message"):
                summary["reason"] = str(timeframe_outcomes["perp"]["message"])

            self._last_check_utc = now_iso
            self._last_check_et = now_et_str
            self._last_cycle_summary = summary
            return summary

    def _finalize_expired_waiting_reports(
        self,
        dt_now: datetime.datetime,
        cfg: Optional[Dict[str, Any]] = None,
    ) -> None:
        reports = self._load_reports()
        has_candidates = any(
            r.get("status") in WAITING_POSITION_STATUSES
            or (r.get("source") == "AUTOPILOT" and r.get("tranche_stage") == "TRANCHE_1_OPEN")
            for r in reports
        )
        if not has_candidates:
            return

        now_iso = dt_now.isoformat()
        now_et_dt = dt_now.astimezone(NY_TZ)
        now_et_str = _format_et_str(dt_now)
        eff_cfg = cfg or self.get_config()

        prof: Optional[Dict[str, Any]] = None
        pq_path: Optional[Path] = None
        try:
            prof, pq_path = self._resolve_active_profile_and_parquet()
        except Exception:
            pass

        reports_by_id = {str(r.get("report_id") or ""): r for r in reports if r.get("report_id")}
        changed = False

        for rep in reports:
            rep_status = str(rep.get("status") or "")
            is_waiting = rep_status in WAITING_POSITION_STATUSES
            is_open_t1 = (
                rep.get("source") == "AUTOPILOT"
                and rep.get("tranche_stage") == "TRANCHE_1_OPEN"
                and not is_waiting
            )
            if not (is_waiting or is_open_t1):
                continue

            rep_tdate = str(rep.get("target_date") or "").strip()
            if not rep_tdate:
                continue
            rep_tf = str(rep.get("timeframe") or "daily").strip().lower()
            ev_sd, _ = extract_ny_settlement_date_and_time(
                {}, event_ticker=str(rep.get("event_ticker") or "")
            )
            try:
                _, target_cutoff_dt = self._compute_target_entry_window_et(
                    timeframe=rep_tf,
                    target_date=rep_tdate,
                    cfg=eff_cfg,
                    settlement_date=ev_sd,
                    prof=prof,
                    pq_path=pq_path,
                )
            except Exception:
                continue

            # Strictly finalize ONLY when NY timestamp has truly passed target_date's cutoff datetime
            if now_et_dt <= target_cutoff_dt:
                continue

            cutoff_lbl = _format_et_str(target_cutoff_dt)
            if is_waiting:
                is_t2_rec = (
                    int(rep.get("tranche_number") or 1) == 2
                    or str(rep.get("idempotency_key") or "").endswith(":T2")
                    or bool(rep.get("parent_report_id"))
                )
                if rep_status == "WAITING_PULLBACK_ANTI_CHASE":
                    final_st = "T2_SKIPPED_ANTI_CHASE" if is_t2_rec else "SKIPPED_ANTI_CHASE"
                    unlock_hint = (
                        f"احتمال ضمنی لنگر به ≤ {P0_ANTI_CHASE_UNLOCK_CENTS:.0f}¢"
                        if rep.get("volatility_source") == "KALSHI_LIVE_LADDER"
                        else "قیمت به ≤ ۰.۴۵ ATR"
                    )
                    reason_txt = (
                        f"پایان پنجره ورود روز هدف {rep_tdate} ({cutoff_lbl}) بدون پولبک {unlock_hint} "
                        f"پس از فعال‌شدن قفل ضدتعقیب (Anti-Chase) ➔ {final_st}."
                    )
                else:
                    final_st = "SKIPPED_NO_EDGE"
                    reason_txt = (
                        f"زمان پنجره ورود روز هدف {rep_tdate} ({cutoff_lbl}) به پایان رسید "
                        "و هیچ استرایکی به حد نصاب برتری خالص (Min Net Edge) نرسید."
                    )

                rep["status"] = final_st
                rep["status_label_fa"] = STATUS_LABELS_FA[final_st]
                rep["is_locked_final"] = True
                rep["tranche_stage"] = "CYCLE_COMPLETE"
                rep["exit_reason_fa"] = reason_txt
                rep["updated_at_utc"] = now_iso
                rep["updated_at_et"] = now_et_str
                rep["closed_at_utc"] = now_iso
                rep["closed_at_et"] = now_et_str
                rep.setdefault("decision_log", []).append(f"[{now_et_str}] {reason_txt}")

                parent_id = str(rep.get("parent_report_id") or "")
                if parent_id and parent_id in reports_by_id:
                    p_rep = reports_by_id[parent_id]
                    p_rep["tranche_stage"] = "CYCLE_COMPLETE"
                    p_rep["t2_status"] = final_st
                    p_rep["linked_t2_report_id"] = rep.get("report_id")
                    p_rep["updated_at_utc"] = now_iso
                    p_rep["updated_at_et"] = now_et_str

                changed = True
                self._push_event(
                    "INFO",
                    f"پایان پنجره ورود {rep_tdate} برای {rep.get('event_ticker')} ➔ {final_st} ثبت شد.",
                    now_utc=dt_now,
                    timeframe=rep.get("timeframe"),
                    target_date=rep.get("target_date"),
                    event_ticker=rep.get("event_ticker"),
                )
            elif is_open_t1:
                rep["tranche_stage"] = "CYCLE_COMPLETE"
                if not rep.get("t2_status"):
                    rep["t2_status"] = (
                        "T2_SKIPPED_ANTI_CHASE"
                        if rep.get("t2_anti_chase_triggered")
                        else "T2_WINDOW_EXPIRED"
                    )
                rep["updated_at_utc"] = now_iso
                rep["updated_at_et"] = now_et_str
                rep.setdefault("decision_log", []).append(
                    f"[{now_et_str}] پایان پنجره ورود روز هدف ({cutoff_lbl}) بدون شلیک قسط دوم — چرخه ورود روی قسط اول بسته شد (CYCLE_COMPLETE)."
                )
                changed = True

        if changed:
            self._save_reports(reports)

    def _evaluate_timeframe_entry(
        self,
        *,
        prof: Dict[str, Any],
        pq_path: Path,
        timeframe: str,
        cfg: Dict[str, Any],
        dt_now: datetime.datetime,
        ignore_time_window: bool,
        reset_day_lock: bool,
        trigger_source: str,
    ) -> Dict[str, Any]:
        now_iso = dt_now.isoformat()
        now_et_dt = dt_now.astimezone(NY_TZ)
        now_et_str = _format_et_str(dt_now)
        _, start_mins = _parse_hhmm_minutes(cfg["entry_window_start_et"], "start")
        _, cutoff_mins = _parse_hhmm_minutes(cfg["entry_window_cutoff_et"], "cutoff")

        exec_mode = str(cfg["execution_mode"]).upper()
        kalshi_mode = "live" if exec_mode == "LIVE" else "dry_run"

        if exec_mode == "LIVE" and not self.kalshi_manager.get_public_status().get("connected"):
            msg = "حالت LIVE انتخاب شده اما کلید Kalshi API متصل نیست؛ اجرای سفارش متوقف شد."
            self._push_event("ERROR", msg, now_utc=dt_now, timeframe=timeframe)
            return {"action": "BLOCKED_NO_LIVE_KEY", "message": msg}

        open_ev, target_date, skip_note = self._discover_open_event_and_pending_target(
            prof=prof,
            pq_path=pq_path,
            timeframe=timeframe,
            now_utc=dt_now,
        )
        if not open_ev or not target_date:
            if skip_note and skip_note.startswith("MARKET_DATA_UNAVAILABLE:"):
                clean_err = skip_note.split("MARKET_DATA_UNAVAILABLE:", 1)[1].strip()
                self._push_event("WARN", clean_err, now_utc=dt_now, timeframe=timeframe)
                return {
                    "action": "MARKET_DATA_UNAVAILABLE",
                    "status": "MARKET_DATA_UNAVAILABLE",
                    "active_ask_count": 0,
                    "message": clean_err,
                }
            return {"action": "NO_MATCHED_OPEN_EVENT", "message": skip_note or "رویداد باز منطبق یافت نشد."}

        event_ticker = str(open_ev["event_ticker"])
        series_ticker = str(open_ev["series_ticker"])
        ev_settlement_date = str(open_ev.get("settlement_date") or "").strip() or None
        idem_key = f"{timeframe}:{target_date}:{event_ticker}:{exec_mode}"
        t2_idem_key = f"{idem_key}:T2"
        two_tranche_cfg_on = (timeframe == "daily") and bool(cfg.get("anchor_two_tranche_enabled", True))

        # Phase 2 / 2.5 Section 1: Compute 14d Gold ATR (Tier-3 fallback) & lock daily P0 + anchor_ticker at/after T-1 18:05 ET
        atr_14d = (
            self.compute_atr_14d(prof["id"], pq_path, target_date=target_date)
            if timeframe == "daily"
            else DEFAULT_ATR_14D_USD
        )
        anchor_meta: Optional[Dict[str, Any]] = None
        if timeframe == "daily":
            anchor_meta = self._resolve_or_lock_daily_anchor_p0(
                target_date=target_date,
                event_ticker=event_ticker,
                series_ticker=series_ticker,
                dt_now=dt_now,
                live_markets=open_ev.get("markets"),
            )

        target_window_start_dt, target_window_cutoff_dt = self._compute_target_entry_window_et(
            timeframe=timeframe,
            target_date=target_date,
            cfg=cfg,
            settlement_date=ev_settlement_date,
            prof=prof,
            pq_path=pq_path,
        )
        is_before_window = now_et_dt < target_window_start_dt
        is_past_cutoff = now_et_dt > target_window_cutoff_dt
        is_weekly_off_hours = (
            timeframe == "weekly"
            and not is_before_window
            and not is_past_cutoff
            and not _is_ny_clock_in_window(now_et_dt, start_mins, cutoff_mins)
        )
        in_target_window = (not is_before_window) and (not is_past_cutoff) and (not is_weekly_off_hours)

        reports = self._load_reports()

        # Critical 2026-12-22 Lock: ANY existing non-deleted record for `2026-12-22` (even if `tranche_stage == "TRANCHE_1_OPEN"`
        # from the previous strategy or manual entry) MUST be recognized as `CYCLE_COMPLETE` locked so zero duplicate orders fire tonight!
        tonight_22_locked: Optional[Dict[str, Any]] = None
        if not reset_day_lock and str(target_date).strip() == LOCKED_TONIGHT_TARGET_DATE:
            tonight_22_locked = next(
                (
                    r
                    for r in reports
                    if not r.get("deleted")
                    and str(r.get("target_date") or "").strip() == LOCKED_TONIGHT_TARGET_DATE
                    and str(r.get("timeframe") or "daily").strip().lower() == timeframe
                    and ":reset-" not in str(r.get("idempotency_key") or "")
                    and (
                        r.get("is_locked_final")
                        or r.get("status") in TERMINAL_LOCKED_STATUSES
                        or bool(r.get("legs"))
                        or str(r.get("tranche_stage") or "").strip().upper() == "TRANCHE_1_OPEN"
                        or r.get("strategy_id") != DUAL_PULLBACK_STRATEGY_ID
                    )
                ),
                None,
            )

        primary_locked = next(
            (
                r
                for r in reports
                if r.get("idempotency_key") == idem_key
                and r.get("source") == "AUTOPILOT"
                and (
                    r.get("is_locked_final")
                    or r.get("status") in TERMINAL_LOCKED_STATUSES
                    or str(r.get("tranche_stage") or "").strip().upper() == "TRANCHE_1_OPEN"
                )
            ),
            None,
        )
        t2_locked = next(
            (
                r
                for r in reports
                if r.get("idempotency_key") == t2_idem_key
                and r.get("source") == "AUTOPILOT"
                and (r.get("is_locked_final") or r.get("status") in TERMINAL_LOCKED_STATUSES)
            ),
            None,
        )

        if reset_day_lock and (primary_locked is not None or t2_locked is not None or tonight_22_locked is not None):
            rst_token = uuid.uuid4().hex[:6]
            for r_item in reports:
                if r_item.get("idempotency_key") in (idem_key, t2_idem_key) or (
                    str(r_item.get("target_date") or "").strip() == LOCKED_TONIGHT_TARGET_DATE
                    and str(r_item.get("timeframe") or "daily").strip().lower() == timeframe
                ):
                    r_item["idempotency_key"] = f"{r_item.get('idempotency_key') or idem_key}:reset-{rst_token}"
            self._save_reports(reports)
            primary_locked = None
            t2_locked = None
            tonight_22_locked = None

        existing_locked_ref = tonight_22_locked or t2_locked or primary_locked
        if existing_locked_ref is not None:
            return {
                "action": "IDEMPOTENT_SKIP",
                "in_target_window": in_target_window,
                "idempotency_key": idem_key,
                "tranche_stage": "CYCLE_COMPLETE",
                "existing_report_id": existing_locked_ref.get("report_id"),
                "existing_status": existing_locked_ref.get("status"),
                "target_date": target_date,
                "event_ticker": event_ticker,
                "anchor_price_p0": (anchor_meta or {}).get("anchor_price_p0"),
                "anchor_ticker": (anchor_meta or {}).get("anchor_ticker"),
                "atr_14d": atr_14d if timeframe == "daily" else None,
                "message": (
                    f"قفل ضدتکرار چرخه کامل فعال است ({idem_key} · CYCLE_COMPLETE) — وضعیت ثبت‌شده قبلی: "
                    f"{existing_locked_ref.get('status_label_fa') or existing_locked_ref.get('status')}."
                ),
            }
        cycle_state = "NO_POSITION"

        if not ignore_time_window:
            if is_before_window or is_weekly_off_hours:
                pre_p0_metrics: Dict[str, Any] = {}
                if timeframe == "daily" and anchor_meta:
                    pre_dir = "UP"
                    try:
                        pre_ch, pre_ens, pre_chs, _ = self._resolve_chain_for_autopilot(
                            profile_id=prof["id"],
                            pq_path=pq_path,
                            timeframe=timeframe,
                            configured_chain_id=cfg["daily_chain_id"],
                            target_date=target_date,
                        )
                        pre_fb = next(
                            (c for c in pre_chs["chains"] if c.get("locked_builtin") and not c.get("is_ensemble")),
                            pre_ch,
                        )
                        pre_steps = (
                            pre_fb["steps"]
                            if (pre_ch.get("is_empty") and not pre_ch.get("steps"))
                            else pre_ch["steps"]
                        )
                        pre_min_s = max(
                            1,
                            int(
                                pre_ch["min_rows"]
                                if pre_ch.get("min_rows") is not None
                                else pre_ch.get("min_samples", 5)
                            ),
                        )
                        pre_ar = self.smart_engine.run_auto_for_target(
                            profile_id=prof["id"],
                            parquet_path=pq_path,
                            conn=None,
                            tbl="",
                            target_date=target_date,
                            chain_steps=pre_steps,
                            min_samples=pre_min_s,
                            max_cap=pre_ch.get("max_cap"),
                            include_today=False,
                            order_mode=str(pre_ch.get("order_mode") or "priority"),
                            timeframe="daily",
                            reference_chains=pre_chs["chains"],
                            ensemble_id=pre_ens,
                            consensus_sizing_enabled=bool(cfg["consensus_sizing_enabled"]),
                        )
                        pre_dir = str(pre_ar.get("predicted_dir") or "UP").upper()
                    except Exception:
                        pre_dir = "UP"

                    anchor_meta = (
                        self._resolve_or_lock_daily_anchor_p0(
                            target_date=target_date,
                            event_ticker=event_ticker,
                            series_ticker=series_ticker,
                            dt_now=dt_now,
                            live_markets=open_ev.get("markets"),
                            predicted_dir=pre_dir,
                        )
                        or anchor_meta
                    )
                    pre_p0_metrics = compute_live_p0_board_metrics(
                        open_ev.get("markets"),
                        predicted_dir=pre_dir,
                        anchor_price_p0=anchor_meta.get("anchor_price_p0"),
                        existing_anchor_ticker=anchor_meta.get("anchor_ticker"),
                        fallback_atr_14d=atr_14d,
                    )
                    pre_spot = (
                        _clean_opt_num(
                            self.kalshi_manager._estimate_implied_spot_from_markets(open_ev.get("markets") or []),
                            2,
                        )
                        or anchor_meta.get("anchor_price_p0")
                    )
                    self._last_phase2_telemetry = {
                        "target_date": target_date,
                        "event_ticker": event_ticker,
                        "anchor_price_p0": anchor_meta.get("anchor_price_p0"),
                        "anchor_ticker": pre_p0_metrics.get("anchor_ticker") or anchor_meta.get("anchor_ticker"),
                        "anchor_strike_val": pre_p0_metrics.get("anchor_strike_val") or anchor_meta.get("anchor_strike_val"),
                        "anchor_source": anchor_meta.get("anchor_source"),
                        "spot_price_now": pre_spot,
                        "p0_implied_cents": pre_p0_metrics.get("p0_implied_cents"),
                        "live_implied_move_usd": pre_p0_metrics.get("live_implied_move_usd"),
                        "volatility_source": pre_p0_metrics.get("volatility_source"),
                        "liquid_strikes_count": pre_p0_metrics.get("liquid_strikes_count"),
                        "atr_14d": atr_14d,
                        "favorable_move_atr": 0.0,
                        "predicted_dir": pre_dir,
                        "tranche_stage": cycle_state,
                        "anti_chase_active": False,
                        "updated_at_et": now_et_str,
                    }
                wait_win_msg = (
                    f"در انتظار شروع پنجره ورود روز هدف {target_date} برای {event_ticker} "
                    f"(اکنون: {now_et_str} · شروع پنجره: {_format_et_str(target_window_start_dt)})."
                )
                return {
                    "action": "WAITING_FOR_WINDOW",
                    "status": "WAITING_FOR_WINDOW",
                    "in_target_window": False,
                    "tranche_stage": cycle_state,
                    "target_date": target_date,
                    "event_ticker": event_ticker,
                    "anchor_price_p0": (anchor_meta or {}).get("anchor_price_p0"),
                    "anchor_ticker": pre_p0_metrics.get("anchor_ticker") or (anchor_meta or {}).get("anchor_ticker"),
                    "anchor_source": (anchor_meta or {}).get("anchor_source"),
                    "p0_implied_cents": pre_p0_metrics.get("p0_implied_cents"),
                    "live_implied_move_usd": pre_p0_metrics.get("live_implied_move_usd"),
                    "volatility_source": pre_p0_metrics.get("volatility_source"),
                    "atr_14d": atr_14d if timeframe == "daily" else None,
                    "window_start_et": _format_et_str(target_window_start_dt),
                    "window_cutoff_et": _format_et_str(target_window_cutoff_dt),
                    "message": wait_win_msg,
                }
            if is_past_cutoff:
                past_msg = (
                    f"پنجره ورود روز هدف {target_date} برای {event_ticker} به پایان رسیده است "
                    f"(پایان پنجره: {_format_et_str(target_window_cutoff_dt)})."
                )
                return {
                    "action": "PAST_ENTRY_CUTOFF",
                    "status": "PAST_ENTRY_CUTOFF",
                    "in_target_window": False,
                    "tranche_stage": cycle_state,
                    "target_date": target_date,
                    "event_ticker": event_ticker,
                    "window_cutoff_et": _format_et_str(target_window_cutoff_dt),
                    "message": past_msg,
                }

        # Resolve configured formula (or auto_top1_ensemble)
        conf_chain_id = cfg["weekly_chain_id"] if timeframe == "weekly" else cfg["daily_chain_id"]
        target_chain, ens_id, chains_state, top1_meta = self._resolve_chain_for_autopilot(
            profile_id=prof["id"],
            pq_path=pq_path,
            timeframe=timeframe,
            configured_chain_id=conf_chain_id,
            target_date=target_date,
        )
        fallback_builtin = next(
            (c for c in chains_state["chains"] if c.get("locked_builtin") and not c.get("is_ensemble")),
            target_chain,
        )
        steps = (
            fallback_builtin["steps"]
            if (target_chain.get("is_empty") and not target_chain.get("steps"))
            else target_chain["steps"]
        )
        min_s = max(
            1,
            int(
                target_chain["min_rows"]
                if target_chain.get("min_rows") is not None
                else target_chain.get("min_samples", 4 if timeframe == "weekly" else 5)
            ),
        )
        max_c = target_chain.get("max_cap")
        ord_m = str(target_chain.get("order_mode") or "priority")
        cs_enabled = bool(cfg["consensus_sizing_enabled"])

        locked_daily_p0 = (
            _clean_opt_num((anchor_meta or {}).get("anchor_price_p0"), 2)
            if timeframe == "daily"
            else None
        )

        k_st = self.kalshi_manager.get_public_status()
        tf_base_budget = (
            float(cfg.get("weekly_max_budget_usd", 100.0))
            if timeframe == "weekly"
            else float(cfg.get("max_budget_usd", 50.0))
        )
        eff_max_budget = round(min(tf_base_budget, float(k_st["max_order_usd"])), 2)

        # Run strict Walk-Forward (`include_today=False` -> `Date < Target` / `Week_End_Date < Target`)
        auto_res = self.smart_engine.run_auto_for_target(
            profile_id=prof["id"],
            parquet_path=pq_path,
            conn=None,
            tbl="",
            target_date=target_date,
            chain_steps=steps,
            min_samples=min_s,
            max_cap=max_c,
            include_today=False,
            order_mode=ord_m,
            custom_base_price=locked_daily_p0 if (locked_daily_p0 and locked_daily_p0 > 0) else None,
            timeframe=timeframe,
            live_implied_spot=locked_daily_p0 if (locked_daily_p0 and locked_daily_p0 > 0) else None,
            reference_chains=chains_state["chains"],
            ensemble_id=ens_id,
            consensus_sizing_enabled=cs_enabled,
            max_order_usd=eff_max_budget,
        )

        kalshi_targets = auto_res["kalshi_targets"]
        if timeframe == "daily" and locked_daily_p0 and locked_daily_p0 > 0:
            kalshi_targets["base_price_source"] = "kalshi_implied_spot"
        consensus_sizing = auto_res["consensus_sizing"]
        predicted_dir = str(auto_res["predicted_dir"]).upper()
        recommended_side = "NO" if predicted_dir == "DOWN" else "YES"
        member_votes = self._extract_member_votes_snapshot(auto_res)

        def _recompute_targets(live_spot: float) -> Dict[str, Any]:
            r_upd = self.smart_engine.run_auto_for_target(
                profile_id=prof["id"],
                parquet_path=pq_path,
                conn=None,
                tbl="",
                target_date=target_date,
                chain_steps=steps,
                min_samples=min_s,
                max_cap=max_c,
                include_today=False,
                order_mode=ord_m,
                custom_base_price=live_spot if timeframe == "daily" else None,
                timeframe=timeframe,
                live_implied_spot=live_spot,
                reference_chains=chains_state["chains"],
                ensemble_id=ens_id,
                consensus_sizing_enabled=cs_enabled,
                max_order_usd=eff_max_budget,
            )["kalshi_targets"]
            if timeframe == "daily":
                r_upd["base_price_source"] = "kalshi_implied_spot"
            return r_upd

        live_bal: Optional[float] = None
        if exec_mode == "LIVE":
            try:
                live_bal = self.kalshi_manager.fetch_live_balance()["balance_dollars"]
            except Exception:
                live_bal = None

        min_edge_c = float(cfg["min_net_edge_cents"])
        min_ev_d = float(cfg.get("min_ev_per_dollar", DEFAULT_MIN_EV_PER_DOLLAR))
        min_ask_c = int(cfg.get("min_ask_cents", DEFAULT_MIN_ASK_CENTS))
        max_ask_c = int(cfg.get("max_ask_cents", DEFAULT_MAX_ASK_CENTS))
        max_spread_c = int(cfg.get("max_spread_cents", DEFAULT_MAX_SPREAD_CENTS))
        runner_tp_c = cfg.get("runner_tp_cents")

        has_fixed_daily_p0 = bool(timeframe == "daily" and locked_daily_p0 and locked_daily_p0 > 0)

        # Use the exact shared Kalshi board engine & cache (`force_refresh=False` + HTTP 429 cache fallback)
        board = self.kalshi_manager.fetch_and_match_markets(
            target_date=target_date,
            kalshi_targets=kalshi_targets,
            daily_series=str(prof.get("kalshi_daily_series") or DAILY_SERIES_TICKER),
            weekly_series=str(prof.get("kalshi_weekly_series") or WEEKLY_SERIES_TICKER),
            selected_event_ticker=event_ticker,
            execution_mode=kalshi_mode,
            live_balance_usd=live_bal,
            force_refresh=False,
            timeframe=timeframe,
            recompute_targets_fn=None if has_fixed_daily_p0 else _recompute_targets,
            now_utc=dt_now,
            consensus_sizing=consensus_sizing,
            consensus_sizing_enabled=cs_enabled,
            max_order_usd_override=eff_max_budget,
            min_net_edge_cents=min_edge_c,
            min_ev_per_dollar=min_ev_d,
            min_ask_cents=min_ask_c,
            max_ask_cents=max_ask_c,
            max_spread_cents=max_spread_c,
            runner_tp_cents=runner_tp_c,
            anchor_daily_pending_to_spot=not has_fixed_daily_p0,
        )
        if board.get("updated_kalshi_targets"):
            kalshi_targets = board["updated_kalshi_targets"]

        # Lock/resolve daily anchor P0 & backfill nearest `anchor_ticker` from full board markets
        if timeframe == "daily":
            had_prior_p0 = bool(anchor_meta and _clean_opt_num(anchor_meta.get("anchor_price_p0"), 2))
            anchor_meta = (
                self._resolve_or_lock_daily_anchor_p0(
                    target_date=target_date,
                    event_ticker=event_ticker,
                    series_ticker=series_ticker,
                    dt_now=dt_now,
                    live_markets=board.get("markets"),
                    live_implied_spot=_clean_opt_num(board.get("implied_spot_price"), 2),
                    predicted_dir=predicted_dir,
                )
                or anchor_meta
            )
            newly_locked_p0 = _clean_opt_num((anchor_meta or {}).get("anchor_price_p0"), 2)
            if (
                not had_prior_p0
                and newly_locked_p0
                and newly_locked_p0 > 0
                and abs(newly_locked_p0 - float(kalshi_targets.get("base_price") or 0.0)) > 0.005
            ):
                kalshi_targets = _recompute_targets(newly_locked_p0)
                board = self.kalshi_manager.fetch_and_match_markets(
                    target_date=target_date,
                    kalshi_targets=kalshi_targets,
                    daily_series=str(prof.get("kalshi_daily_series") or DAILY_SERIES_TICKER),
                    weekly_series=str(prof.get("kalshi_weekly_series") or WEEKLY_SERIES_TICKER),
                    selected_event_ticker=event_ticker,
                    execution_mode=kalshi_mode,
                    live_balance_usd=live_bal,
                    force_refresh=False,
                    timeframe=timeframe,
                    recompute_targets_fn=None,
                    now_utc=dt_now,
                    consensus_sizing=consensus_sizing,
                    consensus_sizing_enabled=cs_enabled,
                    max_order_usd_override=eff_max_budget,
                    min_net_edge_cents=min_edge_c,
                    min_ev_per_dollar=min_ev_d,
                    min_ask_cents=min_ask_c,
                    max_ask_cents=max_ask_c,
                    max_spread_cents=max_spread_c,
                    runner_tp_cents=runner_tp_c,
                    anchor_daily_pending_to_spot=False,
                )

        eff_cs = board.get("consensus_sizing") or consensus_sizing

        # ---- Guard 0: HTTP 429 / Network / 0 Active Ask Quotes -> MARKET_DATA_UNAVAILABLE (NEVER lock day!) ----
        tradable_markets = [m for m in (board.get("markets") or []) if m.get("is_tradable")]
        active_ask_markets = [
            m
            for m in tradable_markets
            if m.get("signal_metrics", {}).get("valid_price")
            and (m.get("signal_metrics", {}).get("price_cents") or 0.0) > 0.0
        ]
        if board.get("market_board_status") == "offline" or len(active_ask_markets) == 0:
            err_hint = f" · {board['board_error']}" if board.get("board_error") else ""
            unavail_msg = (
                f"دیتای مظنه فعال کالشی برای {event_ticker} ({target_date}) موقتاً در دسترس نیست "
                f"(تعداد استرایک دارای مظنه Ask > 0: ۰{err_hint}) — وضعیت روز قفل نشد تا در تیک بعدی مجدداً بررسی شود."
            )
            self._push_event(
                "WARN",
                unavail_msg,
                now_utc=dt_now,
                timeframe=timeframe,
                target_date=target_date,
                event_ticker=event_ticker,
            )
            return {
                "action": "MARKET_DATA_UNAVAILABLE",
                "status": "MARKET_DATA_UNAVAILABLE",
                "in_target_window": in_target_window,
                "target_date": target_date,
                "event_ticker": event_ticker,
                "active_ask_count": 0,
                "board_error": board.get("board_error"),
                "message": unavail_msg,
            }

        # Compute Phase 2.5 Live P0 Board Metrics (`p0_implied_cents`, `anchor_ticker`, `live_implied_move_usd`)
        # alongside Tier-3 Parquet ATR (`atr_14d` & `favorable_move_atr`)
        spot_now = _clean_opt_num(board.get("implied_spot_price"), 2) or _clean_num(
            board.get("base_price") or kalshi_targets.get("base_price"), 0.0, 2
        )
        anchor_p0 = (
            _clean_opt_num((anchor_meta or {}).get("anchor_price_p0"), 2)
            or _clean_num(board.get("base_price") or kalshi_targets.get("base_price"), 0.0, 2)
            or spot_now
        )
        anchor_source = str((anchor_meta or {}).get("anchor_source") or "FALLBACK_LIVE_ATM")
        dir_sign = 1.0 if predicted_dir == "UP" else -1.0
        if timeframe == "daily" and anchor_p0 > 0 and spot_now > 0 and atr_14d > 0:
            favorable_move_atr = round(dir_sign * (spot_now - anchor_p0) / atr_14d, 4)
        else:
            favorable_move_atr = 0.0

        p0_board: Dict[str, Any] = (
            compute_live_p0_board_metrics(
                tradable_markets,
                predicted_dir=predicted_dir,
                anchor_price_p0=anchor_p0,
                existing_anchor_ticker=(anchor_meta or {}).get("anchor_ticker"),
                fallback_atr_14d=atr_14d,
            )
            if timeframe == "daily"
            else {
                "volatility_source": "PARQUET_ATR_FALLBACK",
                "p0_implied_cents": None,
                "live_implied_move_usd": atr_14d,
                "anchor_ticker": None,
                "anchor_strike_val": None,
                "liquid_strikes_count": 0,
            }
        )
        volatility_source = str(p0_board.get("volatility_source") or "PARQUET_ATR_FALLBACK")
        p0_implied_cents = _clean_opt_num(p0_board.get("p0_implied_cents"), 2) if timeframe == "daily" else None
        live_implied_move_usd = (
            _clean_num(p0_board.get("live_implied_move_usd"), atr_14d, 2)
            if timeframe == "daily"
            else atr_14d
        )
        anchor_ticker = (
            (p0_board.get("anchor_ticker") or (anchor_meta or {}).get("anchor_ticker"))
            if timeframe == "daily"
            else None
        )
        anchor_strike_val = (
            _clean_opt_num(p0_board.get("anchor_strike_val") or (anchor_meta or {}).get("anchor_strike_val"), 2)
            if timeframe == "daily"
            else None
        )
        liquid_strikes_count = int(p0_board.get("liquid_strikes_count") or 0)
        use_live_p0_cents = bool(
            timeframe == "daily"
            and volatility_source == "KALSHI_LIVE_LADDER"
            and p0_implied_cents is not None
        )

        active_idem_key = t2_idem_key if cycle_state == "TRANCHE_1_OPEN" else idem_key
        waiting_existing = next(
            (
                r
                for r in reports
                if r.get("idempotency_key") == active_idem_key
                and r.get("source") == "AUTOPILOT"
                and r.get("status") in WAITING_POSITION_STATUSES
            ),
            None,
        )
        report_id = (
            str(waiting_existing["report_id"])
            if waiting_existing
            else (
                f"rep-{target_date.replace('-', '')}-t2-{uuid.uuid4().hex[:8]}"
                if cycle_state == "TRANCHE_1_OPEN"
                else f"rep-{target_date.replace('-', '')}-{uuid.uuid4().hex[:8]}"
            )
        )
        prior_logs: List[str] = list(waiting_existing.get("decision_log") or []) if waiting_existing else []

        base_report: Dict[str, Any] = {
            "report_id": report_id,
            "idempotency_key": active_idem_key,
            "parent_report_id": primary_locked.get("report_id") if (cycle_state == "TRANCHE_1_OPEN" and primary_locked) else None,
            "linked_t2_report_id": None,
            "tranche_number": 2 if cycle_state == "TRANCHE_1_OPEN" else 1,
            "tranche_code": "T2" if cycle_state == "TRANCHE_1_OPEN" else "T1_FULL",
            "tranche_label": "T2 (40%)" if cycle_state == "TRANCHE_1_OPEN" else "T1_FULL (100%)",
            "tranche_stage": "CYCLE_COMPLETE",
            "anchor_price_p0": round(float(anchor_p0), 2) if anchor_p0 else None,
            "anchor_ticker": anchor_ticker,
            "anchor_strike_val": anchor_strike_val,
            "anchor_source": anchor_source if timeframe == "daily" else None,
            "p0_implied_cents": p0_implied_cents,
            "live_implied_move_usd": live_implied_move_usd if timeframe == "daily" else None,
            "volatility_source": volatility_source if timeframe == "daily" else None,
            "liquid_strikes_count": liquid_strikes_count if timeframe == "daily" else None,
            "atr_14d": atr_14d if timeframe == "daily" else None,
            "spot_price_at_eval": round(float(spot_now), 2) if spot_now else None,
            "favorable_move_atr": favorable_move_atr if timeframe == "daily" else None,
            "anti_chase_triggered": bool(waiting_existing.get("anti_chase_triggered")) if waiting_existing else False,
            "gift_boost_triggered": False,
            "shock_guard_active": False,
            "strategy_id": DUAL_PULLBACK_STRATEGY_ID,
            "strategy_badge_fa": DUAL_PULLBACK_BADGE_FA,
            "is_locked_final": True,
            "created_at_utc": waiting_existing["created_at_utc"] if waiting_existing else now_iso,
            "created_at_et": waiting_existing["created_at_et"] if waiting_existing else now_et_str,
            "updated_at_utc": now_iso,
            "updated_at_et": now_et_str,
            "closed_at_utc": None,
            "closed_at_et": None,
            "source": "AUTOPILOT",
            "trigger_source": trigger_source,
            "execution_mode": exec_mode,
            "profile_id": prof["id"],
            "timeframe": timeframe,
            "target_date": target_date,
            "event_ticker": event_ticker,
            "series_ticker": series_ticker,
            "configured_chain_id": conf_chain_id,
            "auto_top1_meta": top1_meta,
            "chain_id": str(target_chain["id"]),
            "chain_name": str(target_chain["name"]),
            "is_ensemble": bool(auto_res.get("is_ensemble")),
            "predicted_dir": predicted_dir,
            "recommended_side": recommended_side,
            "unique_twins_count": int(auto_res.get("final_count") or 0),
            "up_twins": int(auto_res.get("up_count") or 0),
            "down_twins": int(auto_res.get("down_count") or 0),
            "confidence_pct": _clean_num(auto_res.get("win_rate_pct"), 0.0, 2),
            "base_price": _clean_num(
                anchor_p0 if timeframe == "daily" else (board.get("base_price") or kalshi_targets.get("base_price")),
                0.0,
                2,
            ),
            "base_price_source": str(
                board.get("base_price_source") or kalshi_targets.get("base_price_source") or "latest_settled_close"
            ),
            "implied_spot_price": _clean_opt_num(board.get("implied_spot_price"), 2),
            "tp1": self._compact_target_level(kalshi_targets.get("tp1")),
            "tp2": self._compact_target_level(kalshi_targets.get("tp2")),
            "tp3": self._compact_target_level(kalshi_targets.get("tp3")),
            "adverse_bound": self._compact_target_level(kalshi_targets.get("adverse_bound")),
            "consensus_sizing": eff_cs,
            "member_votes": member_votes,
            "best_candidate_snapshot": None,
            "legs": [],
            "total_contracts": 0,
            "total_cost_usd": 0.0,
            "total_fee_usd": 0.0,
            "open_exposure_usd": 0.0,
            "unrealized_pnl_usd": 0.0,
            "realized_pnl_usd": 0.0,
            "net_pnl_usd": 0.0,
            "roi_pct": 0.0,
            "settlement_gold_price": None,
            "decision_log": prior_logs,
        }

        def _update_live_phase2_telemetry(anti_chase_on: bool, stage_now: str, t2_stat: Optional[str] = None) -> None:
            if timeframe != "daily":
                return
            self._last_phase2_telemetry = {
                "target_date": target_date,
                "event_ticker": event_ticker,
                "anchor_price_p0": round(float(anchor_p0), 2) if anchor_p0 else None,
                "anchor_ticker": anchor_ticker,
                "anchor_strike_val": anchor_strike_val,
                "anchor_source": anchor_source,
                "spot_price_now": round(float(spot_now), 2) if spot_now else None,
                "p0_implied_cents": p0_implied_cents,
                "live_implied_move_usd": live_implied_move_usd,
                "volatility_source": volatility_source,
                "liquid_strikes_count": liquid_strikes_count,
                "atr_14d": atr_14d,
                "favorable_move_atr": favorable_move_atr,
                "predicted_dir": predicted_dir,
                "tranche_stage": stage_now,
                "t1_report_id": primary_locked.get("report_id") if primary_locked else None,
                "t2_status": t2_stat,
                "anti_chase_active": anti_chase_on,
                "anti_chase_max_atr": float(cfg.get("anti_chase_max_atr", 0.60)),
                "gift_boost_atr": float(cfg.get("gift_boost_atr", 0.25)),
                "p0_anti_chase_lock_cents": P0_ANTI_CHASE_LOCK_CENTS,
                "p0_anti_chase_unlock_cents": P0_ANTI_CHASE_UNLOCK_CENTS,
                "p0_gift_boost_min_cents": P0_GIFT_BOOST_MIN_CENTS,
                "p0_gift_boost_max_cents": P0_GIFT_BOOST_MAX_CENTS,
                "updated_at_et": now_et_str,
            }

        # ---- Gate 1: Minimum Consensus Level Check ----
        actual_tier = str(eff_cs.get("tier") or "FULL").upper()
        req_tier = str(cfg["min_consensus_level"]).upper()
        if CONSENSUS_LEVEL_RANK.get(actual_tier, 0) < CONSENSUS_LEVEL_RANK.get(req_tier, 1):
            reason = (
                f"سطح توافق فعلی ({actual_tier} · {eff_cs.get('vote_ratio_label')}) کمتر از حداقل توافق مجاز "
                f"تنظیم‌شده ({req_tier}) است؛ طبق قانون ایمنی هیچ سفارشی ارسال نشد."
            )
            base_report["status"] = "SKIPPED_LOW_CONSENSUS"
            base_report["status_label_fa"] = STATUS_LABELS_FA["SKIPPED_LOW_CONSENSUS"]
            base_report["exit_reason_fa"] = reason
            base_report["is_locked_final"] = True
            base_report["tranche_stage"] = "CYCLE_COMPLETE"
            base_report["closed_at_utc"] = now_iso
            base_report["closed_at_et"] = now_et_str
            base_report["decision_log"].append(f"[{now_et_str}] {reason}")
            if cycle_state == "TRANCHE_1_OPEN" and primary_locked is not None:
                primary_locked["tranche_stage"] = "CYCLE_COMPLETE"
                primary_locked["t2_status"] = "SKIPPED_LOW_CONSENSUS"
                primary_locked["linked_t2_report_id"] = report_id
            self._upsert_report(reports, base_report)
            _update_live_phase2_telemetry(False, "CYCLE_COMPLETE", "SKIPPED_LOW_CONSENSUS" if cycle_state == "TRANCHE_1_OPEN" else None)
            self._push_event(
                "WARN",
                f"رد خودکار {event_ticker} ({target_date}): {reason}",
                now_utc=dt_now,
                timeframe=timeframe,
                target_date=target_date,
                event_ticker=event_ticker,
            )
            return {
                "action": "SKIPPED_LOW_CONSENSUS",
                "in_target_window": in_target_window,
                "report_id": report_id,
                "target_date": target_date,
                "event_ticker": event_ticker,
                "message": reason,
            }

        # Snapshot best directional T-strike candidate inside [min_ask_c..max_ask_c]
        valid_priced = [
            m for m in active_ask_markets if m.get("signal_metrics", {}).get("net_edge_cents") is not None
        ]
        clamped_directional = [
            m
            for m in valid_priced
            if m.get("is_directional_threshold", True)
            and min_ask_c <= int(round(float(m["signal_metrics"].get("price_cents") or 0))) <= max_ask_c
        ]
        best_cand_snap: Optional[Dict[str, Any]] = None
        snap_pool = clamped_directional if clamped_directional else valid_priced
        if snap_pool:
            best_m = max(
                snap_pool,
                key=lambda m: (
                    float(m["signal_metrics"].get("ev_per_dollar") if m["signal_metrics"].get("ev_per_dollar") is not None else -999.0),
                    float(m["signal_metrics"]["net_edge_cents"]),
                ),
            )
            sm = best_m["signal_metrics"]
            best_cand_snap = {
                "ticker": best_m["ticker"],
                "strike_display": best_m["strike_display"],
                "side": recommended_side,
                "ask_cents": sm.get("price_cents"),
                "fair_cents": best_m["fair_no_cents"] if recommended_side == "NO" else best_m["fair_yes_cents"],
                "net_edge_cents": _clean_num(sm.get("net_edge_cents"), 0.0, 2),
                "ev_per_dollar": _clean_num(sm.get("ev_per_dollar"), 0.0, 4),
                "ev_per_dollar_pct": _clean_num(sm.get("ev_per_dollar_pct"), 0.0, 2),
                "win_twins": best_m["no_win_count"] if recommended_side == "NO" else best_m["yes_win_count"],
                "total_twins": best_m["total_twins"],
            }
        base_report["best_candidate_snapshot"] = best_cand_snap

        # ---- Phase 2.5 Section 2: Native P0-Implied-Cent Timing Gates + Tier-3 ATR Fallback ----
        sc = board.get("sizing_context") or {}
        sc_bankroll = float(sc.get("bankroll_usd") if sc.get("bankroll_usd") is not None else eff_max_budget)
        sc_rem_daily = float(
            sc.get("remaining_daily_exposure_usd")
            if sc.get("remaining_daily_exposure_usd") is not None
            else eff_max_budget
        )
        eff_mult_val = float(eff_cs.get("effective_multiplier") if eff_cs.get("effective_multiplier") is not None else 1.0)
        if not cs_enabled:
            eff_mult_val = 1.0
        eff_mult_val = max(0.0, min(1.0, eff_mult_val))

        tranche_budget_usd: Optional[float] = None
        tranche_max_spread_c = max_spread_c
        tranche_code = "T1_FULL"
        tranche_label = "T1_FULL (100%)"
        next_tranche_stage = "CYCLE_COMPLETE"
        cycle_effective_budget = round(
            min(eff_max_budget * eff_mult_val, max(0.0, min(eff_max_budget, sc_rem_daily, sc_bankroll))),
            2,
        )
        gift_boost_triggered = False
        tranche_timing_note = ""

        if two_tranche_cfg_on:
            anti_chase_max = float(cfg.get("anti_chase_max_atr", 0.60))
            anti_chase_pullback = (
                0.45
                if abs(anti_chase_max - 0.60) <= 1e-9
                else round(min(0.45, max(0.0, anti_chase_max - 0.15)), 4)
            )
            gift_boost_thr = float(cfg.get("gift_boost_atr", 0.25))
            w1 = float(cfg.get("tranche1_weight", 0.60))
            w2 = round(max(0.0, 1.0 - w1), 4)
            p0_c = float(p0_implied_cents) if p0_implied_cents is not None else 50.0

            was_anti_chase_latched = bool(
                (waiting_existing and (waiting_existing.get("anti_chase_triggered") or waiting_existing.get("status") == "WAITING_PULLBACK_ANTI_CHASE"))
                or (cycle_state == "TRANCHE_1_OPEN" and primary_locked and primary_locked.get("t2_anti_chase_triggered"))
            )
            if use_live_p0_cents:
                is_anti_chase_blocked = (p0_c > P0_ANTI_CHASE_LOCK_CENTS + 1e-9) or (
                    was_anti_chase_latched and p0_c > P0_ANTI_CHASE_UNLOCK_CENTS + 1e-9
                )
            else:
                is_anti_chase_blocked = (favorable_move_atr > anti_chase_max + 1e-9) or (
                    was_anti_chase_latched and favorable_move_atr > anti_chase_pullback + 1e-9
                )

            if is_anti_chase_blocked:
                cutoff_lbl = _format_et_str(target_window_cutoff_dt)
                tr_lbl_fa = "قسط دوم (۴۰٪)" if cycle_state == "TRANCHE_1_OPEN" else "ورود جدید"
                if is_past_cutoff and not ignore_time_window:
                    ac_status = "T2_SKIPPED_ANTI_CHASE" if cycle_state == "TRANCHE_1_OPEN" else "SKIPPED_ANTI_CHASE"
                    ac_locked = True
                    if use_live_p0_cents:
                        ac_reason = (
                            f"قفل ضدتعقیب بومی کالشی (Anti-Chase): احتمال ضمنی لنگر P₀=${anchor_p0:,.2f} به "
                            f"{p0_c:.1f}¢ رسیده (> {P0_ANTI_CHASE_UNLOCK_CENTS:.0f}¢ · دامنه نوسان زنده: ${live_implied_move_usd:.2f}) "
                            f"و تا پایان پنجره ({cutoff_lbl}) به ≤ {P0_ANTI_CHASE_UNLOCK_CENTS:.0f}¢ پولبک نزد ➔ {ac_status}."
                        )
                    else:
                        ac_reason = (
                            f"قفل ضدتعقیب (Anti-Chase Tier-3 ATR): آمازون از لنگر P₀=${anchor_p0:,.2f} به ${spot_now:,.2f} جابه‌جا شده "
                            f"(favorable_move_atr={favorable_move_atr:+.2f} ATR > {anti_chase_pullback:.2f} ATR · ATR₁₄=${atr_14d:.2f}) "
                            f"و تا پایان پنجره ({cutoff_lbl}) پولبک نزد ➔ {ac_status}."
                        )
                    base_report["closed_at_utc"] = now_iso
                    base_report["closed_at_et"] = now_et_str
                    base_report["tranche_stage"] = "CYCLE_COMPLETE"
                    if cycle_state == "TRANCHE_1_OPEN" and primary_locked is not None:
                        primary_locked["tranche_stage"] = "CYCLE_COMPLETE"
                        primary_locked["t2_status"] = "T2_SKIPPED_ANTI_CHASE"
                        primary_locked["linked_t2_report_id"] = report_id
                else:
                    ac_status = "WAITING_PULLBACK_ANTI_CHASE"
                    ac_locked = False
                    base_report["tranche_stage"] = cycle_state
                    if use_live_p0_cents:
                        ac_reason = (
                            f"قفل ضدتعقیب بومی کالشی (Anti-Chase) فعال شد: احتمال ضمنی لنگر P₀=${anchor_p0:,.2f} "
                            f"برابر {p0_c:.1f}¢ است (سقف مجاز: {P0_ANTI_CHASE_LOCK_CENTS:.0f}¢ · دامنه نوسان زنده: ${live_implied_move_usd:.2f}). "
                            f"{tr_lbl_fa} مسدود شد و تا {cutoff_lbl} فقط در صورت پولبک به ≤ {P0_ANTI_CHASE_UNLOCK_CENTS:.0f}¢ اجازه ورود دارد."
                        )
                    else:
                        ac_reason = (
                            f"قفل ضدتعقیب (Anti-Chase Tier-3 ATR) فعال شد: حرکت هم‌جهت آمازون از P₀=${anchor_p0:,.2f} به ${spot_now:,.2f} "
                            f"معادل {favorable_move_atr:+.2f} ATR است (سقف مجاز: {anti_chase_max:.2f} ATR · ATR₁₄=${atr_14d:.2f}). "
                            f"{tr_lbl_fa} مسدود شد و تا {cutoff_lbl} فقط در صورت پولبک به ≤ {anti_chase_pullback:.2f} ATR اجازه ورود دارد."
                        )
                    if cycle_state == "TRANCHE_1_OPEN" and primary_locked is not None:
                        primary_locked["t2_anti_chase_triggered"] = True
                        primary_locked["t2_status"] = "WAITING_PULLBACK_ANTI_CHASE"
                        primary_locked["linked_t2_report_id"] = report_id

                base_report["anti_chase_triggered"] = True
                base_report["status"] = ac_status
                base_report["status_label_fa"] = STATUS_LABELS_FA[ac_status]
                base_report["exit_reason_fa"] = ac_reason
                base_report["is_locked_final"] = ac_locked
                base_report["decision_log"].append(f"[{now_et_str}] {ac_reason}")
                self._upsert_report(reports, base_report)
                _update_live_phase2_telemetry(True, "CYCLE_COMPLETE" if ac_locked else cycle_state, ac_status if cycle_state == "TRANCHE_1_OPEN" else None)
                self._push_event(
                    "WARN",
                    f"{event_ticker} ({target_date}): {ac_reason}",
                    now_utc=dt_now,
                    timeframe=timeframe,
                    target_date=target_date,
                    event_ticker=event_ticker,
                )
                return {
                    "action": ac_status,
                    "status": ac_status,
                    "in_target_window": in_target_window,
                    "tranche_stage": "CYCLE_COMPLETE" if ac_locked else cycle_state,
                    "report_id": report_id,
                    "target_date": target_date,
                    "event_ticker": event_ticker,
                    "anchor_price_p0": anchor_p0,
                    "anchor_ticker": anchor_ticker,
                    "spot_price_now": spot_now,
                    "p0_implied_cents": p0_implied_cents,
                    "live_implied_move_usd": live_implied_move_usd,
                    "volatility_source": volatility_source,
                    "atr_14d": atr_14d,
                    "favorable_move_atr": favorable_move_atr,
                    "message": ac_reason,
                }

            if was_anti_chase_latched:
                if use_live_p0_cents:
                    pullback_msg = (
                        f"پولبک احتمال ضمنی لنگر به P₀ Implied={p0_c:.1f}¢ (≤ {P0_ANTI_CHASE_UNLOCK_CENTS:.0f}¢) "
                        f"تایید شد — قفل ضدتعقیب (Anti-Chase) باز شد."
                    )
                else:
                    pullback_msg = (
                        f"پولبک قیمت آمازون به favorable_move_atr={favorable_move_atr:+.2f} ATR (≤ {anti_chase_pullback:.2f} ATR) "
                        f"تایید شد — قفل ضدتعقیب (Anti-Chase) باز شد."
                    )
                base_report["anti_chase_triggered"] = False
                base_report["decision_log"].append(f"[{now_et_str}] {pullback_msg}")
                if cycle_state == "TRANCHE_1_OPEN" and primary_locked is not None:
                    primary_locked["t2_anti_chase_triggered"] = False

            # Extreme Adverse News Shock Guard (`p0_implied_cents < 18.0¢` when NO_POSITION):
            # Never fire Gift Boost or enter blindly into an extreme `< 18¢` adverse shock against the signal!
            if use_live_p0_cents and cycle_state == "NO_POSITION" and p0_c < P0_GIFT_BOOST_MIN_CENTS - 1e-9:
                cutoff_lbl = _format_et_str(target_window_cutoff_dt)
                if is_past_cutoff and not ignore_time_window:
                    sh_status = "SKIPPED_NO_EDGE"
                    sh_locked = True
                    base_report["tranche_stage"] = "CYCLE_COMPLETE"
                    base_report["closed_at_utc"] = now_iso
                    base_report["closed_at_et"] = now_et_str
                    sh_reason = (
                        f"شوک خبری خلاف‌روند افراطی (P₀ Implied = {p0_c:.1f}¢ < {P0_GIFT_BOOST_MIN_CENTS:.0f}¢) "
                        f"تا پایان پنجره ({cutoff_lbl}) تثبیت نشد ➔ {sh_status}."
                    )
                else:
                    sh_status = "WAITING_FOR_EDGE"
                    sh_locked = False
                    base_report["tranche_stage"] = "NO_POSITION"
                    sh_reason = (
                        f"شوک خبری خلاف‌روند افراطی (P₀ Implied = {p0_c:.1f}¢ < {P0_GIFT_BOOST_MIN_CENTS:.0f}¢): "
                        f"عدم اجرای Gift Boost و انتظار تا {cutoff_lbl} برای بازگشت به بازه امن [{P0_GIFT_BOOST_MIN_CENTS:.0f}¢..{P0_ANTI_CHASE_LOCK_CENTS:.0f}¢]."
                    )
                base_report["shock_guard_active"] = True
                base_report["gift_boost_triggered"] = False
                base_report["status"] = sh_status
                base_report["status_label_fa"] = STATUS_LABELS_FA[sh_status]
                base_report["exit_reason_fa"] = sh_reason
                base_report["is_locked_final"] = sh_locked
                base_report["decision_log"].append(f"[{now_et_str}] {sh_reason}")
                self._upsert_report(reports, base_report)
                _update_live_phase2_telemetry(False, "CYCLE_COMPLETE" if sh_locked else "NO_POSITION")
                self._push_event(
                    "WARN",
                    f"{event_ticker} ({target_date}): {sh_reason}",
                    now_utc=dt_now,
                    timeframe=timeframe,
                    target_date=target_date,
                    event_ticker=event_ticker,
                )
                return {
                    "action": sh_status,
                    "status": sh_status,
                    "in_target_window": in_target_window,
                    "tranche_stage": "CYCLE_COMPLETE" if sh_locked else "NO_POSITION",
                    "gift_boost_triggered": False,
                    "shock_guard_active": True,
                    "report_id": report_id,
                    "target_date": target_date,
                    "event_ticker": event_ticker,
                    "anchor_price_p0": anchor_p0,
                    "anchor_ticker": anchor_ticker,
                    "p0_implied_cents": p0_implied_cents,
                    "live_implied_move_usd": live_implied_move_usd,
                    "volatility_source": volatility_source,
                    "atr_14d": atr_14d,
                    "favorable_move_atr": favorable_move_atr,
                    "message": sh_reason,
                }

            if use_live_p0_cents and P0_GIFT_BOOST_MIN_CENTS - 1e-9 <= p0_c <= P0_GIFT_BOOST_MAX_CENTS + 1e-9:
                gift_boost_triggered = True
            elif (not use_live_p0_cents) and favorable_move_atr <= -gift_boost_thr + 1e-9:
                gift_boost_triggered = True

        # ---- Gate 2: DUAL_ATM_PULLBACK_V1 Strike Selection & Sizing (`[42..60]¢` / `[38..64]¢` ATM + Safer Pullback Limit) ----
        signal_win_prob_q = round(
            max(0.0, min(1.0, float(auto_res.get("win_rate_pct") or 50.0) / 100.0)),
            6,
        )
        dual_plan = self.kalshi_manager._select_dual_atm_pullback_pair(
            markets=board.get("markets") or [],
            predicted_dir=predicted_dir,
            bankroll_usd=sc_bankroll,
            max_order_usd=eff_max_budget,
            remaining_daily_exposure_usd=sc_rem_daily,
            consensus_sizing=eff_cs,
            signal_win_prob=signal_win_prob_q,
            max_spread_cents=max_spread_c,
        )
        raw_plan_legs = dual_plan.get("legs") if isinstance(dual_plan.get("legs"), list) else []

        selected_plan_legs: List[Dict[str, Any]] = []
        if dual_plan.get("available") and raw_plan_legs:
            leg1_cand = next(
                (lg for lg in raw_plan_legs if lg and str(lg.get("role") or "") != "pullback_limit"),
                None,
            )
            leg2_cand = next(
                (lg for lg in raw_plan_legs if lg and str(lg.get("role") or "") == "pullback_limit"),
                None,
            )
            if (
                leg1_cand is not None
                and int(leg1_cand.get("contracts") or 0) >= 1
                and DUAL_P1_FALLBACK_MIN_ASK_CENTS
                <= int(leg1_cand.get("price_cents") or 0)
                <= DUAL_P1_FALLBACK_MAX_ASK_CENTS
            ):
                # Honor custom elevated `min_net_edge_cents` only when user/test raises it above default 2.0¢
                custom_edge_gate_blocked = (
                    min_edge_c > DEFAULT_MIN_NET_EDGE_CENTS + 1e-9
                    and float(leg1_cand.get("net_edge_cents") or 0.0) < min_edge_c - 1e-9
                )
                if not custom_edge_gate_blocked:
                    selected_plan_legs.append(leg1_cand)
                    if leg2_cand is not None and int(leg2_cand.get("contracts") or 0) >= 1:
                        selected_plan_legs.append(leg2_cand)

        split_lbl = str(dual_plan.get("split_label") or "60/40")
        tranche_code = "DUAL_V1"
        tranche_label = f"DUAL ({split_lbl})"
        next_tranche_stage = "CYCLE_COMPLETE"
        base_report["tranche_number"] = 1
        base_report["tranche_code"] = tranche_code
        base_report["tranche_label"] = tranche_label
        base_report["tranche_stage"] = next_tranche_stage
        base_report["cycle_effective_budget_usd"] = cycle_effective_budget
        base_report["tranche_budget_usd"] = float(dual_plan.get("recommended_budget_usd") or cycle_effective_budget)
        base_report["gift_boost_triggered"] = gift_boost_triggered
        base_report["signal_win_prob_q"] = signal_win_prob_q
        base_report["w1"] = dual_plan.get("w1")
        base_report["w2"] = dual_plan.get("w2")

        def _record_no_qualifying_edge(extra_note: str = "") -> Dict[str, Any]:
            best_edge_txt = (
                f"{best_cand_snap['ticker']} ({best_cand_snap.get('ask_cents')}¢ · Net Edge {best_cand_snap['net_edge_cents']:+.2f}¢)"
                if best_cand_snap
                else "بدون مظنه Ask معتبر در بازه مجاز"
            )
            cutoff_et_lbl = _format_et_str(target_window_cutoff_dt)
            plan_reason = str(dual_plan.get("reason") or "").strip()
            note_sfx = f" · {extra_note}" if extra_note else (f" · {plan_reason}" if plan_reason else "")
            if is_past_cutoff and not ignore_time_window:
                status_no_edge = "SKIPPED_NO_EDGE"
                locked_flag = True
                base_report["tranche_stage"] = "CYCLE_COMPLETE"
                reason = (
                    f"پایان پنجره ورود ({cutoff_et_lbl}) بدون یافتن استرایک آستانه‌ای T-strike در بازه ATM "
                    f"[{DUAL_P1_FALLBACK_MIN_ASK_CENTS}¢..{DUAL_P1_FALLBACK_MAX_ASK_CENTS}¢] با اسپرد ≤ {max_spread_c}¢ "
                    f"(بهترین گزینه فعلی: {best_edge_txt}){note_sfx}."
                )
                base_report["closed_at_utc"] = now_iso
                base_report["closed_at_et"] = now_et_str
            else:
                status_no_edge = "WAITING_FOR_EDGE"
                locked_flag = False
                base_report["tranche_stage"] = "NO_POSITION"
                reason = (
                    f"در حال رصد تابلوی زنده تا پایان پنجره ورود ({cutoff_et_lbl}) در بازه ATM "
                    f"[{DUAL_P1_FALLBACK_MIN_ASK_CENTS}¢..{DUAL_P1_FALLBACK_MAX_ASK_CENTS}¢] با اسپرد ≤ {max_spread_c}¢ "
                    f"(بهترین گزینه فعلی: {best_edge_txt}){note_sfx}."
                )

            base_report["status"] = status_no_edge
            base_report["status_label_fa"] = STATUS_LABELS_FA[status_no_edge]
            base_report["exit_reason_fa"] = reason
            base_report["is_locked_final"] = locked_flag
            base_report["decision_log"].append(f"[{now_et_str}] {reason}")
            self._upsert_report(reports, base_report)
            _update_live_phase2_telemetry(False, "CYCLE_COMPLETE" if locked_flag else "NO_POSITION")
            self._push_event(
                "INFO",
                f"{event_ticker} ({target_date}): {reason}",
                now_utc=dt_now,
                timeframe=timeframe,
                target_date=target_date,
                event_ticker=event_ticker,
            )
            return {
                "action": status_no_edge,
                "in_target_window": in_target_window,
                "tranche_stage": "CYCLE_COMPLETE" if locked_flag else "NO_POSITION",
                "report_id": report_id,
                "target_date": target_date,
                "event_ticker": event_ticker,
                "anchor_price_p0": anchor_p0 if timeframe == "daily" else None,
                "anchor_ticker": anchor_ticker,
                "p0_implied_cents": p0_implied_cents,
                "live_implied_move_usd": live_implied_move_usd if timeframe == "daily" else None,
                "volatility_source": volatility_source if timeframe == "daily" else None,
                "atr_14d": atr_14d if timeframe == "daily" else None,
                "favorable_move_atr": favorable_move_atr if timeframe == "daily" else None,
                "message": reason,
            }

        if not selected_plan_legs:
            return _record_no_qualifying_edge()

        # ---- Step B.7: Execute DUAL_ATM_PULLBACK_V1 Basket (Leg 1 ATM Immediate + Leg 2 Resting Pullback Limit, Zero Auto-TP) ----
        mkt_by_tkr = {m["ticker"]: m for m in tradable_markets}
        order_legs_payload: List[Dict[str, Any]] = []
        for lg in selected_plan_legs:
            tkr = str(lg["ticker"])
            side = str(lg["side"]).upper()
            live_m = mkt_by_tkr.get(tkr) or {}
            bid_val = lg.get("bid_cents")
            if bid_val is None:
                bid_val = live_m.get("yes_bid_cents") if side == "YES" else live_m.get("no_bid_cents")
            cur_ask_val = lg.get("current_ask_cents")
            if cur_ask_val is None:
                cur_ask_val = live_m.get("yes_ask_cents") if side == "YES" else live_m.get("no_ask_cents")
            order_legs_payload.append(
                {
                    "role": lg["role"],
                    "ticker": tkr,
                    "side": side,
                    "count": int(lg["contracts"]),
                    "price_cents": int(lg["price_cents"]),
                    "bid_cents": bid_val,
                    "current_ask_cents": cur_ask_val,
                    "target_limit_cents": lg.get("target_limit_cents"),
                    "cancel_after_et": lg.get("cancel_after_et"),
                    "time_in_force": "good_till_canceled",
                    "strike_type": lg.get("strike_type"),
                    "floor_strike": lg.get("floor_strike"),
                    "cap_strike": lg.get("cap_strike"),
                    "fair_cents": lg.get("fair_cents"),
                    "total_twins": lg.get("total_twins"),
                    "win_twins": lg.get("win_twins"),
                }
            )

        exec_cap_usd = round(
            min(
                float(dual_plan.get("recommended_budget_usd") or cycle_effective_budget),
                eff_max_budget,
            ),
            2,
        )
        exec_resp = self.kalshi_manager.execute_dual_atm_pullback_basket(
            mode=kalshi_mode,
            legs=order_legs_payload,
            confirm_live=(exec_mode == "LIVE"),
            target_date=target_date,
            predicted_dir=predicted_dir,
            idem_seed=idem_key,
            maker_first_enabled=bool(cfg.get("maker_first_enabled", True)),
            maker_wait_sec=5.0,
            max_budget_cap_usd=exec_cap_usd,
        )

        plan_by_role = {str(p["role"]): p for p in selected_plan_legs}
        journal_legs: List[Dict[str, Any]] = []
        for ord_res in exec_resp["results"]:
            role_key = str(ord_res.get("role") or "atm_50")
            plan_lg = plan_by_role.get(role_key) or selected_plan_legs[0]
            tkr = str(plan_lg["ticker"])
            side = str(plan_lg["side"]).upper()
            live_m = mkt_by_tkr.get(tkr) or {}
            cur_bid = live_m.get("yes_bid_cents") if side == "YES" else live_m.get("no_bid_cents")
            is_pullback = role_key == "pullback_limit"

            oid = str(ord_res.get("order_id") or "")
            ord_st = str(ord_res.get("order_status") or ("RESTING" if is_pullback else "FILLED")).upper()
            req_cnt = int(ord_res.get("requested_count") or plan_lg.get("contracts") or 0)
            filled_cnt = int(ord_res.get("filled_count") or 0)
            rem_cnt = int(ord_res.get("remaining_count") or 0)
            maker_filled = int(ord_res.get("maker_filled_count") or 0)
            taker_filled = int(ord_res.get("taker_filled_count") or 0)

            if filled_cnt + rem_cnt <= 0:
                continue

            actual_p = int(ord_res.get("entry_price_cents") or plan_lg["price_cents"])
            actual_fee = _clean_num(ord_res.get("fee_dollars"), 0.0, 2)
            actual_cost = _clean_num(ord_res.get("total_cost_usd"), 0.0, 2)
            committed_cost = _clean_num(ord_res.get("committed_cost_usd"), actual_cost, 2)
            cancel_after_et = ord_res.get("cancel_after_et") if is_pullback else None

            if is_pullback:
                if ord_st == "FILLED" or (filled_cnt > 0 and rem_cnt == 0):
                    ord_st = "FILLED"
                    l_stat = "OPEN"
                    disp_cnt = filled_cnt
                elif ord_st == "PARTIAL" or (filled_cnt > 0 and rem_cnt > 0):
                    ord_st = "PARTIAL"
                    l_stat = "PARTIAL"
                    disp_cnt = filled_cnt
                else:
                    ord_st = "RESTING"
                    l_stat = "RESTING"
                    disp_cnt = req_cnt
            else:
                if filled_cnt > 0:
                    ord_st = "PARTIAL" if rem_cnt > 0 else "FILLED"
                    l_stat = "OPEN"
                    disp_cnt = filled_cnt
                else:
                    ord_st = "RESTING"
                    l_stat = "RESTING"
                    disp_cnt = rem_cnt

            fair_c_val = _clean_num(plan_lg.get("fair_cents"), 50.0, 2)
            ev_m = compute_fee_adjusted_edge_and_kelly(
                fair_prob=fair_c_val / 100.0,
                price_cents=float(actual_p),
                contracts=max(1, disp_cnt),
                is_maker=is_pullback or (maker_filled > 0 and taker_filled == 0),
            )
            unrl_init = (
                round(filled_cnt * (float(cur_bid) / 100.0) - actual_cost, 2)
                if (filled_cnt > 0 and cur_bid is not None)
                else 0.0
            )
            leg_entry: Dict[str, Any] = {
                "role": role_key,
                "role_label": plan_lg["role_label"],
                "bucket_label": plan_lg.get("bucket_label"),
                "base_weight_pct": int(plan_lg.get("base_weight_pct") or plan_lg.get("weight_pct") or 0),
                "weight_pct": int(plan_lg.get("weight_pct") or 0),
                "order_id": oid,
                "maker_order_id": ord_res.get("maker_order_id"),
                "taker_order_id": ord_res.get("taker_order_id"),
                "auto_tp_order_id": None,
                "order_status": ord_st,
                "cancel_after_et": cancel_after_et,
                "hold_to_settlement": True,
                "ticker": tkr,
                "strike_display": plan_lg["strike_display"],
                "strike_type": plan_lg.get("strike_type") or "greater",
                "floor_strike": plan_lg.get("floor_strike"),
                "cap_strike": plan_lg.get("cap_strike"),
                "side": side,
                "raw_contracts": int(plan_lg.get("raw_contracts") or req_cnt),
                "requested_contracts": req_cnt,
                "contracts": disp_cnt,
                "filled_contracts": filled_cnt,
                "maker_filled_contracts": maker_filled,
                "taker_filled_contracts": taker_filled,
                "remaining_contracts": rem_cnt,
                "canceled_contracts": 0,
                "entry_price_cents": actual_p,
                "current_ask_cents_at_entry": plan_lg.get("current_ask_cents"),
                "fair_cents": fair_c_val,
                "win_twins": int(plan_lg.get("win_twins") or 0),
                "total_twins": int(plan_lg.get("total_twins") or 0),
                "net_edge_cents": _clean_num(
                    ev_m.get("net_edge_cents") if ev_m.get("net_edge_cents") is not None else plan_lg.get("net_edge_cents"),
                    0.0,
                    2,
                ),
                "ev_per_dollar": _clean_num(
                    ev_m.get("ev_per_dollar") if ev_m.get("ev_per_dollar") is not None else plan_lg.get("ev_per_dollar"),
                    0.0,
                    4,
                ),
                "ev_per_dollar_pct": _clean_num(
                    ev_m.get("ev_per_dollar_pct") if ev_m.get("ev_per_dollar_pct") is not None else plan_lg.get("ev_per_dollar_pct"),
                    0.0,
                    2,
                ),
                "raw_quarter_kelly_pct": _clean_num(plan_lg.get("raw_quarter_kelly_pct"), 0.0, 2),
                "adjusted_quarter_kelly_pct": _clean_num(
                    plan_lg.get("adjusted_quarter_kelly_pct") or plan_lg.get("quarter_kelly_pct"),
                    0.0,
                    2,
                ),
                "fee_dollars": actual_fee,
                "total_cost_usd": actual_cost,
                "committed_cost_usd": committed_cost,
                "max_payout_usd": round(float(disp_cnt), 2),
                "auto_tp_cents": None,
                "tp_sell_contracts": 0,
                "freeroll_sell_count": 0,
                "runner_contracts": disp_cnt,
                "exit_strategy": "HOLD_TO_SETTLEMENT",
                "freeroll_tp_filled": False,
                "current_bid_cents": _clean_opt_num(cur_bid, 2),
                "exit_price_cents": None,
                "exit_fee_usd": 0.0,
                "payout_usd": None,
                "unrealized_pnl_usd": unrl_init,
                "realized_pnl_usd": None,
                "leg_status": l_stat,
                "settlement_gold_price": None,
                "exited_at": None,
            }
            if is_pullback:
                leg_entry["order_status_label"] = _format_leg2_pullback_status_label(leg_entry)
            else:
                leg_entry["order_status_label"] = f"FILLED ({filled_cnt}× @ {actual_p}¢ · بدون TP)"
            journal_legs.append(leg_entry)

        has_filled_leg1 = any(
            lg.get("role") != "pullback_limit" and (int(lg.get("filled_contracts") or 0) > 0 or int(lg.get("remaining_contracts") or 0) > 0)
            for lg in journal_legs
        )
        if not journal_legs or not has_filled_leg1:
            return _record_no_qualifying_edge("سفارش Maker پله ۱ پر نشد و مظنه Ask خارج از بازه [38¢..64¢] رفت")

        base_report["legs"] = journal_legs
        base_report["status"] = "OPEN"
        base_report["status_label_fa"] = STATUS_LABELS_FA["OPEN"]
        base_report["is_locked_final"] = True
        base_report["tranche_stage"] = "CYCLE_COMPLETE"
        base_report["realized_pnl_usd"] = None
        self._recompute_report_aggregates(base_report, dt_now)

        legs_desc_parts: List[str] = []
        for lg in journal_legs:
            if lg.get("role") == "pullback_limit":
                legs_desc_parts.append(
                    f"پله ۲: {lg['requested_contracts']}× {lg['side']} {lg['ticker']} [{lg.get('order_status_label')}]"
                )
            else:
                legs_desc_parts.append(
                    f"پله ۱ ATM: {lg['contracts']}× {lg['side']} {lg['ticker']} @ {lg['entry_price_cents']}¢ (بدون TP تا تسویه ۱۷:۰۰)"
                )
        legs_desc = " + ".join(legs_desc_parts)
        committed_tot = round(
            base_report["total_cost_usd"] + _clean_num(base_report.get("committed_resting_cost_usd"), 0.0, 2),
            2,
        )
        entry_msg = (
            f"ورود خودکار اتوپایلوت ({exec_mode} · {DUAL_PULLBACK_STRATEGY_ID}) [{tranche_label}] "
            f"{legs_desc} · احتمال سیگنال q={signal_win_prob_q:.1%} · ضریب توافق {eff_cs.get('effective_multiplier', 1.0):.2f}x · "
            f"هزینه پرشده فوری: ${base_report['total_cost_usd']:.2f} (کل تعهد با لیمیت پولبک: ${committed_tot:.2f})."
        )
        base_report["exit_reason_fa"] = (
            "نگهداری بدون حد سود (No-TP) تا تسویه ساعت ۱۷:۰۰ نیویورک + انقضای خودکار ۱۱:۳۰ ET برای بخش پرنشده پله ۲"
        )
        base_report["decision_log"].append(f"[{now_et_str}] {entry_msg}")

        self._upsert_report(reports, base_report)
        _update_live_phase2_telemetry(False, "CYCLE_COMPLETE", None)
        self._push_event(
            "SUCCESS",
            entry_msg,
            now_utc=dt_now,
            timeframe=timeframe,
            target_date=target_date,
            event_ticker=event_ticker,
        )
        return {
            "action": "ORDER_PLACED",
            "strategy_id": DUAL_PULLBACK_STRATEGY_ID,
            "in_target_window": in_target_window,
            "report_id": report_id,
            "tranche_code": tranche_code,
            "tranche_label": tranche_label,
            "tranche_stage": "CYCLE_COMPLETE",
            "gift_boost_triggered": gift_boost_triggered,
            "anchor_price_p0": anchor_p0 if timeframe == "daily" else None,
            "anchor_ticker": anchor_ticker,
            "p0_implied_cents": p0_implied_cents,
            "live_implied_move_usd": live_implied_move_usd if timeframe == "daily" else None,
            "volatility_source": volatility_source if timeframe == "daily" else None,
            "atr_14d": atr_14d if timeframe == "daily" else None,
            "favorable_move_atr": favorable_move_atr if timeframe == "daily" else None,
            "target_date": target_date,
            "event_ticker": event_ticker,
            "legs_count": len(journal_legs),
            "total_cost_usd": base_report["total_cost_usd"],
            "committed_resting_cost_usd": base_report.get("committed_resting_cost_usd", 0.0),
            "message": entry_msg,
        }

    def _upsert_report(self, reports: List[Dict[str, Any]], record: Dict[str, Any]) -> None:
        rid = record["report_id"]
        replaced = False
        for i, item in enumerate(reports):
            if item.get("report_id") == rid:
                reports[i] = record
                replaced = True
                break
        if not replaced:
            reports.insert(0, record)
        self._save_reports(reports)

    # ---- Manual One-Click Order / Barbell Auto-Journaling (`source = "MANUAL"`) ----
    def record_manual_trade_report(
        self,
        *,
        mode: str,
        target_date: Optional[str],
        predicted_dir: Optional[str],
        legs_input: List[Dict[str, Any]],
        order_results: List[Dict[str, Any]],
        timeframe: Optional[str] = None,
        chain_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        if not legs_input or not order_results:
            return None
        with self._cycle_thread_lock:
            dt_now = datetime.datetime.now(datetime.timezone.utc)
            now_iso = dt_now.isoformat()
            now_et_str = _format_et_str(dt_now)
            exec_mode = "LIVE" if str(mode or "dry_run").strip().lower() == "live" else "DRY_RUN"

            first_tkr = str(legs_input[0].get("ticker") or "").strip().upper()
            assert_silver_ticker_isolation(first_tkr)
            parts = first_tkr.split("-")
            event_ticker = f"{parts[0]}-{parts[1]}" if len(parts) >= 2 else first_tkr
            series_ticker = parts[0] if parts else DAILY_SERIES_TICKER

            prof = self.storage.get_profile(None)
            pq_path: Optional[Path] = self.storage.parquet_path(prof["id"])
            if pq_path is not None and not pq_path.exists():
                pq_path = None
            w_series = str(prof.get("kalshi_weekly_series") or WEEKLY_SERIES_TICKER).strip().upper()
            eff_tf = (
                "weekly"
                if (timeframe == "weekly" or (timeframe is None and series_ticker == w_series))
                else "daily"
            )

            chains_state = self.storage.load_chains_state(timeframe=eff_tf)
            req_cid = chain_id or chains_state["active_chain_id"]
            target_chain = next(
                (c for c in chains_state["all_chains"] if c["id"] == req_cid),
                chains_state["active_chain"],
            )
            ens_id = str(target_chain["id"]) if target_chain.get("is_ensemble") else None
            fallback_builtin = next(
                (c for c in chains_state["chains"] if c.get("locked_builtin") and not c.get("is_ensemble")),
                target_chain,
            )
            steps = (
                fallback_builtin["steps"]
                if (target_chain.get("is_empty") and not target_chain.get("steps"))
                else target_chain["steps"]
            )

            eff_date = target_date
            if not eff_date:
                ev_sd, _ = extract_ny_settlement_date_and_time({}, event_ticker=event_ticker)
                eff_date = ev_sd

            auto_res: Optional[Dict[str, Any]] = None
            if pq_path is not None:
                try:
                    manual_min_s = max(
                        1,
                        int(
                            target_chain["min_rows"]
                            if target_chain.get("min_rows") is not None
                            else target_chain.get("min_samples", 4 if eff_tf == "weekly" else 5)
                        ),
                    )
                    auto_res = self.smart_engine.run_auto_for_target(
                        profile_id=prof["id"],
                        parquet_path=pq_path,
                        conn=None,
                        tbl="",
                        target_date=eff_date,
                        chain_steps=steps,
                        min_samples=manual_min_s,
                        max_cap=target_chain.get("max_cap"),
                        include_today=False,
                        order_mode=str(target_chain.get("order_mode") or "priority"),
                        timeframe=eff_tf,
                        reference_chains=chains_state["chains"],
                        ensemble_id=ens_id,
                        consensus_sizing_enabled=True,
                    )
                    eff_date = auto_res["target_date"]
                except Exception:
                    auto_res = None

            kt = (auto_res or {}).get("kalshi_targets") or {}
            cs = (auto_res or {}).get("consensus_sizing") or {
                "tier": "FULL",
                "vote_ratio_label": "1/1",
                "raw_multiplier": 1.0,
                "effective_multiplier": 1.0,
                "barbell_split_label": "50/30/20",
                "anchor_weight_pct": 50,
                "sniper_weight_pct": 50,
                "badge_text": "ثبت دستی کاربر از پنل کالشی",
                "effective_badge_text": "ثبت دستی کاربر از پنل کالشی",
            }
            eff_pred = str(predicted_dir or (auto_res or {}).get("predicted_dir") or "UP").upper()

            role_labels_map = {
                "atm_50": "پله ۱ · ATM فوری (~۵۰¢ · بدون TP · دستی)",
                "pullback_limit": "پله ۲ · لیمیت پولبک امن (انقضا ۱۱:۳۰ ET · بدون TP · دستی)",
                "safe_anchor": "پله ۱ · Anchor ATM (دستی)",
                "accelerator": "پله ۲ · Accelerator (دستی)",
                "convex_runner": "پله ۳ · Convex Runner (دستی)",
                "sniper": "پله ۲ · اسنایپر (دستی)",
                "single": "سفارش تکی دستی",
            }
            has_dual_manual = any(
                str(lg.get("role") or "").lower() in ("atm_50", "pullback_limit")
                for lg in legs_input
            )

            journal_legs: List[Dict[str, Any]] = []
            for idx, (lg_in, ord_res) in enumerate(zip(legs_input, order_results), start=1):
                tkr = str(lg_in.get("ticker") or "")
                side = str(lg_in.get("side") or "YES").upper()
                cnt_i = int(lg_in.get("count") or 1)
                fair_c = _clean_num(lg_in.get("fair_cents"), 50.0, 2)
                role_str = str(lg_in.get("role") or ("single" if len(legs_input) == 1 else f"leg_{idx}"))
                is_pullback_man = role_str == "pullback_limit"
                cancel_et_man = (
                    str(ord_res.get("cancel_after_et") or lg_in.get("cancel_after_et") or DUAL_P2_CANCEL_AFTER_ET)
                    if is_pullback_man
                    else None
                )

                if exec_mode == "DRY_RUN":
                    rec = ord_res.get("order") or {}
                    oid = str(rec.get("order_id") or "")
                    tp_oid = None
                    actual_p = int(rec.get("price_cents") or lg_in.get("price_cents") or 50)
                    actual_fee = _clean_num(rec.get("fee_dollars"), 0.0, 2)
                    actual_cost = _clean_num(rec.get("total_cost_usd"), 0.0, 2)
                    comm_cost = _clean_num(rec.get("committed_cost_usd"), actual_cost, 2)
                    filled_c_man = int(
                        rec["filled_count"]
                        if rec.get("filled_count") is not None
                        else (0 if rec.get("status") == "resting" and is_pullback_man else cnt_i)
                    )
                    rem_c_man = int(
                        rec["remaining_count"]
                        if rec.get("remaining_count") is not None
                        else (cnt_i - filled_c_man)
                    )
                    l_stat = "RESTING" if rec.get("status") == "resting" else "OPEN"
                    ord_st_man = str(rec.get("order_status") or l_stat).upper()
                    tp_c_val = None if has_dual_manual else (
                        rec.get("auto_tp_cents")
                        if rec.get("auto_tp_cents") is not None
                        else (int(lg_in["auto_tp_cents"]) if lg_in.get("auto_tp_cents") else None)
                    )
                    tp_sell_cnt = 0 if has_dual_manual else (
                        int(rec["tp_sell_contracts"])
                        if rec.get("tp_sell_contracts") is not None
                        else (int(lg_in["tp_sell_count"]) if lg_in.get("tp_sell_count") else (cnt_i if tp_c_val else 0))
                    )
                else:
                    oid = str(ord_res.get("order_id") or "")
                    tp_resp_obj = (ord_res.get("auto_tp_order") or {}).get("response") or {}
                    tp_ord = tp_resp_obj.get("order") if isinstance(tp_resp_obj.get("order"), dict) else tp_resp_obj
                    tp_oid = str(tp_ord.get("order_id") or "") or None
                    actual_p = int(ord_res.get("entry_price_cents") or lg_in.get("price_cents") or 50)
                    filled_c_man = int(
                        ord_res["filled_count"]
                        if ord_res.get("filled_count") is not None
                        else int(ord_res.get("fill_count") or 0)
                    )
                    rem_c_man = int(
                        ord_res["remaining_count"]
                        if ord_res.get("remaining_count") is not None
                        else max(0, cnt_i - filled_c_man)
                    )
                    if ord_res.get("fee_dollars") is not None:
                        actual_fee = _clean_num(ord_res.get("fee_dollars"), 0.0, 2)
                        actual_cost = _clean_num(ord_res.get("total_cost_usd"), 0.0, 2)
                    elif is_pullback_man and filled_c_man == 0:
                        actual_fee = 0.0
                        actual_cost = 0.0
                    else:
                        actual_fee = compute_kalshi_taker_fee_dollars(cnt_i, round(actual_p / 100.0, 4))
                        actual_cost = round(cnt_i * (actual_p / 100.0) + actual_fee, 2)
                    comm_cost = _clean_num(ord_res.get("committed_cost_usd"), actual_cost, 2)
                    l_stat = "OPEN" if filled_c_man > 0 else "RESTING"
                    ord_st_man = str(ord_res.get("order_status") or ("FILLED" if filled_c_man > 0 else "RESTING")).upper()
                    tp_c_val = None if has_dual_manual else (int(lg_in["auto_tp_cents"]) if lg_in.get("auto_tp_cents") else None)
                    placed_tp_cnt = (ord_res.get("auto_tp_order") or {}).get("filled_contracts_covered")
                    if placed_tp_cnt is None:
                        placed_tp_cnt = (ord_res.get("auto_tp_order") or {}).get("sell_count")
                    tp_sell_cnt = 0 if has_dual_manual else (
                        int(placed_tp_cnt)
                        if placed_tp_cnt is not None
                        else (int(lg_in["tp_sell_count"]) if lg_in.get("tp_sell_count") else (cnt_i if tp_c_val else 0))
                    )

                ev_m = compute_fee_adjusted_edge_and_kelly(
                    fair_prob=fair_c / 100.0,
                    price_cents=float(actual_p),
                    contracts=max(1, cnt_i),
                    is_maker=is_pullback_man,
                )
                net_edge_c = _clean_num(ev_m.get("net_edge_cents"), round(fair_c - actual_p, 2), 2)
                role_lbl = role_labels_map.get(role_str, f"پله {idx} (دستی)")
                fl = lg_in.get("floor_strike")
                cp = lg_in.get("cap_strike")
                st_disp = f"> ${float(fl):,.2f}" if fl is not None else tkr
                runner_cnt = max(0, cnt_i - tp_sell_cnt)

                leg_man_obj: Dict[str, Any] = {
                    "role": role_str,
                    "role_label": role_lbl,
                    "weight_pct": round(100 / max(1, len(legs_input))),
                    "order_id": oid,
                    "auto_tp_order_id": tp_oid,
                    "order_status": ord_st_man,
                    "cancel_after_et": cancel_et_man,
                    "hold_to_settlement": tp_c_val is None,
                    "ticker": tkr,
                    "strike_display": st_disp,
                    "strike_type": str(lg_in.get("strike_type") or "greater"),
                    "floor_strike": _clean_opt_num(fl, 2),
                    "cap_strike": _clean_opt_num(cp, 2),
                    "side": side,
                    "raw_contracts": cnt_i,
                    "requested_contracts": cnt_i,
                    "contracts": cnt_i,
                    "filled_contracts": filled_c_man if has_dual_manual else None,
                    "remaining_contracts": rem_c_man if has_dual_manual else 0,
                    "canceled_contracts": 0,
                    "entry_price_cents": actual_p,
                    "fair_cents": fair_c,
                    "win_twins": int(lg_in.get("win_twins") or 0),
                    "total_twins": int(lg_in.get("total_twins") or (auto_res or {}).get("final_count") or 0),
                    "net_edge_cents": net_edge_c,
                    "ev_per_dollar": _clean_num(ev_m.get("ev_per_dollar"), 0.0, 4),
                    "ev_per_dollar_pct": _clean_num(ev_m.get("ev_per_dollar_pct"), 0.0, 2),
                    "raw_quarter_kelly_pct": 0.0,
                    "adjusted_quarter_kelly_pct": 0.0,
                    "fee_dollars": actual_fee,
                    "total_cost_usd": actual_cost,
                    "committed_cost_usd": comm_cost,
                    "max_payout_usd": round(float(cnt_i), 2),
                    "auto_tp_cents": tp_c_val,
                    "tp_sell_contracts": tp_sell_cnt,
                    "freeroll_sell_count": tp_sell_cnt if role_str == "safe_anchor" else 0,
                    "runner_contracts": runner_cnt,
                    "exit_strategy": (
                        "FREEROLL_PARTIAL_PLUS_RUNNER"
                        if (tp_c_val and 0 < tp_sell_cnt < cnt_i)
                        else ("AUTO_TP_FULL" if (tp_c_val and tp_sell_cnt >= cnt_i) else "HOLD_TO_SETTLEMENT")
                    ),
                    "freeroll_tp_filled": False,
                    "current_bid_cents": None,
                    "exit_price_cents": None,
                    "exit_fee_usd": 0.0,
                    "payout_usd": None,
                    "unrealized_pnl_usd": 0.0,
                    "realized_pnl_usd": None,
                    "leg_status": l_stat,
                    "settlement_gold_price": None,
                    "exited_at": None,
                }
                if leg_man_obj["filled_contracts"] is None:
                    del leg_man_obj["filled_contracts"]
                if is_pullback_man:
                    leg_man_obj["order_status_label"] = _format_leg2_pullback_status_label(leg_man_obj)
                journal_legs.append(leg_man_obj)

            rep_id = f"rep-man-{uuid.uuid4().hex[:10]}"
            manual_report: Dict[str, Any] = {
                "report_id": rep_id,
                "idempotency_key": f"manual:{rep_id}",
                "strategy_id": DUAL_PULLBACK_STRATEGY_ID,
                "strategy_badge_fa": DUAL_PULLBACK_BADGE_FA,
                "tranche_stage": "CYCLE_COMPLETE",
                "is_locked_final": True,
                "created_at_utc": now_iso,
                "created_at_et": now_et_str,
                "updated_at_utc": now_iso,
                "updated_at_et": now_et_str,
                "closed_at_utc": None,
                "closed_at_et": None,
                "source": "MANUAL",
                "trigger_source": "USER_CLICK",
                "execution_mode": exec_mode,
                "profile_id": prof["id"],
                "timeframe": eff_tf,
                "target_date": eff_date or dt_now.astimezone(NY_TZ).strftime("%Y-%m-%d"),
                "event_ticker": event_ticker,
                "series_ticker": series_ticker,
                "configured_chain_id": str(target_chain["id"]),
                "auto_top1_meta": None,
                "chain_id": str(target_chain["id"]),
                "chain_name": str(target_chain["name"]),
                "is_ensemble": bool((auto_res or {}).get("is_ensemble")),
                "predicted_dir": eff_pred,
                "recommended_side": "NO" if eff_pred == "DOWN" else "YES",
                "unique_twins_count": int((auto_res or {}).get("final_count") or 0),
                "up_twins": int((auto_res or {}).get("up_count") or 0),
                "down_twins": int((auto_res or {}).get("down_count") or 0),
                "confidence_pct": _clean_num((auto_res or {}).get("win_rate_pct"), 0.0, 2),
                "base_price": _clean_num(kt.get("base_price"), 0.0, 2),
                "base_price_source": str(kt.get("base_price_source") or "latest_settled_close"),
                "implied_spot_price": None,
                "tp1": self._compact_target_level(kt.get("tp1")),
                "tp2": self._compact_target_level(kt.get("tp2")),
                "tp3": self._compact_target_level(kt.get("tp3")),
                "adverse_bound": self._compact_target_level(kt.get("adverse_bound")),
                "consensus_sizing": cs,
                "member_votes": self._extract_member_votes_snapshot(auto_res) if auto_res else [],
                "best_candidate_snapshot": None,
                "legs": journal_legs,
                "status": "OPEN",
                "status_label_fa": STATUS_LABELS_FA["OPEN"],
                "exit_reason_fa": (
                    "نگهداری بدون حد سود (No-TP) تا تسویه ساعت ۱۷:۰۰ نیویورک + انقضای ۱۱:۳۰ ET پله ۲"
                    if has_dual_manual
                    else "پوزیشن ثبت‌شده دستی — نگهداری تا تسویه ۱۷:۰۰ نیویورک"
                ),
                "settlement_gold_price": None,
                "decision_log": [
                    f"[{now_et_str}] ثبت سفارش دستی توسط کاربر از پنل کالشی ({exec_mode} · {len(journal_legs)} پایه)."
                ],
            }
            self._recompute_report_aggregates(manual_report, dt_now)
            reports = self._load_reports()
            reports.insert(0, manual_report)
            self._save_reports(reports)
            return manual_report

    # ---- Status, Filtered Daily Reports + KPI Summary & Multi-Sheet XLSX Export ----
    def _build_phase2_status_telemetry(
        self,
        *,
        cfg: Dict[str, Any],
        reports: List[Dict[str, Any]],
        today_et: str,
        now_et_str: str,
    ) -> Dict[str, Any]:
        anchors = self._load_anchors()
        live_snap = dict(self._last_phase2_telemetry or {})
        active_date = str(live_snap.get("target_date") or "").strip()

        daily_ap_reports = [
            r
            for r in reports
            if r.get("source") == "AUTOPILOT" and str(r.get("timeframe") or "daily").lower() == "daily"
        ]
        if not active_date:
            cand_dates = sorted(
                {
                    str(r.get("target_date") or "")
                    for r in daily_ap_reports
                    if str(r.get("target_date") or "") >= today_et
                }
                | {k for k in anchors.keys() if k >= today_et}
            )
            if cand_dates:
                active_date = cand_dates[-1]
            elif daily_ap_reports:
                active_date = str(daily_ap_reports[0].get("target_date") or today_et)
            else:
                active_date = today_et

        anchor_entry = anchors.get(active_date) if isinstance(anchors.get(active_date), dict) else {}
        atr_val = _clean_opt_num(live_snap.get("atr_14d"), 2)
        if atr_val is None:
            try:
                prof, pq_path = self._resolve_active_profile_and_parquet()
                atr_val = self.compute_atr_14d(prof["id"], pq_path, target_date=active_date)
            except Exception:
                atr_val = DEFAULT_ATR_14D_USD

        date_reps = [r for r in daily_ap_reports if str(r.get("target_date") or "") == active_date]
        t1_rep = next(
            (
                r
                for r in date_reps
                if int(r.get("tranche_number") or 1) == 1
                and not str(r.get("idempotency_key") or "").endswith(":T2")
            ),
            None,
        )
        t2_rep = next(
            (
                r
                for r in date_reps
                if int(r.get("tranche_number") or 1) == 2
                or str(r.get("idempotency_key") or "").endswith(":T2")
            ),
            None,
        )

        leg1_status_label: Optional[str] = None
        leg2_status_label: Optional[str] = None
        leg2_order_status: Optional[str] = None
        leg2_committed_cost = 0.0

        if t1_rep is None:
            tranche_stage = "NO_POSITION"
            t1_status = "WAITING"
            t1_label = "پله ۱ · ATM (~50¢)"
            t1_cost = 0.0
            t2_status = "PENDING_ENTRY"
            t2_label = "پله ۲ · لیمیت پولبک (11:30 ET)"
            t2_cost = 0.0
        else:
            t1_status = str(t1_rep.get("status") or "OPEN")
            rep_legs = t1_rep.get("legs") or []
            p1_leg = next((l for l in rep_legs if str(l.get("role") or "") != "pullback_limit"), None)
            p2_leg = next((l for l in rep_legs if str(l.get("role") or "") == "pullback_limit"), None)

            if t1_status in WAITING_POSITION_STATUSES and active_date != LOCKED_TONIGHT_TARGET_DATE:
                tranche_stage = "NO_POSITION"
            else:
                # Under DUAL_ATM_PULLBACK_V1 (and strictly for 2026-12-22 tonight), any existing position is CYCLE_COMPLETE!
                tranche_stage = "CYCLE_COMPLETE"

            if p1_leg is not None:
                t1_label = f"پله ۱ · ATM ({p1_leg.get('entry_price_cents')}¢)"
                t1_cost = _clean_num(p1_leg.get("total_cost_usd"), _clean_num(t1_rep.get("total_cost_usd"), 0.0, 2), 2)
                leg1_status_label = str(
                    p1_leg.get("order_status_label")
                    or f"FILLED ({p1_leg.get('contracts')}× @ {p1_leg.get('entry_price_cents')}¢ · بدون TP)"
                )
            else:
                t1_label = str(t1_rep.get("tranche_label") or "پله ۱ · ATM (~50¢)")
                t1_cost = _clean_num(t1_rep.get("total_cost_usd"), 0.0, 2)

            if p2_leg is not None:
                leg2_order_status = str(p2_leg.get("order_status") or p2_leg.get("leg_status") or "RESTING").upper()
                leg2_status_label = _format_leg2_pullback_status_label(p2_leg)
                t2_label = f"پله ۲ · لیمیت پولبک ({p2_leg.get('entry_price_cents')}¢)"
                t2_status = leg2_status_label
                t2_cost = _clean_num(p2_leg.get("total_cost_usd"), 0.0, 2)
                leg2_committed_cost = _clean_num(p2_leg.get("committed_cost_usd"), 0.0, 2)
            elif t2_rep is not None:
                t2_status = str(t2_rep.get("status") or "OPEN")
                t2_label = str(t2_rep.get("tranche_label") or "T2 (40%)")
                t2_cost = _clean_num(t2_rep.get("total_cost_usd"), 0.0, 2)
            else:
                t2_label = "پله ۲ · لیمیت پولبک (11:30 ET)"
                t2_status = "LOCKED_SINGLE_CYCLE" if t1_status in EXECUTED_POSITION_STATUSES else t1_status
                t2_cost = 0.0

        anchor_p0_val = (
            _clean_opt_num((anchor_entry or {}).get("anchor_price_p0"), 2)
            or _clean_opt_num(live_snap.get("anchor_price_p0"), 2)
            or _clean_opt_num((t1_rep or {}).get("anchor_price_p0") or (t1_rep or {}).get("base_price"), 2)
        )
        anchor_tkr_val = (
            (anchor_entry or {}).get("anchor_ticker")
            or live_snap.get("anchor_ticker")
            or (t2_rep or t1_rep or {}).get("anchor_ticker")
        )
        anchor_strike_val = (
            _clean_opt_num((anchor_entry or {}).get("anchor_strike_val"), 2)
            or _clean_opt_num(live_snap.get("anchor_strike_val"), 2)
            or _clean_opt_num((t2_rep or t1_rep or {}).get("anchor_strike_val"), 2)
        )
        anchor_src_val = (
            (anchor_entry or {}).get("anchor_source")
            or live_snap.get("anchor_source")
            or (t1_rep or {}).get("anchor_source")
        )
        p0_cents_val = _clean_opt_num(
            live_snap.get("p0_implied_cents")
            if live_snap.get("target_date") == active_date and live_snap.get("p0_implied_cents") is not None
            else ((t2_rep or t1_rep or {}).get("p0_implied_cents")),
            2,
        )
        live_move_val = _clean_opt_num(
            live_snap.get("live_implied_move_usd")
            if live_snap.get("target_date") == active_date and live_snap.get("live_implied_move_usd") is not None
            else ((t2_rep or t1_rep or {}).get("live_implied_move_usd")),
            2,
        )
        vol_src_val = (
            live_snap.get("volatility_source")
            if live_snap.get("target_date") == active_date and live_snap.get("volatility_source")
            else ((t2_rep or t1_rep or {}).get("volatility_source") or "PARQUET_ATR_FALLBACK")
        )
        liq_cnt_val = (
            int(live_snap["liquid_strikes_count"])
            if live_snap.get("target_date") == active_date and live_snap.get("liquid_strikes_count") is not None
            else int((t2_rep or t1_rep or {}).get("liquid_strikes_count") or 0)
        )
        fav_atr_val = _clean_opt_num(
            live_snap.get("favorable_move_atr")
            if live_snap.get("target_date") == active_date and live_snap.get("favorable_move_atr") is not None
            else ((t2_rep or t1_rep or {}).get("favorable_move_atr")),
            4,
        )
        spot_now_val = _clean_opt_num(
            live_snap.get("spot_price_now")
            if live_snap.get("target_date") == active_date and live_snap.get("spot_price_now") is not None
            else ((t2_rep or t1_rep or {}).get("implied_spot_price")),
            2,
        )
        anti_chase_active = bool(
            (live_snap.get("target_date") == active_date and live_snap.get("anti_chase_active"))
            or any(r.get("status") == "WAITING_PULLBACK_ANTI_CHASE" for r in date_reps)
        )

        return {
            "enabled": bool(cfg.get("anchor_two_tranche_enabled", True)),
            "strategy_id": DUAL_PULLBACK_STRATEGY_ID,
            "target_date": active_date,
            "event_ticker": live_snap.get("event_ticker")
            or (anchor_entry or {}).get("event_ticker")
            or (t1_rep or {}).get("event_ticker"),
            "anchor_price_p0": anchor_p0_val,
            "anchor_ticker": anchor_tkr_val,
            "anchor_strike_val": anchor_strike_val,
            "anchor_source": anchor_src_val,
            "spot_price_now": spot_now_val,
            "p0_implied_cents": p0_cents_val,
            "live_implied_move_usd": live_move_val if live_move_val is not None else atr_val,
            "volatility_source": vol_src_val,
            "liquid_strikes_count": liq_cnt_val,
            "atr_14d": atr_val,
            "favorable_move_atr": fav_atr_val,
            "predicted_dir": live_snap.get("predicted_dir") or (t1_rep or {}).get("predicted_dir"),
            "tranche_stage": tranche_stage,
            "tranche1_weight": float(cfg.get("tranche1_weight", 0.60)),
            "tranche2_weight": round(1.0 - float(cfg.get("tranche1_weight", 0.60)), 4),
            "tranche1_label": t1_label,
            "tranche1_status": t1_status,
            "tranche1_cost_usd": t1_cost,
            "tranche2_label": t2_label,
            "tranche2_status": t2_status,
            "tranche2_cost_usd": t2_cost,
            "leg1_status_label": leg1_status_label,
            "leg2_order_status": leg2_order_status,
            "leg2_status_label": leg2_status_label,
            "leg2_committed_cost_usd": leg2_committed_cost,
            "cancel_after_et": DUAL_P2_CANCEL_AFTER_ET,
            "anti_chase_active": anti_chase_active,
            "anti_chase_max_atr": float(cfg.get("anti_chase_max_atr", 0.60)),
            "anti_chase_pullback_atr": 0.45,
            "gift_boost_atr": float(cfg.get("gift_boost_atr", 0.25)),
            "p0_anti_chase_lock_cents": P0_ANTI_CHASE_LOCK_CENTS,
            "p0_anti_chase_unlock_cents": P0_ANTI_CHASE_UNLOCK_CENTS,
            "p0_gift_boost_min_cents": P0_GIFT_BOOST_MIN_CENTS,
            "p0_gift_boost_max_cents": P0_GIFT_BOOST_MAX_CENTS,
            "updated_at_et": live_snap.get("updated_at_et") or now_et_str,
        }

    def _build_perp_status_telemetry(
        self,
        *,
        dt_now: datetime.datetime,
        cfg: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        poll_sec = max(5, int(cfg.get("poll_interval_sec") or 60))
        audit_opt: Optional[Dict[str, Any]] = None
        prof_opt: Optional[Dict[str, Any]] = None
        try:
            prof_opt, pq_opt = self._resolve_active_profile_and_parquet()
            audit_opt = self.engine.get_dataset_audit(prof_opt["id"], pq_opt)
        except Exception:
            prof_opt = None
            audit_opt = None

        sess = self._resolve_perp_session_window(
            dt_now=dt_now,
            audit=audit_opt,
            ignore_time_window=False,
            poll_interval_sec=poll_sec,
        )

        cached = dict(self._last_perp_telemetry or {})
        telemetry: Dict[str, Any] = {
            "ticker": PERP_MARKET_TICKER,
            "strategy_id": PLAYBOOK_STRATEGY_ID,
            "active_date": sess["eval_target_date"],
            "week_monday": cached.get("week_monday"),
            "week_friday": cached.get("week_friday"),
            "week_open_p0": cached.get("week_open_p0"),
            "pattern_code": cached.get("pattern_code"),
            "category": cached.get("category"),
            "category_label_fa": cached.get("category_label_fa"),
            "command": cached.get("command"),
            "command_label_fa": cached.get("command_label_fa"),
            "weekly_trend_dir": cached.get("weekly_trend_dir"),
            "weekly_vote_ratio_label": cached.get("weekly_vote_ratio_label"),
            "target_sign": cached.get("target_sign", 0),
            "target_position": cached.get("target_position", "FLAT"),
            "target_position_fa": cached.get("target_position_fa", "خنثی (FLAT)"),
            "target_leverage": cached.get("target_leverage", 0.0),
            "current_contracts": cached.get("current_contracts", 0.0),
            "target_contracts": cached.get("target_contracts", 0.0),
            "delta_contracts": cached.get("delta_contracts", 0.0),
            "share_price_usd": cached.get("share_price_usd"),
            "contract_price_usd": cached.get("contract_price_usd"),
            "base_budget_usd": float(cfg.get("perp_base_budget_usd") or 100.0),
            "block_mode": cfg.get("perp_block_mode") or BLOCK_MODE_TWO_WAY_FLIP,
            "zigzag_mode": cfg.get("perp_zigzag_mode") or ZIGZAG_MODE_WEEKLY_TREND_OPEN,
            "window_slot": sess["window_slot"],
            "market_open": sess["market_open"],
            "in_eval_window": sess["in_eval_window"],
            "is_holiday": sess["is_holiday"],
            "last_scheduler_action": cached.get("last_scheduler_action"),
            "last_scheduler_executed": bool(cached.get("last_scheduler_executed", False)),
            "last_scheduler_message_fa": cached.get("last_scheduler_message_fa") or sess["reason_fa"],
            "last_scheduler_at_et": cached.get("last_scheduler_at_et") or self._last_check_et,
            "next_check_utc": sess["next_check_utc"],
            "next_check_et": sess["next_check_et"],
        }

        if prof_opt is not None and audit_opt and (audit_opt.get("dates") or []):
            try:
                snap = self.build_weekly_perp_playbook_snapshot(
                    profile_id=prof_opt["id"],
                    target_date=sess["eval_target_date"],
                    block_mode=cfg.get("perp_block_mode"),
                    zigzag_mode=cfg.get("perp_zigzag_mode"),
                    base_budget_usd=float(cfg.get("perp_base_budget_usd") or 100.0),
                    force_refresh_quote=False,
                )
                pb = snap.get("playbook") or {}
                act_d = pb.get("active_day_plan") or {}
                d_prev = snap.get("delta_preview") or {}
                q_s = snap.get("quote") or {}
                exec_m = str(cfg.get("execution_mode") or "DRY_RUN").strip().upper()
                cur_c = (
                    float(((snap.get("live_account") or {}).get("current_contracts")) or 0.0)
                    if (exec_m == "LIVE" and (snap.get("live_account") or {}).get("margin_enabled"))
                    else float(((snap.get("paper_ledger") or {}).get("current_contracts")) or 0.0)
                )
                telemetry.update(
                    {
                        "active_date": act_d.get("date") or sess["eval_target_date"],
                        "week_monday": snap.get("week_monday"),
                        "week_friday": snap.get("week_friday"),
                        "week_open_p0": snap.get("week_open_p0"),
                        "pattern_code": pb.get("pattern_code"),
                        "category": pb.get("category"),
                        "category_label_fa": pb.get("category_label_fa"),
                        "command": pb.get("command"),
                        "command_label_fa": pb.get("command_label_fa"),
                        "weekly_trend_dir": pb.get("weekly_trend_dir") or pb.get("weekly_tie_dir"),
                        "weekly_vote_ratio_label": pb.get("weekly_vote_ratio_label"),
                        "target_sign": act_d.get("target_sign", 0),
                        "target_position": act_d.get("target_position", "FLAT"),
                        "target_position_fa": act_d.get("target_position_fa", "خنثی (FLAT)"),
                        "target_leverage": act_d.get("target_leverage", 0.0),
                        "current_contracts": cur_c,
                        "target_contracts": d_prev.get("target_contracts", act_d.get("target_contracts", 0.0)),
                        "delta_contracts": d_prev.get("delta_contracts", 0.0),
                        "share_price_usd": q_s.get("share_price_usd"),
                        "contract_price_usd": q_s.get("contract_mark_price"),
                        "base_budget_usd": snap.get("base_budget_usd"),
                        "block_mode": snap.get("block_mode"),
                        "zigzag_mode": snap.get("zigzag_mode"),
                    }
                )
            except Exception:
                pass

        return telemetry, sess

    def get_status(self, now_utc: Optional[datetime.datetime] = None) -> Dict[str, Any]:
        dt_now = now_utc or datetime.datetime.now(datetime.timezone.utc)
        ny_now = dt_now.astimezone(NY_TZ)
        now_hm = ny_now.strftime("%H:%M")
        today_et = ny_now.strftime("%Y-%m-%d")
        now_et_full = _format_et_str(dt_now)

        cfg = self.get_config()
        perp_telemetry, sess = self._build_perp_status_telemetry(dt_now=dt_now, cfg=cfg)
        in_window = bool(sess["in_eval_window"] and not sess["is_holiday"])

        reports = self._load_reports()
        open_reports_count = sum(1 for r in reports if r.get("status") in ("OPEN", "FREEROLL_RUNNER"))
        cur_perp_cnt = float(perp_telemetry.get("current_contracts") or 0.0)
        open_positions_count = max(open_reports_count, 1 if abs(cur_perp_cnt) >= 0.01 else 0)

        if not cfg["enabled"]:
            today_cycle_state = "DISABLED"
            today_cycle_label_fa = "ربات KXAMZNPERP خاموش است"
        elif sess["is_holiday"]:
            today_cycle_state = "SKIP_MARKET_HOLIDAY"
            today_cycle_label_fa = f"تعطیلی کامل بازار ({sess['active_date']}) · عدم ارسال سفارش"
        elif not sess["market_open"]:
            today_cycle_state = "WAITING_FOR_WINDOW"
            today_cycle_label_fa = "بازار پرپ بسته است (یکشنبه ۱۸:۰۰ تا جمعه ۱۷:۰۰ ET)"
        elif not sess["in_eval_window"]:
            today_cycle_state = "WAITING_FOR_WINDOW"
            today_cycle_label_fa = "در انتظار بازگشایی سشن ۱۸:۰۵ ET"
        elif abs(cur_perp_cnt) >= 0.01:
            today_cycle_state = "POSITION_ENTERED"
            p_dir_lbl = "LONG" if cur_perp_cnt > 0 else "SHORT"
            today_cycle_label_fa = (
                f"پوزیشن فعال {PERP_MARKET_TICKER}: {p_dir_lbl} ({cur_perp_cnt:+.2f} قرارداد ۰.۰۲ سهمی)"
            )
        else:
            today_cycle_state = "SCANNING_WINDOW"
            today_cycle_label_fa = (
                f"در پنجره فعال {PERP_MARKET_TICKER} · پترن {perp_telemetry.get('pattern_code') or '—'}"
            )

        phase2_telemetry = self._build_phase2_status_telemetry(
            cfg=cfg,
            reports=reports,
            today_et=today_et,
            now_et_str=now_et_full,
        )
        k_status = self.kalshi_manager.get_public_status()
        price_sync_status = (
            self.price_updater.get_status(now_utc=dt_now)
            if self.price_updater is not None
            else None
        )
        return {
            "strategy_id": PLAYBOOK_STRATEGY_ID,
            "strategy_badge_fa": PERP_AUTOPILOT_BADGE_FA,
            "active_ticker": ACTIVE_EXECUTION_TICKER,
            "config": cfg,
            "perp_telemetry": perp_telemetry,
            "phase2_telemetry": phase2_telemetry,
            "price_sync": price_sync_status,
            "scheduler_running": self._scheduler_running,
            "kalshi_connected": bool(k_status.get("connected")),
            "now_utc": dt_now.isoformat(),
            "now_et": now_et_full,
            "now_et_hm": now_hm,
            "today_et_date": today_et,
            "in_entry_window": in_window,
            "last_check_utc": self._last_check_utc,
            "last_check_et": self._last_check_et,
            "next_check_utc": sess["next_check_utc"],
            "next_check_et": sess["next_check_et"],
            "today_cycle_state": today_cycle_state,
            "today_cycle_label_fa": today_cycle_label_fa,
            "open_positions_count": open_positions_count,
            "total_reports_count": len(reports),
            "last_cycle_summary": self._last_cycle_summary,
            "recent_events": list(self._recent_events[:25]),
        }

    def delete_daily_report(self, report_id: str) -> Dict[str, Any]:
        """
        Delete a `SKIPPED_*` / `T2_SKIPPED_*` / `WAITING_*` report or a `DRY_RUN` test report and release its
        anti-duplicate `idempotency_key` lock (plus linked Dry-Run paper orders).
        Executed real-money `LIVE` records remain immutable for financial audit integrity (raises ValueError).
        """
        rid = str(report_id or "").strip()
        if not rid:
            raise KeyError("شناسه رکورد گزارش الزامی است.")

        with self._cycle_thread_lock, self._file_lock:
            reports = self._load_reports()
            idx = next((i for i, r in enumerate(reports) if str(r.get("report_id") or "") == rid), None)
            if idx is None:
                raise KeyError(f"رکورد گزارش '{rid}' در دفتر گزارش روزانه یافت نشد.")

            target = reports[idx]
            status = str(target.get("status") or "").strip().upper()
            exec_mode = str(target.get("execution_mode") or "DRY_RUN").strip().upper()

            is_skipped_or_waiting = (
                status.startswith("SKIPPED_")
                or status.startswith("T2_SKIPPED_")
                or status.startswith("WAITING_")
                or status == "MARKET_DATA_UNAVAILABLE"
            )
            is_dry_run = exec_mode == "DRY_RUN"

            if not (is_skipped_or_waiting or is_dry_run):
                raise ValueError(
                    "رکوردهای اجراشده در حالت واقعی (LIVE) برای حفظ حسابرسی مالی غیرقابل حذف هستند."
                )

            removed_paper_cnt = 0
            if is_dry_run:
                paper_oids = {
                    str(lg.get("order_id") or "")
                    for lg in (target.get("legs") or [])
                    if str(lg.get("order_id") or "").startswith("paper-")
                }
                if paper_oids:
                    paper_trades = self.kalshi_manager._load_paper_trades()
                    kept_trades = [
                        t for t in paper_trades if str(t.get("order_id") or "") not in paper_oids
                    ]
                    removed_paper_cnt = len(paper_trades) - len(kept_trades)
                    if removed_paper_cnt > 0:
                        self.kalshi_manager._save_paper_trades(kept_trades)

            parent_id = str(target.get("parent_report_id") or "")
            reports.pop(idx)
            if parent_id:
                for p_item in reports:
                    if str(p_item.get("report_id") or "") == parent_id:
                        if str(p_item.get("linked_t2_report_id") or "") == rid:
                            p_item["linked_t2_report_id"] = None
                        p_item["t2_status"] = None
                        p_item["t2_anti_chase_triggered"] = False
                        if p_item.get("tranche_code") == "T1":
                            p_item["tranche_stage"] = "TRANCHE_1_OPEN"
                        break

            self._save_reports(reports)

            self._push_event(
                "INFO",
                f"رکورد گزارش {rid} ({target.get('event_ticker')} · {target.get('target_date')} · "
                f"{exec_mode}/{status}) حذف شد و قفل ضدتکرار آزاد گردید.",
                timeframe=target.get("timeframe"),
                target_date=target.get("target_date"),
                event_ticker=target.get("event_ticker"),
            )

            return {
                "deleted_report_id": rid,
                "released_idempotency_key": target.get("idempotency_key"),
                "timeframe": target.get("timeframe"),
                "target_date": target.get("target_date"),
                "event_ticker": target.get("event_ticker"),
                "execution_mode": exec_mode,
                "previous_status": status,
                "removed_paper_orders_count": removed_paper_cnt,
            }

    def query_daily_reports(
        self,
        *,
        timeframe: str = "all",
        mode: str = "all",
        status: str = "all",
        source: str = "all",
        limit: int = 200,
    ) -> Dict[str, Any]:
        all_reports = self._load_reports()
        tf_f = str(timeframe or "all").strip().lower()
        mode_f = str(mode or "all").strip().upper().replace("-", "_")
        stat_f = str(status or "all").strip().upper()
        src_f = str(source or "all").strip().upper()

        filtered: List[Dict[str, Any]] = []
        for r in all_reports:
            if tf_f in ("daily", "weekly") and str(r.get("timeframe") or "").lower() != tf_f:
                continue
            if mode_f in ("DRY_RUN", "LIVE") and str(r.get("execution_mode") or "").upper() != mode_f:
                continue
            if src_f in ("AUTOPILOT", "MANUAL") and str(r.get("source") or "").upper() != src_f:
                continue
            r_st = str(r.get("status") or "").upper()
            if stat_f not in ("ALL", ""):
                if stat_f == "OPEN":
                    if r_st not in ("OPEN", "FREEROLL_RUNNER", *WAITING_POSITION_STATUSES):
                        continue
                elif stat_f == "SETTLED":
                    if r_st not in CLOSED_POSITION_STATUSES:
                        continue
                elif stat_f == "SKIPPED":
                    if r_st not in SKIPPED_POSITION_STATUSES:
                        continue
                elif r_st != stat_f:
                    continue
            filtered.append(r)

        kpi_summary = self._compute_kpi_summary(filtered)
        safe_lim = max(1, min(1000, int(limit or 200)))
        return {
            "strategy_id": PLAYBOOK_STRATEGY_ID,
            "strategy_badge_fa": PERP_AUTOPILOT_BADGE_FA,
            "total_matching": len(filtered),
            "kpi_summary": kpi_summary,
            "reports": filtered[:safe_lim],
        }

    @staticmethod
    def _compute_kpi_summary(items: List[Dict[str, Any]]) -> Dict[str, Any]:
        total_cnt = len(items)
        open_cnt = 0
        waiting_cnt = 0
        tp_hit_cnt = 0
        settled_win_cnt = 0
        settled_loss_cnt = 0
        skipped_cnt = 0

        win_cnt = 0
        loss_cnt = 0
        total_fees = 0.0
        total_invested = 0.0
        open_exposure = 0.0
        unrealized_pnl = 0.0
        realized_pnl = 0.0

        for r in items:
            st = str(r.get("status") or "").upper()
            total_fees += _clean_num(r.get("total_fee_usd"), 0.0, 2)
            total_invested += _clean_num(r.get("total_cost_usd"), 0.0, 2)
            open_exposure += _clean_num(r.get("open_exposure_usd"), 0.0, 2)
            unrealized_pnl += _clean_num(r.get("unrealized_pnl_usd"), 0.0, 2)

            if r.get("realized_pnl_usd") is not None and st in EXECUTED_POSITION_STATUSES:
                realized_pnl += _clean_num(r.get("realized_pnl_usd"), 0.0, 2)

            if st in ("OPEN", "FREEROLL_RUNNER"):
                open_cnt += 1
            elif st in WAITING_POSITION_STATUSES:
                waiting_cnt += 1
            elif st == "TP_HIT":
                tp_hit_cnt += 1
                if _clean_num(r.get("realized_pnl_usd"), 0.0, 2) >= 0:
                    win_cnt += 1
                else:
                    loss_cnt += 1
            elif st == "SETTLED_WIN":
                settled_win_cnt += 1
                win_cnt += 1
            elif st == "SETTLED_LOSS":
                settled_loss_cnt += 1
                loss_cnt += 1
            elif st in SKIPPED_POSITION_STATUSES:
                skipped_cnt += 1

        closed_cnt = win_cnt + loss_cnt
        win_rate = round((win_cnt / closed_cnt) * 100.0, 2) if closed_cnt > 0 else 0.0
        executed_cnt = open_cnt + tp_hit_cnt + settled_win_cnt + settled_loss_cnt

        return {
            "total_reports": total_cnt,
            "executed_positions_count": executed_cnt,
            "open_count": open_cnt,
            "waiting_count": waiting_cnt,
            "tp_hit_count": tp_hit_cnt,
            "settled_count": settled_win_cnt + settled_loss_cnt,
            "settled_win_count": settled_win_cnt,
            "settled_loss_count": settled_loss_cnt,
            "skipped_count": skipped_cnt,
            "closed_count": closed_cnt,
            "win_count": win_cnt,
            "loss_count": loss_cnt,
            "win_rate_pct": win_rate,
            "total_fees_usd": round(total_fees, 2),
            "total_invested_usd": round(total_invested, 2),
            "open_exposure_usd": round(open_exposure, 2),
            "unrealized_pnl_usd": round(unrealized_pnl, 2),
            "realized_pnl_usd": round(realized_pnl, 2),
            "net_total_pnl_usd": round(realized_pnl + unrealized_pnl, 2),
        }

    def export_reports_xlsx(
        self,
        *,
        timeframe: str = "all",
        mode: str = "all",
        status: str = "all",
        source: str = "all",
    ) -> bytes:
        queried = self.query_daily_reports(
            timeframe=timeframe,
            mode=mode,
            status=status,
            source=source,
            limit=1000,
        )
        kpi = queried["kpi_summary"]
        reports = queried["reports"]

        wb = openpyxl.Workbook()
        header_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
        header_font = Font(color="67E8F9", bold=True, size=10)
        bold_font = Font(bold=True, size=10)
        thin_border = Border(
            left=Side(style="thin", color="CBD5E1"),
            right=Side(style="thin", color="CBD5E1"),
            top=Side(style="thin", color="CBD5E1"),
            bottom=Side(style="thin", color="CBD5E1"),
        )

        # Sheet 1: KPI_Summary
        ws_kpi = wb.active
        ws_kpi.title = "KPI_Summary"
        ws_kpi.append(["شاخص عملکرد گزارش روزانه پوزیشن‌ها (Metric)", "مقدار (Value)"])
        for cell in ws_kpi[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center")

        kpi_rows = [
            ("تعداد کل رکوردهای گزارش (Total Reports)", kpi["total_reports"]),
            ("پوزیشن‌های اجراشده (Executed Positions)", kpi["executed_positions_count"]),
            ("پوزیشن‌های باز فعلی (Open Positions)", kpi["open_count"]),
            ("در انتظار Net Edge (Waiting for Edge)", kpi["waiting_count"]),
            ("نقدشده با حد سود (Auto-TP Hit)", kpi["tp_hit_count"]),
            ("تسویه‌شده برنده ۱۷:۰۰ (Settled Win)", kpi["settled_win_count"]),
            ("تسویه‌شده بازنده ۱۷:۰۰ (Settled Loss)", kpi["settled_loss_count"]),
            ("ردشده توسط گیت‌های ایمنی (Skipped)", kpi["skipped_count"]),
            ("درصد برد واقعی پوزیشن‌های بسته‌شده (Win Rate %)", kpi["win_rate_pct"]),
            ("سرمایه درگیر فعلی (Open Exposure USD)", kpi["open_exposure_usd"]),
            ("سود/زیان شناور فعلی (Unrealized PnL USD)", kpi["unrealized_pnl_usd"]),
            ("سود/زیان خالص تحقق‌یافته (Realized PnL USD)", kpi["realized_pnl_usd"]),
            ("مجموع کارمزدها (Total Kalshi Fees USD)", kpi["total_fees_usd"]),
        ]
        for label_txt, val in kpi_rows:
            ws_kpi.append([label_txt, val])
        ws_kpi.column_dimensions["A"].width = 46
        ws_kpi.column_dimensions["B"].width = 22

        # Sheet 2: Daily_Position_Reports
        ws_rep = wb.create_sheet("Daily_Position_Reports")
        rep_headers = [
            "Report_ID",
            "Target_Date",
            "Timeframe",
            "Event_Ticker",
            "Created_At_ET",
            "Source",
            "Mode",
            "Formula_Name",
            "Predicted_Dir",
            "Consensus_Tier",
            "Vote_Ratio",
            "Sizing_Multiplier",
            "Barbell_Split",
            "Unique_Twins",
            "P0_Entry_Price",
            "TP1_Price",
            "TP2_Median_Price",
            "TP3_Sniper_Price",
            "Adverse_Price",
            "Total_Contracts",
            "Total_Cost_USD",
            "Total_Fees_USD",
            "Status",
            "Status_Label_FA",
            "Unrealized_PnL_USD",
            "Realized_PnL_USD",
            "ROI_Pct",
            "Settlement_AMZN_Price",
            "Exit_Reason_FA",
        ]
        ws_rep.append(rep_headers)
        for cell in ws_rep[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center")

        for r in reports:
            cs = r.get("consensus_sizing") or {}
            ws_rep.append(
                [
                    r.get("report_id"),
                    r.get("target_date"),
                    str(r.get("timeframe") or "").upper(),
                    r.get("event_ticker"),
                    r.get("created_at_et"),
                    r.get("source"),
                    r.get("execution_mode"),
                    r.get("chain_name"),
                    r.get("predicted_dir"),
                    cs.get("tier"),
                    cs.get("vote_ratio_label"),
                    cs.get("effective_multiplier"),
                    cs.get("barbell_split_label"),
                    r.get("unique_twins_count"),
                    r.get("base_price"),
                    (r.get("tp1") or {}).get("price"),
                    (r.get("tp2") or {}).get("price"),
                    (r.get("tp3") or {}).get("price"),
                    (r.get("adverse_bound") or {}).get("price"),
                    r.get("total_contracts"),
                    r.get("total_cost_usd"),
                    r.get("total_fee_usd"),
                    r.get("status"),
                    r.get("status_label_fa"),
                    r.get("unrealized_pnl_usd"),
                    r.get("realized_pnl_usd"),
                    r.get("roi_pct"),
                    r.get("settlement_gold_price"),
                    r.get("exit_reason_fa"),
                ]
            )

        for col_idx in range(1, len(rep_headers) + 1):
            ws_rep.column_dimensions[get_column_letter(col_idx)].width = 19

        # Sheet 3: Position_Strike_Legs
        ws_legs = wb.create_sheet("Position_Strike_Legs")
        leg_headers = [
            "Report_ID",
            "Target_Date",
            "Timeframe",
            "Mode",
            "Source",
            "Leg_Role",
            "Weight_Pct",
            "Ticker",
            "Strike_Display",
            "Side",
            "Raw_Contracts",
            "Executed_Contracts",
            "Entry_Price_Cents",
            "Fair_Value_Cents",
            "Twins_Ratio",
            "Net_Edge_Cents",
            "EV_Per_Dollar_Pct",
            "Kalshi_Fee_USD",
            "Total_Cost_USD",
            "Auto_TP_Cents",
            "FreeRoll_TP_Contracts",
            "Runner_Contracts",
            "Exit_Strategy",
            "Current_Bid_Cents",
            "Exit_Price_Cents",
            "Leg_Status",
            "Unrealized_PnL_USD",
            "Realized_PnL_USD",
            "Order_ID",
        ]
        ws_legs.append(leg_headers)
        for cell in ws_legs[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center")

        for r in reports:
            for lg in r.get("legs") or []:
                c_tot = int(lg.get("contracts") or 0)
                tp_cnt_cell = (
                    int(lg["tp_sell_contracts"])
                    if lg.get("tp_sell_contracts") is not None
                    else (c_tot if lg.get("auto_tp_cents") is not None else 0)
                )
                run_cnt_cell = (
                    int(lg["runner_contracts"])
                    if lg.get("runner_contracts") is not None
                    else max(0, c_tot - tp_cnt_cell)
                )
                ws_legs.append(
                    [
                        r.get("report_id"),
                        r.get("target_date"),
                        str(r.get("timeframe") or "").upper(),
                        r.get("execution_mode"),
                        r.get("source"),
                        lg.get("role"),
                        lg.get("weight_pct"),
                        lg.get("ticker"),
                        lg.get("strike_display"),
                        lg.get("side"),
                        lg.get("raw_contracts"),
                        c_tot,
                        lg.get("entry_price_cents"),
                        lg.get("fair_cents"),
                        f"{lg.get('win_twins', 0)}/{lg.get('total_twins', 0)}",
                        lg.get("net_edge_cents"),
                        lg.get("ev_per_dollar_pct"),
                        lg.get("fee_dollars"),
                        lg.get("total_cost_usd"),
                        lg.get("auto_tp_cents"),
                        tp_cnt_cell,
                        run_cnt_cell,
                        lg.get("exit_strategy") or ("AUTO_TP_FULL" if tp_cnt_cell >= c_tot and tp_cnt_cell > 0 else "HOLD_TO_SETTLEMENT"),
                        lg.get("current_bid_cents"),
                        lg.get("exit_price_cents"),
                        lg.get("leg_status"),
                        lg.get("unrealized_pnl_usd"),
                        lg.get("realized_pnl_usd"),
                        lg.get("order_id"),
                    ]
                )

        for col_idx in range(1, len(leg_headers) + 1):
            ws_legs.column_dimensions[get_column_letter(col_idx)].width = 18

        for ws in (ws_kpi, ws_rep, ws_legs):
            for row in ws.iter_rows(min_row=2):
                for c in row:
                    c.border = thin_border
                    if ws is ws_kpi and c.column == 1:
                        c.font = bold_font

        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    # ---- KXAMZNPERP 32-Pattern Fixed Weekly Playbook & Simple Delta Rebalance ----
    @staticmethod
    def _monday_of_iso_date(iso_date: str) -> datetime.date:
        dt = datetime.date.fromisoformat(iso_date)
        return dt - datetime.timedelta(days=dt.weekday())

    def _resolve_fallback_amzn_share_price(
        self,
        profile_id: str,
        pq_path: Optional[Path],
        candidate_p0: float = 0.0,
    ) -> Tuple[float, str]:
        if self.price_updater is not None:
            try:
                ps = self.price_updater.get_status()
                last_cl = float(ps.get("last_settled_close") or 0.0)
                if math.isfinite(last_cl) and last_cl > 0.0:
                    return round(last_cl, PRICE_DECIMALS), "YAHOO_SYNC_CLOSE"
            except Exception:
                pass
        if pq_path is not None and pq_path.exists():
            try:
                idx_d = self.smart_engine._get_indexed(profile_id, pq_path, timeframe="daily")
                for cl_v in reversed(idx_d.settled_closes):
                    if cl_v is not None and math.isfinite(float(cl_v)) and float(cl_v) > 0.0:
                        return round(float(cl_v), PRICE_DECIMALS), "EXCEL_PARQUET_P0"
            except Exception:
                pass
        if math.isfinite(candidate_p0) and candidate_p0 > 0.0:
            return round(float(candidate_p0), PRICE_DECIMALS), "EXCEL_PARQUET_P0"
        return 0.0, "UNAVAILABLE"

    def build_weekly_perp_playbook_snapshot(
        self,
        *,
        profile_id: Optional[str] = None,
        target_date: Optional[str] = None,
        block_mode: Optional[str] = None,
        zigzag_mode: Optional[str] = None,
        base_budget_usd: Optional[float] = None,
        force_refresh_quote: bool = False,
    ) -> Dict[str, Any]:
        """
        Evaluate the active week's Monday..Friday daily `ens_ref3_aligned` signals (and `weekly_ens_ref3_aligned`
        weekly trend & tie-breaker), classify into the deterministic 32-Pattern Fixed Weekly Playbook (zero stop-loss,
        hard leverage ceiling `<= 2.5x`, Category 3 `WEEKLY_TREND_OPEN` default holding a single fixed weekly position
        from Week Open `P0` with `3/3=2.0x` and `2/3=1.0x`), fetch live `KXAMZNPERP` Margin quote with graceful
        fallback, and compute the `0.02`-share Simple Delta Rebalance preview.
        """
        cfg = self.get_config()
        eff_mode = normalize_block_mode(block_mode or cfg.get("perp_block_mode"))
        eff_zigzag_mode = normalize_zigzag_mode(zigzag_mode or cfg.get("perp_zigzag_mode"))
        raw_bud = base_budget_usd if base_budget_usd is not None else cfg.get("perp_base_budget_usd", 100.0)
        try:
            eff_budget = round(max(1.0, float(raw_bud)), 2)
        except (TypeError, ValueError):
            eff_budget = 100.0
        exec_mode = str(cfg.get("execution_mode") or "DRY_RUN").strip().upper()

        prof = self.storage.get_profile(profile_id)
        pq_path = self.storage.parquet_path(prof["id"])

        if not pq_path.exists():
            quote_empty = self.kalshi_manager.fetch_perp_market_snapshot(force_refresh=force_refresh_quote)
            sh_empty = float(quote_empty.get("share_price_usd") or 0.0)
            c_size_empty = float(quote_empty.get("contract_size") or PERP_DEFAULT_CONTRACT_SIZE)
            c_px_empty = float(quote_empty.get("contract_mark_price") or 0.0)
            paper_empty = self.perp_ledger.snapshot_with_mark(
                share_price_usd=sh_empty,
                base_budget_usd=eff_budget,
                contract_size=c_size_empty,
                contract_price_usd=c_px_empty if c_px_empty > 0.0 else None,
            )
            pb_empty = classify_weekly_pattern(
                [],
                block_mode=eff_mode,
                zigzag_mode=eff_zigzag_mode,
            )
            return {
                "has_dataset": False,
                "strategy_id": PLAYBOOK_STRATEGY_ID,
                "ticker": PERP_MARKET_TICKER,
                "profile_id": prof["id"],
                "execution_mode": exec_mode,
                "autopilot_enabled": bool(cfg.get("enabled", False)),
                "perp_enabled": bool(cfg.get("perp_enabled", True)),
                "block_mode": eff_mode,
                "zigzag_mode": eff_zigzag_mode,
                "base_budget_usd": eff_budget,
                "week_monday": None,
                "week_friday": None,
                "weekly_row_date": None,
                "week_open_p0": None,
                "week_open_contract_p0": None,
                "holiday_skipped_dates": [],
                "available_weeks": [],
                "playbook": pb_empty,
                "quote": quote_empty,
                "paper_ledger": paper_empty,
                "live_account": self.kalshi_manager.fetch_perp_account_state(),
                "delta_preview": compute_perp_delta_rebalance(
                    target_sign=0,
                    base_budget_usd=eff_budget,
                    target_leverage=0.0,
                    share_price_usd=sh_empty,
                    current_contracts=float(paper_empty.get("current_contracts") or 0.0),
                    contract_size=c_size_empty,
                    contract_price_usd=c_px_empty if c_px_empty > 0.0 else None,
                    contract_step=float(quote_empty.get("minimum_quantity") or PERP_DEFAULT_MIN_QTY),
                ),
            }

        audit = self.engine.get_dataset_audit(prof["id"], pq_path)
        all_daily: List[Dict[str, Any]] = list(audit.get("dates") or [])
        if not all_daily:
            quote_empty = self.kalshi_manager.fetch_perp_market_snapshot(force_refresh=force_refresh_quote)
            c_px_empty = float(quote_empty.get("contract_mark_price") or 0.0)
            pb_empty = classify_weekly_pattern(
                [],
                block_mode=eff_mode,
                zigzag_mode=eff_zigzag_mode,
            )
            paper_empty = self.perp_ledger.snapshot_with_mark(
                share_price_usd=float(quote_empty.get("share_price_usd") or 0.0),
                base_budget_usd=eff_budget,
                contract_price_usd=c_px_empty if c_px_empty > 0.0 else None,
            )
            return {
                "has_dataset": False,
                "strategy_id": PLAYBOOK_STRATEGY_ID,
                "ticker": PERP_MARKET_TICKER,
                "profile_id": prof["id"],
                "execution_mode": exec_mode,
                "autopilot_enabled": bool(cfg.get("enabled", False)),
                "perp_enabled": bool(cfg.get("perp_enabled", True)),
                "block_mode": eff_mode,
                "zigzag_mode": eff_zigzag_mode,
                "base_budget_usd": eff_budget,
                "week_monday": None,
                "week_friday": None,
                "weekly_row_date": None,
                "week_open_p0": None,
                "week_open_contract_p0": None,
                "holiday_skipped_dates": [],
                "available_weeks": [],
                "playbook": pb_empty,
                "quote": quote_empty,
                "paper_ledger": paper_empty,
                "live_account": self.kalshi_manager.fetch_perp_account_state(),
                "delta_preview": compute_perp_delta_rebalance(
                    target_sign=0,
                    base_budget_usd=eff_budget,
                    target_leverage=0.0,
                    share_price_usd=float(quote_empty.get("share_price_usd") or 0.0),
                    current_contracts=0.0,
                    contract_price_usd=c_px_empty if c_px_empty > 0.0 else None,
                ),
            }

        raw_req_date = str(target_date or "").strip()
        anchor_date = ""
        if raw_req_date:
            try:
                datetime.date.fromisoformat(raw_req_date)
                anchor_date = raw_req_date
            except ValueError:
                anchor_date = ""
        if not anchor_date:
            anchor_date = str(
                audit.get("first_pending_date")
                or audit.get("last_settled_date")
                or all_daily[-1]["date"]
            )

        target_monday = self._monday_of_iso_date(anchor_date)
        week_candidates = [
            r
            for r in all_daily
            if self._monday_of_iso_date(str(r["date"])) == target_monday
            and datetime.date.fromisoformat(str(r["date"])).weekday() < 5
        ]
        if not week_candidates:
            idx_d = self.smart_engine._get_indexed(prof["id"], pq_path, timeframe="daily")
            nearest_d = idx_d.resolve_nearest_date(anchor_date)
            anchor_date = nearest_d
            target_monday = self._monday_of_iso_date(nearest_d)
            week_candidates = [
                r
                for r in all_daily
                if self._monday_of_iso_date(str(r["date"])) == target_monday
                and datetime.date.fromisoformat(str(r["date"])).weekday() < 5
            ]

        week_candidates.sort(key=lambda x: str(x["date"]))
        holiday_skipped_dates: List[str] = []
        week_trading_rows: List[Dict[str, Any]] = []
        for r in week_candidates:
            d_str = str(r["date"])
            dt_obj = datetime.date.fromisoformat(d_str)
            act_norm = str(r.get("actual_dir") or "").strip().upper()
            if act_norm == "PENDING" and is_us_cme_holiday_candidate(dt_obj):
                holiday_skipped_dates.append(d_str)
                continue
            week_trading_rows.append(r)

        if not week_trading_rows and week_candidates:
            week_trading_rows = list(week_candidates)
            holiday_skipped_dates = []

        cfg_daily_cid = str(cfg.get("daily_chain_id") or "ens_ref3_aligned").strip() or "ens_ref3_aligned"
        cfg_weekly_cid = (
            str(cfg.get("weekly_chain_id") or "weekly_ens_ref3_aligned").strip()
            or "weekly_ens_ref3_aligned"
        )
        d_ch, d_ens_id, daily_chains_state, d_top1_meta = self._resolve_chain_for_autopilot(
            profile_id=prof["id"],
            pq_path=pq_path,
            timeframe="daily",
            configured_chain_id=cfg_daily_cid,
            target_date=str(week_trading_rows[-1]["date"]),
        )
        d_slot_min_rows = int(d_ch.get("min_rows") or d_ch.get("min_samples") or 5)
        d_slot_steps = [] if d_ens_id else (d_ch.get("steps") or [])
        d_slot_order_mode = str(d_ch.get("order_mode") or "priority")

        day_signals: List[Dict[str, Any]] = []
        day_extra_by_date: Dict[str, Dict[str, Any]] = {}
        candidate_p0 = 0.0
        week_open_p0 = 0.0
        for idx_day, r in enumerate(week_trading_rows):
            d_str = str(r["date"])
            d_res = self.smart_engine.run_auto_for_target(
                profile_id=prof["id"],
                parquet_path=pq_path,
                conn=None,
                tbl="",
                target_date=d_str,
                chain_steps=d_slot_steps,
                min_samples=d_slot_min_rows,
                order_mode=d_slot_order_mode,
                include_today=False,
                timeframe="daily",
                reference_chains=daily_chains_state["chains"],
                ensemble_id=d_ens_id,
            )
            ens_meta = d_res.get("ensemble") or {}
            fc_meta = d_res.get("formula_consensus") or {}
            kt = d_res.get("kalshi_targets") or {}
            p0_v = float(kt.get("base_price") or 0.0)
            if p0_v > 0.0:
                candidate_p0 = p0_v
            if idx_day == 0:
                day0_open = float(kt.get("actual_open_price") or 0.0)
                if day0_open > 0.0:
                    week_open_p0 = round(day0_open, PRICE_DECIMALS)
                elif p0_v > 0.0:
                    week_open_p0 = round(p0_v, PRICE_DECIMALS)

            if d_ens_id:
                d_agree = int(ens_meta.get("agree_count") or 3)
                d_tot_m = int(ens_meta.get("total_members") or 3)
                member_min_rows = {
                    str(m.get("chain_id")): int(m.get("min_rows") or m.get("min_samples") or 5)
                    for m in (ens_meta.get("members") or [])
                    if m.get("chain_id")
                }
            else:
                d_agree = int(fc_meta.get("agree_count") or 1)
                d_tot_m = int(fc_meta.get("total_formulas") or 1)
                member_min_rows = {str(d_ch.get("id")): d_slot_min_rows}

            day_signals.append(
                {
                    "date": d_str,
                    "weekday": str(r.get("weekday") or "").strip().upper()[:3],
                    "predicted_dir": d_res.get("predicted_dir") or "UP",
                    "agree_count": d_agree,
                    "total_members": d_tot_m,
                    "win_rate_pct": float(d_res.get("win_rate_pct") or 50.0),
                    "actual_dir": d_res.get("actual_dir") or r.get("actual_dir") or "PENDING",
                    "unique_twins_count": int(d_res.get("final_count") or 0),
                    "base_p0": round(p0_v, PRICE_DECIMALS) if p0_v > 0.0 else None,
                    "member_min_rows": member_min_rows,
                }
            )
            day_extra_by_date[d_str] = {
                "up_twins": int(d_res.get("up_count") or 0),
                "down_twins": int(d_res.get("down_count") or 0),
                "unique_twins_count": int(d_res.get("final_count") or 0),
                "confidence_pct": float(d_res.get("win_rate_pct") or 50.0),
                "base_p0": round(p0_v, PRICE_DECIMALS) if p0_v > 0.0 else None,
                "tp1": self._compact_target_level(kt.get("tp1")),
                "tp2": self._compact_target_level(kt.get("tp2")),
                "tp3": self._compact_target_level(kt.get("tp3")),
                "adverse_bound": self._compact_target_level(kt.get("adverse_bound")),
                "member_votes": self._extract_member_votes_snapshot(d_res),
                "member_min_rows": member_min_rows,
            }

        weekly_tie_dir = "UP"
        weekly_row_date: Optional[str] = None
        weekly_win_rate_pct: Optional[float] = None
        weekly_agree_count = 3
        weekly_total_members = 3
        weekly_vote_ratio: Optional[str] = "3/3"
        weekly_resolved_cid = "weekly_ens_ref3_aligned"
        weekly_resolved_name = "توافق ۳تایی هم‌سو هفتگی"
        weekly_member_min_rows: Dict[str, int] = {}
        try:
            wk_target_hint = week_trading_rows[-1]["date"]
            for wk_item in audit.get("weekly_dates") or []:
                wk_d = str(wk_item.get("date") or "")
                if wk_d and self._monday_of_iso_date(wk_d) == target_monday:
                    wk_target_hint = wk_d
                    break
            w_ch, w_ens_id, weekly_chains_state, _ = self._resolve_chain_for_autopilot(
                profile_id=prof["id"],
                pq_path=pq_path,
                timeframe="weekly",
                configured_chain_id=cfg_weekly_cid,
                target_date=wk_target_hint,
            )
            weekly_resolved_cid = str(w_ch.get("id") or "weekly_ens_ref3_aligned")
            weekly_resolved_name = str(w_ch.get("name") or weekly_resolved_cid)
            w_slot_min_rows = int(w_ch.get("min_rows") or w_ch.get("min_samples") or 5)
            w_slot_steps = [] if w_ens_id else (w_ch.get("steps") or [])
            w_slot_order_mode = str(w_ch.get("order_mode") or "priority")

            w_res = self.smart_engine.run_auto_for_target(
                profile_id=prof["id"],
                parquet_path=pq_path,
                conn=None,
                tbl="",
                target_date=wk_target_hint,
                chain_steps=w_slot_steps,
                min_samples=w_slot_min_rows,
                order_mode=w_slot_order_mode,
                include_today=False,
                timeframe="weekly",
                reference_chains=weekly_chains_state["chains"],
                ensemble_id=w_ens_id,
            )
            weekly_tie_dir = str(w_res.get("predicted_dir") or "UP").upper()
            weekly_row_date = str(w_res.get("target_date") or wk_target_hint)
            weekly_win_rate_pct = round(float(w_res.get("win_rate_pct") or 50.0), 2)
            w_ens = w_res.get("ensemble") or {}
            w_fc = w_res.get("formula_consensus") or {}
            if w_ens_id:
                if w_ens.get("agree_count") is not None:
                    weekly_agree_count = int(w_ens["agree_count"])
                if w_ens.get("total_members") is not None:
                    weekly_total_members = int(w_ens["total_members"])
                weekly_member_min_rows = {
                    str(m.get("chain_id")): int(m.get("min_rows") or m.get("min_samples") or 5)
                    for m in (w_ens.get("members") or [])
                    if m.get("chain_id")
                }
            else:
                weekly_agree_count = int(w_fc.get("agree_count") or 1)
                weekly_total_members = int(w_fc.get("total_formulas") or 1)
                weekly_member_min_rows = {weekly_resolved_cid: w_slot_min_rows}
            weekly_vote_ratio = f"{weekly_agree_count}/{weekly_total_members}"
            w_kt = w_res.get("kalshi_targets") or {}
            w_open_px = float(w_kt.get("actual_open_price") or w_kt.get("base_price") or 0.0)
            if week_open_p0 <= 0.0 and w_open_px > 0.0:
                week_open_p0 = round(w_open_px, PRICE_DECIMALS)
        except Exception:
            weekly_tie_dir = "UP"

        trading_date_set = {d["date"] for d in day_signals}
        if anchor_date in trading_date_set:
            selected_day_for_plan = anchor_date
        else:
            first_pend_in_wk = next(
                (d["date"] for d in day_signals if str(d.get("actual_dir") or "").upper() == "PENDING"),
                None,
            )
            selected_day_for_plan = first_pend_in_wk or day_signals[-1]["date"]

        fb_share, fb_src = self._resolve_fallback_amzn_share_price(prof["id"], pq_path, candidate_p0)
        if week_open_p0 <= 0.0 and fb_share > 0.0:
            week_open_p0 = round(fb_share, PRICE_DECIMALS)

        clean_week_open_p0 = round(week_open_p0, PRICE_DECIMALS) if week_open_p0 > 0.0 else None

        playbook = classify_weekly_pattern(
            day_signals,
            weekly_tie_dir=weekly_tie_dir,
            weekly_agree_count=weekly_agree_count,
            weekly_total_members=weekly_total_members,
            weekly_win_rate_pct=weekly_win_rate_pct,
            week_open_p0=clean_week_open_p0,
            block_mode=eff_mode,
            zigzag_mode=eff_zigzag_mode,
            selected_date=selected_day_for_plan,
        )

        quote = self.kalshi_manager.fetch_perp_market_snapshot(
            fallback_share_price=fb_share,
            fallback_source=fb_src,
            force_refresh=force_refresh_quote,
        )

        sh_px = float(quote.get("share_price_usd") or fb_share or 0.0)
        c_size = float(quote.get("contract_size") or PERP_DEFAULT_CONTRACT_SIZE)
        c_step = float(quote.get("minimum_quantity") or PERP_DEFAULT_MIN_QTY)
        raw_quote_c_px = float(quote.get("contract_mark_price") or 0.0)
        eff_c_px = (
            raw_quote_c_px
            if raw_quote_c_px > 0.0
            else (round(sh_px * c_size, 6) if (sh_px > 0.0 and c_size > 0.0) else 0.0)
        )
        clean_week_open_contract_p0 = (
            round(clean_week_open_p0 * c_size, 4)
            if (clean_week_open_p0 is not None and c_size > 0.0)
            else None
        )
        playbook["week_open_contract_p0"] = clean_week_open_contract_p0

        for dp in playbook.get("days") or []:
            d_calc = compute_perp_delta_rebalance(
                target_sign=int(dp["target_sign"]),
                base_budget_usd=eff_budget,
                target_leverage=float(dp["target_leverage"]),
                share_price_usd=sh_px,
                current_contracts=0.0,
                contract_size=c_size,
                contract_price_usd=eff_c_px if eff_c_px > 0.0 else None,
                contract_step=c_step,
            )
            dp["target_contracts"] = d_calc["target_contracts"]
            dp["target_shares_equiv"] = d_calc["target_shares_equiv"]
            dp["target_notional_usd"] = d_calc["target_notional_usd"]
            ex_meta = day_extra_by_date.get(str(dp.get("date") or ""))
            if ex_meta:
                dp["member_min_rows"] = ex_meta["member_min_rows"]
                dp["unique_twins_count"] = ex_meta["unique_twins_count"]

        if playbook.get("active_day_index") is not None and playbook.get("days"):
            playbook["active_day_plan"] = playbook["days"][int(playbook["active_day_index"])]

        paper_snap = self.perp_ledger.snapshot_with_mark(
            share_price_usd=sh_px,
            base_budget_usd=eff_budget,
            contract_size=c_size,
            contract_price_usd=eff_c_px if eff_c_px > 0.0 else None,
        )
        live_acct = self.kalshi_manager.fetch_perp_account_state()

        active_cur_contracts = (
            float(live_acct.get("current_contracts") or 0.0)
            if (exec_mode == "LIVE" and live_acct.get("margin_enabled"))
            else float(paper_snap.get("current_contracts") or 0.0)
        )
        active_day = playbook.get("active_day_plan") or {}
        delta_preview = compute_perp_delta_rebalance(
            target_sign=int(active_day.get("target_sign") or 0),
            base_budget_usd=eff_budget,
            target_leverage=float(active_day.get("target_leverage") or 0.0),
            share_price_usd=sh_px,
            current_contracts=active_cur_contracts,
            contract_size=c_size,
            contract_price_usd=eff_c_px if eff_c_px > 0.0 else None,
            contract_step=c_step,
        )

        # Build compact recent + upcoming weeks list for quick week switcher in Tab 2
        weeks_by_monday: Dict[str, Dict[str, Any]] = {}
        for r in all_daily:
            d_s = str(r["date"])
            dt_o = datetime.date.fromisoformat(d_s)
            if dt_o.weekday() >= 5:
                continue
            mon_s = (dt_o - datetime.timedelta(days=dt_o.weekday())).isoformat()
            ent = weeks_by_monday.get(mon_s)
            if ent is None:
                weeks_by_monday[mon_s] = {
                    "week_monday": mon_s,
                    "first_date": d_s,
                    "last_date": d_s,
                    "status": "PENDING" if str(r.get("actual_dir") or "").upper() == "PENDING" else "SETTLED",
                }
            else:
                ent["last_date"] = d_s
                if str(r.get("actual_dir") or "").upper() == "PENDING":
                    ent["status"] = "PENDING"
        all_weeks_sorted = [weeks_by_monday[k] for k in sorted(weeks_by_monday.keys())]
        settled_wks = [w for w in all_weeks_sorted if w["status"] == "SETTLED"][-12:]
        pending_wks = [w for w in all_weeks_sorted if w["status"] == "PENDING"][:12]
        cur_mon_s = target_monday.isoformat()
        recent_and_upcoming = settled_wks + pending_wks
        if cur_mon_s in weeks_by_monday and not any(w["week_monday"] == cur_mon_s for w in recent_and_upcoming):
            recent_and_upcoming.insert(0, weeks_by_monday[cur_mon_s])

        active_extra = day_extra_by_date.get(str(active_day.get("date") or ""), {})

        return {
            "has_dataset": True,
            "strategy_id": PLAYBOOK_STRATEGY_ID,
            "ticker": PERP_MARKET_TICKER,
            "profile_id": prof["id"],
            "execution_mode": exec_mode,
            "autopilot_enabled": bool(cfg.get("enabled", False)),
            "perp_enabled": bool(cfg.get("perp_enabled", True)),
            "block_mode": eff_mode,
            "zigzag_mode": eff_zigzag_mode,
            "base_budget_usd": eff_budget,
            "max_safe_leverage": PERP_MAX_SAFE_LEVERAGE,
            "daily_chain_id": str(d_ch.get("id") or cfg_daily_cid),
            "daily_chain_name": str(d_ch.get("name") or cfg_daily_cid),
            "daily_auto_top1_meta": d_top1_meta,
            "weekly_chain_id": weekly_resolved_cid,
            "weekly_chain_name": weekly_resolved_name,
            "week_monday": cur_mon_s,
            "week_friday": (target_monday + datetime.timedelta(days=4)).isoformat(),
            "selected_date": selected_day_for_plan,
            "weekly_row_date": weekly_row_date,
            "week_open_p0": clean_week_open_p0,
            "week_open_contract_p0": clean_week_open_contract_p0,
            "weekly_tie_signal": {
                "chain_id": weekly_resolved_cid,
                "chain_name": weekly_resolved_name,
                "predicted_dir": weekly_tie_dir,
                "agree_count": weekly_agree_count,
                "total_members": weekly_total_members,
                "vote_ratio_label": weekly_vote_ratio,
                "win_rate_pct": weekly_win_rate_pct,
                "member_min_rows": weekly_member_min_rows,
            },
            "active_day_context": active_extra,
            "holiday_skipped_dates": holiday_skipped_dates,
            "available_weeks": recent_and_upcoming,
            "playbook": playbook,
            "quote": quote,
            "paper_ledger": paper_snap,
            "live_account": live_acct,
            "delta_preview": delta_preview,
        }

    def _record_perp_rebalance_report(
        self,
        *,
        snap: Dict[str, Any],
        delta_plan: Dict[str, Any],
        exec_mode: str,
        trigger_source: str,
        order_id: str,
        client_order_id: str,
        execution_style: str,
        fee_usd: float,
        realized_delta_pnl_usd: float = 0.0,
        new_contracts: float = 0.0,
        now_utc: Optional[datetime.datetime] = None,
    ) -> str:
        """Record an executed `KXAMZNPERP` Delta Rebalance action into Tab 5 `daily_position_reports.json`."""
        dt_now = now_utc or datetime.datetime.now(datetime.timezone.utc)
        now_iso = dt_now.isoformat()
        now_et_str = _format_et_str(dt_now)

        pb = snap.get("playbook") or {}
        act_day = pb.get("active_day_plan") or {}
        act_ctx = snap.get("active_day_context") or {}
        quote = snap.get("quote") or {}

        t_date = str(act_day.get("date") or snap.get("selected_date") or "")
        sh_px = round(float(quote.get("share_price_usd") or 0.0), PRICE_DECIMALS)
        c_size = float(quote.get("contract_size") or PERP_DEFAULT_CONTRACT_SIZE)
        c_px = round(
            float(quote.get("contract_mark_price") or (sh_px * c_size)),
            4,
        )
        ord_cnt = round(abs(float(delta_plan.get("order_count") or delta_plan.get("delta_contracts") or 0.0)), 4)
        ord_side = str(delta_plan.get("order_side") or ("bid" if float(delta_plan.get("delta_contracts") or 0.0) >= 0 else "ask"))
        t_sign = int(act_day.get("target_sign") or 0)
        t_lev = round(float(act_day.get("target_leverage") or 0.0), 2)
        pred_dir = "DOWN" if t_sign < 0 else ("UP" if t_sign > 0 else str(act_day.get("predicted_dir") or "UP"))
        rec_side = "NO" if pred_dir == "DOWN" else "YES"
        notional_order_usd = round(ord_cnt * c_px, 2)
        open_notional_usd = round(abs(float(new_contracts)) * c_px, 2)

        is_flattened = abs(float(new_contracts)) < 0.01
        if is_flattened:
            rep_status = "SETTLED_WIN" if realized_delta_pnl_usd >= 0.0 else "SETTLED_LOSS"
            status_lbl = (
                f"بسته‌شده KXAMZNPERP · سود تحقق‌یافته ${realized_delta_pnl_usd:+,.2f}"
                if realized_delta_pnl_usd >= 0.0
                else f"بسته‌شده KXAMZNPERP · زیان تحقق‌یافته ${realized_delta_pnl_usd:+,.2f}"
            )
            exit_reason = f"خروج به وضعیت خنثی (0.0x) در پترن {pb.get('pattern_code')} ({pb.get('category')})"
            closed_utc: Optional[str] = now_iso
            closed_et: Optional[str] = now_et_str
            realized_val: Optional[float] = round(realized_delta_pnl_usd, 2)
        else:
            rep_status = "OPEN"
            pos_lbl = "LONG" if new_contracts > 0 else "SHORT"
            status_lbl = f"پوزیشن باز KXAMZNPERP ({pos_lbl} {t_lev:.1f}x · {new_contracts:+.2f} قرارداد)"
            exit_reason = ""
            closed_utc = None
            closed_et = None
            realized_val = round(realized_delta_pnl_usd, 2) if abs(realized_delta_pnl_usd) > 0 else None

        src_norm = "AUTOPILOT" if trigger_source in ("SCHEDULER", "RUN_NOW") else "MANUAL"
        rep_id = f"perp-{exec_mode.lower()}-{t_date}-{uuid.uuid4().hex[:8]}"
        entry_cents_equiv = max(1, int(round(c_px * 100.0)))

        leg_obj: Dict[str, Any] = {
            "role": "perp_delta_rebalance",
            "role_label": f"KXAMZNPERP · {ord_side.upper()} ({pb.get('pattern_code')} · {t_lev:.1f}x)",
            "bucket_label": str(pb.get("category") or "PERP"),
            "order_execution_type": execution_style,
            "order_status": "RESTING" if (exec_mode == "LIVE" and execution_style == "MAKER_POST_ONLY") else "FILLED",
            "order_status_label": f"{ord_side.upper()} {ord_cnt:.2f}× @ ${c_px:.4f} ({execution_style})",
            "cancel_after_et": None,
            "hold_to_settlement": True,
            "base_weight_pct": 100.0,
            "weight_pct": 100.0,
            "order_id": order_id,
            "maker_order_id": order_id,
            "taker_order_id": None,
            "auto_tp_order_id": None,
            "ticker": PERP_MARKET_TICKER,
            "strike_display": f"KXAMZNPERP ({ord_side.upper()} · ${sh_px:,.2f}/sh · ${c_px:.4f}/c)",
            "strike_type": "perp",
            "floor_strike": sh_px,
            "cap_strike": None,
            "side": rec_side,
            "raw_contracts": round(ord_cnt, 2),
            "requested_contracts": round(ord_cnt, 2),
            "canceled_contracts": 0,
            "contracts": round(ord_cnt, 2),
            "filled_contracts": round(ord_cnt, 2),
            "entry_price_cents": entry_cents_equiv,
            "fair_cents": entry_cents_equiv,
            "win_twins": int(act_ctx.get("up_twins" if pred_dir == "UP" else "down_twins") or 0),
            "total_twins": int(act_ctx.get("unique_twins_count") or 0),
            "net_edge_cents": 0.0,
            "ev_per_dollar": 0.0,
            "ev_per_dollar_pct": 0.0,
            "raw_quarter_kelly_pct": 0.0,
            "adjusted_quarter_kelly_pct": 0.0,
            "fee_dollars": round(fee_usd, 4),
            "total_cost_usd": notional_order_usd,
            "committed_cost_usd": notional_order_usd,
            "max_payout_usd": notional_order_usd,
            "auto_tp_cents": None,
            "tp_sell_contracts": 0,
            "freeroll_sell_count": 0,
            "runner_contracts": round(ord_cnt, 2),
            "exit_strategy": "PERP_32_PATTERN_NO_SL",
            "freeroll_tp_filled": False,
            "freeroll_tp_payout_usd": None,
            "current_bid_cents": entry_cents_equiv,
            "exit_price_cents": entry_cents_equiv if is_flattened else None,
            "exit_fee_usd": 0.0,
            "payout_usd": None,
            "unrealized_pnl_usd": 0.0,
            "realized_pnl_usd": realized_val,
            "leg_status": rep_status,
            "settlement_gold_price": sh_px if is_flattened else None,
            "exited_at": closed_utc,
        }

        vote_lbl = str(act_day.get("vote_ratio_label") or pb.get("weekly_vote_ratio_label") or "3/3")
        agree_n = int(act_day.get("agree_count") or 3)
        tot_m = int(act_day.get("total_members") or 3)
        tier_str = "FULL" if agree_n >= tot_m else "CAUTIOUS"

        report_entry: Dict[str, Any] = {
            "report_id": rep_id,
            "idempotency_key": f"KXAMZNPERP:{exec_mode}:{t_date}:{client_order_id}",
            "tranche_number": 1,
            "tranche_code": str(pb.get("pattern_code") or "PERP"),
            "tranche_label": f"{pb.get('pattern_code')} · {pb.get('category')} · {t_lev:.1f}x",
            "tranche_stage": "CYCLE_COMPLETE" if is_flattened else "OPEN",
            "anchor_price_p0": snap.get("week_open_p0") or sh_px,
            "anchor_ticker": PERP_MARKET_TICKER,
            "anchor_strike_val": snap.get("week_open_p0") or sh_px,
            "anchor_source": quote.get("price_source") or "KXAMZNPERP",
            "spot_price_at_eval": sh_px,
            "strategy_id": PLAYBOOK_STRATEGY_ID,
            "strategy_badge_fa": PERP_AUTOPILOT_BADGE_FA,
            "pattern_code": pb.get("pattern_code"),
            "perp_category": pb.get("category"),
            "perp_category_label_fa": pb.get("category_label_fa"),
            "target_position": act_day.get("target_position"),
            "target_leverage": t_lev,
            "target_contracts": round(float(delta_plan.get("target_contracts") or new_contracts), 2),
            "delta_contracts": round(float(delta_plan.get("delta_contracts") or 0.0), 2),
            "contract_price_usd": c_px,
            "share_price_usd": sh_px,
            "is_locked_final": is_flattened,
            "created_at_utc": now_iso,
            "created_at_et": now_et_str,
            "updated_at_utc": now_iso,
            "updated_at_et": now_et_str,
            "closed_at_utc": closed_utc,
            "closed_at_et": closed_et,
            "source": src_norm,
            "trigger_source": trigger_source,
            "execution_mode": exec_mode,
            "profile_id": str(snap.get("profile_id") or "amzn"),
            "timeframe": "weekly" if str(pb.get("category")) == "ZIGZAG_WEEKLY_OPEN" else "daily",
            "target_date": t_date,
            "event_ticker": PERP_MARKET_TICKER,
            "series_ticker": PERP_MARKET_TICKER,
            "configured_chain_id": str(snap.get("daily_chain_id") or "ens_ref3_aligned"),
            "auto_top1_meta": snap.get("daily_auto_top1_meta"),
            "chain_id": str(snap.get("daily_chain_id") or "ens_ref3_aligned"),
            "chain_name": f"{pb.get('pattern_code')} · {pb.get('category_label_fa') or pb.get('category')}",
            "is_ensemble": True,
            "predicted_dir": pred_dir,
            "recommended_side": rec_side,
            "unique_twins_count": int(act_ctx.get("unique_twins_count") or 0),
            "up_twins": int(act_ctx.get("up_twins") or 0),
            "down_twins": int(act_ctx.get("down_twins") or 0),
            "confidence_pct": round(float(act_ctx.get("confidence_pct") or act_day.get("win_rate_pct") or 50.0), 2),
            "base_price": sh_px,
            "base_price_source": str(quote.get("price_source") or "KXAMZNPERP"),
            "implied_spot_price": sh_px,
            "tp1": act_ctx.get("tp1"),
            "tp2": act_ctx.get("tp2"),
            "tp3": act_ctx.get("tp3"),
            "adverse_bound": act_ctx.get("adverse_bound"),
            "consensus_sizing": {
                "enabled": True,
                "tier": tier_str,
                "badge_fa": f"پترن {pb.get('pattern_code')} · اهرم {t_lev:.1f}x",
                "vote_ratio_label": vote_lbl,
                "agree_count": agree_n,
                "total_formulas": tot_m,
                "is_unanimous": agree_n >= tot_m,
                "effective_multiplier": t_lev,
                "barbell_split_label": f"KXAMZNPERP · 0.02sh · {t_lev:.1f}x",
            },
            "member_votes": list(act_ctx.get("member_votes") or []),
            "best_candidate_snapshot": None,
            "legs": [leg_obj],
            "total_contracts": round(ord_cnt, 2),
            "resting_contracts": round(ord_cnt, 2) if (exec_mode == "LIVE" and execution_style == "MAKER_POST_ONLY") else 0,
            "committed_resting_cost_usd": notional_order_usd if (exec_mode == "LIVE" and execution_style == "MAKER_POST_ONLY") else 0.0,
            "total_cost_usd": round(float(snap.get("base_budget_usd") or 100.0), 2),
            "total_fee_usd": round(fee_usd, 4),
            "open_exposure_usd": open_notional_usd,
            "unrealized_pnl_usd": 0.0,
            "realized_pnl_usd": realized_val,
            "net_pnl_usd": round(realized_delta_pnl_usd, 2),
            "roi_pct": round((realized_delta_pnl_usd / max(1.0, float(snap.get("base_budget_usd") or 100.0))) * 100.0, 2) if realized_val is not None else 0.0,
            "status": rep_status,
            "status_label_fa": status_lbl,
            "exit_reason_fa": exit_reason,
            "settlement_gold_price": sh_px if is_flattened else None,
            "decision_log": [
                f"KXAMZNPERP 32-Pattern Playbook: هفته {snap.get('week_monday')} تا {snap.get('week_friday')} · پترن {pb.get('pattern_code')} ({pb.get('category')})",
                f"هدف روز {t_date}: {act_day.get('target_position_fa')} با اهرم {t_lev:.1f}x (سقف سخت <= 2.5x · بدون استاپ‌لاس)",
                f"سایز ۰.۰۲ سهمی: قیمت سهم ${sh_px:,.2f} -> قیمت هر قرارداد ${c_px:.4f} -> سفارش {ord_side.upper()} به تعداد {ord_cnt:.2f} قرارداد ({client_order_id})",
            ],
        }

        with self._file_lock:
            reports = self._load_reports()
            # Close any previous OPEN KXAMZNPERP report of the same execution_mode when position flips or flattens
            for prev in reports:
                if (
                    str(prev.get("event_ticker") or "").upper() == PERP_MARKET_TICKER
                    and str(prev.get("execution_mode") or "").upper() == exec_mode
                    and str(prev.get("status") or "").upper() == "OPEN"
                ):
                    prev_dir = str(prev.get("predicted_dir") or "")
                    if is_flattened or (prev_dir and prev_dir != pred_dir):
                        prev_pnl = round(realized_delta_pnl_usd, 2) if is_flattened else _clean_num(prev.get("unrealized_pnl_usd"), 0.0, 2)
                        prev["status"] = "SETTLED_WIN" if prev_pnl >= 0.0 else "SETTLED_LOSS"
                        prev["status_label_fa"] = (
                            f"تعدیل/چرخش پوزیشن KXAMZNPERP · PnL=${prev_pnl:+,.2f}"
                        )
                        prev["realized_pnl_usd"] = prev_pnl
                        prev["net_pnl_usd"] = prev_pnl
                        prev["unrealized_pnl_usd"] = 0.0
                        prev["open_exposure_usd"] = 0.0
                        prev["is_locked_final"] = True
                        prev["closed_at_utc"] = now_iso
                        prev["closed_at_et"] = now_et_str
                        prev["updated_at_utc"] = now_iso
                        prev["updated_at_et"] = now_et_str
                        prev["exit_reason_fa"] = f"تطبیق Delta به هدف جدید ({act_day.get('target_position')} {t_lev:.1f}x) در {t_date}"
            reports.insert(0, report_entry)
            self._save_reports(reports)
        return rep_id

    def execute_perp_delta_rebalance(
        self,
        *,
        profile_id: Optional[str] = None,
        target_date: Optional[str] = None,
        mode: Optional[str] = None,
        confirm_live: bool = False,
        block_mode: Optional[str] = None,
        zigzag_mode: Optional[str] = None,
        base_budget_usd: Optional[float] = None,
        preserve_aligned_hold: bool = True,
        custom_share_price: Optional[float] = None,
        trigger_source: str = "MANUAL",
        now_utc: Optional[datetime.datetime] = None,
    ) -> Dict[str, Any]:
        """
        Execute a single Simple Delta Rebalance step (`delta = target_contracts - current_contracts`)
        for `KXAMZNPERP` in either `DRY_RUN` (paper ledger with `0.02%` Maker fee) or `LIVE`
        (Kalshi Margin API Maker-First `post_only=True` with safe bounded limit fallback),
        dividing target dollar notional strictly by the `0.02`-share contract dollar price.

        Includes strict Anti-Duplicate Idempotency and `afp`/`KXAMZNPERP` resting order isolation:
        - If `abs(delta) < 0.01` or an active `afp` resting order on `KXAMZNPERP` already matches the target,
          zero duplicate orders and zero unnecessary cancellations are sent.
        - When target changes (e.g., Category 2 mid-week inflection or new week), prior unfilled resting orders
          matching `ticker == 'KXAMZNPERP'` and `client_order_id` prefix `afp` are canceled first.
        """
        with self._cycle_thread_lock:
            dt_now = now_utc or datetime.datetime.now(datetime.timezone.utc)
            cfg = self.get_config()
            eff_exec_mode = str(mode or cfg.get("execution_mode") or "DRY_RUN").strip().upper().replace("-", "_")
            if eff_exec_mode not in ("DRY_RUN", "LIVE"):
                raise ValueError("حالت اجرای تطبیق پوزیشن پرپ باید 'DRY_RUN' یا 'LIVE' باشد.")

            snap = self.build_weekly_perp_playbook_snapshot(
                profile_id=profile_id,
                target_date=target_date,
                block_mode=block_mode,
                zigzag_mode=zigzag_mode,
                base_budget_usd=base_budget_usd,
                force_refresh_quote=(eff_exec_mode == "LIVE"),
            )
            if not snap.get("has_dataset") or not (snap.get("playbook") or {}).get("active_day_plan"):
                raise ValueError("دیتاست آمازون (AMZN) خالی است؛ ابتدا فایل اکسل ۹۴ ستونی را بارگذاری کنید.")

            pb = snap["playbook"]
            active_day = pb["active_day_plan"]
            quote = dict(snap["quote"])
            eff_budget = float(snap["base_budget_usd"])
            c_size = float(quote.get("contract_size") or PERP_DEFAULT_CONTRACT_SIZE)
            c_step = float(quote.get("minimum_quantity") or PERP_DEFAULT_MIN_QTY)

            if custom_share_price is not None and float(custom_share_price) > 0.0:
                sh_px = round(float(custom_share_price), 4)
                eff_c_px = round(sh_px * c_size, 6)
                quote["share_price_usd"] = round(sh_px, 2)
                quote["contract_mark_price"] = round(eff_c_px, 4)
            else:
                sh_px = float(quote.get("share_price_usd") or 0.0)
                raw_q_c_px = float(quote.get("contract_mark_price") or 0.0)
                eff_c_px = (
                    raw_q_c_px
                    if raw_q_c_px > 0.0
                    else (round(sh_px * c_size, 6) if (sh_px > 0.0 and c_size > 0.0) else 0.0)
                )

            if eff_exec_mode == "DRY_RUN":
                res = self.perp_ledger.apply_paper_rebalance(
                    target_date=str(active_day["date"]),
                    pattern_code=str(pb["pattern_code"]),
                    category=str(pb["category"]),
                    target_sign=int(active_day["target_sign"]),
                    target_leverage=float(active_day["target_leverage"]),
                    base_budget_usd=eff_budget,
                    share_price_usd=sh_px,
                    contract_size=c_size,
                    contract_price_usd=eff_c_px if eff_c_px > 0.0 else None,
                    contract_step=c_step,
                    preserve_aligned_hold=preserve_aligned_hold,
                )
                report_id_dry: Optional[str] = None
                if res.get("executed") and isinstance(res.get("trade"), dict):
                    tr = res["trade"]
                    report_id_dry = self._record_perp_rebalance_report(
                        snap=snap,
                        delta_plan=res.get("delta_plan") or {},
                        exec_mode="DRY_RUN",
                        trigger_source=trigger_source,
                        order_id=str(tr.get("order_id") or f"paper-perp-{uuid.uuid4().hex[:8]}"),
                        client_order_id=str(tr.get("client_order_id") or f"{CLIENT_ORDER_ID_PREFIX}-paper-perp"),
                        execution_style="PAPER_MAKER_0.02PCT",
                        fee_usd=float(tr.get("fee_usd") or 0.0),
                        realized_delta_pnl_usd=float(tr.get("realized_delta_pnl_usd") or 0.0),
                        new_contracts=float(tr.get("new_contracts") or 0.0),
                        now_utc=dt_now,
                    )
                self._push_event(
                    "INFO",
                    f"[DRY_RUN · {PERP_MARKET_TICKER}] {active_day['date']} ({pb['pattern_code']} · {pb['category']}): {res['message_fa']}",
                    now_utc=dt_now,
                    timeframe="weekly",
                    target_date=str(active_day["date"]),
                    event_ticker=PERP_MARKET_TICKER,
                )
                refreshed = self.build_weekly_perp_playbook_snapshot(
                    profile_id=profile_id,
                    target_date=str(active_day["date"]),
                    block_mode=snap["block_mode"],
                    zigzag_mode=snap["zigzag_mode"],
                    base_budget_usd=eff_budget,
                    force_refresh_quote=False,
                )
                return {
                    "mode": "DRY_RUN",
                    "report_id": report_id_dry,
                    **res,
                    "playbook": refreshed["playbook"],
                    "snapshot": refreshed,
                }

            # LIVE Kalshi Perps / Margin execution path
            if not confirm_live:
                raise PermissionError(
                    "برای ارسال سفارش واقعی (LIVE) روی قرارداد دائمی KXAMZNPERP، تایید صریح confirm_live=True الزامی است."
                )
            k_st = self.kalshi_manager.get_public_status()
            if not k_st.get("connected"):
                raise PermissionError(
                    "کلید API کالشی متصل نیست؛ امکان ارسال سفارش واقعی (LIVE) روی KXAMZNPERP وجود ندارد."
                )

            acct = self.kalshi_manager.fetch_perp_account_state()
            if not acct.get("margin_enabled"):
                raise PermissionError(
                    f"دسترسی Kalshi Margin/Perps روی حساب فعال نیست یا خطا رخ داد: {acct.get('error') or 'margin_disabled'}"
                )

            clean_sign = 1 if int(active_day["target_sign"]) > 0 else (-1 if int(active_day["target_sign"]) < 0 else 0)
            eff_lev = (
                0.0
                if clean_sign == 0
                else round(min(PERP_MAX_SAFE_LEVERAGE, max(0.0, float(active_day["target_leverage"]))), 4)
            )
            cur_live_contracts = float(acct.get("current_contracts") or 0.0)

            # Strict isolation filter: ONLY resting orders with ticker == "KXAMZNPERP" AND client_order_id starting with "afp"
            afp_resting_orders: List[Dict[str, Any]] = []
            for ro in acct.get("resting_orders") or []:
                ro_tkr = str(ro.get("ticker") or "").strip().upper()
                ro_cid = str(ro.get("client_order_id") or "").strip()
                ro_rem = float(ro.get("remaining_count") or 0.0)
                if is_amzn_perp_ticker(ro_tkr) and has_amzn_afp_client_order_id(ro_cid) and ro_rem > 0.0:
                    afp_resting_orders.append(ro)

            resting_sides = {str(ro.get("side") or "").strip().lower() for ro in afp_resting_orders}
            signed_resting_contracts = round(
                sum(
                    (
                        float(ro.get("remaining_count") or 0.0)
                        if str(ro.get("side") or "").strip().lower() == "bid"
                        else -float(ro.get("remaining_count") or 0.0)
                    )
                    for ro in afp_resting_orders
                ),
                4,
            )
            projected_contracts = round(cur_live_contracts + signed_resting_contracts, 4)
            live_target_st = self._load_live_perp_target_state()
            same_saved_target = (
                clean_sign != 0
                and int(live_target_st.get("active_target_sign") or 0) == clean_sign
                and abs(float(live_target_st.get("active_target_leverage") or 0.0) - eff_lev) < 1e-6
                and abs(float(live_target_st.get("active_base_budget_usd") or 0.0) - eff_budget) < 1e-2
            )

            plan_on_filled = compute_perp_delta_rebalance(
                target_sign=clean_sign,
                base_budget_usd=eff_budget,
                target_leverage=eff_lev,
                share_price_usd=sh_px,
                current_contracts=cur_live_contracts,
                contract_size=c_size,
                contract_price_usd=eff_c_px if eff_c_px > 0.0 else None,
                contract_step=c_step,
            )
            if not plan_on_filled["ok"]:
                return {
                    "ok": False,
                    "mode": "LIVE",
                    "executed": False,
                    "action": plan_on_filled["action"],
                    "message_fa": plan_on_filled["reason_fa"],
                    "canceled_resting_ids": [],
                    "delta_plan": plan_on_filled,
                    "playbook": pb,
                    "snapshot": snap,
                }

            plan_on_projected = compute_perp_delta_rebalance(
                target_sign=clean_sign,
                base_budget_usd=eff_budget,
                target_leverage=eff_lev,
                share_price_usd=sh_px,
                current_contracts=projected_contracts,
                contract_size=c_size,
                contract_price_usd=eff_c_px if eff_c_px > 0.0 else None,
                contract_step=c_step,
            )

            # Guard 1: Active `afp` resting order on `KXAMZNPERP` already covers today's exact target -> do NOT cancel or duplicate!
            if (
                afp_resting_orders
                and len(resting_sides) == 1
                and plan_on_filled["should_trade"]
                and (
                    not plan_on_projected["should_trade"]
                    or (
                        preserve_aligned_hold
                        and same_saved_target
                        and abs(projected_contracts) >= c_step
                        and (1 if projected_contracts > 0 else -1) == clean_sign
                    )
                )
            ):
                pending_oids = [str(ro.get("order_id") or "") for ro in afp_resting_orders if ro.get("order_id")]
                msg_pending = (
                    f"[LIVE · {PERP_MARKET_TICKER}] سفارش باز فعال با پیشوند {CLIENT_ORDER_ID_PREFIX} "
                    f"({signed_resting_contracts:+.2f} قرارداد در انتظار) دقیقاً هم‌تراز هدف امروز است؛ سفارش تکراری ارسال نشد."
                )
                return {
                    "ok": True,
                    "mode": "LIVE",
                    "executed": False,
                    "action": "HOLD_RESTING_TARGET_PENDING",
                    "message_fa": msg_pending,
                    "pending_resting_order_ids": pending_oids,
                    "canceled_resting_ids": [],
                    "delta_plan": plan_on_projected,
                    "playbook": pb,
                    "snapshot": snap,
                }

            # Guard 2: No resting orders, and filled position is already at target (`abs(delta) < 0.01` or aligned hold preserved)
            if not afp_resting_orders and (
                not plan_on_filled["should_trade"]
                or (
                    preserve_aligned_hold
                    and same_saved_target
                    and abs(cur_live_contracts) >= c_step
                    and (1 if cur_live_contracts > 0 else -1) == clean_sign
                )
            ):
                hold_act = "HOLD" if not plan_on_filled["should_trade"] else "HOLD_ALIGNED"
                hold_msg = (
                    plan_on_filled["reason_fa"]
                    if hold_act == "HOLD"
                    else (
                        f"روز هم‌جهت متوالی ({sign_to_position_label(clean_sign)} {eff_lev:.1f}x): "
                        f"پوزیشن زنده فعلی ({cur_live_contracts:+.2f} قرارداد) بدون سفارش تکراری حفظ شد."
                    )
                )
                self._save_live_perp_target_state(
                    {
                        "active_target_sign": clean_sign,
                        "active_target_leverage": eff_lev,
                        "active_base_budget_usd": eff_budget,
                        "last_rebalance_date": str(active_day["date"]),
                        "updated_at": dt_now.isoformat(),
                    }
                )
                return {
                    "ok": True,
                    "mode": "LIVE",
                    "executed": False,
                    "action": hold_act,
                    "message_fa": hold_msg,
                    "canceled_resting_ids": [],
                    "delta_plan": plan_on_filled,
                    "playbook": pb,
                    "snapshot": snap,
                }

            # Target changed (or stale resting orders remain when filled already at target):
            # Cancel ONLY resting orders matching ticker == "KXAMZNPERP" and client_order_id prefix "afp"
            canceled_resting_ids: List[str] = []
            for ro in afp_resting_orders:
                oid = str(ro.get("order_id") or "").strip()
                if oid:
                    self.kalshi_manager.cancel_perp_order(oid)
                    canceled_resting_ids.append(oid)
            if canceled_resting_ids:
                acct = self.kalshi_manager.fetch_perp_account_state()

            cur_live_contracts = float(acct.get("current_contracts") or 0.0)
            plan = compute_perp_delta_rebalance(
                target_sign=clean_sign,
                base_budget_usd=eff_budget,
                target_leverage=eff_lev,
                share_price_usd=sh_px,
                current_contracts=cur_live_contracts,
                contract_size=c_size,
                contract_price_usd=eff_c_px if eff_c_px > 0.0 else None,
                contract_step=c_step,
            )

            if not plan["ok"] or not plan["should_trade"]:
                self._save_live_perp_target_state(
                    {
                        "active_target_sign": clean_sign,
                        "active_target_leverage": eff_lev,
                        "active_base_budget_usd": eff_budget,
                        "last_rebalance_date": str(active_day["date"]),
                        "updated_at": dt_now.isoformat(),
                    }
                )
                refreshed = self.build_weekly_perp_playbook_snapshot(
                    profile_id=profile_id,
                    target_date=str(active_day["date"]),
                    block_mode=snap["block_mode"],
                    zigzag_mode=snap["zigzag_mode"],
                    base_budget_usd=eff_budget,
                    force_refresh_quote=False,
                )
                return {
                    "ok": plan["ok"],
                    "mode": "LIVE",
                    "executed": False,
                    "action": plan["action"],
                    "message_fa": plan["reason_fa"],
                    "canceled_resting_ids": canceled_resting_ids,
                    "delta_plan": plan,
                    "playbook": refreshed["playbook"],
                    "snapshot": refreshed,
                }

            live_order = self.kalshi_manager.place_perp_maker_first_order(
                side=str(plan["order_side"]),
                count=float(plan["order_count"]),
                snapshot=quote,
            )
            self._save_live_perp_target_state(
                {
                    "active_target_sign": clean_sign,
                    "active_target_leverage": eff_lev,
                    "active_base_budget_usd": eff_budget,
                    "last_rebalance_date": str(active_day["date"]),
                    "updated_at": dt_now.isoformat(),
                }
            )
            req_pl = live_order.get("request_payload") or {}
            k_resp = live_order.get("kalshi_response") or {}
            k_ord = k_resp.get("order") if isinstance(k_resp.get("order"), dict) else k_resp
            live_oid = str(k_ord.get("order_id") or req_pl.get("client_order_id") or f"live-perp-{uuid.uuid4().hex[:8]}")
            live_cid = str(req_pl.get("client_order_id") or f"{CLIENT_ORDER_ID_PREFIX}-perp")
            est_fee = float(plan.get("estimated_maker_fee_usd") or round(float(plan["order_count"]) * max(eff_c_px, 0.0) * PERP_MAKER_FEE_RATE, 4))
            report_id_live = self._record_perp_rebalance_report(
                snap=snap,
                delta_plan=plan,
                exec_mode="LIVE",
                trigger_source=trigger_source,
                order_id=live_oid,
                client_order_id=live_cid,
                execution_style=str(live_order.get("execution_style") or "MAKER_POST_ONLY"),
                fee_usd=est_fee,
                realized_delta_pnl_usd=0.0,
                new_contracts=float(plan.get("target_contracts") or 0.0),
                now_utc=dt_now,
            )
            msg_live = (
                f"[LIVE · {PERP_MARKET_TICKER}] سفارش {plan['order_side']} به تعداد {plan['order_count_str']} قرارداد "
                f"({live_order['execution_style']}) ثبت شد."
            )
            self._push_event(
                "SUCCESS",
                msg_live,
                now_utc=dt_now,
                timeframe="weekly",
                target_date=str(active_day["date"]),
                event_ticker=PERP_MARKET_TICKER,
            )
            refreshed = self.build_weekly_perp_playbook_snapshot(
                profile_id=profile_id,
                target_date=str(active_day["date"]),
                block_mode=snap["block_mode"],
                zigzag_mode=snap["zigzag_mode"],
                base_budget_usd=eff_budget,
                force_refresh_quote=True,
            )
            return {
                "ok": True,
                "mode": "LIVE",
                "executed": True,
                "report_id": report_id_live,
                "action": plan["action"],
                "message_fa": msg_live,
                "canceled_resting_ids": canceled_resting_ids,
                "live_order": live_order,
                "delta_plan": plan,
                "playbook": refreshed["playbook"],
                "snapshot": refreshed,
            }

    def reset_paper_perp_ledger(
        self,
        *,
        profile_id: Optional[str] = None,
        target_date: Optional[str] = None,
        base_budget_usd: Optional[float] = None,
    ) -> Dict[str, Any]:
        cfg = self.get_config()
        eff_bud = float(base_budget_usd if base_budget_usd is not None else cfg.get("perp_base_budget_usd", 100.0))
        self.perp_ledger.reset(base_budget_usd=eff_bud)
        snap = self.build_weekly_perp_playbook_snapshot(
            profile_id=profile_id,
            target_date=target_date,
            base_budget_usd=eff_bud,
            force_refresh_quote=False,
        )
        return {
            "ok": True,
            "message_fa": "دفتر کل پوزیشن کاغذی KXAMZNPERP با موفقیت صفر و ریست شد.",
            "snapshot": snap,
        }

