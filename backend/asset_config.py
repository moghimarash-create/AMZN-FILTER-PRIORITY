"""
Central Asset Configuration for AMZN-FILTER-PRIORITY (AMZN / Amazon / آمازون).

Kalshi Trade API v2 series verification for Amazon (`AMZN`):
- Configured Daily Series (`DAILY_SERIES_TICKER`): `KXAMZND`
- Configured Weekly Series (`WEEKLY_SERIES_TICKER`): `KXAMZNW`
- Public Kalshi v2 currently lists `KXAMZNPERP` (perp) and corporate KPI series (`KXAMZN`, `KXAMZNA`, `KXAMZNREV`)
  with zero open daily/weekly price `T-strike` events on `KXAMZND` / `KXAMZNW`; the engine boots cleanly in safe
  `DRY_RUN` (`enabled = False`) with graceful fallback to 14-day Parquet `ATR` and the 2-decimal Excel simulated ladder,
  while retaining 100% of `DUAL_ATM_PULLBACK_V1` and shared-account `afp` / `KXAMZND` / `KXAMZNW` isolation.
"""
from __future__ import annotations

import math
from typing import Iterable, Optional, Tuple

ASSET_CODE: str = "AMZN"
ASSET_NAME_FA: str = "آمازون"
ASSET_NAME_EN: str = "Amazon"

SERVICE_CODE: str = "AMZN-FILTER-PRIORITY"
SERVICE_TITLE: str = "Amazon Filter Priority"
SERVICE_SLUG: str = "amzn-filter-priority"

DEFAULT_PROFILE_ID: str = "amzn"
DEFAULT_PROFILE_NAME: str = "AMZN (Amazon · 94 Cols)"

# Kalshi Trade API v2 Amazon Perp (`KXAMZNPERP`) + Daily/Weekly Series Tickers (strict cross-asset isolation)
PERP_MARKET_TICKER: str = "KXAMZNPERP"
ACTIVE_EXECUTION_TICKER: str = PERP_MARKET_TICKER
PERP_MAX_SAFE_LEVERAGE: float = 2.50
PERP_EXCHANGE_MAX_LEVERAGE: float = 4.96
PERP_MAKER_FEE_RATE: float = 0.0002
PERP_DEFAULT_CONTRACT_SIZE: float = 0.02
PERP_DEFAULT_MIN_QTY: float = 0.01
PERP_DEFAULT_TICK_SIZE: float = 0.0001
PERP_SESSION_OPEN_SUNDAY_HM_ET: str = "18:00"
PERP_SESSION_EVAL_OPEN_HM_ET: str = "18:05"
PERP_MORNING_CHECK_HM_ET: str = "09:35"
PERP_SESSION_CLOSE_FRIDAY_HM_ET: str = "17:00"

DAILY_SERIES_TICKER: str = "KXAMZND"
WEEKLY_SERIES_TICKER: str = "KXAMZNW"
ALLOWED_SERIES_PREFIXES: Tuple[str, ...] = (DAILY_SERIES_TICKER, WEEKLY_SERIES_TICKER, PERP_MARKET_TICKER)
FORBIDDEN_FOREIGN_SERIES_PREFIXES: Tuple[str, ...] = (
    "KXGOLD",
    "KXGOLDD",
    "KXGOLDW",
    "KXSILVER",
    "KXSILVERD",
    "KXSILVERW",
    "KXBTC",
    "KXBTCD",
    "KXBTCW",
)

# Price & Strike Precision (strictly 2 decimal places across all price levels; zero threshold rounding)
PRICE_DECIMALS: int = 2
STRIKE_STEP_USD: float = 1.00
WEEKLY_STRIKE_STEP_USD: float = 2.50

# Amazon (AMZN) USD Price Sanity Validation Bounds:
# - Single-row bounds [$5.00 .. $1000.00/share] cover 20-for-1 split-adjusted 2012-2026 AMZN prices ($8.655 .. $284.02+)
# - Dataset-level max-price bounds [$100.00 .. $1000.00/share] auto-reject Silver (~$20-$55) and Gold/BTC (>$1000) sheets
MIN_VALID_PRICE_USD: float = 5.0
MAX_VALID_PRICE_USD: float = 1000.0
MIN_DATASET_MAX_PRICE_USD: float = 100.0
MAX_DATASET_MAX_PRICE_USD: float = 1000.0

# Amazon-Scaled Live Ladder Implied Move ($) & 14-Day ATR Fallback Bounds (2 decimal places)
DEFAULT_LIVE_IMPLIED_MOVE_USD: float = 4.50
MIN_LIVE_IMPLIED_MOVE_USD: float = 0.50
MAX_LIVE_IMPLIED_MOVE_USD: float = 50.00

DEFAULT_ATR_14D_USD: float = 4.50
MIN_ATR_14D_USD: float = 0.50
MAX_ATR_14D_USD: float = 50.00

# Empty Google Sheet URL by default so foreign sheets are never synced accidentally
DEFAULT_GOOGLE_SHEET_URL: str = ""
DEFAULT_SHEET_TAB: str = ""

# Export filenames, Auth cookie, and Kalshi client_order_id namespace
EXPORT_XLSX_FILENAME: str = "amzn_filter_priority_export.xlsx"
DAILY_REPORTS_XLSX_PREFIX: str = "amzn_daily_position_reports"
AUTH_COOKIE_NAME: str = "amzn_fp_auth"
CLIENT_ORDER_ID_PREFIX: str = "afp"
FORBIDDEN_FOREIGN_CLIENT_ORDER_ID_PREFIXES: Tuple[str, ...] = ("gfp", "sfp", "bfp")


def is_forbidden_foreign_client_order_id(client_order_id: Optional[str]) -> bool:
    """Return True if `client_order_id` belongs to a foreign service (e.g. Gold `gfp`, Silver `sfp`, BTC `bfp`)."""
    cid = str(client_order_id or "").strip().lower()
    if not cid:
        return False
    for forbidden in FORBIDDEN_FOREIGN_CLIENT_ORDER_ID_PREFIXES:
        fb = forbidden.lower()
        if cid == fb or cid.startswith(f"{fb}-") or cid.startswith(fb):
            return True
    return False


def has_amzn_afp_client_order_id(client_order_id: Optional[str]) -> bool:
    """Return True ONLY when `client_order_id` explicitly carries the `afp` prefix (`afp` or `afp-...`)."""
    cid = str(client_order_id or "").strip().lower()
    if not cid or is_forbidden_foreign_client_order_id(cid):
        return False
    pref = CLIENT_ORDER_ID_PREFIX.lower()
    return cid == pref or cid.startswith(f"{pref}-")


def normalize_and_assert_amzn_client_order_id(
    client_order_id: Optional[str],
    fallback_suffix: str,
) -> str:
    """
    Guarantee 100% of Amazon Kalshi orders carry the dedicated `afp` prefix and
    explicitly block any foreign `gfp` / `sfp` / `bfp` `client_order_id`.
    """
    raw = str(client_order_id or "").strip()
    if is_forbidden_foreign_client_order_id(raw):
        raise ValueError(
            f"ایزولاسیون اکانت مشترک کالشی: شناسه سفارش '{raw}' متعلق به پیشوند سرویس‌های دیگر (gfp/sfp/bfp) است و در سرویس آمازون (AMZN) مسدود شد."
        )
    if not raw:
        return f"{CLIENT_ORDER_ID_PREFIX}-{fallback_suffix}"
    low = raw.lower()
    pref = CLIENT_ORDER_ID_PREFIX.lower()
    if low == pref or low.startswith(f"{pref}-"):
        return raw
    return f"{CLIENT_ORDER_ID_PREFIX}-{raw}"


def round_asset_price(value: float) -> float:
    """Round any Amazon (AMZN) price, strike, or settlement projection to 2 decimal places."""
    return round(float(value), PRICE_DECIMALS)


def validate_amzn_price(value: Optional[float]) -> Optional[float]:
    """
    Validate that a parsed Amazon (`AMZN`) USD price is finite and lies within single-row AMZN scale
    `[MIN_VALID_PRICE_USD, MAX_VALID_PRICE_USD]` (`$5.00 .. $1000.00`, covering 2012+ 20-for-1 split-adjusted prices),
    rounded to `PRICE_DECIMALS` (2 decimals). Returns `None` when absent or outside valid bounds.
    """
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    if v < MIN_VALID_PRICE_USD or v > MAX_VALID_PRICE_USD:
        return None
    return round(v, PRICE_DECIMALS)


def is_amzn_series_ticker(
    ticker: Optional[str],
    extra_allowed_prefixes: Optional[Iterable[str]] = None,
) -> bool:
    """
    Strict shared-Kalshi-account isolation predicate:
    Returns `True` ONLY when `ticker` (series, event, or market ticker) belongs to the Amazon
    series (`KXAMZND` / `KXAMZNW` or an explicitly configured non-foreign AMZN series) and
    explicitly rejects `KXGOLDD`/`KXGOLDW`, `KXSILVERD`/`KXSILVERW`, `KXBTCD`/`KXBTCW`, or any other asset.
    """
    t = str(ticker or "").strip().upper()
    if not t:
        return False
    for forbidden in FORBIDDEN_FOREIGN_SERIES_PREFIXES:
        if t == forbidden or t.startswith(f"{forbidden}-") or t.startswith(forbidden):
            return False

    prefixes = list(ALLOWED_SERIES_PREFIXES)
    if extra_allowed_prefixes:
        for pref in extra_allowed_prefixes:
            clean_p = str(pref or "").strip().upper()
            if clean_p and not any(
                clean_p == fb or clean_p.startswith(f"{fb}-") or clean_p.startswith(fb)
                for fb in FORBIDDEN_FOREIGN_SERIES_PREFIXES
            ):
                if clean_p not in prefixes:
                    prefixes.append(clean_p)

    for pref in prefixes:
        if t == pref or t.startswith(f"{pref}-"):
            return True
    return False


def assert_amzn_ticker_isolation(
    ticker: Optional[str],
    extra_allowed_prefixes: Optional[Iterable[str]] = None,
) -> None:
    """
    Raise `ValueError` if an order placement or cancellation targets any non-AMZN ticker
    (such as Gold `KXGOLDD`/`KXGOLDW` or Silver `KXSILVERD`/`KXSILVERW`), guaranteeing 100% zero
    cross-asset interference on a shared Kalshi account.
    """
    if not is_amzn_series_ticker(ticker, extra_allowed_prefixes=extra_allowed_prefixes):
        raise ValueError(
            f"ایزولاسیون اکانت مشترک کالشی: تیکر '{ticker}' متعلق به سری آمازون ({DAILY_SERIES_TICKER}/{WEEKLY_SERIES_TICKER}) نیست "
            "و هرگونه عملیات سفارش روی مارکت‌های دیگر (مانند طلا یا نقره) مطلقاً مسدود است."
        )


def is_amzn_perp_ticker(ticker: Optional[str]) -> bool:
    """
    Strict shared-Kalshi-account isolation predicate for Kalshi Margin / Perps API:
    Returns `True` ONLY when `ticker` is the exact Amazon perpetual contract `KXAMZNPERP`.
    """
    t = str(ticker or "").strip().upper()
    return t == PERP_MARKET_TICKER


def assert_amzn_perp_ticker_isolation(ticker: Optional[str]) -> None:
    """
    Raise `ValueError` if any Kalshi Margin / Perps operation targets anything other than `KXAMZNPERP`.
    """
    if not is_amzn_perp_ticker(ticker):
        raise ValueError(
            f"ایزولاسیون اکانت مشترک پرپ کالشی: تیکر '{ticker}' مجاز نیست؛ این سرویس منحصراً مجاز به معامله روی '{PERP_MARKET_TICKER}' با پیشوند '{CLIENT_ORDER_ID_PREFIX}' است."
        )


# Backward-compatible aliases so internal call sites remain 100% compatible
normalize_and_assert_silver_client_order_id = normalize_and_assert_amzn_client_order_id
validate_silver_price = validate_amzn_price
is_silver_series_ticker = is_amzn_series_ticker
assert_silver_ticker_isolation = assert_amzn_ticker_isolation
