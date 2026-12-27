from __future__ import annotations

import datetime
import io
from pathlib import Path
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

import openpyxl
import pytest
from fastapi.testclient import TestClient

from backend.asset_config import (
    ASSET_CODE,
    ASSET_NAME_EN,
    ASSET_NAME_FA,
    CLIENT_ORDER_ID_PREFIX,
    DAILY_SERIES_TICKER,
    DEFAULT_ATR_14D_USD,
    DEFAULT_GOOGLE_SHEET_URL,
    DEFAULT_LIVE_IMPLIED_MOVE_USD,
    EXPORT_XLSX_FILENAME,
    MAX_ATR_14D_USD,
    MAX_DATASET_MAX_PRICE_USD,
    MAX_LIVE_IMPLIED_MOVE_USD,
    MAX_VALID_PRICE_USD,
    MIN_ATR_14D_USD,
    MIN_DATASET_MAX_PRICE_USD,
    MIN_LIVE_IMPLIED_MOVE_USD,
    MIN_VALID_PRICE_USD,
    PRICE_DECIMALS,
    STRIKE_STEP_USD,
    WEEKLY_SERIES_TICKER,
    WEEKLY_STRIKE_STEP_USD,
    assert_amzn_ticker_isolation,
    is_amzn_series_ticker,
    normalize_and_assert_amzn_client_order_id,
    round_asset_price,
    validate_amzn_price,
)
from backend.kalshi_client import (
    KalshiTradingManager,
    build_v2_event_order_payload,
    compute_live_p0_board_metrics,
)
from backend.main import create_app
from backend.price_updater import fetch_yahoo_amzn_1700_ny_candles
from backend.schema import COLUMNS_94


def _build_94col_xlsx_bytes(
    *,
    start_price: float = 245.50,
    settled_days: int = 45,
    pending_days: int = 5,
    include_weekly_rows: bool = False,
) -> bytes:
    """Build an in-memory 94-column (A..CP) Excel workbook at the requested price scale."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "AMZN_TAB3_MERGED"
    ws.append([c.name for c in COLUMNS_94])

    weekdays = [
        ("MONDAY", "Mon", "Moon"),
        ("TUESDAY", "Tue", "Mars"),
        ("WEDNESDAY", "Wed", "Mercury"),
        ("THURSDAY", "Thu", "Jupiter"),
        ("FRIDAY", "Fri", "Venus"),
    ]
    elems_prim = ["4 FIRE", "3 AIR", "2 WATER", "5 EARTH"]
    elems_final = ["3 FIRE", "4 AIR", "3 WATER", "2 EARTH"]

    cur_date = datetime.date(2026, 9, 1)
    cur_price = start_price
    row_num = 1
    total_target = settled_days + pending_days
    generated = 0

    # Scale daily move appropriately for Gold (~2650), AMZN (~245), or Silver (~41)
    up_step = 2.40 if start_price >= 60.0 else 0.48
    down_step = -1.85 if start_price >= 60.0 else -0.36

    while generated < total_target:
        if cur_date.weekday() >= 5:
            cur_date += datetime.timedelta(days=1)
            continue

        day_full, day_short, ruler = weekdays[cur_date.weekday()]
        is_pending = generated >= settled_days
        iso_str = cur_date.isoformat()

        row = [""] * 94
        row[0] = day_full
        row[1] = iso_str
        row[4] = "2"
        row[5] = "1"
        row[6] = "2"
        row[7] = "1"
        for i in range(4):
            row[9 + i] = elems_final[(generated + i) % 4]
            row[14 + i] = elems_prim[(generated + i) % 4]
        row[18] = "0100" if (generated % 2 == 0) else "2112"
        row[19] = str(row_num)
        row[20] = iso_str
        row[21] = day_short
        row[22] = "YES"
        row[23] = ruler
        row[24] = "Sun" if (generated % 2 == 0) else "Venus"
        row[25] = "FIRE" if (generated % 2 == 0) else "EARTH"
        row[26] = "POS" if (generated % 2 == 0) else "NEG"
        row[27] = "1"
        # Populate categorical & numeric middle columns (AC..CI)
        for idx in range(28, 87):
            spec = COLUMNS_94[idx]
            if spec.has_numeric:
                row[idx] = str((generated % 5) + 1)
            else:
                row[idx] = "REGIME_A" if (generated % 2 == 0) else "REGIME_B"

        if not is_pending:
            delta = up_step if (generated % 3 != 1) else down_step
            open_p = round(cur_price, 2)
            close_p = round(open_p + delta, 2)
            pct = round((delta / open_p) * 100.0, 4)
            actual_dir = "UP" if delta >= 0 else "DOWN"
            row[2] = f"{delta:.2f}"
            row[87] = "92.5"
            row[88] = f"{open_p:.2f}"
            row[89] = f"{close_p:.2f}"
            row[90] = f"{delta:.2f}"
            row[91] = f"{pct:.4f}"
            row[92] = actual_dir
            row[93] = actual_dir
            cur_price = close_p
        else:
            row[88] = ""
            row[89] = ""
            row[90] = ""
            row[91] = ""
            row[92] = "PENDING"
            row[93] = "PENDING"

        ws.append(row)
        generated += 1
        row_num += 1
        if include_weekly_rows and (cur_date.weekday() == 4 or generated == total_target):
            w_row = [""] * 94
            w_row[0] = "WEEKLY"
            w_row[1] = iso_str
            w_row[20] = iso_str
            w_row[21] = "WEEKLY"
            ws.append(w_row)
            row_num += 1
        cur_date += datetime.timedelta(days=1)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_asset_config_and_series_isolation_guards() -> None:
    assert ASSET_CODE == "AMZN"
    assert ASSET_NAME_FA == "آمازون"
    assert ASSET_NAME_EN == "Amazon"
    assert DAILY_SERIES_TICKER == "KXAMZND"
    assert WEEKLY_SERIES_TICKER == "KXAMZNW"
    assert PRICE_DECIMALS == 2
    assert STRIKE_STEP_USD == 1.00
    assert WEEKLY_STRIKE_STEP_USD == 2.50
    assert MIN_VALID_PRICE_USD == 5.0
    assert MAX_VALID_PRICE_USD == 1000.0
    assert MIN_DATASET_MAX_PRICE_USD == 100.0
    assert MAX_DATASET_MAX_PRICE_USD == 1000.0
    assert DEFAULT_GOOGLE_SHEET_URL == ""
    assert EXPORT_XLSX_FILENAME == "amzn_filter_priority_export.xlsx"
    assert CLIENT_ORDER_ID_PREFIX == "afp"
    assert round_asset_price(273.2456) == 273.25

    # AMZN single-row price bounds [5.00, 1000.00] cover 2012+ 20-for-1 split-adjusted prices ($8.655 .. $284.02+)
    assert validate_amzn_price(8.655) == 8.65
    assert validate_amzn_price(58.4735) == 58.47
    assert validate_amzn_price(273.246) == 273.25
    assert validate_amzn_price(MIN_VALID_PRICE_USD) == 5.00
    assert validate_amzn_price(MAX_VALID_PRICE_USD) == 1000.00
    assert validate_amzn_price(4.99) is None      # Below $5.00 rejected!
    assert validate_amzn_price(0.50) is None      # Penny scale rejected!
    assert validate_amzn_price(1000.01) is None   # Above $1000 rejected!
    assert validate_amzn_price(2650.00) is None   # Gold price scale rejected!

    # Strict AMZN-only series check
    assert is_amzn_series_ticker("KXAMZND") is True
    assert is_amzn_series_ticker("KXAMZND-26DEC2416-T274.50") is True
    assert is_amzn_series_ticker("KXAMZNW") is True
    assert is_amzn_series_ticker("KXAMZNW-26DEC2616-T272.50") is True

    for forbidden in (
        "KXGOLD",
        "KXGOLDD",
        "KXGOLDW",
        "KXGOLDD-26DEC2417-T2650",
        "KXGOLDW-26DEC2417-T2650",
        "KXSILVER",
        "KXSILVERD",
        "KXSILVERW",
        "KXSILVERD-26DEC2413-T42.25",
        "KXSILVERW-26DEC2413-T41.99",
        "KXBTCD-26DEC2417-T98000",
        "",
    ):
        assert is_amzn_series_ticker(forbidden) is False
        with pytest.raises(ValueError):
            assert_amzn_ticker_isolation(forbidden)

    # Strict afp client_order_id isolation (blocks gfp, sfp, bfp)
    assert normalize_and_assert_amzn_client_order_id(None, "abc123") == "afp-abc123"
    assert normalize_and_assert_amzn_client_order_id("custom99", "abc123") == "afp-custom99"
    assert normalize_and_assert_amzn_client_order_id("afp-p1-amzn", "abc123") == "afp-p1-amzn"
    for bad_cid in ("gfp-p1-gold", "sfp-p1-silver", "bfp-p1-btc", "gfp", "sfp", "bfp"):
        with pytest.raises(ValueError):
            normalize_and_assert_amzn_client_order_id(bad_cid, "abc123")


def test_clean_empty_db_boot_health_and_safe_autopilot_defaults(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "amzn_data")
    with TestClient(app) as client:
        # 1. Health check returns AMZN & empty dataset cleanly without any seed parquet
        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        h = r_health.json()
        assert h["ok"] is True
        assert h["asset"] == "AMZN"
        assert h["title"] == "Amazon Filter Priority"
        assert h["daily_series"] == "KXAMZND"
        assert h["weekly_series"] == "KXAMZNW"
        assert h["active_profile_id"] == "amzn"
        assert h["dataset"] is None

        # 2. Default profile has empty spreadsheet_url and KXAMZND / KXAMZNW
        r_prof = client.get("/api/profiles")
        assert r_prof.status_code == 200
        profs = r_prof.json()["profiles"]
        assert len(profs) == 1
        assert profs[0]["id"] == "amzn"
        assert profs[0]["symbol"] == "AMZN"
        assert profs[0]["spreadsheet_url"] == ""
        assert profs[0]["has_parquet"] is False
        assert profs[0]["kalshi_daily_series"] == "KXAMZND"
        assert profs[0]["kalshi_weekly_series"] == "KXAMZNW"

        # Creating a profile pointing to KXGOLDD or KXSILVERD must be rejected
        for bad_series, bad_sym in (("KXGOLDD", "XAUUSD"), ("KXSILVERD", "XAGUSD")):
            r_bad_prof = client.post(
                "/api/profiles",
                json={
                    "name": f"Bad {bad_sym} Series",
                    "symbol": bad_sym,
                    "spreadsheet_url": "",
                    "sheet_tab": "TEST",
                    "kalshi_daily_series": bad_series,
                    "auto_sync": False,
                },
            )
            assert r_bad_prof.status_code == 400

        # 3. AutoPilot safe initial defaults: DRY_RUN + enabled=False
        r_ap = client.get("/api/autopilot/status")
        assert r_ap.status_code == 200
        ap = r_ap.json()
        assert ap["config"]["enabled"] is False
        assert ap["config"]["execution_mode"] == "DRY_RUN"
        assert ap["config"]["auto_sync_sheets"] is False

        # Running autopilot on empty DB handles missing AMZN xlsx gracefully without 500
        r_run = client.post("/api/autopilot/run-now", json={"ignore_time_window": True})
        assert r_run.status_code == 200
        assert r_run.json()["ok"] is True


def test_reject_gold_and_silver_xlsx_and_ingest_amzn_xlsx_with_2_decimal_projections(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "amzn_data")
    with TestClient(app) as client:
        # 1A. Uploading Gold-scale xlsx ($2650/oz) must be rejected cleanly with HTTP 400
        gold_bytes = _build_94col_xlsx_bytes(start_price=2650.00, settled_days=15, pending_days=2)
        r_gold = client.post(
            "/api/datasets/amzn/upload",
            files={
                "file": (
                    "accidental_gold.xlsx",
                    gold_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_gold.status_code == 400

        # 1B. Uploading Silver-scale xlsx ($41.25/oz, < $60.00) must ALSO be rejected cleanly with HTTP 400
        silver_bytes = _build_94col_xlsx_bytes(start_price=41.25, settled_days=15, pending_days=2)
        r_silver = client.post(
            "/api/datasets/amzn/upload",
            files={
                "file": (
                    "accidental_silver.xlsx",
                    silver_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_silver.status_code == 400

        # 2. Uploading valid AMZN-scale xlsx (~$245.50/share) succeeds
        amzn_bytes = _build_94col_xlsx_bytes(start_price=245.50, settled_days=120, pending_days=5)
        r_up = client.post(
            "/api/datasets/amzn/upload",
            files={
                "file": (
                    "amzn_stock_94cols.xlsx",
                    amzn_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_up.status_code == 200
        up_data = r_up.json()
        assert up_data["ok"] is True
        audit = up_data["audit"]
        assert audit["settled_rows"] == 120
        assert audit["pending_rows"] == 5
        first_pending = audit["first_pending_date"]
        assert first_pending

        # 3. Auto-Run with ens_ref3_aligned verifies strict 2-decimal rounding at AMZN prices
        r_auto = client.post(
            "/api/auto/run",
            json={
                "profile_id": "amzn",
                "timeframe": "daily",
                "target_date": first_pending,
                "chain_id": "ens_ref3_aligned",
                "strike_step": 1.00,
                "custom_base_price": 273.24,
            },
        )
        assert r_auto.status_code == 200
        auto_payload = r_auto.json()
        assert auto_payload["is_ensemble"] is True
        kt = auto_payload["kalshi_targets"]
        assert kt["base_price"] == 273.24
        assert kt["strike_step"] == 1.00
        for lvl_key in ("tp1", "tp2", "tp3"):
            lvl = kt.get(lvl_key)
            if lvl and lvl.get("price") is not None:
                p = lvl["price"]
                assert round(p, 2) == p, f"{lvl_key}.price {p} exceeded 2 decimals!"
        for row in kt["strike_ladder"]:
            assert round(row["strike"], 2) == row["strike"]
            assert round(row["bracket_upper"] - row["strike"], 2) == 1.00

        # 4. Manual Query, Weekly Schedule (Daily & Weekly), Optimizer, and XLSX Export
        r_man = client.post(
            "/api/manual/query",
            json={"profile_id": "amzn", "timeframe": "daily", "target_date": first_pending},
        )
        assert r_man.status_code == 200

        r_wk = client.post(
            "/api/weekly/schedule",
            json={"profile_id": "amzn", "timeframe": "weekly", "window": "all"},
        )
        assert r_wk.status_code == 200

        r_opt = client.post(
            "/api/optimizer/optimize",
            json={"profile_id": "amzn", "timeframe": "daily", "min_samples": 3, "max_steps": 4},
        )
        assert r_opt.status_code == 200

        r_exp = client.get(f"/api/export/xlsx?profile_id=amzn&target_date={first_pending}")
        assert r_exp.status_code == 200
        assert EXPORT_XLSX_FILENAME in r_exp.headers.get("content-disposition", "")

        # 5. Verify 14-day ATR on AMZN Parquet is in AMZN scale [0.50, 50.00] with 2 decimals
        pq_path = app.state.storage.parquet_path("amzn")
        atr_val = app.state.autopilot.compute_atr_14d("amzn", pq_path)
        assert MIN_ATR_14D_USD <= atr_val <= MAX_ATR_14D_USD
        assert round(atr_val, 2) == atr_val


def test_graceful_fallback_when_kalshi_kxamznd_kxamznw_have_no_open_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify live Kalshi v2 reality where `KXAMZND` and `KXAMZNW` have zero open binary `T-strike`
    events (`events: []`, `markets: []`):
    - `/api/kalshi/markets` responds HTTP 200 without crashing, falling back cleanly to 14-day Parquet ATR.
    - Autopilot `run-now` in safe `DRY_RUN` skips cleanly with `NO_MATCHED_OPEN_EVENT` and zero errors.
    """
    import json as _json

    app = create_app(data_dir=tmp_path / "amzn_no_open_kalshi_events")
    mgr: KalshiTradingManager = app.state.kalshi_manager
    monkeypatch.setattr(
        mgr,
        "_cached_public_get",
        lambda cache_key, endpoint_path, params=None, force_refresh=False: (
            {"events": []} if "/events" in endpoint_path else {"markets": []}
        ),
    )

    with TestClient(app) as client:
        ds_bytes = _build_94col_xlsx_bytes(
            start_price=250.00,
            settled_days=60,
            pending_days=4,
            include_weekly_rows=True,
        )
        r_up = client.post(
            "/api/datasets/amzn/upload",
            files={
                "file": (
                    "amzn_graceful_fallback.xlsx",
                    ds_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_up.status_code == 200
        aud = r_up.json()["audit"]
        d_target = aud["first_pending_date"]
        w_target = aud["weekly_first_pending_date"]

        for tf, tgt, expected_series in (
            ("daily", d_target, "KXAMZND"),
            ("weekly", w_target, "KXAMZNW"),
        ):
            q_str = _json.dumps({"profile_id": "amzn", "timeframe": tf, "target_date": tgt})
            r_mkts = client.get(f"/api/kalshi/markets?q={q_str}")
            assert r_mkts.status_code == 200
            body = r_mkts.json()
            assert body["markets"] == []
            assert body["daily_series"] == "KXAMZND"
            assert body["weekly_series"] == "KXAMZNW"
            assert body["strategy_id"] == "DUAL_ATM_PULLBACK_V1"
            assert body["market_board_status"] == "unlisted_pending"
            assert expected_series in body["market_board_message"]
            assert body["active_event"] is None

        r_run = client.post("/api/autopilot/run-now", json={"ignore_time_window": True})
        assert r_run.status_code == 200
        run_json = r_run.json()
        assert run_json["ok"] is True


def test_fractional_float_strikes_and_live_p0_implied_move_amzn_scale() -> None:
    # 1. Fractional $0.50 / $0.25 and $.99 T-strikes at AMZN ~$274 scale must NEVER be truncated to int
    m_frac = KalshiTradingManager._normalize_market_dict(
        {
            "ticker": "KXAMZND-26DEC2416-T274.25",
            "event_ticker": "KXAMZND-26DEC2416",
            "strike_type": "greater",
            "floor_strike": 274.25,
            "yes_bid_dollars": "0.5200",
            "yes_ask_dollars": "0.5600",
            "no_bid_dollars": "0.4400",
            "no_ask_dollars": "0.4800",
            "status": "active",
        },
        series_ticker="KXAMZND",
    )
    assert m_frac["floor_strike"] == 274.25
    assert m_frac["cap_strike"] is None

    # Fallback parser from ticker suffix when floor_strike is omitted
    m_fb = KalshiTradingManager._normalize_market_dict(
        {
            "ticker": "KXAMZND-26DEC2416-T276.50",
            "event_ticker": "KXAMZND-26DEC2416",
            "strike_type": "greater",
            "yes_bid": 34,
            "yes_ask": 38,
            "status": "active",
        },
        series_ticker="KXAMZND",
    )
    assert m_fb["floor_strike"] == 276.50

    m_wk = KalshiTradingManager._normalize_market_dict(
        {
            "ticker": "KXAMZNW-26DEC2616-T272.50",
            "event_ticker": "KXAMZNW-26DEC2616",
            "strike_type": "greater",
            "floor_strike": 272.50,
            "yes_bid": 58,
            "yes_ask": 62,
            "status": "active",
        },
        series_ticker="KXAMZNW",
    )
    assert m_wk["floor_strike"] == 272.50

    # 2. Live P0 board interpolation & AMZN implied move bounds [0.50, 50.00]
    ladder = [
        KalshiTradingManager._normalize_market_dict(
            {
                "ticker": "KXAMZND-26DEC2416-T270.00",
                "event_ticker": "KXAMZND-26DEC2416",
                "strike_type": "greater",
                "floor_strike": 270.00,
                "yes_bid": 76,
                "yes_ask": 80,
                "status": "active",
            },
            series_ticker="KXAMZND",
        ),
        KalshiTradingManager._normalize_market_dict(
            {
                "ticker": "KXAMZND-26DEC2416-T272.00",
                "event_ticker": "KXAMZND-26DEC2416",
                "strike_type": "greater",
                "floor_strike": 272.00,
                "yes_bid": 62,
                "yes_ask": 66,
                "status": "active",
            },
            series_ticker="KXAMZND",
        ),
        m_frac,  # 274.25 -> mid 54c
        KalshiTradingManager._normalize_market_dict(
            {
                "ticker": "KXAMZND-26DEC2416-T276.00",
                "event_ticker": "KXAMZND-26DEC2416",
                "strike_type": "greater",
                "floor_strike": 276.00,
                "yes_bid": 38,
                "yes_ask": 42,
                "status": "active",
            },
            series_ticker="KXAMZND",
        ),
        KalshiTradingManager._normalize_market_dict(
            {
                "ticker": "KXAMZND-26DEC2416-T278.00",
                "event_ticker": "KXAMZND-26DEC2416",
                "strike_type": "greater",
                "floor_strike": 278.00,
                "yes_bid": 20,
                "yes_ask": 24,
                "status": "active",
            },
            series_ticker="KXAMZND",
        ),
    ]
    metrics = compute_live_p0_board_metrics(
        markets=ladder,
        anchor_price_p0=275.10,
        predicted_dir="UP",
        fallback_atr_14d=DEFAULT_ATR_14D_USD,
    )
    assert metrics["volatility_source"] == "KALSHI_LIVE_LADDER"
    assert 40.0 <= metrics["p0_implied_cents"] <= 55.0
    assert MIN_LIVE_IMPLIED_MOVE_USD <= metrics["live_implied_move_usd"] <= MAX_LIVE_IMPLIED_MOVE_USD
    assert round(metrics["live_implied_move_usd"], 2) == metrics["live_implied_move_usd"]

    # Empty ladder falls back to AMZN DEFAULT_LIVE_IMPLIED_MOVE_USD = 4.50
    fb_metrics = compute_live_p0_board_metrics(
        markets=[],
        anchor_price_p0=275.10,
        predicted_dir="UP",
        fallback_atr_14d=None,
    )
    assert fb_metrics["volatility_source"] == "PARQUET_ATR_FALLBACK"
    assert fb_metrics["live_implied_move_usd"] == DEFAULT_LIVE_IMPLIED_MOVE_USD


def test_dual_atm_pullback_v1_on_amzn_strikes(tmp_path: Path) -> None:
    def _mk(suffix: str, strike: float, yes_bid: int, yes_ask: int, strike_type: str = "greater") -> Dict[str, Any]:
        m = KalshiTradingManager._normalize_market_dict(
            {
                "ticker": f"KXAMZND-26DEC2416-{suffix}",
                "event_ticker": "KXAMZND-26DEC2416",
                "strike_type": strike_type,
                "floor_strike": strike,
                "cap_strike": round(strike + 1.00, 2) if strike_type == "between" else None,
                "yes_bid": yes_bid,
                "yes_ask": yes_ask,
                "no_bid": 100 - yes_ask,
                "no_ask": 100 - yes_bid,
                "status": "active",
            },
            series_ticker="KXAMZND",
        )
        m["is_tradable"] = True
        m["sort_strike"] = strike
        m["win_twins"] = 18
        m["total_twins"] = 20
        m["fair_yes_cents"] = 90.0
        m["fair_no_cents"] = 10.0
        return m

    markets = [
        _mk("B273.50", 273.00, 18, 22, strike_type="between"),  # B-bracket -> must be ignored!
        _mk("T272.00", 272.00, 76, 80),
        _mk("T273.00", 273.00, 61, 65),  # 1-bracket safer neighbor for UP
        _mk("T274.00", 274.00, 48, 52),  # ATM ~50c (inside [42, 60]c, spread 4c <= 12c)
        _mk("T275.00", 275.00, 34, 38),  # < 38c YES / 62..66c NO (1-bracket safer neighbor for DOWN)
        _mk("T276.00", 276.00, 10, 28),  # spread 18c > 12c -> must be ignored!
    ]

    # 1. UP direction: Leg 1 = T274.00 YES @52c, Leg 2 = Strict 1-bracket adjacent T273.00 YES
    plan_up = KalshiTradingManager._select_dual_atm_pullback_pair(
        markets=markets,
        predicted_dir="UP",
        bankroll_usd=1000.0,
        max_order_usd=50.0,
        remaining_daily_exposure_usd=200.0,
        consensus_sizing={"tier": "FULL", "vote_ratio_label": "3/3", "effective_multiplier": 1.0},
        signal_win_prob=0.88,
    )
    assert plan_up["available"] is True
    assert plan_up["strategy_id"] == "DUAL_ATM_PULLBACK_V1"
    legs_up = plan_up["legs"]
    assert len(legs_up) == 2
    leg1, leg2 = legs_up[0], legs_up[1]
    assert leg1["role"] == "atm_50"
    assert leg1["ticker"] == "KXAMZND-26DEC2416-T274.00"
    assert leg1["floor_strike"] == 274.00
    assert leg1["side"] == "YES"
    assert 42 <= leg1["price_cents"] <= 60
    assert leg1["auto_tp_cents"] is None

    assert leg2["role"] == "pullback_limit"
    assert leg2["ticker"] == "KXAMZND-26DEC2416-T273.00"
    assert leg2["floor_strike"] == 273.00  # Strict 1-bracket adjacent ($274.00 - $1.00)
    # Non-Crossing Guard: clamp(min(45, 61 - 2, 65 - 3), 35, 48) = 45 < bid_2 (61)
    assert leg2["price_cents"] == 45
    assert leg2["price_cents"] < 61
    assert leg2["cancel_after_et"] == "11:30"
    assert leg2["auto_tp_cents"] is None

    # 2A. Fallback [38, 64]c when no strike lies inside primary [42, 60]c
    fb_markets = [
        _mk("T273.00", 273.00, 65, 69),  # > 64c -> not eligible for Leg 1
        _mk("T274.00", 274.00, 36, 40),  # 40c -> inside fallback [38, 64]c!
    ]
    plan_fb = KalshiTradingManager._select_dual_atm_pullback_pair(
        markets=fb_markets,
        predicted_dir="UP",
        bankroll_usd=1000.0,
        max_order_usd=50.0,
        remaining_daily_exposure_usd=200.0,
        consensus_sizing={"tier": "FULL", "vote_ratio_label": "3/3", "effective_multiplier": 1.0},
        signal_win_prob=0.85,
    )
    assert plan_fb["available"] is True
    assert plan_fb["legs"][0]["ticker"] == "KXAMZND-26DEC2416-T274.00"
    assert plan_fb["legs"][0]["price_cents"] == 40

    # 2B. Non-Crossing Guard when bid_2 = 44, ask_2 = 55 (spread 11 <= 12) -> clamp(min(45, 42, 52), 35, 48) = 42c < 44c
    tight_markets = [
        _mk("T273.00", 273.00, 44, 55),  # Leg 2 neighbor (ask 55 > 49, bid 44 <= 45)
        _mk("T274.00", 274.00, 45, 49),  # Leg 1 ATM (|49-50| = 1)
    ]
    plan_tight = KalshiTradingManager._select_dual_atm_pullback_pair(
        markets=tight_markets,
        predicted_dir="UP",
        bankroll_usd=1000.0,
        max_order_usd=50.0,
        remaining_daily_exposure_usd=200.0,
        consensus_sizing={"tier": "FULL", "vote_ratio_label": "3/3", "effective_multiplier": 1.0},
        signal_win_prob=0.85,
    )
    assert plan_tight["available"] is True
    assert plan_tight["legs"][0]["ticker"] == "KXAMZND-26DEC2416-T274.00"
    assert plan_tight["legs"][1]["price_cents"] == 42  # strictly < bid_2 (44)

    # 3. Execute Dual Basket in DRY_RUN mode: Leg 1 filled (no TP), Leg 2 RESTING ($0 filled cost, 11:30 ET expiry, afp-* IDs)
    mgr = KalshiTradingManager(data_dir=tmp_path / "kalshi_dual")
    exec_res = mgr.execute_dual_atm_pullback_basket(
        mode="dry_run",
        legs=[
            {
                "role": leg1["role"],
                "ticker": leg1["ticker"],
                "side": leg1["side"],
                "count": leg1["contracts"],
                "price_cents": leg1["price_cents"],
                "floor_strike": leg1["floor_strike"],
            },
            {
                "role": leg2["role"],
                "ticker": leg2["ticker"],
                "side": leg2["side"],
                "count": leg2["contracts"],
                "price_cents": leg2["price_cents"],
                "floor_strike": leg2["floor_strike"],
            },
        ],
        target_date="2026-12-24",
        predicted_dir="UP",
        sleep_fn=lambda _s: None,
    )
    assert exec_res["legs_executed"] == 2
    out_legs = exec_res["results"]
    assert len(out_legs) == 2
    assert out_legs[0]["auto_tp_cents"] is None
    assert out_legs[1]["order_status"] == "RESTING"
    assert out_legs[1]["cancel_after_et"] == "11:30"
    assert out_legs[1]["total_cost_usd"] == 0.0
    assert all(str(lg["order"]["client_order_id"]).startswith("afp-") for lg in out_legs)


def test_shared_kalshi_account_isolation_blocks_gold_and_silver_orders_and_positions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(data_dir=tmp_path / "amzn_iso")
    mgr: KalshiTradingManager = app.state.kalshi_manager

    # Pretend credentials exist so portfolio blotter queries mocked _request_kalshi
    monkeypatch.setattr(
        mgr,
        "_resolve_credentials_and_settings",
        lambda: {
            "has_credentials": True,
            "api_key_id": "test-shared-key-id",
            "private_key_pem": "MOCK",
            "env": "prod",
            "paper_bankroll_usd": 1000.0,
            "max_order_usd": 50.0,
            "max_daily_exposure_usd": 200.0,
        },
    )

    def _mock_request_kalshi(method: str, path: str = "", endpoint_path: str = "", **kwargs: Any) -> Dict[str, Any]:
        ep = path or endpoint_path
        if method == "DELETE":
            raise AssertionError(f"DELETE must never be called for Gold/Silver order: {ep}")
        if "/portfolio/balance" in ep:
            return {"balance": 150000, "portfolio_value": 42000}
        if "/portfolio/positions" in ep:
            return {
                "market_positions": [
                    {
                        "ticker": "KXGOLDD-26DEC2417-T2650",
                        "position": 12,
                        "market_exposure_dollars": "6.24",
                    },
                    {
                        "ticker": "KXSILVERD-26DEC2413-T42.25",
                        "position": 18,
                        "market_exposure_dollars": "9.36",
                    },
                    {
                        "ticker": "KXAMZND-26DEC2416-T274.00",
                        "position": 20,
                        "market_exposure_dollars": "10.40",
                    },
                ]
            }
        if ep.endswith("/orders/ord-gold-live-1"):
            return {
                "order": {
                    "order_id": "ord-gold-live-1",
                    "ticker": "KXGOLDD-26DEC2417-T2640",
                    "status": "resting",
                    "remaining_count": 10,
                }
            }
        if ep.endswith("/orders/ord-silver-live-1"):
            return {
                "order": {
                    "order_id": "ord-silver-live-1",
                    "ticker": "KXSILVERD-26DEC2413-T42.00",
                    "status": "resting",
                    "remaining_count": 15,
                }
            }
        if "/portfolio/orders" in ep:
            return {
                "orders": [
                    {
                        "order_id": "ord-gold-live-1",
                        "ticker": "KXGOLDD-26DEC2417-T2640",
                        "side": "yes",
                        "action": "buy",
                        "status": "resting",
                        "yes_price": 45,
                        "remaining_count": 10,
                    },
                    {
                        "order_id": "ord-silver-live-1",
                        "ticker": "KXSILVERD-26DEC2413-T42.00",
                        "side": "yes",
                        "action": "buy",
                        "status": "resting",
                        "yes_price": 45,
                        "remaining_count": 15,
                    },
                    {
                        "order_id": "ord-amzn-live-1",
                        "ticker": "KXAMZND-26DEC2416-T273.00",
                        "side": "yes",
                        "action": "buy",
                        "status": "resting",
                        "yes_price": 45,
                        "remaining_count": 20,
                    },
                ]
            }
        raise AssertionError(f"Unexpected Kalshi call: {method} {ep}")

    monkeypatch.setattr(mgr, "_request_kalshi", _mock_request_kalshi)

    # 1. Portfolio blotter ONLY exposes KXAMZND/KXAMZNW and hides KXGOLDD/KXGOLDW + KXSILVERD/KXSILVERW completely
    blotter = mgr.fetch_portfolio_blotter()
    pos_tickers = [p["ticker"] for p in blotter["positions"]]
    ord_tickers = [o["ticker"] for o in blotter["resting_orders"]]
    assert pos_tickers == ["KXAMZND-26DEC2416-T274.00"]
    assert ord_tickers == ["KXAMZND-26DEC2416-T273.00"]
    assert blotter["gold_positions_count"] == 1

    # 2. Order payload builder & cancel_order strictly block BOTH KXGOLDD and KXSILVERD
    for foreign_tkr in ("KXGOLDD-26DEC2417-T2650", "KXSILVERD-26DEC2413-T42.25"):
        with pytest.raises(ValueError):
            build_v2_event_order_payload(
                ticker=foreign_tkr,
                action="buy",
                outcome="YES",
                count=5,
                price_cents=50,
                client_order_id="afp-should-fail",
            )

    ok_payload = build_v2_event_order_payload(
        ticker="KXAMZND-26DEC2416-T274.00",
        action="buy",
        outcome="YES",
        count=5,
        price_cents=50,
    )
    assert ok_payload["client_order_id"].startswith("afp-")

    # Attempting to cancel a Gold or Silver resting order is blocked BEFORE any DELETE hits Kalshi!
    with pytest.raises(ValueError):
        mgr.cancel_order("ord-gold-live-1", market_ticker="KXGOLDD-26DEC2417-T2640")
    with pytest.raises(ValueError):
        mgr.cancel_order("ord-gold-live-1")
    with pytest.raises(ValueError):
        mgr.cancel_order("ord-silver-live-1", market_ticker="KXSILVERD-26DEC2413-T42.00")
    with pytest.raises(ValueError):
        mgr.cancel_order("ord-silver-live-1")

    # 3. HTTP endpoint /api/kalshi/orderbook/{ticker} blocks BOTH KXGOLDD and KXSILVERD
    with TestClient(app) as client:
        assert client.get("/api/kalshi/orderbook/KXGOLDD-26DEC2417-T2650").status_code == 400
        assert client.get("/api/kalshi/orderbook/KXSILVERD-26DEC2413-T42.25").status_code == 400


def test_amzn_prices_and_fractional_strikes_across_full_range(tmp_path: Path) -> None:
    """
    Verify that AMZN prices ($60.00 .. $1000.00), fractional Kalshi strikes (e.g. $252.25 and $275.75),
    settlement projections, P0, weekly aggregation, XLSX export, and Live Implied Move
    preserve unconditional 2-decimal precision (`PRICE_DECIMALS = 2`) without threshold rounding.
    """
    assert validate_amzn_price(60.25) == 60.25
    assert validate_amzn_price(252.25) == 252.25
    assert validate_amzn_price(275.75) == 275.75
    assert validate_amzn_price(985.75) == 985.75

    from backend.weekly_aggregator import _fmt_price

    assert _fmt_price(252.0) == "252.00"
    assert _fmt_price(252.25) == "252.25"
    assert _fmt_price(275.5) == "275.50"
    assert _fmt_price(275.75) == "275.75"
    assert _fmt_price(985.75) == "985.75"

    app = create_app(data_dir=tmp_path / "amzn_full_range")
    with TestClient(app) as client:
        # 1. Ingest 94-column AMZN workbook starting at $252.25/share with WEEKLY rows
        amzn_bytes = _build_94col_xlsx_bytes(
            start_price=252.25,
            settled_days=120,
            pending_days=5,
            include_weekly_rows=True,
        )
        r_up = client.post(
            "/api/datasets/amzn/upload",
            files={
                "file": (
                    "amzn_fractional_strikes.xlsx",
                    amzn_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_up.status_code == 200
        audit = r_up.json()["audit"]
        first_pending = audit["first_pending_date"]
        assert first_pending
        assert audit["weekly_first_pending_date"]

        # Verify weekly aggregated Parquet rows preserve exact 2-decimal strings at AMZN scale
        r_wk_q = client.post(
            "/api/manual/query",
            json={
                "profile_id": "amzn",
                "timeframe": "weekly",
                "target_date": audit["weekly_first_pending_date"],
                "full_columns": True,
            },
        )
        assert r_wk_q.status_code == 200
        wk_rows = [r for r in r_wk_q.json()["rows"] if r.get("actual_dir") in ("UP", "DOWN")]
        assert len(wk_rows) > 0
        for wk_r in wk_rows:
            for col_name in ("Open_Price", "Close_Price", "Price_Change"):
                val_str = wk_r["cells"][col_name]
                assert "." in val_str and len(val_str.split(".")[1]) == 2
                if col_name in ("Open_Price", "Close_Price"):
                    assert float(val_str) >= 60.0

        # 2. Test /api/auto/run at P0 = 252.25, P0 = 275.75, and P0 = 485.75 with $0.25 strike step
        for test_p0 in (252.25, 275.75, 485.75):
            r_auto = client.post(
                "/api/auto/run",
                json={
                    "profile_id": "amzn",
                    "timeframe": "daily",
                    "target_date": first_pending,
                    "chain_id": "ens_ref3_aligned",
                    "strike_step": 0.25,
                    "custom_base_price": test_p0,
                },
            )
            assert r_auto.status_code == 200
            kt = r_auto.json()["kalshi_targets"]
            assert kt["base_price"] == test_p0
            assert kt["strike_step"] == 0.25
            assert kt["k_center"] == test_p0  # Exact .25 / .75 center, NEVER rounded to integer!

            ladder_strikes = [row["strike"] for row in kt["strike_ladder"]]
            assert test_p0 in ladder_strikes
            assert round(test_p0 - 0.25, 2) in ladder_strikes
            assert round(test_p0 + 0.25, 2) in ladder_strikes
            assert any(abs((s * 100) % 100 - 25) < 1e-6 for s in ladder_strikes)
            assert any(abs((s * 100) % 100 - 75) < 1e-6 for s in ladder_strikes)

            for row in kt["strike_ladder"]:
                assert round(row["strike"], PRICE_DECIMALS) == row["strike"]
                assert round(row["bracket_upper"] - row["strike"], PRICE_DECIMALS) == 0.25

            for lvl_key in ("tp1", "tp2", "tp3"):
                lvl = kt.get(lvl_key)
                assert lvl is not None and lvl["price"] is not None
                assert lvl["price"] > 60.0
                assert round(lvl["price"], PRICE_DECIMALS) == lvl["price"]

        # 3. Verify XLSX Export Sheet 4 preserves [275.75, 276.00) fractional strikes at AMZN scale
        r_exp = client.post(
            "/api/export/xlsx",
            json={
                "profile_id": "amzn",
                "target_date": first_pending,
                "custom_base_price": 275.75,
                "strike_step": 0.25,
            },
        )
        assert r_exp.status_code == 200
        wb_exp = openpyxl.load_workbook(io.BytesIO(r_exp.content), data_only=True)
        ws4 = wb_exp["Kalshi_Targets_Strikes"]
        ws4_values = [cell for row in ws4.iter_rows(values_only=True) for cell in row if cell is not None]
        assert 275.75 in ws4_values
        assert "[275.75, 276.00)" in ws4_values
        assert "[275.50, 275.75)" in ws4_values

    # 4. Kalshi Market Normalization, Live P0 Implied Move & DUAL_ATM_PULLBACK_V1 at $275.75
    def _mk_amzn(strike: float, yes_bid: int, yes_ask: int) -> Dict[str, Any]:
        tkr_suffix = f"T{strike:.2f}".rstrip("0").rstrip(".")
        m = KalshiTradingManager._normalize_market_dict(
            {
                "ticker": f"KXAMZND-26DEC2416-{tkr_suffix}",
                "event_ticker": "KXAMZND-26DEC2416",
                "strike_type": "greater",
                "floor_strike": strike,
                "yes_bid": yes_bid,
                "yes_ask": yes_ask,
                "no_bid": 100 - yes_ask,
                "no_ask": 100 - yes_bid,
                "status": "active",
            },
            series_ticker="KXAMZND",
        )
        m["is_tradable"] = True
        return m

    m_27575 = _mk_amzn(275.75, 49, 53)
    assert m_27575["floor_strike"] == 275.75
    assert m_27575["strike_display"] == "> $275.75"

    ladder_275 = [
        _mk_amzn(273.25, 76, 80),
        _mk_amzn(274.50, 62, 66),
        m_27575,  # 275.75 -> mid 51c
        _mk_amzn(277.00, 36, 40),
        _mk_amzn(278.25, 18, 22),
    ]
    p0_metrics_275 = compute_live_p0_board_metrics(
        markets=ladder_275,
        anchor_price_p0=275.75,
        predicted_dir="UP",
        fallback_atr_14d=DEFAULT_ATR_14D_USD,
    )
    assert p0_metrics_275["volatility_source"] == "KALSHI_LIVE_LADDER"
    assert p0_metrics_275["anchor_price_p0"] == 275.75
    assert p0_metrics_275["anchor_strike_val"] == 275.75
    assert p0_metrics_275["p0_implied_cents"] == 51.0
    assert MIN_LIVE_IMPLIED_MOVE_USD <= p0_metrics_275["live_implied_move_usd"] <= MAX_LIVE_IMPLIED_MOVE_USD
    assert round(p0_metrics_275["live_implied_move_usd"], PRICE_DECIMALS) == p0_metrics_275["live_implied_move_usd"]

    plan_275 = KalshiTradingManager._select_dual_atm_pullback_pair(
        markets=ladder_275,
        predicted_dir="UP",
        bankroll_usd=1000.0,
        max_order_usd=50.0,
        remaining_daily_exposure_usd=200.0,
        consensus_sizing={"tier": "FULL", "vote_ratio_label": "3/3", "effective_multiplier": 1.0},
        signal_win_prob=0.88,
    )
    assert plan_275["available"] is True
    assert plan_275["legs"][0]["floor_strike"] == 275.75
    assert plan_275["legs"][0]["strike_display"] == "> $275.75"
    assert plan_275["legs"][1]["floor_strike"] == 274.50
    assert plan_275["legs"][1]["strike_display"] == "> $274.50"


def test_locked_amzn_base1_daily_weekly_and_discovery_slot_preservation(tmp_path: Path) -> None:
    """
    Verify locked AMZN Base 1 chains (Daily & Weekly), initial Discovery 1 & 2 defaults,
    permanent lock protection against overwrite/delete, and 100% preservation of existing
    user-saved discovery slots on `/app/data/priority_chains.json`.
    """
    import json
    from backend.storage import StorageManager

    # 1. Fresh DATA_DIR initializes locked AMZN Base 1 + initial Discovery 1 & 2 defaults
    fresh_app = create_app(data_dir=tmp_path / "fresh_amzn_chains")
    with TestClient(fresh_app) as client:
        d_res = client.get("/api/chains?timeframe=daily")
        assert d_res.status_code == 200
        d_json = d_res.json()
        d_chains = {c["id"]: c for c in d_json["chains"]}

        base1_d = d_chains["amzn-weekly-90plus"]
        assert d_json["active_chain_id"] == "amzn-weekly-90plus"
        assert base1_d["locked_builtin"] is True
        assert base1_d["min_samples"] == 5
        assert base1_d["order_mode"] == "priority"
        assert [(s["col_key"], s["mode"], float(s["tolerance"])) for s in base1_d["steps"]] == [
            ("DAY", "exact", 0.0),
            ("Fast5_Yang", "range", 2.8724),
            ("Air_Score", "range", 1.2312),
            ("Opposite_Weight", "range", 5.44),
            ("Opposite_Count", "range", 2.0),
            ("Earth_Count", "range", 1.0),
        ]

        disc1_d = d_chains["daily_discovery_1"]
        assert disc1_d["is_empty"] is False
        assert [(s["col_key"], s["mode"], float(s["tolerance"])) for s in disc1_d["steps"]] == [
            ("DAY", "exact", 0.0),
            ("Fast5_Yang", "range", 2.8724),
            ("Air_Score", "range", 1.2312),
            ("Opposite_Weight", "range", 9.52),
            ("Interaction_Regime", "exact", 0.0),
            ("Retro_Count", "range", 1.0),
        ]

        disc2_d = d_chains["daily_discovery_2"]
        assert disc2_d["is_empty"] is False
        assert [(s["col_key"], s["mode"], float(s["tolerance"])) for s in disc2_d["steps"]] == [
            ("DAY", "exact", 0.0),
            ("Air_Score", "range", 2.4624),
            ("Opposite_Pct", "range", 2.586),
            ("ELE-FINAL-2", "range", 1.0),
            ("ELE-P-4", "range", 1.0),
            ("ELE-FINAL-3", "exact", 0.0),
        ]

        w_res = client.get("/api/chains?timeframe=weekly")
        assert w_res.status_code == 200
        w_json = w_res.json()
        w_chains = {c["id"]: c for c in w_json["chains"]}

        base1_w = w_chains["amzn-weekly-raw-default"]
        assert w_json["active_chain_id"] == "amzn-weekly-raw-default"
        assert base1_w["locked_builtin"] is True
        assert base1_w["min_samples"] == 5
        assert base1_w["order_mode"] == "priority"
        assert [(s["col_key"], s["mode"], float(s["tolerance"])) for s in base1_w["steps"]] == [
            ("Friend_Weight", "range", 9.36),
            ("Channel_C_Score", "range", 11.19),
            ("ELE-PRIM-2", "range", 2.0),
            ("Yin_Score", "range", 10.5332),
            ("Channel_B_Score", "range", 23.98),
        ]

        disc1_w = w_chains["weekly_discovery_1"]
        assert disc1_w["is_empty"] is False
        disc2_w = w_chains["weekly_discovery_2"]
        assert disc2_w["is_empty"] is False

        # Locked Base 1 cannot be overwritten or deleted
        r_ow = client.post(
            "/api/chains",
            json={
                "timeframe": "daily",
                "chain_id": "amzn-weekly-90plus",
                "steps": [{"col_key": "DAY", "mode": "exact", "tolerance": 0.0, "enabled": True}],
            },
        )
        assert r_ow.status_code == 400
        r_del = client.post(
            "/api/chains",
            json={"timeframe": "daily", "delete_chain_id": "amzn-weekly-90plus"},
        )
        assert r_del.status_code == 400

        # Explicit user clear on discovery slot keeps it empty until reset_defaults
        r_clr = client.post(
            "/api/chains",
            json={"timeframe": "daily", "delete_chain_id": "daily_discovery_1"},
        )
        assert r_clr.status_code == 200
        cleared_d1 = next(c for c in r_clr.json()["chains"] if c["id"] == "daily_discovery_1")
        assert cleared_d1["is_empty"] is True

    # 2. Existing /app/data volume migration preserves user-saved discovery slots 100%
    existing_dir = tmp_path / "existing_app_data"
    (existing_dir / "datasets").mkdir(parents=True, exist_ok=True)
    custom_disc_steps = [{"col_key": "GEO-FIG", "mode": "exact", "tolerance": 0.0, "enabled": True}]
    with open(existing_dir / "priority_chains.json", "w", encoding="utf-8") as f:
        json.dump(
            {
                "schema_version": 4,
                "active_chain_id": "amzn-weekly-90plus",
                "active_weekly_chain_id": "amzn-weekly-raw-default",
                "chains": [
                    {
                        "id": "daily_discovery_1",
                        "timeframe": "daily",
                        "is_discovery_slot": True,
                        "is_empty": False,
                        "min_samples": 7,
                        "steps": custom_disc_steps,
                    },
                    {
                        "id": "weekly_discovery_2",
                        "timeframe": "weekly",
                        "is_discovery_slot": True,
                        "is_empty": False,
                        "min_samples": 6,
                        "steps": custom_disc_steps,
                    },
                ],
            },
            f,
        )

    st_mig = StorageManager(data_dir=existing_dir)
    d_mig = {c["id"]: c for c in st_mig.load_chains_state("daily")["chains"]}
    w_mig = {c["id"]: c for c in st_mig.load_chains_state("weekly")["chains"]}

    assert d_mig["amzn-weekly-90plus"]["steps"][1]["col_key"] == "Fast5_Yang"
    assert w_mig["amzn-weekly-raw-default"]["steps"][0]["col_key"] == "Friend_Weight"
    assert w_mig["amzn-weekly-raw-default"]["min_samples"] == 5

    # User's saved discovery slots in /app/data were NOT wiped
    assert d_mig["daily_discovery_1"]["steps"] == custom_disc_steps
    assert d_mig["daily_discovery_1"]["min_samples"] == 7
    assert w_mig["weekly_discovery_2"]["steps"] == custom_disc_steps
    assert w_mig["weekly_discovery_2"]["min_samples"] == 6


def test_series_ticker_discovery_early_holiday_1300_nasdaq_and_consensus_multipliers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify open event discovery for KXAMZND / KXAMZNW runs strictly via `series_ticker`
    without assuming a fixed `-16`/`-17` suffix, accurately parsing early Nasdaq holiday closes (`13:00 EST`
    on `KXAMZND-26DEC2413`), 2-decimal strikes (`272.50`, `273.50`, `274.50`, `275.50`),
    and consensus budget multipliers (`3/3 -> 1.0x`, `2/3 -> 0.50x`).
    """
    from backend.smart_narrowing import SmartNarrowingEngine

    c3 = SmartNarrowingEngine.build_consensus_sizing_meta(
        predicted_dir="UP",
        is_ensemble=True,
        ensemble_meta={"agree_count": 3, "total_members": 3},
        consensus_sizing_enabled=True,
    )
    assert c3["multiplier"] == 1.0
    assert c3["effective_multiplier"] == 1.0

    c2 = SmartNarrowingEngine.build_consensus_sizing_meta(
        predicted_dir="UP",
        is_ensemble=True,
        ensemble_meta={"agree_count": 2, "total_members": 3},
        consensus_sizing_enabled=True,
    )
    assert c2["multiplier"] == 0.5
    assert c2["effective_multiplier"] == 0.5

    app = create_app(data_dir=tmp_path / "holiday_series_discovery")
    with TestClient(app) as client:
        amzn_bytes = _build_94col_xlsx_bytes(start_price=245.50, settled_days=30, pending_days=3)
        r_up = client.post(
            "/api/datasets/amzn/upload",
            files={
                "file": (
                    "amzn_holiday.xlsx",
                    amzn_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_up.status_code == 200
        pending_date = r_up.json()["audit"]["first_pending_date"]
        dt_obj = datetime.date.fromisoformat(pending_date)
        mon_abbr = dt_obj.strftime("%b").upper()
        # Early Nasdaq holiday event ticker suffix `13` settling at 13:00 ET!
        early_ev_ticker = f"KXAMZND-{str(dt_obj.year)[2:]}{mon_abbr}{dt_obj.day:02d}13"
        close_iso_utc = (
            datetime.datetime(dt_obj.year, dt_obj.month, dt_obj.day, 13, 0, 0, tzinfo=ZoneInfo("America/New_York"))
            .astimezone(datetime.timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%SZ")
        )

        raw_holiday_markets = [
            {
                "ticker": f"{early_ev_ticker}-T272.50",
                "event_ticker": early_ev_ticker,
                "series_ticker": "KXAMZND",
                "strike_type": "greater",
                "floor_strike": 272.50,
                "yes_bid": 61,
                "yes_ask": 65,
                "no_bid": 35,
                "no_ask": 39,
                "status": "active",
                "close_time": close_iso_utc,
            },
            {
                "ticker": f"{early_ev_ticker}-T273.50",
                "event_ticker": early_ev_ticker,
                "series_ticker": "KXAMZND",
                "strike_type": "greater",
                "floor_strike": 273.50,
                "yes_bid": 48,
                "yes_ask": 52,
                "no_bid": 48,
                "no_ask": 52,
                "status": "active",
                "close_time": close_iso_utc,
            },
            {
                "ticker": f"{early_ev_ticker}-T274.50",
                "event_ticker": early_ev_ticker,
                "series_ticker": "KXAMZND",
                "strike_type": "greater",
                "floor_strike": 274.50,
                "yes_bid": 34,
                "yes_ask": 38,
                "no_bid": 62,
                "no_ask": 66,
                "status": "active",
                "close_time": close_iso_utc,
            },
            {
                "ticker": f"{early_ev_ticker}-T275.50",
                "event_ticker": early_ev_ticker,
                "series_ticker": "KXAMZND",
                "strike_type": "greater",
                "floor_strike": 275.50,
                "yes_bid": 20,
                "yes_ask": 24,
                "no_bid": 76,
                "no_ask": 80,
                "status": "active",
                "close_time": close_iso_utc,
            },
        ]

        queried_endpoints: List[tuple[str, Dict[str, Any]]] = []

        def _mock_cached_public_get(
            cache_key: str,
            endpoint_path: str,
            params: Dict[str, Any] | None = None,
            force_refresh: bool = False,
        ) -> Dict[str, Any]:
            p = dict(params or {})
            queried_endpoints.append((endpoint_path, p))
            if endpoint_path == "/markets" and p.get("series_ticker") == "KXAMZND":
                return {"markets": raw_holiday_markets}
            if endpoint_path == "/markets" and p.get("series_ticker") == "KXAMZNW":
                return {"markets": []}
            if endpoint_path == "/events" and p.get("series_ticker") == "KXAMZND":
                return {
                    "events": [
                        {
                            "event_ticker": early_ev_ticker,
                            "series_ticker": "KXAMZND",
                            "title": f"Amazon stock price on {pending_date} at 1:00 PM ET?",
                            "sub_title": f"{pending_date} at 1:00 PM ET",
                            "strike_date": close_iso_utc,
                        }
                    ]
                }
            if endpoint_path == "/events" and p.get("series_ticker") == "KXAMZNW":
                return {"events": []}
            if endpoint_path == f"/events/{early_ev_ticker}":
                return {
                    "event": {
                        "event_ticker": early_ev_ticker,
                        "series_ticker": "KXAMZND",
                        "title": f"Amazon stock price on {pending_date} at 1:00 PM ET?",
                        "sub_title": f"{pending_date} at 1:00 PM ET",
                        "strike_date": close_iso_utc,
                    },
                    "markets": raw_holiday_markets,
                }
            raise AssertionError(f"Unexpected public endpoint: {endpoint_path} {p}")

        mgr: KalshiTradingManager = app.state.kalshi_manager
        monkeypatch.setattr(mgr, "_cached_public_get", _mock_cached_public_get)

        prof, pq_path = app.state.autopilot._resolve_active_profile_and_parquet()
        open_ev, matched_date, skip_note = app.state.autopilot._discover_open_event_and_pending_target(
            prof=prof,
            pq_path=pq_path,
            timeframe="daily",
            now_utc=datetime.datetime.now(datetime.timezone.utc),
        )
        assert skip_note is None
        assert matched_date == pending_date
        assert open_ev is not None
        assert open_ev["event_ticker"] == early_ev_ticker
        assert "13:00" in str(open_ev["settlement_time_et"])
        assert [m["floor_strike"] for m in open_ev["markets"]] == [272.50, 273.50, 274.50, 275.50]
        assert any(ep == "/markets" and prm.get("series_ticker") == "KXAMZND" for ep, prm in queried_endpoints)

        # Verify 3/3 (1.0x -> $50.00) vs 2/3 (0.50x -> $25.00) budget sizing
        plan_3of3 = mgr._select_dual_atm_pullback_pair(
            markets=open_ev["markets"],
            predicted_dir="UP",
            bankroll_usd=1010.0,
            max_order_usd=50.0,
            remaining_daily_exposure_usd=201.0,
            consensus_sizing=c3,
            signal_win_prob=0.90,
        )
        plan_2of3 = mgr._select_dual_atm_pullback_pair(
            markets=open_ev["markets"],
            predicted_dir="UP",
            bankroll_usd=1010.0,
            max_order_usd=50.0,
            remaining_daily_exposure_usd=201.0,
            consensus_sizing=c2,
            signal_win_prob=0.90,
        )
        assert plan_3of3["available"] is True and plan_2of3["available"] is True
        assert plan_3of3["recommended_budget_usd"] == 50.0
        assert plan_2of3["recommended_budget_usd"] == 25.0
        assert plan_3of3["legs"][0]["floor_strike"] == 273.50
        assert plan_3of3["legs"][1]["floor_strike"] == 272.50
        assert plan_3of3["legs"][1]["cancel_after_et"] == "11:30"


def test_autopilot_1130_cancel_and_client_order_id_strictly_isolated_from_gold_and_silver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Guarantee 100% shared-account isolation between AMZN (`afp-*`) and Gold (`gfp-*`) / Silver (`sfp-*`):
    1. AMZN `client_order_id` always starts with `afp-` and rejects any `gfp-*`, `sfp-*`, or `bfp-*` ID.
    2. `cancel_order` blocks DELETE even if an AMZN `market_ticker` was passed when the live
       order on Kalshi belongs to `KXGOLDD`/`KXSILVERD` or carries `client_order_id="gfp-*"` / `"sfp-*"`.
    3. Autopilot `11:30 ET` Leg 2 auto-expiration cancels ONLY `KXAMZND`/`KXAMZNW` (`afp-*`)
       resting orders and NEVER cancels or touches Gold or Silver resting orders.
    """
    # 1. client_order_id prefix enforcement
    for bad_prefix_cid in ("gfp-p1-foreign-gold", "sfp-p1-foreign-silver", "bfp-p1-foreign-btc"):
        with pytest.raises(ValueError):
            build_v2_event_order_payload(
                ticker="KXAMZND-26DEC2416-T273.50",
                action="buy",
                outcome="YES",
                count=5,
                price_cents=50,
                client_order_id=bad_prefix_cid,
            )

    auto_prefixed = build_v2_event_order_payload(
        ticker="KXAMZND-26DEC2416-T273.50",
        action="buy",
        outcome="YES",
        count=5,
        price_cents=50,
        client_order_id="custom123",
    )
    assert auto_prefixed["client_order_id"] == "afp-custom123"

    app = create_app(data_dir=tmp_path / "iso_1130_cancel")
    mgr: KalshiTradingManager = app.state.kalshi_manager
    ap = app.state.autopilot

    monkeypatch.setattr(
        mgr,
        "_resolve_credentials_and_settings",
        lambda: {
            "has_credentials": True,
            "api_key_id": "shared-acct-key",
            "private_key_pem": "MOCK",
            "env": "prod",
            "paper_bankroll_usd": 1010.0,
            "max_order_usd": 50.0,
            "max_daily_exposure_usd": 201.0,
        },
    )

    deleted_order_ids: List[str] = []

    def _mock_kalshi_req(method: str, path: str = "", endpoint_path: str = "", **kwargs: Any) -> Dict[str, Any]:
        ep = path or endpoint_path
        if method == "DELETE":
            oid_del = ep.rsplit("/", 1)[-1]
            if "gold" in oid_del or "silver" in oid_del:
                raise AssertionError(f"CRITICAL ISOLATION BREACH: attempted DELETE on foreign order {oid_del}!")
            deleted_order_ids.append(oid_del)
            return {
                "order": {
                    "order_id": oid_del,
                    "ticker": "KXAMZND-26DEC2416-T272.50",
                    "client_order_id": "afp-pbk-amzn2",
                    "status": "canceled",
                    "fill_count": 0,
                    "remaining_count": 0,
                }
            }
        if "/portfolio/balance" in ep:
            return {"balance": 125000, "portfolio_value": 45000}
        if "/portfolio/positions" in ep:
            return {
                "market_positions": [
                    {"ticker": "KXGOLDD-26DEC2417-T2650", "position": 30, "market_exposure_dollars": "15.00"},
                    {"ticker": "KXSILVERD-26DEC2413-T42.25", "position": 20, "market_exposure_dollars": "10.00"},
                    {"ticker": "KXAMZND-26DEC2416-T273.50", "position": 40, "market_exposure_dollars": "20.80"},
                ]
            }
        if ep.endswith("/orders/ord-gold-sneaky"):
            return {
                "order": {
                    "order_id": "ord-gold-sneaky",
                    "ticker": "KXGOLDD-26DEC2417-T2640",
                    "client_order_id": "gfp-pbk-gold2",
                    "status": "resting",
                    "fill_count": 0,
                    "remaining_count": 20,
                }
            }
        if ep.endswith("/orders/ord-silver-sneaky"):
            return {
                "order": {
                    "order_id": "ord-silver-sneaky",
                    "ticker": "KXSILVERD-26DEC2413-T42.00",
                    "client_order_id": "sfp-pbk-silver2",
                    "status": "resting",
                    "fill_count": 0,
                    "remaining_count": 20,
                }
            }
        if ep.endswith("/orders/ord-sfp-cid"):
            return {
                "order": {
                    "order_id": "ord-sfp-cid",
                    "ticker": "KXAMZND-26DEC2416-T272.50",
                    "client_order_id": "sfp-foreign-id",
                    "status": "resting",
                    "fill_count": 0,
                    "remaining_count": 10,
                }
            }
        if ep.endswith("/orders/ord-amzn-pbk-2"):
            st_now = "canceled" if "ord-amzn-pbk-2" in deleted_order_ids else "resting"
            rem_now = 0 if "ord-amzn-pbk-2" in deleted_order_ids else 24
            return {
                "order": {
                    "order_id": "ord-amzn-pbk-2",
                    "ticker": "KXAMZND-26DEC2416-T272.50",
                    "client_order_id": "afp-pbk-amzn2",
                    "status": st_now,
                    "fill_count": 0,
                    "remaining_count": rem_now,
                }
            }
        if "/portfolio/orders" in ep:
            return {
                "orders": [
                    {
                        "order_id": "ord-gold-sneaky",
                        "client_order_id": "gfp-pbk-gold2",
                        "ticker": "KXGOLDD-26DEC2417-T2640",
                        "side": "yes",
                        "action": "buy",
                        "status": "resting",
                        "yes_price": 45,
                        "remaining_count": 20,
                    },
                    {
                        "order_id": "ord-silver-sneaky",
                        "client_order_id": "sfp-pbk-silver2",
                        "ticker": "KXSILVERD-26DEC2413-T42.00",
                        "side": "yes",
                        "action": "buy",
                        "status": "resting",
                        "yes_price": 45,
                        "remaining_count": 20,
                    },
                    {
                        "order_id": "ord-amzn-pbk-2",
                        "client_order_id": "afp-pbk-amzn2",
                        "ticker": "KXAMZND-26DEC2416-T272.50",
                        "side": "yes",
                        "action": "buy",
                        "status": "resting",
                        "yes_price": 45,
                        "remaining_count": 24,
                    },
                ]
            }
        return {}

    monkeypatch.setattr(mgr, "_request_kalshi", _mock_kalshi_req)
    monkeypatch.setattr(
        mgr,
        "_cached_public_get",
        lambda cache_key, endpoint_path, params=None, force_refresh=False: {
            "market": {
                "ticker": "KXAMZND-26DEC2416-T272.50",
                "event_ticker": "KXAMZND-26DEC2416",
                "strike_type": "greater",
                "floor_strike": 272.50,
                "yes_bid": 58,
                "yes_ask": 62,
                "no_bid": 38,
                "no_ask": 42,
                "status": "active",
            }
        },
    )

    # 2. Even if caller passes an AMZN market_ticker, cancel_order verifies live order status & blocks Gold/Silver/gfp/sfp!
    with pytest.raises(ValueError):
        mgr.cancel_order("ord-gold-sneaky", market_ticker="KXAMZND-26DEC2416-T272.50")
    with pytest.raises(ValueError):
        mgr.cancel_order("ord-silver-sneaky", market_ticker="KXAMZND-26DEC2416-T272.50")
    with pytest.raises(ValueError):
        mgr.cancel_order("ord-sfp-cid", market_ticker="KXAMZND-26DEC2416-T272.50")
    assert deleted_order_ids == []

    # 3. Seed an OPEN LIVE AMZN report PLUS foreign Gold & Silver reports, then run 11:30 ET sweep at 11:31 ET
    ap._save_reports(
        [
            {
                "report_id": "rep-foreign-gold-must-ignore",
                "target_date": "2026-12-24",
                "timeframe": "daily",
                "event_ticker": "KXGOLDD-26DEC2417",
                "execution_mode": "LIVE",
                "status": "OPEN",
                "legs": [
                    {
                        "role": "pullback_limit",
                        "ticker": "KXGOLDD-26DEC2417-T2640",
                        "side": "YES",
                        "order_id": "ord-gold-sneaky",
                        "client_order_id": "gfp-pbk-gold2",
                        "requested_contracts": 20,
                        "contracts": 20,
                        "filled_contracts": 0,
                        "remaining_contracts": 20,
                        "entry_price_cents": 45,
                        "cancel_after_et": "11:30",
                        "order_status": "RESTING",
                        "leg_status": "RESTING",
                    }
                ],
            },
            {
                "report_id": "rep-foreign-silver-must-ignore",
                "target_date": "2026-12-24",
                "timeframe": "daily",
                "event_ticker": "KXSILVERD-26DEC2413",
                "execution_mode": "LIVE",
                "status": "OPEN",
                "legs": [
                    {
                        "role": "pullback_limit",
                        "ticker": "KXSILVERD-26DEC2413-T42.00",
                        "side": "YES",
                        "order_id": "ord-silver-sneaky",
                        "client_order_id": "sfp-pbk-silver2",
                        "requested_contracts": 20,
                        "contracts": 20,
                        "filled_contracts": 0,
                        "remaining_contracts": 20,
                        "entry_price_cents": 45,
                        "cancel_after_et": "11:30",
                        "order_status": "RESTING",
                        "leg_status": "RESTING",
                    }
                ],
            },
            {
                "report_id": "rep-amzn-live-20261224",
                "target_date": "2026-12-24",
                "timeframe": "daily",
                "event_ticker": "KXAMZND-26DEC2416",
                "execution_mode": "LIVE",
                "status": "OPEN",
                "legs": [
                    {
                        "role": "atm_50",
                        "ticker": "KXAMZND-26DEC2416-T273.50",
                        "side": "YES",
                        "order_id": "ord-amzn-p1",
                        "client_order_id": "afp-p1-amzn1",
                        "requested_contracts": 40,
                        "contracts": 40,
                        "filled_contracts": 40,
                        "remaining_contracts": 0,
                        "entry_price_cents": 52,
                        "total_cost_usd": 21.50,
                        "fee_dollars": 0.70,
                        "order_status": "FILLED",
                        "leg_status": "OPEN",
                    },
                    {
                        "role": "pullback_limit",
                        "ticker": "KXAMZND-26DEC2416-T272.50",
                        "side": "YES",
                        "order_id": "ord-amzn-pbk-2",
                        "client_order_id": "afp-pbk-amzn2",
                        "requested_contracts": 24,
                        "contracts": 24,
                        "filled_contracts": 0,
                        "remaining_contracts": 24,
                        "entry_price_cents": 45,
                        "committed_cost_usd": 11.01,
                        "total_cost_usd": 0.0,
                        "cancel_after_et": "11:30",
                        "order_status": "RESTING",
                        "leg_status": "RESTING",
                    },
                ],
            },
        ]
    )

    dt_1131_et = datetime.datetime(2026, 12, 24, 11, 31, 0, tzinfo=ZoneInfo("America/New_York")).astimezone(
        datetime.timezone.utc
    )
    rec_sum = ap.reconcile_open_positions(now_utc=dt_1131_et)
    assert rec_sum["checked_open_reports"] == 1
    assert deleted_order_ids == ["ord-amzn-pbk-2"]

    saved_reps = {r["report_id"]: r for r in ap._load_reports()}
    assert saved_reps["rep-foreign-gold-must-ignore"]["legs"][0]["leg_status"] == "RESTING"
    assert saved_reps["rep-foreign-silver-must-ignore"]["legs"][0]["leg_status"] == "RESTING"
    amzn_leg2 = saved_reps["rep-amzn-live-20261224"]["legs"][1]
    assert amzn_leg2["leg_status"] == "CANCELED"
    assert amzn_leg2["order_status"] == "CANCELED"
    assert amzn_leg2["total_cost_usd"] == 0.0
    assert amzn_leg2["committed_cost_usd"] == 0.0


def test_amzn_daily_yahoo_price_sync_nasdaq_1600_and_1300_early_close_dec25_holiday_and_astro_preservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify:
      1) `fetch_yahoo_amzn_1700_ny_candles` properly aligns Nasdaq `16:00 ET` regular closes AND
         `13:00 EST` early-close half-holiday equity sessions (Dec 24 Christmas Eve) in `America/New_York`
         up to `17:00 America/New_York`, plus `1h` fallback when `1d` has not indexed yet.
      2) Surgical 7-cell mutation on `/app/data/datasets/amzn.parquet` (`PRICE_DECIMALS = 2`) with
         100% bit-for-bit preservation of all 87 non-price columns (astro, decans, 4-digit leading-zero
         `GEO-FIG` `'0100'`, and `74/70/144` `Channel_B/C/D_Score`) and `auto_sync_sheets == False`.
      3) Full no-candle market holiday pruning after `17:05 ET` (`2026-12-25` Christmas Day) updating
         the week into a settled `4D` `WEEKLY` row with exact `DAILY PRIC` sum.
    """
    import pyarrow.parquet as pq
    import backend.price_updater as pu_mod

    ny_tz = ZoneInfo("America/New_York")

    # Part 1: Direct unit test of fetch_yahoo_amzn_1700_ny_candles (16:00 ET regular + 13:00 EST early close + 1h fallback)
    ts_dec22_0930 = int(datetime.datetime(2026, 12, 22, 9, 30, tzinfo=ny_tz).timestamp())
    ts_dec23_0930 = int(datetime.datetime(2026, 12, 23, 9, 30, tzinfo=ny_tz).timestamp())
    ts_dec24_0930 = int(datetime.datetime(2026, 12, 24, 9, 30, tzinfo=ny_tz).timestamp())
    ts_dec24_1230 = int(datetime.datetime(2026, 12, 24, 12, 30, tzinfo=ny_tz).timestamp())
    ts_dec24_1300 = int(datetime.datetime(2026, 12, 24, 13, 0, tzinfo=ny_tz).timestamp())

    def _fake_yahoo_http(path_and_query: str, timeout: int = 20) -> Dict[str, Any]:
        assert "/v8/finance/chart/AMZN?" in path_and_query
        if "interval=1d" in path_and_query:
            # Simulate 1d having Dec 22 & Dec 23 official 16:00 ET Nasdaq closes, while Dec 24 13:00 EST early close
            # is only in 1h so far (verifying both 1d official close AND <17:00 NY 1h early-close fallback!)
            return {
                "chart": {
                    "result": [
                        {
                            "timestamp": [ts_dec22_0930, ts_dec23_0930],
                            "indicators": {
                                "quote": [
                                    {
                                        "open": [269.10, 271.15],
                                        "high": [272.00, 274.00],
                                        "low": [268.50, 270.80],
                                        "close": [271.00, 273.24],
                                    }
                                ]
                            },
                        }
                    ]
                }
            }
        # 1h bars: Dec 23 regular + Dec 24 early-close 13:00 EST (with null 12:30 slot just like live Yahoo!)
        return {
            "chart": {
                "result": [
                    {
                        "timestamp": [ts_dec23_0930, ts_dec24_0930, ts_dec24_1230, ts_dec24_1300],
                        "indicators": {
                            "quote": [
                                {
                                    "open": [271.15, 273.40, None, 274.05],
                                    "high": [273.90, 274.30, None, 274.50],
                                    "low": [270.90, 273.10, None, 273.95],
                                    "close": [273.20, 273.90, None, 274.21],
                                }
                            ]
                        },
                    }
                ]
            }
        }

    monkeypatch.setattr(pu_mod, "_http_get_yahoo_json", _fake_yahoo_http)
    feed_label, parsed_candles = fetch_yahoo_amzn_1700_ny_candles(
        datetime.date(2026, 12, 22),
        datetime.date(2026, 12, 25),
        datetime.datetime(2026, 12, 25, 18, 0, tzinfo=ny_tz).astimezone(datetime.timezone.utc),
    )
    assert "AMZN" in feed_label
    # Dec 23 preserves official 1d Nasdaq 16:00 ET auction close (273.24, not 1h 273.20)
    assert parsed_candles[datetime.date(2026, 12, 23)]["close"] == 273.24
    assert parsed_candles[datetime.date(2026, 12, 23)]["open"] == 271.00
    assert parsed_candles[datetime.date(2026, 12, 23)]["change"] == 2.24
    # Dec 24 early-close 13:00 EST half-holiday captured cleanly with close=274.21, open=273.24, change=+0.97
    assert parsed_candles[datetime.date(2026, 12, 24)]["close"] == 274.21
    assert parsed_candles[datetime.date(2026, 12, 24)]["open"] == 273.24
    assert parsed_candles[datetime.date(2026, 12, 24)]["change"] == 0.97
    # Dec 25 full market holiday has zero bars
    assert datetime.date(2026, 12, 25) not in parsed_candles

    # Part 2: End-to-end AmznPriceUpdater Parquet surgical settlement & Dec 25 holiday pruning
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "AMZN_TAB3_MERGED"
    ws.append([c.name for c in COLUMNS_94])

    def _make_astro_row(
        day_name: str,
        iso_date: str,
        day_short: str,
        geo_fig: str,
        ch_b: str,
        ch_c: str,
        ch_d: str,
        *,
        open_p: str = "",
        close_p: str = "",
        chg_p: str = "",
        ret_pct: str = "",
        act_dir: str = "PENDING",
    ) -> List[str]:
        r = [""] * 94
        r[0] = day_name
        r[1] = iso_date
        r[2] = chg_p if act_dir in ("UP", "DOWN") else ""
        r[4], r[5], r[6], r[7] = "3", "1", "2", "1"
        r[9], r[10], r[11], r[12] = "3 FIRE", "4 AIR", "2 WATER", "3 EARTH"
        r[14], r[15], r[16], r[17] = "4 FIRE", "3 AIR", "2 WATER", "5 EARTH"
        r[18] = geo_fig  # Must preserve leading zero '0100'!
        r[19] = "101"
        r[20] = iso_date
        r[21] = day_short
        r[22] = "YES"
        r[23] = "Jupiter"
        r[24] = "Venus"
        r[25] = "AIR"
        r[26] = "POS"
        r[27] = "1"
        for idx in range(28, 87):
            spec = COLUMNS_94[idx]
            r[idx] = "14.25" if spec.has_numeric else "HARMONIC_74_70_144"
        col_idx_by_name = {c.name: i for i, c in enumerate(COLUMNS_94)}
        r[col_idx_by_name["Channel_B_Score"]] = ch_b
        r[col_idx_by_name["Channel_C_Score"]] = ch_c
        if "Channel_D_Score" in col_idx_by_name:
            r[col_idx_by_name["Channel_D_Score"]] = ch_d
        r[87] = "94.125"
        r[88] = open_p
        r[89] = close_p
        r[90] = chg_p
        r[91] = ret_pct
        r[92] = act_dir
        r[93] = act_dir if act_dir in ("UP", "DOWN") else "N/A"
        return r

    # Settled Mon..Wed (2026-12-21..2026-12-23) matching live AMZN prices
    ws.append(
        _make_astro_row(
            "MONDAY", "2026-12-21", "Mon", "0101", "74.12", "70.34", "144.46",
            open_p="268.50", close_p="269.80", chg_p="1.3", ret_pct="0.484", act_dir="UP",
        )
    )
    ws.append(
        _make_astro_row(
            "TUESDAY", "2026-12-22", "Tue", "0011", "74.55", "70.11", "144.66",
            open_p="269.80", close_p="271", chg_p="1.2", ret_pct="0.445", act_dir="UP",
        )
    )
    ws.append(
        _make_astro_row(
            "WEDNESDAY", "2026-12-23", "Wed", "0110", "74.88", "70.22", "145.10",
            open_p="271", close_p="273.24", chg_p="2.24", ret_pct="0.827", act_dir="UP",
        )
    )
    # PENDING Thu 2026-12-24 (Christmas Eve 13:00 EST early close) & Fri 2026-12-25 (Christmas full holiday)
    ws.append(
        _make_astro_row(
            "THURSDAY", "2026-12-24", "Thu", "0100", "74.74", "70.70", "144.144",
            act_dir="PENDING",
        )
    )
    ws.append(
        _make_astro_row(
            "FRIDAY", "2026-12-25", "Fri", "0001", "74.01", "70.02", "144.03",
            act_dir="PENDING",
        )
    )
    wk_row = [""] * 94
    wk_row[0] = "WEEKLY"
    wk_row[1] = "2026-12-25"
    wk_row[2] = ""
    wk_row[18] = "0111"
    ws.append(wk_row)
    # Future Monday 2026-12-28 PENDING
    ws.append(
        _make_astro_row(
            "MONDAY", "2026-12-28", "Mon", "0100", "74.99", "70.99", "144.99",
            act_dir="PENDING",
        )
    )

    buf = io.BytesIO()
    wb.save(buf)
    xlsx_bytes = buf.getvalue()

    app = create_app(data_dir=tmp_path / "amzn_price_sync_test")
    mock_candles = {
        datetime.date(2026, 12, 21): {"isoDate": "2026-12-21", "open": 268.50, "close": 269.80, "high": 270.20, "low": 268.10, "change": 1.30, "source": "yahoo_1d"},
        datetime.date(2026, 12, 22): {"isoDate": "2026-12-22", "open": 269.80, "close": 271.00, "high": 272.00, "low": 269.50, "change": 1.20, "source": "yahoo_1d"},
        datetime.date(2026, 12, 23): {"isoDate": "2026-12-23", "open": 271.00, "close": 273.24, "high": 274.00, "low": 270.80, "change": 2.24, "source": "yahoo_1d"},
        datetime.date(2026, 12, 24): {"isoDate": "2026-12-24", "open": 273.24, "close": 274.21, "high": 274.50, "low": 273.10, "change": 0.97, "source": "yahoo_1h_1700_ny"},
    }
    current_clock = {"dt": datetime.datetime(2026, 12, 25, 14, 30, 0, tzinfo=ny_tz).astimezone(datetime.timezone.utc)}
    app.state.price_updater._candle_fetcher = lambda s_d, e_d, n_u: ("mock_yahoo_amzn_1700_ny", mock_candles)
    orig_sync_prices = app.state.price_updater.sync_prices

    def _clocked_sync(*, profile_id=None, now_utc=None, trigger="MANUAL_API"):
        return orig_sync_prices(
            profile_id=profile_id,
            now_utc=now_utc or current_clock["dt"],
            trigger=trigger,
        )

    app.state.price_updater.sync_prices = _clocked_sync

    with TestClient(app) as client:
        r_up = client.post(
            "/api/datasets/amzn/upload",
            files={
                "file": (
                    "amzn_xmas_2026.xlsx",
                    xlsx_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_up.status_code == 200
        assert app.state.autopilot.get_config()["auto_sync_sheets"] is False

        pq_path = app.state.storage.parquet_path("amzn")
        before_tbl = pq.read_table(pq_path).to_pydict()
        dec24_idx_before = before_tbl["norm_date"].index("2026-12-24")
        non_price_indices = [i for i in range(94) if i not in {2, 88, 89, 90, 91, 92, 93}]
        before_non_price_dec24 = {
            COLUMNS_94[i].name: before_tbl[COLUMNS_94[i].str_col][dec24_idx_before]
            for i in non_price_indices
        }
        assert before_non_price_dec24["GEO-FIG"] == "0100"
        assert before_non_price_dec24["Channel_B_Score"] == "74.74"
        assert before_non_price_dec24["Channel_C_Score"] == "70.70"

        # Step A: At 2026-12-25 14:30 EST (before 17:05 EST on Dec 25), settled_cutoff is 2026-12-24
        r_sync = client.post("/api/prices/sync")
        assert r_sync.status_code == 200
        sync_json = r_sync.json()
        assert sync_json["ok"] is True
        assert sync_json["updated"] is True
        assert sync_json["settled_cutoff"] == "2026-12-24"
        assert sync_json["newly_settled_dates"] == ["2026-12-24"]
        assert sync_json["pruned_holiday_dates"] == []

        after_a = pq.read_table(pq_path).to_pydict()
        dec24_idx_after = after_a["norm_date"].index("2026-12-24")
        assert after_a[COLUMNS_94[88].str_col][dec24_idx_after] == "273.24"  # Open_Price == Dec 23 Close_Price
        assert after_a[COLUMNS_94[89].str_col][dec24_idx_after] == "274.21"  # Close_Price == 13:00 EST early close
        assert after_a[COLUMNS_94[90].str_col][dec24_idx_after] == "0.97"    # Price_Change (2 decimals)
        assert after_a[COLUMNS_94[2].str_col][dec24_idx_after] == "0.97"     # DAILY PRIC
        assert after_a[COLUMNS_94[91].str_col][dec24_idx_after] == "0.355"   # Return_Pct (3 decimals)
        assert after_a[COLUMNS_94[92].str_col][dec24_idx_after] == "UP"      # Actual_Dir
        assert after_a[COLUMNS_94[93].str_col][dec24_idx_after] == "N/A"     # Twin_Result untouched

        # Zero mutation across ALL 87 non-price astro / decan / 4-digit GEO-FIG / 74-70-144 columns!
        after_non_price_dec24 = {
            COLUMNS_94[i].name: after_a[COLUMNS_94[i].str_col][dec24_idx_after]
            for i in non_price_indices
        }
        assert after_non_price_dec24 == before_non_price_dec24
        assert "2026-12-25" in [
            after_a["norm_date"][i]
            for i in range(len(after_a["norm_date"]))
            if after_a["is_daily"][i]
        ]

        # Step B: Advance clock past 17:05 EST on Christmas Day (2026-12-25 17:06 EST) -> automatic scheduled slot!
        dt_1706_et = datetime.datetime(2026, 12, 25, 17, 6, 0, tzinfo=ny_tz).astimezone(datetime.timezone.utc)
        current_clock["dt"] = dt_1706_et
        cyc = app.state.autopilot.run_once_sync(now_utc=dt_1706_et, trigger_source="SCHEDULER")
        assert cyc["price_sync"] is not None
        assert cyc["price_sync"]["updated"] is True
        assert cyc["price_sync"]["trigger"] == "SCHEDULED_1705_ET"
        assert cyc["price_sync"]["pruned_holiday_dates"] == ["2026-12-25"]

        after_b = pq.read_table(pq_path).to_pydict()
        daily_dates_b = [
            after_b["norm_date"][i]
            for i in range(len(after_b["norm_date"]))
            if after_b["is_daily"][i]
        ]
        assert "2026-12-25" not in daily_dates_b
        assert "2026-12-24" in daily_dates_b
        assert "2026-12-28" in daily_dates_b

        # WEEKLY rows: index 0 is Christmas week (4D DAILY PRIC sum: 1.3 + 1.2 + 2.24 + 0.97 = 5.71),
        # index 1 is trailing pending week starting 2026-12-28
        wk_indices = [i for i in range(len(after_b["norm_date"])) if not after_b["is_daily"][i]]
        assert len(wk_indices) == 2
        assert after_b[COLUMNS_94[2].str_col][wk_indices[0]] == "5.71"

        r_audit = client.get("/api/audit?profile_id=amzn")
        assert r_audit.status_code == 200
        aud_b = r_audit.json()["audit"]
        assert aud_b["last_settled_date"] == "2026-12-24"
        assert aud_b["weekly_settled_rows"] == 1
        assert aud_b["weekly_dates"][0]["trading_days_count"] == 4
        assert aud_b["weekly_dates"][0]["actual_dir"] == "UP"

        r_st = client.get("/api/prices/status")
        assert r_st.status_code == 200
        assert r_st.json()["price_sync"]["last_settled_date"] == "2026-12-24"


def test_weekly_100_vs_daily_50_autopilot_budgets_and_risk_caps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Verify:
      - weekly_enabled == True by default
      - Daily (KXAMZND) base budget == $50.00 (3/3 -> $50.00, 2/3 -> $25.00)
      - Weekly (KXAMZNW) base budget == $100.00 (3/3 -> $100.00, 2/3 -> $50.00)
      - Risk caps: max_order_usd == 100.0, max_daily_exposure_usd == 301.0
      - Weekly Autopilot uses DUAL_ATM_PULLBACK_V1 + weekly_ens_ref3_aligned with afp-* isolation
        and concurrent Daily ($50) + Weekly ($100) orders are never capped or blocked.
    """
    app = create_app(data_dir=tmp_path / "dual_budget_amzn")
    with TestClient(app) as client:
        k_st = client.get("/api/kalshi/status").json()
        assert k_st["max_order_usd"] == 100.0
        assert k_st["max_daily_exposure_usd"] == 301.0

        ap_st = client.get("/api/autopilot/status").json()
        ap_cfg = ap_st["config"]
        assert ap_cfg["daily_enabled"] is True
        assert ap_cfg["weekly_enabled"] is True
        assert ap_cfg["daily_chain_id"] == "ens_ref3_aligned"
        assert ap_cfg["weekly_chain_id"] == "weekly_ens_ref3_aligned"
        assert ap_cfg["max_budget_usd"] == 50.0
        assert ap_cfg["weekly_max_budget_usd"] == 100.0
        assert ap_cfg["auto_sync_sheets"] is False

        ds_bytes = _build_94col_xlsx_bytes(
            start_price=245.00,
            settled_days=90,
            pending_days=5,
            include_weekly_rows=True,
        )
        r_up = client.post(
            "/api/datasets/amzn/upload",
            files={
                "file": (
                    "amzn_dual_budget.xlsx",
                    ds_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_up.status_code == 200
        aud = r_up.json()["audit"]
        d_target = aud["first_pending_date"]
        w_target = aud["weekly_first_pending_date"]
        assert d_target and w_target

        mgr: KalshiTradingManager = app.state.kalshi_manager

        def _fake_public_get(cache_key: str, endpoint_path: str, params=None, force_refresh=False):
            p = params or {}
            st = str(p.get("series_ticker") or "")
            ev_t = str(p.get("event_ticker") or "")
            if endpoint_path.endswith("/events"):
                if st == "KXAMZND":
                    return {
                        "events": [
                            {
                                "event_ticker": "KXAMZND-26DEC2816",
                                "series_ticker": "KXAMZND",
                                "title": f"Amazon stock price on {d_target}?",
                                "strike_date": f"{d_target}T21:00:00Z",
                            }
                        ]
                    }
                if st == "KXAMZNW":
                    return {
                        "events": [
                            {
                                "event_ticker": "KXAMZNW-27JAN0216",
                                "series_ticker": "KXAMZNW",
                                "title": f"Amazon weekly stock price on {w_target}?",
                                "strike_date": f"{w_target}T21:00:00Z",
                            }
                        ]
                    }
            if endpoint_path.endswith("/markets"):
                if "KXAMZNW" in ev_t or st == "KXAMZNW":
                    return {
                        "markets": [
                            {
                                "ticker": "KXAMZNW-27JAN0216-T292.50",
                                "event_ticker": "KXAMZNW-27JAN0216",
                                "strike_type": "greater",
                                "floor_strike": 292.50,
                                "yes_bid": 60,
                                "yes_ask": 64,
                                "no_bid": 36,
                                "no_ask": 40,
                                "status": "active",
                            },
                            {
                                "ticker": "KXAMZNW-27JAN0216-T295",
                                "event_ticker": "KXAMZNW-27JAN0216",
                                "strike_type": "greater",
                                "floor_strike": 295.0,
                                "yes_bid": 48,
                                "yes_ask": 52,
                                "no_bid": 48,
                                "no_ask": 52,
                                "status": "active",
                            },
                            {
                                "ticker": "KXAMZNW-27JAN0216-T297.50",
                                "event_ticker": "KXAMZNW-27JAN0216",
                                "strike_type": "greater",
                                "floor_strike": 297.50,
                                "yes_bid": 36,
                                "yes_ask": 40,
                                "no_bid": 60,
                                "no_ask": 64,
                                "status": "active",
                            },
                        ]
                    }
                return {
                    "markets": [
                        {
                            "ticker": "KXAMZND-26DEC2816-T294",
                            "event_ticker": "KXAMZND-26DEC2816",
                            "strike_type": "greater",
                            "floor_strike": 294.00,
                            "yes_bid": 60,
                            "yes_ask": 64,
                            "no_bid": 36,
                            "no_ask": 40,
                            "status": "active",
                        },
                        {
                            "ticker": "KXAMZND-26DEC2816-T295",
                            "event_ticker": "KXAMZND-26DEC2816",
                            "strike_type": "greater",
                            "floor_strike": 295.0,
                            "yes_bid": 48,
                            "yes_ask": 52,
                            "no_bid": 48,
                            "no_ask": 52,
                            "status": "active",
                        },
                        {
                            "ticker": "KXAMZND-26DEC2816-T296",
                            "event_ticker": "KXAMZND-26DEC2816",
                            "strike_type": "greater",
                            "floor_strike": 296.00,
                            "yes_bid": 36,
                            "yes_ask": 40,
                            "no_bid": 60,
                            "no_ask": 64,
                            "status": "active",
                        },
                    ]
                }
            return {}

        monkeypatch.setattr(mgr, "_cached_public_get", _fake_public_get)

        import json as _json

        q_daily = _json.dumps({"profile_id": "amzn", "timeframe": "daily", "target_date": d_target})
        r_m_daily = client.get(f"/api/kalshi/markets?q={q_daily}")
        assert r_m_daily.status_code == 200
        md_json = r_m_daily.json()
        assert md_json["daily_max_budget_usd"] == 50.0
        assert md_json["weekly_max_budget_usd"] == 100.0
        assert md_json["active_horizon_budget_usd"] == 50.0
        assert md_json["sizing_context"]["max_order_usd"] == 50.0
        d_mult = md_json["sizing_context"]["sizing_multiplier"]
        assert md_json["sizing_context"]["effective_max_order_usd"] == round(50.0 * d_mult, 2)

        q_weekly = _json.dumps({"profile_id": "amzn", "timeframe": "weekly", "target_date": w_target})
        r_m_weekly = client.get(f"/api/kalshi/markets?q={q_weekly}")
        assert r_m_weekly.status_code == 200
        mw_json = r_m_weekly.json()
        assert mw_json["daily_max_budget_usd"] == 50.0
        assert mw_json["weekly_max_budget_usd"] == 100.0
        assert mw_json["active_horizon_budget_usd"] == 100.0
        assert mw_json["sizing_context"]["max_order_usd"] == 100.0
        w_mult = mw_json["sizing_context"]["sizing_multiplier"]
        assert mw_json["sizing_context"]["effective_max_order_usd"] == round(100.0 * w_mult, 2)

        w_mkts = mw_json["markets"]
        d_mkts = md_json["markets"]

        plan_w_3of3 = mgr._select_dual_atm_pullback_pair(
            markets=w_mkts,
            predicted_dir="UP",
            bankroll_usd=1010.0,
            max_order_usd=100.0,
            remaining_daily_exposure_usd=301.0,
            consensus_sizing={"tier": "FULL", "vote_ratio_label": "3/3", "effective_multiplier": 1.0},
            signal_win_prob=0.90,
        )
        assert plan_w_3of3["available"] is True
        assert plan_w_3of3["recommended_budget_usd"] == 100.0
        assert 95.0 <= plan_w_3of3["total_cost_usd"] <= 100.0

        plan_w_2of3 = mgr._select_dual_atm_pullback_pair(
            markets=w_mkts,
            predicted_dir="UP",
            bankroll_usd=1010.0,
            max_order_usd=100.0,
            remaining_daily_exposure_usd=301.0,
            consensus_sizing={"tier": "CAUTIOUS", "vote_ratio_label": "2/3", "effective_multiplier": 0.5},
            signal_win_prob=0.90,
        )
        assert plan_w_2of3["available"] is True
        assert plan_w_2of3["recommended_budget_usd"] == 50.0
        assert 46.0 <= plan_w_2of3["total_cost_usd"] <= 50.0

        plan_d_3of3 = mgr._select_dual_atm_pullback_pair(
            markets=d_mkts,
            predicted_dir="UP",
            bankroll_usd=1010.0,
            max_order_usd=50.0,
            remaining_daily_exposure_usd=301.0,
            consensus_sizing={"tier": "FULL", "vote_ratio_label": "3/3", "effective_multiplier": 1.0},
            signal_win_prob=0.90,
        )
        assert plan_d_3of3["available"] is True
        assert plan_d_3of3["recommended_budget_usd"] == 50.0
        assert 46.0 <= plan_d_3of3["total_cost_usd"] <= 50.0

        plan_d_2of3 = mgr._select_dual_atm_pullback_pair(
            markets=d_mkts,
            predicted_dir="UP",
            bankroll_usd=1010.0,
            max_order_usd=50.0,
            remaining_daily_exposure_usd=301.0,
            consensus_sizing={"tier": "CAUTIOUS", "vote_ratio_label": "2/3", "effective_multiplier": 0.5},
            signal_win_prob=0.90,
        )
        assert plan_d_2of3["available"] is True
        assert plan_d_2of3["recommended_budget_usd"] == 25.0
        assert 22.0 <= plan_d_2of3["total_cost_usd"] <= 25.0

        exec_w = mgr.execute_dual_atm_pullback_basket(
            mode="dry_run",
            legs=[
                {
                    "role": lg["role"],
                    "ticker": lg["ticker"],
                    "side": lg["side"],
                    "count": lg["contracts"],
                    "price_cents": lg["price_cents"],
                    "bid_cents": lg.get("bid_cents"),
                    "current_ask_cents": lg.get("current_ask_cents"),
                    "target_limit_cents": lg.get("target_limit_cents"),
                    "cancel_after_et": lg.get("cancel_after_et"),
                }
                for lg in plan_w_3of3["legs"]
            ],
            target_date=w_target,
            predicted_dir="UP",
            max_budget_cap_usd=100.0,
            sleep_fn=lambda _: None,
        )
        assert exec_w["legs_executed"] == 2
        assert all(str(r["order"]["client_order_id"]).startswith("afp-") for r in exec_w["results"])

        exec_d = mgr.execute_dual_atm_pullback_basket(
            mode="dry_run",
            legs=[
                {
                    "role": lg["role"],
                    "ticker": lg["ticker"],
                    "side": lg["side"],
                    "count": lg["contracts"],
                    "price_cents": lg["price_cents"],
                    "bid_cents": lg.get("bid_cents"),
                    "current_ask_cents": lg.get("current_ask_cents"),
                    "target_limit_cents": lg.get("target_limit_cents"),
                    "cancel_after_et": lg.get("cancel_after_et"),
                }
                for lg in plan_d_3of3["legs"]
            ],
            target_date=d_target,
            predicted_dir="UP",
            max_budget_cap_usd=50.0,
            sleep_fn=lambda _: None,
        )
        assert exec_d["legs_executed"] == 2
        assert all(str(r["order"]["client_order_id"]).startswith("afp-") for r in exec_d["results"])


def test_historical_2012_split_adjusted_amzn_weekly_settlement_and_parquet_auto_repair(tmp_path: Path) -> None:
    """
    Verify:
      1) Uploading Silver (~$35/oz, max < $100) and Gold (~$2650/oz, max > $1000) datasets are BOTH
         rejected with HTTP 400 under the dataset-level max-price guard [100.0, 1000.0].
      2) Uploading a multi-year 2012..2027 AMZN dataset with 20-for-1 split-adjusted 2012 prices
         ($8.655 .. $11.3425 in 2012-01-06 and 2012-04-27) alongside 2026 prices ($268.50 .. $273.70)
         and future 2027-01-01 PENDING rows succeeds (HTTP 200), marks all 2012 & 2026 WEEKLY rows
         as settled (UP/DOWN), and places `weekly_first_pending_date` on `2027-01-01`.
      3) If an existing `/app/data/datasets/amzn.parquet` was previously written under the old $60 floor
         (preserving `s89`/`s90` strings for 2012 while leaving `n89`/`n90` NULL and 2012 WEEKLY rows
         marked `PENDING`), booting `create_app` auto-repairs the Parquet file in place from `s01..s94`
         without any manual re-upload so 2012 weeks become settled and `weekly_first_pending_date == "2027-01-01"`.
    """
    import pyarrow as pa
    import pyarrow.parquet as pq

    def _mk_daily_row(
        day_full: str,
        iso_date: str,
        day_short: str,
        row_idx: int,
        open_s: str = "",
        close_s: str = "",
        chg_s: str = "",
        ret_s: str = "",
        act_dir: str = "PENDING",
    ) -> List[str]:
        r = [""] * 94
        r[0] = day_full
        r[1] = iso_date
        r[2] = chg_s if act_dir in ("UP", "DOWN") else ""
        r[4], r[5], r[6], r[7] = "2", "1", "2", "1"
        r[9], r[10], r[11], r[12] = "3 FIRE", "4 AIR", "3 WATER", "2 EARTH"
        r[14], r[15], r[16], r[17] = "4 FIRE", "3 AIR", "2 WATER", "5 EARTH"
        r[18] = "0100"
        r[19] = str(row_idx)
        r[20] = iso_date
        r[21] = day_short
        r[22] = "YES"
        r[23] = "Jupiter"
        r[24] = "Sun"
        r[25] = "FIRE"
        r[26] = "POS"
        r[27] = "1"
        for idx in range(28, 87):
            spec = COLUMNS_94[idx]
            r[idx] = "3" if spec.has_numeric else "REGIME_A"
        r[87] = "92.5"
        r[88] = open_s
        r[89] = close_s
        r[90] = chg_s
        r[91] = ret_s
        r[92] = act_dir
        r[93] = act_dir if act_dir in ("UP", "DOWN") else "PENDING"
        return r

    def _mk_weekly_stub(iso_end: str) -> List[str]:
        w = [""] * 94
        w[0] = "WEEKLY"
        w[1] = iso_end
        w[18] = "0100"
        w[20] = iso_end
        w[21] = "WEEKLY"
        return w

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "AMZN_2012_2027"
    ws.append([c.name for c in COLUMNS_94])

    # Week 1: Jan 2012 (4D post-New-Year holiday week 2012-01-03 .. 2012-01-06, prices $8.655 .. $9.1305)
    ws.append(_mk_daily_row("TUESDAY", "2012-01-03", "Tue", 1, "8.655", "8.9515", "0.2965", "3.4258", "UP"))
    ws.append(_mk_daily_row("WEDNESDAY", "2012-01-04", "Wed", 2, "8.9515", "8.8755", "-0.076", "-0.849", "DOWN"))
    ws.append(_mk_daily_row("THURSDAY", "2012-01-05", "Thu", 3, "8.8755", "8.8805", "0.005", "0.0563", "UP"))
    ws.append(_mk_daily_row("FRIDAY", "2012-01-06", "Fri", 4, "8.8805", "9.1305", "0.25", "2.8152", "UP"))
    ws.append(_mk_weekly_stub("2012-01-06"))

    # Week 2: Apr 2012 (2012-04-23 .. 2012-04-27, prices $9.52 .. $11.3425)
    ws.append(_mk_daily_row("MONDAY", "2012-04-23", "Mon", 5, "9.52", "9.44", "-0.08", "-0.8403", "DOWN"))
    ws.append(_mk_daily_row("TUESDAY", "2012-04-24", "Tue", 6, "9.44", "9.55", "0.11", "1.1653", "UP"))
    ws.append(_mk_daily_row("WEDNESDAY", "2012-04-25", "Wed", 7, "9.55", "9.72", "0.17", "1.7801", "UP"))
    ws.append(_mk_daily_row("THURSDAY", "2012-04-26", "Thu", 8, "9.72", "9.7995", "0.0795", "0.8179", "UP"))
    ws.append(_mk_daily_row("FRIDAY", "2012-04-27", "Fri", 9, "9.7995", "11.3425", "1.543", "15.7457", "UP"))
    ws.append(_mk_weekly_stub("2012-04-27"))

    # Week 3: Dec 2026 settled Christmas week (4D 2026-12-21 .. 2026-12-24, prices $264.67 .. $273.70)
    ws.append(_mk_daily_row("MONDAY", "2026-12-21", "Mon", 10, "264.67", "268.50", "3.83", "1.4471", "UP"))
    ws.append(_mk_daily_row("TUESDAY", "2026-12-22", "Tue", 11, "268.50", "271.00", "2.50", "0.9311", "UP"))
    ws.append(_mk_daily_row("WEDNESDAY", "2026-12-23", "Wed", 12, "271.00", "273.20", "2.20", "0.8118", "UP"))
    ws.append(_mk_daily_row("THURSDAY", "2026-12-24", "Thu", 13, "273.20", "273.70", "0.50", "0.183", "UP"))
    ws.append(_mk_weekly_stub("2026-12-24"))

    # Week 4: Future PENDING week ending 2027-01-01 (2026-12-28 .. 2027-01-01)
    ws.append(_mk_daily_row("MONDAY", "2026-12-28", "Mon", 14, act_dir="PENDING"))
    ws.append(_mk_daily_row("TUESDAY", "2026-12-29", "Tue", 15, act_dir="PENDING"))
    ws.append(_mk_daily_row("WEDNESDAY", "2026-12-30", "Wed", 16, act_dir="PENDING"))
    ws.append(_mk_daily_row("THURSDAY", "2026-12-31", "Thu", 17, act_dir="PENDING"))
    ws.append(_mk_daily_row("FRIDAY", "2027-01-01", "Fri", 18, act_dir="PENDING"))
    ws.append(_mk_weekly_stub("2027-01-01"))

    buf = io.BytesIO()
    wb.save(buf)
    amzn_2012_2027_bytes = buf.getvalue()

    app = create_app(data_dir=tmp_path / "amzn_2012_split")
    with TestClient(app) as client:
        # 1A. Silver dataset (~$35/oz, max < $100) rejected with HTTP 400
        silver_35_bytes = _build_94col_xlsx_bytes(start_price=35.00, settled_days=30, pending_days=3)
        r_silver = client.post(
            "/api/datasets/amzn/upload",
            files={
                "file": (
                    "silver_35.xlsx",
                    silver_35_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_silver.status_code == 400

        # 1B. Gold dataset (~$2650/oz, max > $1000) rejected with HTTP 400
        gold_2650_bytes = _build_94col_xlsx_bytes(start_price=2650.00, settled_days=20, pending_days=2)
        r_gold = client.post(
            "/api/datasets/amzn/upload",
            files={
                "file": (
                    "gold_2650.xlsx",
                    gold_2650_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_gold.status_code == 400

        # 2. Historical 2012 ($8.655) + 2026 ($273.70) + 2027 PENDING AMZN dataset succeeds!
        r_up = client.post(
            "/api/datasets/amzn/upload",
            files={
                "file": (
                    "amzn_2012_2027_split_adjusted.xlsx",
                    amzn_2012_2027_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_up.status_code == 200
        aud = r_up.json()["audit"]
        assert aud["settled_rows"] == 13
        assert aud["pending_rows"] == 5
        assert aud["weekly_settled_rows"] == 3
        assert aud["weekly_pending_rows"] == 1
        assert aud["weekly_first_pending_date"] == "2027-01-01"
        wk_by_date = {w["date"]: w for w in aud["weekly_dates"]}
        assert wk_by_date["2012-01-06"]["actual_dir"] == "UP"
        assert wk_by_date["2012-04-27"]["actual_dir"] == "UP"
        assert wk_by_date["2026-12-24"]["actual_dir"] == "UP"
        assert wk_by_date["2027-01-01"]["actual_dir"] == "PENDING"

    # 3. Simulate pre-fix Parquet on /app/data (2012 n89/n90 NULL & 2012 WEEKLY marked PENDING while s89/s90 strings exist)
    legacy_dir = tmp_path / "legacy_railway_volume"
    (legacy_dir / "datasets").mkdir(parents=True, exist_ok=True)
    src_pq = app.state.storage.parquet_path("amzn")
    tbl_dict = pq.read_table(src_pq).to_pydict()
    schema = pq.read_schema(src_pq)

    for i in range(len(tbl_dict["norm_date"])):
        nd = tbl_dict["norm_date"][i]
        if nd < "2018-01-10":
            if tbl_dict["is_daily"][i]:
                # Keep raw s89/s90 ("8.655", "8.9515", ...) untouched, null out n89/n90 just like old $60 floor
                tbl_dict["n89"][i] = None
                tbl_dict["n90"][i] = None
            elif tbl_dict["is_weekly"][i]:
                # Corrupt 2012 weekly rows to PENDING just like old $60 floor
                tbl_dict["actual_dir_norm"][i] = "PENDING"
                tbl_dict["s89"][i] = "PENDING"
                tbl_dict["s90"][i] = "PENDING"
                tbl_dict["s91"][i] = "PENDING"
                tbl_dict["s92"][i] = "PENDING"
                tbl_dict["s93"][i] = "PENDING"
                tbl_dict["n89"][i] = None
                tbl_dict["n90"][i] = None
                tbl_dict["n91"][i] = None
                tbl_dict["n92"][i] = None

    legacy_pq = legacy_dir / "datasets" / "amzn.parquet"
    corrupted_tbl = pa.Table.from_pydict(tbl_dict, schema=schema)
    pq.write_table(corrupted_tbl, legacy_pq, compression="zstd")

    # Boot fresh app pointing to legacy_railway_volume WITHOUT re-uploading Excel -> auto-repairs on startup!
    repaired_app = create_app(data_dir=legacy_dir)
    with TestClient(repaired_app) as client2:
        r_aud2 = client2.get("/api/audit?profile_id=amzn")
        assert r_aud2.status_code == 200
        aud2 = r_aud2.json()["audit"]
        assert aud2["weekly_settled_rows"] == 3
        assert aud2["weekly_pending_rows"] == 1
        assert aud2["weekly_first_pending_date"] == "2027-01-01"
        wk2 = {w["date"]: w for w in aud2["weekly_dates"]}
        assert wk2["2012-01-06"]["actual_dir"] == "UP"
        assert wk2["2012-04-27"]["actual_dir"] == "UP"
        assert wk2["2026-12-24"]["actual_dir"] == "UP"
        assert wk2["2027-01-01"]["actual_dir"] == "PENDING"

        # Verify numeric n89/n90 & formatted cells restored on 2012-01-03 daily and 2012-01-06 weekly
        r_q_d = client2.post(
            "/api/manual/query",
            json={"profile_id": "amzn", "timeframe": "daily", "target_date": "2012-01-03", "full_columns": True},
        )
        assert r_q_d.status_code == 200
        tr_d = r_q_d.json()["target_row"]
        assert tr_d["price"] == 8.95
        assert tr_d["cells"]["Open_Price"] == "8.655"
        assert tr_d["cells"]["Close_Price"] == "8.9515"

        r_q_w = client2.post(
            "/api/manual/query",
            json={"profile_id": "amzn", "timeframe": "weekly", "target_date": "2012-01-06", "full_columns": True},
        )
        assert r_q_w.status_code == 200
        tr_w = r_q_w.json()["target_row"]
        assert tr_w["actual_dir"] == "UP"
        assert tr_w["cells"]["Open_Price"] == "8.65"
        assert tr_w["cells"]["Close_Price"] == "9.13"
        assert tr_w["cells"]["Price_Change"] == "0.48"


def test_kxamznperp_all_32_five_day_and_16_four_day_patterns_deterministic_playbook() -> None:
    """
    Exhaustively verify all 32 5-day patterns (2^5) and 16 4-day half-holiday patterns (2^4):
      - Exact 32-pattern partition: 12 TREND_HOLD + 10 BLOCK_INFLECTION + 10 ZIGZAG_WEEKLY_OPEN = 32
      - Zero stop-loss (`stop_loss is None`) and hard leverage ceiling `0.0 <= target_leverage <= 2.50`
      - `DDUUU` in `TWO_WAY_FLIP` -> [-1.5, -1.5, +2.5, +2.0, +2.5] vs `ONE_WAY_WAIT` -> [0.0, 0.0, +2.5, +2.0, +2.5]
      - `DUUUD` isolated 1-day C -> [0.0, +2.5, +2.5, +2.5, 0.0] even in `TWO_WAY_FLIP`
      - Category 3 (`UDUDU`, `DUDUD`, ..., and 4D `UDUD`, `DUDU`, `UDDU`, `DUUD`):
          * Default `WEEKLY_TREND_OPEN` holds a single fixed position across all trading days of the week
            in `weekly_ens_ref3_aligned` direction from `week_open_p0` (`3/3 -> 2.0x`, `2/3 -> 1.0x`) with
            zero mid-week rotation/exit.
          * Optional `NO_TRADE` mode sets `0.0x` across all days of the week.
      - 4-day `DDUU` and `UUDD` -> `BLOCK_INFLECTION` with 2-2 tie broken by `weekly_tie_dir`
    """
    import itertools
    from backend.perp_playbook import (
        BLOCK_MODE_ONE_WAY_WAIT,
        BLOCK_MODE_TWO_WAY_FLIP,
        CATEGORY_BLOCK_INFLECTION,
        CATEGORY_TREND_HOLD,
        CATEGORY_ZIGZAG_WEEKLY_OPEN,
        ZIGZAG_MODE_NO_TRADE,
        ZIGZAG_MODE_WEEKLY_TREND_OPEN,
        evaluate_pattern_code,
        generate_all_32_patterns_catalog,
    )

    for mode in (BLOCK_MODE_TWO_WAY_FLIP, BLOCK_MODE_ONE_WAY_WAIT):
        cat32 = generate_all_32_patterns_catalog(
            block_mode=mode,
            zigzag_mode=ZIGZAG_MODE_WEEKLY_TREND_OPEN,
            weekly_tie_dir="UP",
            weekly_agree_count=3,
        )
        assert len(cat32) == 32
        by_cat: Dict[str, List[str]] = {
            CATEGORY_TREND_HOLD: [],
            CATEGORY_BLOCK_INFLECTION: [],
            CATEGORY_ZIGZAG_WEEKLY_OPEN: [],
        }
        for plan in cat32:
            assert plan["stop_loss"] is None
            assert plan["max_safe_leverage"] == 2.50
            assert plan["zigzag_mode"] == ZIGZAG_MODE_WEEKLY_TREND_OPEN
            by_cat[plan["category"]].append(plan["pattern_code"])
            for dp in plan["days"]:
                assert 0.0 <= dp["target_leverage"] <= 2.50
                assert abs(dp["signed_leverage"]) <= 2.50
                if plan["category"] == CATEGORY_ZIGZAG_WEEKLY_OPEN:
                    assert dp["target_leverage"] == 2.0
                    assert dp["target_sign"] == 1
                    assert dp["signed_leverage"] == 2.0
                    assert dp["action_tag"] == "HOLD_WEEKLY_TREND_OPEN"

        assert len(by_cat[CATEGORY_TREND_HOLD]) == 12
        assert len(by_cat[CATEGORY_BLOCK_INFLECTION]) == 10
        assert len(by_cat[CATEGORY_ZIGZAG_WEEKLY_OPEN]) == 10

        assert set(by_cat[CATEGORY_BLOCK_INFLECTION]) == {
            "DDUUU",
            "UUDDD",
            "UUUDD",
            "DDDUU",
            "DUUUD",
            "UDDDU",
            "UUDDU",
            "DDUUD",
            "UDDUU",
            "DUUDD",
        }
        assert set(by_cat[CATEGORY_ZIGZAG_WEEKLY_OPEN]) == {
            "UDUDU",
            "DUDUD",
            "UUDUD",
            "DDUDU",
            "UDUUD",
            "DUDDU",
            "UDDUD",
            "DUUDU",
            "UDUDD",
            "DUDUU",
        }

    # Verify 5-0 (2.5x) vs 4-1 (2.0x) full-week hold without mid-week exit
    p_50 = evaluate_pattern_code("UUUUU")
    assert p_50["category"] == CATEGORY_TREND_HOLD
    assert [d["signed_leverage"] for d in p_50["days"]] == [2.5, 2.5, 2.5, 2.5, 2.5]

    p_41 = evaluate_pattern_code("DUUUU")
    assert p_41["category"] == CATEGORY_TREND_HOLD
    assert [d["signed_leverage"] for d in p_41["days"]] == [2.0, 2.0, 2.0, 2.0, 2.0]

    p_41_short = evaluate_pattern_code("DDDUD")
    assert p_41_short["category"] == CATEGORY_TREND_HOLD
    assert [d["signed_leverage"] for d in p_41_short["days"]] == [-2.0, -2.0, -2.0, -2.0, -2.0]

    # Verify DDUUU in TWO_WAY_FLIP vs ONE_WAY_WAIT (with 3/3 and 2/3 daily consensus)
    dduuu_flip = evaluate_pattern_code(
        "DDUUU",
        agree_counts=[3, 2, 3, 2, 3],
        block_mode=BLOCK_MODE_TWO_WAY_FLIP,
    )
    assert dduuu_flip["category"] == CATEGORY_BLOCK_INFLECTION
    assert dduuu_flip["maj_dir"] == "UP"
    assert [d["signed_leverage"] for d in dduuu_flip["days"]] == [-1.5, -1.5, 2.5, 2.0, 2.5]

    dduuu_wait = evaluate_pattern_code(
        "DDUUU",
        agree_counts=[3, 2, 3, 2, 3],
        block_mode=BLOCK_MODE_ONE_WAY_WAIT,
    )
    assert dduuu_wait["category"] == CATEGORY_BLOCK_INFLECTION
    assert [d["signed_leverage"] for d in dduuu_wait["days"]] == [0.0, 0.0, 2.5, 2.0, 2.5]

    # Verify DUUUD isolated 1-day C blocks stay 0.0x even in TWO_WAY_FLIP
    duuud_flip = evaluate_pattern_code("DUUUD", block_mode=BLOCK_MODE_TWO_WAY_FLIP)
    assert duuud_flip["category"] == CATEGORY_BLOCK_INFLECTION
    assert [d["signed_leverage"] for d in duuud_flip["days"]] == [0.0, 2.5, 2.5, 2.5, 0.0]

    # Verify Category 3 5-day & 4-day zigzag rules (3/3 -> 2.0x, 2/3 -> 1.0x, UP -> LONG, DOWN -> SHORT, plus optional NO_TRADE)
    ududu_long_3of3 = evaluate_pattern_code(
        "UDUDU",
        weekly_tie_dir="UP",
        weekly_agree_count=3,
        week_open_p0=273.70,
    )
    assert ududu_long_3of3["category"] == CATEGORY_ZIGZAG_WEEKLY_OPEN
    assert ududu_long_3of3["zigzag_mode"] == ZIGZAG_MODE_WEEKLY_TREND_OPEN
    assert ududu_long_3of3["command"] == "WEEKLY_TREND_OPEN_UP_2.0X"
    assert ududu_long_3of3["week_open_p0"] == 273.70
    assert "زیگزاگ روزانه ← ورود واحد با ترند هفتگی از اوپن هفته (۳/۳=۲.۰x ، ۲/۳=۱.۰x)" in ududu_long_3of3["category_label_fa"]
    assert [d["signed_leverage"] for d in ududu_long_3of3["days"]] == [2.0, 2.0, 2.0, 2.0, 2.0]

    duduu_short_2of3 = evaluate_pattern_code(
        "DUDUU",
        weekly_tie_dir="DOWN",
        weekly_agree_count=2,
        week_open_p0=273.70,
    )
    assert duduu_short_2of3["category"] == CATEGORY_ZIGZAG_WEEKLY_OPEN
    assert duduu_short_2of3["command"] == "WEEKLY_TREND_OPEN_DOWN_1.0X"
    assert [d["signed_leverage"] for d in duduu_short_2of3["days"]] == [-1.0, -1.0, -1.0, -1.0, -1.0]

    # Verify all 16 4-day half-holiday patterns
    for tup4 in itertools.product(("U", "D"), repeat=4):
        code4 = "".join(tup4)
        p4 = evaluate_pattern_code(code4, weekly_tie_dir="UP", block_mode=BLOCK_MODE_TWO_WAY_FLIP)
        assert p4["trading_days_count"] == 4
        assert p4["stop_loss"] is None
        for dp in p4["days"]:
            assert 0.0 <= dp["target_leverage"] <= 2.50

    udud_4d_default = evaluate_pattern_code(
        "UDUD",
        weekly_tie_dir="UP",
        weekly_agree_count=2,
        week_open_p0=273.70,
    )
    assert udud_4d_default["category"] == CATEGORY_ZIGZAG_WEEKLY_OPEN
    assert udud_4d_default["command"] == "WEEKLY_TREND_OPEN_UP_1.0X"
    assert [d["signed_leverage"] for d in udud_4d_default["days"]] == [1.0, 1.0, 1.0, 1.0]

    udud_4d_notrade = evaluate_pattern_code(
        "UDUD",
        weekly_tie_dir="UP",
        weekly_agree_count=3,
        zigzag_mode=ZIGZAG_MODE_NO_TRADE,
    )
    assert udud_4d_notrade["category"] == CATEGORY_ZIGZAG_WEEKLY_OPEN
    assert udud_4d_notrade["command"] == "NO_TRADE"
    assert [d["signed_leverage"] for d in udud_4d_notrade["days"]] == [0.0, 0.0, 0.0, 0.0]

    dduu_4d_up = evaluate_pattern_code("DDUU", weekly_tie_dir="UP", block_mode=BLOCK_MODE_TWO_WAY_FLIP)
    assert dduu_4d_up["category"] == CATEGORY_BLOCK_INFLECTION
    assert dduu_4d_up["tie_broken_by_weekly"] is True
    assert dduu_4d_up["maj_dir"] == "UP"
    assert [d["signed_leverage"] for d in dduu_4d_up["days"]] == [-1.5, -1.5, 2.5, 2.5]


def test_perp_simple_delta_rebalance_zero_division_guards_and_paper_ledger(tmp_path: Path) -> None:
    """
    Verify:
      1) Complete division-by-zero & invalid-price guards (`0`, `-10`, `NaN`, `Inf`) return
         `SKIP_INVALID_PRICE` with `delta_contracts == 0.0` and zero exceptions.
      2) Exact `0.02`-share `KXAMZNPERP` contract sizing math (no 50x discrepancy, no 1-tick drift):
         For `$100` base budget and `2.0x` leverage (`$200` notional) at AMZN `$274.27`
         (`contract_price_usd = $274.27 * 0.02 = $5.4854`), `target_contracts == 36.46`
         (`0.7292` shares, `$200.00` notional, `$0.04` Maker fee at `0.02%`), NEVER `0.73`!
      3) Hard `<= 2.50x` leverage ceiling clamps any higher input (e.g. `4.95x` -> `2.50x`).
      4) Consecutive aligned days hold position untouched with `$0.00` fee (`HOLD_ALIGNED`),
         and `PaperPerpLedger` tracks `0.02`-share contracts, avg entry, unrealized & realized PnL
         accurately across open -> aligned hold -> two-way flip -> flat close.
    """
    from backend.perp_playbook import PaperPerpLedger, compute_perp_delta_rebalance

    # 1. Zero-division and invalid input guards
    for bad_px in (0.0, -25.0, float("nan"), float("inf")):
        res_bad = compute_perp_delta_rebalance(
            target_sign=1,
            base_budget_usd=100.0,
            target_leverage=2.5,
            share_price_usd=bad_px,
            current_contracts=12.5,
        )
        assert res_bad["ok"] is False
        assert res_bad["action"] == "SKIP_INVALID_PRICE"
        assert res_bad["should_trade"] is False
        assert res_bad["delta_contracts"] == 0.0

    # 2. Exact 0.02-share contract sizing benchmark ($100 * 2.0x = $200 / $5.4854 = 36.46 contracts, NEVER 0.73!)
    exact_002 = compute_perp_delta_rebalance(
        target_sign=1,
        base_budget_usd=100.0,
        target_leverage=2.0,
        share_price_usd=274.27,
        current_contracts=0.0,
        contract_size=0.02,
        contract_price_usd=5.4854,
        contract_step=0.01,
    )
    assert exact_002["ok"] is True
    assert exact_002["contract_size"] == 0.02
    assert exact_002["contract_price_usd"] == 5.4854
    assert exact_002["target_contracts"] == 36.46
    assert exact_002["target_shares_equiv"] == 0.7292
    assert exact_002["target_notional_usd"] == 200.00
    assert exact_002["order_side"] == "bid"
    assert exact_002["order_count_str"] == "36.46"
    assert exact_002["estimated_maker_fee_usd"] == 0.04  # $199.9977 * 0.0002 = $0.0400

    # Also verify explicit 4-decimal contract_price_usd=5.4855 avoids 1-tick drift from rounded $274.28 share price
    exact_tick = compute_perp_delta_rebalance(
        target_sign=-1,
        base_budget_usd=100.0,
        target_leverage=2.0,
        share_price_usd=274.28,
        current_contracts=0.0,
        contract_size=0.02,
        contract_price_usd=5.4855,
        contract_step=0.01,
    )
    assert exact_tick["contract_price_usd"] == 5.4855
    assert exact_tick["target_contracts"] == -36.45
    assert exact_tick["order_side"] == "ask"
    assert exact_tick["order_count_str"] == "36.45"

    # 3. Hard <= 2.5x clamp & exact 0.02-share contract sizing ($100 * 2.5x = $250 notional;
    #    at $250/share -> $5.0000/contract -> +50.00 contracts)
    clamped = compute_perp_delta_rebalance(
        target_sign=1,
        base_budget_usd=100.0,
        target_leverage=4.95,  # Must be clamped strictly to 2.50x!
        share_price_usd=250.00,
        current_contracts=0.0,
        contract_size=0.02,
        contract_step=0.01,
    )
    assert clamped["ok"] is True
    assert clamped["target_leverage"] == 2.50
    assert clamped["target_contracts"] == 50.00
    assert clamped["delta_contracts"] == 50.00
    assert clamped["order_side"] == "bid"
    assert clamped["order_count_str"] == "50.00"
    assert clamped["estimated_maker_fee_usd"] == 0.05  # $250 * 0.0002 = $0.05

    # 4. Persistent PaperPerpLedger lifecycle: SHORT -1.5x -> HOLD -> FLIP LONG +2.5x -> CLOSE 0.0x
    ledger = PaperPerpLedger(tmp_path / "perp_ledger_test")

    # Day 1 (Mon of DDUUU): Open SHORT -1.5x ($150 notional @ $250/sh = $5.00/ctr -> -30.00 contracts, fee $0.03)
    d1 = ledger.apply_paper_rebalance(
        target_date="2026-12-14",
        pattern_code="DDUUU",
        category="BLOCK_INFLECTION",
        target_sign=-1,
        target_leverage=1.5,
        base_budget_usd=100.0,
        share_price_usd=250.00,
    )
    assert d1["ok"] is True
    assert d1["executed"] is True
    assert d1["action"] == "REBALANCE_ASK"
    assert d1["ledger"]["current_contracts"] == -30.00
    assert d1["ledger"]["current_shares_equiv"] == -0.60
    assert d1["ledger"]["current_leverage"] == 1.50
    assert d1["ledger"]["total_fees_usd"] == 0.03
    assert str(d1["trade"]["client_order_id"]).startswith("afp-perp-dry-")

    # Day 2 (Tue of DDUUU): Consecutive aligned SHORT -1.5x even after price moves to $240/sh -> HOLD with $0 fee!
    d2 = ledger.apply_paper_rebalance(
        target_date="2026-12-15",
        pattern_code="DDUUU",
        category="BLOCK_INFLECTION",
        target_sign=-1,
        target_leverage=1.5,
        base_budget_usd=100.0,
        share_price_usd=240.00,
    )
    assert d2["ok"] is True
    assert d2["executed"] is False
    assert d2["action"] == "HOLD_ALIGNED"
    assert d2["ledger"]["current_contracts"] == -30.00
    assert d2["ledger"]["total_fees_usd"] == 0.03  # Zero fee on consecutive hold!
    # Unrealized profit on -30 contracts * ($4.80 - $5.00) = +$6.00 (equivalent to -0.60 shares * -$10 = +$6.00!)
    assert d2["ledger"]["unrealized_pnl_usd"] == 6.00

    # Day 3 (Wed of DDUUU): Flip from SHORT -30.00 to LONG +2.5x @ $240/sh ($4.80/ctr -> floor(250/4.80, 0.01) = +52.08 ctrs)
    # Delta = +82.08 contracts (closes 30 short for +$6.00 gross realized profit, opens +52.08 long @ $4.80)
    d3 = ledger.apply_paper_rebalance(
        target_date="2026-12-16",
        pattern_code="DDUUU",
        category="BLOCK_INFLECTION",
        target_sign=1,
        target_leverage=2.5,
        base_budget_usd=100.0,
        share_price_usd=240.00,
    )
    assert d3["ok"] is True
    assert d3["executed"] is True
    assert d3["action"] == "REBALANCE_BID"
    assert d3["ledger"]["current_contracts"] == 52.08
    assert d3["ledger"]["gross_realized_pnl_usd"] == 6.00
    assert d3["ledger"]["avg_entry_share_price"] == 240.00

    # Close to FLAT (0.0x) @ $250.00/sh ($5.00/ctr -> +52.08 * $0.20 = +$10.416 gross -> total gross $16.42)
    d4 = ledger.apply_paper_rebalance(
        target_date="2026-12-21",
        pattern_code="UDUDU",
        category="ZIGZAG_WEEKLY_OPEN",
        target_sign=0,
        target_leverage=0.0,
        base_budget_usd=100.0,
        share_price_usd=250.00,
    )
    assert d4["ok"] is True
    assert d4["executed"] is True
    assert d4["action"] == "REBALANCE_ASK"
    assert d4["ledger"]["current_contracts"] == 0.0
    assert d4["ledger"]["gross_realized_pnl_usd"] == 16.42
    assert d4["ledger"]["realized_pnl_usd"] > 15.90


def test_kxamznperp_margin_api_isolation_sentinel_sanitization_and_2026_12_28_udud_holiday_week(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Verify:
      1) `build_v2_margin_perp_order_payload` enforces `KXAMZNPERP` + `afp-*` and blocks Gold, Silver,
         BTC, other stock perps, and foreign prefixes (`gfp-*`, `sfp-*`, `bfp-*`).
      2) `fetch_perp_market_snapshot` sanitizes Kalshi's empty-ask sentinel `922337203685477.5807` to `None`
         and falls back cleanly to Parquet/Yahoo `P0` when Margin API is unreachable.
      3) `fetch_perp_account_state` and `cancel_perp_order` strictly isolate `KXAMZNPERP` + `afp-*`.
      4) End-to-end `/api/perp/playbook`, `/api/perp/config`, `/api/perp/rebalance`, `/api/perp/paper-reset`:
         - Week `2026-12-28 .. 2027-01-01` skips full holiday Friday `2027-01-01` (New Year's Day),
           evaluates 4-day `UDUD` as `ZIGZAG_WEEKLY_OPEN` under default `WEEKLY_TREND_OPEN` (entering a single
           fixed weekly position from `week_open_p0` across all 4 days with exact `0.02`-share contract count
           and zero mid-week exit on Tuesday `2026-12-29`), supports optional `perp_zigzag_mode="NO_TRADE"`
           (`0.0x`), and keeps `autopilot` startup defaults (`enabled=False`, `DRY_RUN`) untouched!
    """
    from backend.kalshi_client import build_v2_margin_perp_order_payload

    # 1. Payload builder & strict cross-asset / prefix isolation
    valid_payload = build_v2_margin_perp_order_payload(
        ticker="KXAMZNPERP",
        side="bid",
        count=12.345,
        price=5.48543,
        post_only=True,
    )
    assert valid_payload["ticker"] == "KXAMZNPERP"
    assert valid_payload["side"] == "bid"
    assert valid_payload["count"] == "12.34"
    assert valid_payload["price"] == "5.4854"
    assert valid_payload["post_only"] is True
    assert valid_payload["time_in_force"] == "good_till_canceled"
    assert valid_payload["self_trade_prevention_type"] == "taker_at_cross"
    assert str(valid_payload["client_order_id"]).startswith("afp-")

    for bad_tkr in ("KXGOLDD", "KXSILVERD", "KXBTCD", "KXBTCPERP", "KXAAPLPERP", "KXAMZND", ""):
        with pytest.raises(ValueError):
            build_v2_margin_perp_order_payload(ticker=bad_tkr, side="bid", count=10.0, price=5.40)

    for bad_cid in ("gfp-perp-1", "sfp-perp-2", "bfp-perp-3"):
        with pytest.raises(ValueError):
            build_v2_margin_perp_order_payload(
                ticker="KXAMZNPERP",
                side="ask",
                count=10.0,
                price=5.40,
                client_order_id=bad_cid,
            )

    # 2. App + Dataset with week 2026-12-28 .. 2027-01-01 (Friday 2027-01-01 New Year's Day PENDING)
    app = create_app(data_dir=tmp_path / "amzn_perp_api_e2e")
    mgr: KalshiTradingManager = app.state.kalshi_manager

    # Mock live Kalshi Margin API response including real INT64_MAX*1e-4 empty-ask sentinel
    monkeypatch.setattr(
        mgr,
        "_cached_public_get",
        lambda cache_key, endpoint_path, params=None, force_refresh=False: (
            {
                "market": {
                    "ticker": "KXAMZNPERP",
                    "market_id": 8801,
                    "status": "active",
                    "contract_size": "0.020000",
                    "underlying_multiplier": "1.000000",
                    "minimum_quantity": "0.01",
                    "tick_size": "0.0001",
                    "fractional_trading_enabled": True,
                    "leverage_estimate": 4.9628,
                    "price": "5.4854",
                    "bid": "5.4840",
                    "bid_size_fp": "120.00",
                    "ask": "922337203685477.5807",
                    "ask_size_fp": "0.00",
                    "schedule": {"is_open": False, "is_pre_open": False},
                }
            }
            if endpoint_path == "/margin/markets/KXAMZNPERP"
            else {"orderbook": {"bids": [["5.4840", "120.00"]], "asks": []}}
        ),
    )

    # Also verify shared-account isolation on fetch_perp_account_state & cancel_perp_order
    monkeypatch.setattr(
        mgr,
        "_resolve_credentials_and_settings",
        lambda: {
            "has_credentials": True,
            "api_key_id": "mock-key",
            "private_key_pem": "MOCK",
            "key_type": "RSA-PSS",
            "cred_source": "env",
            "key_error": None,
            "env": "prod",
            "paper_bankroll_usd": 1000.0,
            "max_order_usd": 100.0,
            "max_daily_exposure_usd": 301.0,
        },
    )

    def _mock_margin_req(method: str, endpoint_path: str = "", **kwargs: Any) -> Dict[str, Any]:
        if method == "DELETE":
            raise AssertionError(f"Foreign perp order must NEVER be deleted: {endpoint_path}")
        if endpoint_path == "/margin/balance":
            return {
                "settled_funds": "500.00",
                "subaccount_balances": [{"subaccount": 0, "account_equity": "512.40", "available_balance": "420.00"}],
            }
        if endpoint_path == "/margin/positions":
            return {
                "positions": [
                    {"market_ticker": "KXBTCPERP", "position": "99.00", "entry_price": "95.0000", "unrealized_pnl": "50.00"},
                    {"market_ticker": "KXAMZNPERP", "position": "25.00", "entry_price": "5.4000", "unrealized_pnl": "2.14"},
                ]
            }
        if endpoint_path == "/margin/orders":
            return {
                "orders": [
                    {"order_id": "ord-foreign-btc", "client_order_id": "bfp-perp-1", "ticker": "KXBTCPERP", "side": "bid", "price": "94.0000", "remaining_count": "10.00"},
                    {"order_id": "ord-foreign-sfp", "client_order_id": "sfp-perp-2", "ticker": "KXAMZNPERP", "side": "bid", "price": "5.4100", "remaining_count": "10.00"},
                    {"order_id": "ord-amzn-afp", "client_order_id": "afp-perp-ok", "ticker": "KXAMZNPERP", "side": "bid", "price": "5.4500", "remaining_count": "15.00"},
                ]
            }
        if endpoint_path == "/margin/orders/ord-foreign-btc":
            return {"order": {"order_id": "ord-foreign-btc", "ticker": "KXBTCPERP", "client_order_id": "bfp-perp-1"}}
        if endpoint_path == "/margin/orders/ord-foreign-sfp":
            return {"order": {"order_id": "ord-foreign-sfp", "ticker": "KXAMZNPERP", "client_order_id": "sfp-perp-2"}}
        return {}

    monkeypatch.setattr(mgr, "_request_kalshi", _mock_margin_req)

    acct_state = mgr.fetch_perp_account_state()
    assert acct_state["margin_enabled"] is True
    assert acct_state["current_contracts"] == 25.00  # Ignored KXBTCPERP 99.00!
    assert [o["order_id"] for o in acct_state["resting_orders"]] == ["ord-amzn-afp"]

    with pytest.raises(ValueError):
        mgr.cancel_perp_order("ord-foreign-btc")
    with pytest.raises(ValueError):
        mgr.cancel_perp_order("ord-foreign-sfp")

    # Build dataset ending with pending week 2026-12-28 .. 2027-01-01 where Mon..Thu evaluate to UDUD
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "AMZN_PERP_TEST"
    ws.append([c.name for c in COLUMNS_94])

    cur_d = datetime.date(2026, 10, 5)
    cur_px = 260.00
    r_num = 1
    while cur_d <= datetime.date(2026, 12, 24):
        if cur_d.weekday() >= 5:
            cur_d += datetime.timedelta(days=1)
            continue
        wd = cur_d.weekday()
        # Make Mon & Wed strongly UP, Tue & Thu strongly DOWN so upcoming Mon..Thu 2026-12-28..31 predicts UDUD!
        is_up_day = wd in (0, 2, 4)
        delta = 1.80 if is_up_day else -1.60
        row = [""] * 94
        row[0] = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY"][wd]
        row[1] = cur_d.isoformat()
        row[2] = f"{delta:.2f}"
        row[4], row[5], row[6], row[7] = "2", "1", "2", "1"
        row[9], row[10], row[11], row[12] = "3 FIRE", "4 AIR", "3 WATER", "2 EARTH"
        row[14], row[15], row[16], row[17] = "4 FIRE", "3 AIR", "2 WATER", "5 EARTH"
        row[18] = "0100" if is_up_day else "1010"
        row[19] = str(r_num)
        row[20] = cur_d.isoformat()
        row[21] = ["Mon", "Tue", "Wed", "Thu", "Fri"][wd]
        row[22] = "YES"
        row[23] = "Jupiter" if is_up_day else "Saturn"
        row[24] = "Sun"
        row[25] = "FIRE"
        row[26] = "POS"
        row[27] = "1"
        for idx in range(28, 87):
            row[idx] = "3" if COLUMNS_94[idx].has_numeric else "REGIME_A"
        op = round(cur_px, 2)
        cl = round(op + delta, 2)
        pct = round((delta / op) * 100.0, 3)
        act = "UP" if delta >= 0 else "DOWN"
        row[87] = "92.0"
        row[88], row[89], row[90], row[91], row[92], row[93] = (
            f"{op:.2f}",
            f"{cl:.2f}",
            f"{delta:.2f}",
            f"{pct:.3f}",
            act,
            act,
        )
        ws.append(row)
        cur_px = cl
        r_num += 1
        cur_d += datetime.timedelta(days=1)

    # Append PENDING week 2026-12-28 (Mon) .. 2027-01-01 (Fri New Year's Day holiday)
    for off, (d_full, d_short, is_up_pat) in enumerate(
        [
            ("MONDAY", "Mon", True),      # 2026-12-28 -> U
            ("TUESDAY", "Tue", False),    # 2026-12-29 -> D
            ("WEDNESDAY", "Wed", True),   # 2026-12-30 -> U
            ("THURSDAY", "Thu", False),   # 2026-12-31 -> D
            ("FRIDAY", "Fri", True),      # 2027-01-01 -> Full US Holiday (must be skipped!)
        ]
    ):
        dt_p = (datetime.date(2026, 12, 28) + datetime.timedelta(days=off)).isoformat()
        row = [""] * 94
        row[0] = d_full
        row[1] = dt_p
        row[4], row[5], row[6], row[7] = "2", "1", "2", "1"
        row[9], row[10], row[11], row[12] = "3 FIRE", "4 AIR", "3 WATER", "2 EARTH"
        row[14], row[15], row[16], row[17] = "4 FIRE", "3 AIR", "2 WATER", "5 EARTH"
        row[18] = "0100" if is_up_pat else "1010"
        row[19] = str(r_num)
        row[20] = dt_p
        row[21] = d_short
        row[22] = "YES"
        row[23] = "Jupiter" if is_up_pat else "Saturn"
        row[24] = "Sun"
        row[25] = "FIRE"
        row[26] = "POS"
        row[27] = "1"
        for idx in range(28, 87):
            row[idx] = "3" if COLUMNS_94[idx].has_numeric else "REGIME_A"
        row[92], row[93] = "PENDING", "PENDING"
        ws.append(row)
        r_num += 1

    buf = io.BytesIO()
    wb.save(buf)

    with TestClient(app) as client:
        # Safe startup defaults still strictly enabled=False and DRY_RUN, with WEEKLY_TREND_OPEN active
        ap_init = client.get("/api/autopilot/status").json()["config"]
        assert ap_init["enabled"] is False
        assert ap_init["execution_mode"] == "DRY_RUN"
        assert ap_init["perp_block_mode"] == "TWO_WAY_FLIP"
        assert ap_init["perp_zigzag_mode"] == "WEEKLY_TREND_OPEN"
        assert ap_init["perp_base_budget_usd"] == 100.0

        r_up = client.post(
            "/api/datasets/amzn/upload",
            files={
                "file": (
                    "amzn_perp_2026_12_28.xlsx",
                    buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_up.status_code == 200

        # Query week 2026-12-28: Friday 2027-01-01 skipped, 4D pattern UDUD -> ZIGZAG_WEEKLY_OPEN (WEEKLY_TREND_OPEN)!
        r_pb = client.get("/api/perp/playbook?target_date=2026-12-28")
        assert r_pb.status_code == 200
        pb_json = r_pb.json()
        assert pb_json["ok"] is True
        assert pb_json["ticker"] == "KXAMZNPERP"
        assert pb_json["zigzag_mode"] == "WEEKLY_TREND_OPEN"
        assert pb_json["week_open_p0"] is not None and pb_json["week_open_p0"] > 200.0
        assert pb_json["holiday_skipped_dates"] == ["2027-01-01"]
        assert pb_json["playbook"]["trading_days_count"] == 4
        assert pb_json["playbook"]["pattern_code"] == "UDUD"
        assert pb_json["playbook"]["category"] == "ZIGZAG_WEEKLY_OPEN"
        assert pb_json["playbook"]["command"].startswith("WEEKLY_TREND_OPEN_")
        w_agree = pb_json["weekly_tie_signal"]["agree_count"]
        expected_lev = 2.0 if w_agree >= 3 else 1.0
        expected_sign = 1 if pb_json["weekly_tie_signal"]["predicted_dir"] == "UP" else -1
        assert [d["target_leverage"] for d in pb_json["playbook"]["days"]] == [expected_lev] * 4
        assert [d["target_sign"] for d in pb_json["playbook"]["days"]] == [expected_sign] * 4
        # Exact 0.02-share contract math @ mark $5.4854 ($274.27/share): 36.46 contracts for 2.0x or 18.23 for 1.0x!
        expected_abs_ctrs = 36.46 if expected_lev == 2.0 else 18.23
        assert abs(pb_json["delta_preview"]["target_contracts"]) == expected_abs_ctrs
        # Sentinel ask 922337203685477.5807 sanitized to None while mark $5.4854 -> $274.27/share!
        assert pb_json["quote"]["best_ask_contract"] is None
        assert pb_json["quote"]["best_bid_contract"] == 5.4840
        assert pb_json["quote"]["share_price_usd"] == 274.27

        # Rebalance on Day 1 (2026-12-28) opens the single fixed weekly position in DRY_RUN
        r_reb_d1 = client.post(
            "/api/perp/rebalance",
            json={"target_date": "2026-12-28", "mode": "DRY_RUN"},
        )
        assert r_reb_d1.status_code == 200
        assert r_reb_d1.json()["executed"] is True
        assert abs(r_reb_d1.json()["snapshot"]["paper_ledger"]["current_contracts"]) == expected_abs_ctrs

        # Rebalance on Day 2 (2026-12-29, opposite daily 'D' inside UDUD) holds untouched with $0 fee!
        r_reb_d2 = client.post(
            "/api/perp/rebalance",
            json={"target_date": "2026-12-29", "mode": "DRY_RUN"},
        )
        assert r_reb_d2.status_code == 200
        assert r_reb_d2.json()["executed"] is False
        assert r_reb_d2.json()["action"] == "HOLD_ALIGNED"
        assert abs(r_reb_d2.json()["snapshot"]["paper_ledger"]["current_contracts"]) == expected_abs_ctrs

        # Optional switch of Category 3 to NO_TRADE sets 0.0x across all 4 days, and switching back restores WEEKLY_TREND_OPEN
        r_cfg_nt = client.post(
            "/api/perp/config",
            json={"perp_zigzag_mode": "NO_TRADE", "target_date": "2026-12-28"},
        )
        assert r_cfg_nt.status_code == 200
        assert r_cfg_nt.json()["config"]["perp_zigzag_mode"] == "NO_TRADE"
        assert r_cfg_nt.json()["snapshot"]["playbook"]["command"] == "NO_TRADE"
        assert [d["target_leverage"] for d in r_cfg_nt.json()["snapshot"]["playbook"]["days"]] == [0.0, 0.0, 0.0, 0.0]

        # LIVE rebalance without confirm_live=True is blocked with HTTP 401
        r_live_unconfirmed = client.post(
            "/api/perp/rebalance",
            json={"target_date": "2026-12-28", "mode": "LIVE", "confirm_live": False},
        )
        assert r_live_unconfirmed.status_code == 401

        # Restore WEEKLY_TREND_OPEN & update block_mode / budget via /api/perp/config and reset paper ledger
        r_cfg = client.post(
            "/api/perp/config",
            json={
                "perp_block_mode": "ONE_WAY_WAIT",
                "perp_zigzag_mode": "WEEKLY_TREND_OPEN",
                "perp_base_budget_usd": 150.0,
            },
        )
        assert r_cfg.status_code == 200
        assert r_cfg.json()["config"]["perp_block_mode"] == "ONE_WAY_WAIT"
        assert r_cfg.json()["config"]["perp_zigzag_mode"] == "WEEKLY_TREND_OPEN"
        assert r_cfg.json()["config"]["perp_base_budget_usd"] == 150.0
        assert r_cfg.json()["config"]["enabled"] is False

        r_rst = client.post("/api/perp/paper-reset", json={"base_budget_usd": 150.0})
        assert r_rst.status_code == 200
        assert r_rst.json()["snapshot"]["paper_ledger"]["current_contracts"] == 0.0

        # Fallback test when Kalshi Perps API raises network error -> falls back cleanly to Parquet P0!
        def _raise_offline(*_a: Any, **_kw: Any) -> Dict[str, Any]:
            raise RuntimeError("kalshi_margin_offline")

        monkeypatch.setattr(mgr, "_cached_public_get", _raise_offline)
        r_fb = client.get("/api/perp/playbook?target_date=2026-12-28&force_refresh=true")
        assert r_fb.status_code == 200
        fb_json = r_fb.json()
        assert fb_json["quote"]["api_reachable"] is False
        assert fb_json["quote"]["share_price_usd"] > 200.0
        assert fb_json["quote"]["price_source"] in ("EXCEL_PARQUET_P0", "YAHOO_SYNC_CLOSE")


def test_discovery_slots_atomic_disk_persistence_min_rows_5_reinit_and_ensemble_autopilot_fidelity(
    tmp_path: Path,
) -> None:
    """
    Regression test for Discovery 1 & 2 (`DAILY-DISC-1` / `DAILY-DISC-2` and `WEEKLY-DISC-1` / `WEEKLY-DISC-2`):
      1. Atomic server-side write on one-click optimizer/panel save persists exact `steps` (columns, exact/range
         modes, float tolerances), `min_rows=5`, `order_mode`, and `active_chain_id` into `priority_chains.json`
         even when slots previously had `min_samples=7`, returning `persisted=True` & `disk_verified=True`.
      2. Full service & StorageManager re-initialization from disk preserves `steps`, `min_rows=5`, `order_mode`,
         and `active_chain_id` (including virtual ensemble IDs like `ens_ref3_aligned`) without reverting to
         `7` or built-in defaults, while `locked_builtin` formulas remain 100% untouched.
      3. Direct slot evaluation (`/api/auto/run`), consensus (`/api/priority-chains/consensus`), ensembles
         (`ENS-REF3-UNION` / `ENS-REF3-ALIGNED`), and background `AutoPilotScheduler` strictly honor each
         slot's saved `min_rows` and never overwrite it with `7`.
    """
    import json
    from backend.storage import StorageManager

    data_dir = tmp_path / "persist_disc_min5"
    (data_dir / "datasets").mkdir(parents=True, exist_ok=True)

    # Pre-seed priority_chains.json with old min_samples=7 on all 4 discovery slots (reproducing the exact bug state)
    old_steps_7 = [
        {"col_key": "DAY", "mode": "exact", "tolerance": 0.0, "enabled": True},
        {"col_key": "GEO-FIG", "mode": "exact", "tolerance": 0.0, "enabled": True},
    ]
    with open(data_dir / "priority_chains.json", "w", encoding="utf-8") as f:
        json.dump(
            {
                "schema_version": 5,
                "active_chain_id": "daily_discovery_1",
                "active_weekly_chain_id": "weekly_discovery_1",
                "chains": [
                    {
                        "id": "daily_discovery_1",
                        "timeframe": "daily",
                        "is_discovery_slot": True,
                        "is_empty": False,
                        "order_mode": "priority",
                        "min_samples": 7,
                        "steps": old_steps_7,
                    },
                    {
                        "id": "daily_discovery_2",
                        "timeframe": "daily",
                        "is_discovery_slot": True,
                        "is_empty": False,
                        "order_mode": "priority",
                        "min_samples": 7,
                        "steps": old_steps_7,
                    },
                    {
                        "id": "weekly_discovery_1",
                        "timeframe": "weekly",
                        "is_discovery_slot": True,
                        "is_empty": False,
                        "order_mode": "priority",
                        "min_samples": 7,
                        "steps": [{"col_key": "GEO-FIG", "mode": "exact", "tolerance": 0.0, "enabled": True}],
                    },
                    {
                        "id": "weekly_discovery_2",
                        "timeframe": "weekly",
                        "is_discovery_slot": True,
                        "is_empty": False,
                        "order_mode": "priority",
                        "min_samples": 7,
                        "steps": [{"col_key": "GEO-FIG", "mode": "exact", "tolerance": 0.0, "enabled": True}],
                    },
                ],
            },
            f,
        )

    disc1_steps = [
        {"col_key": "DAY", "mode": "exact", "tolerance": 0.0, "enabled": True},
        {"col_key": "Fast5_Yang", "mode": "range", "tolerance": 3.125, "enabled": True},
        {"col_key": "Channel_B_Score", "mode": "range", "tolerance": 11.45, "enabled": True},
        {"col_key": "Polarity_Lock", "mode": "exact", "tolerance": 0.0, "enabled": True},
    ]
    disc2_steps = [
        {"col_key": "DAY", "mode": "exact", "tolerance": 0.0, "enabled": True},
        {"col_key": "Air_Score", "mode": "range", "tolerance": 1.875, "enabled": True},
        {"col_key": "Harmony_Ratio", "mode": "range", "tolerance": 0.0425, "enabled": True},
        {"col_key": "ELE-PRIM-3", "mode": "exact", "tolerance": 0.0, "enabled": True},
    ]
    w_disc1_steps = [
        {"col_key": "BCD_Phase", "mode": "exact", "tolerance": 0.0, "enabled": True},
        {"col_key": "Channel_C_Score", "mode": "range", "tolerance": 12.75, "enabled": True},
        {"col_key": "Yin_Score", "mode": "range", "tolerance": 8.25, "enabled": True},
    ]

    # Phase 1: Boot app #1, upload AMZN 94-col dataset, and save DAILY-DISC-1 & DAILY-DISC-2 with min_rows=5
    app1 = create_app(data_dir=data_dir)
    with TestClient(app1) as client1:
        xlsx_bytes = _build_94col_xlsx_bytes(
            start_price=245.50,
            settled_days=65,
            pending_days=5,
            include_weekly_rows=True,
        )
        r_up = client1.post(
            "/api/datasets/amzn/upload",
            files={
                "file": (
                    "amzn_persist.xlsx",
                    xlsx_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_up.status_code == 200
        target_date = r_up.json()["audit"]["first_pending_date"]

        base1_before = next(
            c
            for c in client1.get("/api/priority-chains?timeframe=daily").json()["chains"]
            if c["id"] == "amzn-weekly-90plus"
        )

        # Save DAILY-DISC-1 via one-click POST using badge alias `DAILY-DISC-1` and `min_rows=5`
        r_s1 = client1.post(
            "/api/priority-chains",
            json={
                "timeframe": "daily",
                "chain_id": "DAILY-DISC-1",
                "active_chain_id": "DAILY-DISC-1",
                "method_badge": "DAILY-DISC-1",
                "order_mode": "priority",
                "min_rows": 5,
                "steps": disc1_steps,
            },
        )
        assert r_s1.status_code == 200
        assert "no-store" in r_s1.headers.get("cache-control", "")
        s1_json = r_s1.json()
        assert s1_json["persisted"] is True
        assert s1_json["disk_verified"] is True
        assert s1_json["saved_chain_id"] == "daily_discovery_1"
        assert s1_json["active_chain_id"] == "daily_discovery_1"

        # Save DAILY-DISC-2 via PUT `/api/priority-chains/DAILY-DISC-2` with `min_rows=5` and activate `ENS-REF3-ALIGNED`
        r_s2 = client1.put(
            "/api/priority-chains/DAILY-DISC-2",
            json={
                "timeframe": "daily",
                "active_chain_id": "ENS-REF3-ALIGNED",
                "order_mode": "largest_freq",
                "min_rows": 5,
                "steps": disc2_steps,
            },
        )
        assert r_s2.status_code == 200
        s2_json = r_s2.json()
        assert s2_json["persisted"] is True
        assert s2_json["disk_verified"] is True
        assert s2_json["saved_chain_id"] == "daily_discovery_2"
        assert s2_json["active_chain_id"] == "ens_ref3_aligned"

        # Save WEEKLY-DISC-1 with `min_rows=5` as well
        r_sw1 = client1.post(
            "/api/priority-chains",
            json={
                "timeframe": "weekly",
                "chain_id": "WEEKLY-DISC-1",
                "active_chain_id": "WEEKLY-DISC-1",
                "order_mode": "priority",
                "min_rows": 5,
                "steps": w_disc1_steps,
            },
        )
        assert r_sw1.status_code == 200
        assert r_sw1.json()["persisted"] is True
        assert r_sw1.json()["disk_verified"] is True
        assert r_sw1.json()["active_chain_id"] == "weekly_discovery_1"

    # Phase 2: Re-initialize a brand-new StorageManager AND brand-new FastAPI app strictly from disk
    reloaded_storage = StorageManager(data_dir=data_dir)
    d_state_disk = reloaded_storage.load_chains_state("daily")
    assert d_state_disk["active_chain_id"] == "ens_ref3_aligned"
    d_by_id_disk = {c["id"]: c for c in d_state_disk["chains"]}
    assert d_by_id_disk["daily_discovery_1"]["min_rows"] == 5
    assert d_by_id_disk["daily_discovery_1"]["min_samples"] == 5
    assert d_by_id_disk["daily_discovery_2"]["min_rows"] == 5
    assert d_by_id_disk["daily_discovery_2"]["min_samples"] == 5
    assert d_by_id_disk["daily_discovery_2"]["order_mode"] == "largest_freq"

    app2 = create_app(data_dir=data_dir)
    with TestClient(app2) as client2:
        r_get_d = client2.get("/api/priority-chains?timeframe=daily")
        assert r_get_d.status_code == 200
        assert "no-store" in r_get_d.headers.get("cache-control", "")
        get_d = r_get_d.json()
        assert get_d["active_chain_id"] == "ens_ref3_aligned"

        chains_d = {c["id"]: c for c in get_d["chains"]}
        # Locked built-in Base 1 is 100% untouched
        assert chains_d["amzn-weekly-90plus"]["steps"] == base1_before["steps"]
        assert chains_d["amzn-weekly-90plus"]["locked_builtin"] is True

        # DAILY-DISC-1 & DAILY-DISC-2 steps, tolerances, order_mode, and min_rows=5 survived restart identically
        d1_after = chains_d["daily_discovery_1"]
        d2_after = chains_d["daily_discovery_2"]
        assert d1_after["min_rows"] == 5 and d1_after["min_samples"] == 5
        assert d1_after["order_mode"] == "priority"
        assert [
            (s["col_key"], s["mode"], round(float(s["tolerance"]), 4), bool(s["enabled"]))
            for s in d1_after["steps"]
        ] == [
            (s["col_key"], s["mode"], round(float(s["tolerance"]), 4), bool(s["enabled"]))
            for s in disc1_steps
        ]

        assert d2_after["min_rows"] == 5 and d2_after["min_samples"] == 5
        assert d2_after["order_mode"] == "largest_freq"
        assert [
            (s["col_key"], s["mode"], round(float(s["tolerance"]), 4), bool(s["enabled"]))
            for s in d2_after["steps"]
        ] == [
            (s["col_key"], s["mode"], round(float(s["tolerance"]), 4), bool(s["enabled"]))
            for s in disc2_steps
        ]

        # Weekly reload check
        get_w = client2.get("/api/priority-chains?timeframe=weekly").json()
        assert get_w["active_chain_id"] == "weekly_discovery_1"
        w1_after = next(c for c in get_w["chains"] if c["id"] == "weekly_discovery_1")
        assert w1_after["min_rows"] == 5 and w1_after["min_samples"] == 5
        assert [(s["col_key"], s["mode"], float(s["tolerance"])) for s in w1_after["steps"]] == [
            (s["col_key"], s["mode"], float(s["tolerance"])) for s in w_disc1_steps
        ]

        # Phase 3: Evaluate slots & ensembles WITHOUT passing min_samples/steps from frontend (server truth only!)
        for slot_cid in ("daily_discovery_1", "daily_discovery_2"):
            r_slot_eval = client2.post(
                "/api/auto/run",
                json={
                    "profile_id": "amzn",
                    "timeframe": "daily",
                    "chain_id": slot_cid,
                    "target_date": target_date,
                },
            )
            assert r_slot_eval.status_code == 200
            ev_slot = r_slot_eval.json()
            assert ev_slot["min_rows"] == 5
            assert ev_slot["min_samples"] == 5

        for ens_cid in ("ens_ref3_union", "ens_ref3_aligned"):
            r_ens = client2.post(
                "/api/auto/run",
                json={
                    "profile_id": "amzn",
                    "timeframe": "daily",
                    "chain_id": ens_cid,
                    "target_date": target_date,
                },
            )
            assert r_ens.status_code == 200
            ens_members = {m["chain_id"]: m for m in r_ens.json()["ensemble"]["members"]}
            assert ens_members["daily_discovery_1"]["min_rows"] == 5
            assert ens_members["daily_discovery_1"]["min_samples"] == 5
            assert ens_members["daily_discovery_2"]["min_rows"] == 5
            assert ens_members["daily_discovery_2"]["min_samples"] == 5
            assert ens_members["daily_discovery_2"]["order_mode"] == "largest_freq"

        r_cons = client2.get(f"/api/priority-chains/consensus?timeframe=daily&target_date={target_date}")
        assert r_cons.status_code == 200
        cons_by_id = {f_item["chain_id"]: f_item for f_item in r_cons.json()["formulas"]}
        assert cons_by_id["daily_discovery_1"]["min_rows"] == 5
        assert cons_by_id["daily_discovery_2"]["min_rows"] == 5

        # Also verify distinct per-slot min_rows (Slot 1 = 5, Slot 2 = 3) simultaneously in ensemble & Autopilot!
        r_s2_min3 = client2.post(
            "/api/priority-chains",
            json={
                "timeframe": "daily",
                "chain_id": "daily_discovery_2",
                "active_chain_id": "ens_ref3_aligned",
                "order_mode": "largest_freq",
                "min_rows": 3,
                "steps": disc2_steps,
            },
        )
        assert r_s2_min3.status_code == 200
        r_ens_mixed = client2.post(
            "/api/auto/run",
            json={
                "profile_id": "amzn",
                "timeframe": "daily",
                "chain_id": "ens_ref3_aligned",
                "target_date": target_date,
            },
        )
        mixed_members = {m["chain_id"]: m for m in r_ens_mixed.json()["ensemble"]["members"]}
        assert mixed_members["daily_discovery_1"]["min_rows"] == 5
        assert mixed_members["daily_discovery_2"]["min_rows"] == 3

        # Verify AutoPilotScheduler resolves both DAILY-DISC-1 (min_rows=5) and daily_discovery_2 (min_rows=3) accurately
        ap2 = app2.state.autopilot
        prof2, pq2 = ap2._resolve_active_profile_and_parquet()
        ap_ch1, _, _, _ = ap2._resolve_chain_for_autopilot(
            profile_id=prof2["id"],
            pq_path=pq2,
            timeframe="daily",
            configured_chain_id="DAILY-DISC-1",
            target_date=target_date,
        )
        ap_ch2, _, _, _ = ap2._resolve_chain_for_autopilot(
            profile_id=prof2["id"],
            pq_path=pq2,
            timeframe="daily",
            configured_chain_id="daily_discovery_2",
            target_date=target_date,
        )
        assert ap_ch1["id"] == "daily_discovery_1" and ap_ch1["min_rows"] == 5 and ap_ch1["min_samples"] == 5
        assert ap_ch2["id"] == "daily_discovery_2" and ap_ch2["min_rows"] == 3 and ap_ch2["min_samples"] == 3


def test_autopilot_scheduler_kxamznperp_loop_idempotency_resting_cancel_and_min_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    End-to-end verification of 100% KXAMZNPERP unification:
    1. Startup defaults remain `enabled=False` and `execution_mode="DRY_RUN"`, `/api/health` and `/api/autopilot/status`
       report `KXAMZNPERP`, and `frontend/src/` contains zero legacy `KXAMZND` / `KXAMZNW` labels.
    2. `AutoPilotScheduler.run_once_sync` NEVER calls legacy binary `_evaluate_timeframe_entry` (`KXAMZND`/`KXAMZNW`),
       runs `PRE_AUTOPILOT` AMZN price sync guard before evaluation, and blocks orders on weekends, daily 17:00..18:04 ET
       rollover, and full US market holidays (e.g. 2026-12-25 Christmas).
    3. Saved per-slot `min_rows` (e.g. Slot 1 = 5, Slot 2 = 3) are honored inside `AutoPilotScheduler` `KXAMZNPERP`
       evaluation without being overwritten by default 7.
    4. Consecutive ticks on the same day/target are 100% idempotent in both `DRY_RUN` (`HOLD`/`HOLD_ALIGNED`) and `LIVE`
       (`HOLD_RESTING_TARGET_PENDING` when an active `afp-*` resting order on `KXAMZNPERP` already covers target).
    5. When the target changes, ONLY resting orders with `ticker == "KXAMZNPERP"` AND `client_order_id` starting with
       `afp` are canceled before placing the new Maker-First order (foreign/non-`afp` orders are never touched).
    """
    # 0. Static audit: zero legacy KXAMZND / KXAMZNW labels anywhere in frontend/src/
    frontend_src = Path(__file__).resolve().parents[1] / "frontend" / "src"
    offending_refs: List[str] = []
    for ts_file in sorted(frontend_src.rglob("*")):
        if ts_file.is_file() and ts_file.suffix in (".ts", ".tsx"):
            txt = ts_file.read_text(encoding="utf-8")
            if "KXAMZND" in txt or "KXAMZNW" in txt:
                offending_refs.append(str(ts_file.relative_to(frontend_src)))
    assert offending_refs == [], f"Legacy KXAMZND/KXAMZNW labels remain in frontend/src: {offending_refs}"

    data_dir = tmp_path / "data_perp_sched_unify"
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.delenv("APP_PASSWORD", raising=False)

    app = create_app(data_dir=data_dir)
    ny_tz = ZoneInfo("America/New_York")

    with TestClient(app) as client:
        # 1. Startup defaults & health check
        health = client.get("/api/health").json()
        assert health["ok"] is True
        assert health["execution_ticker"] == "KXAMZNPERP"
        assert health["perp_ticker"] == "KXAMZNPERP"

        st0 = client.get("/api/autopilot/status").json()
        assert st0["ok"] is True
        assert st0["active_ticker"] == "KXAMZNPERP"
        assert st0["strategy_id"] == "KXAMZNPERP_WEEKLY_32_PLAYBOOK_V1"
        assert st0["config"]["enabled"] is False
        assert st0["config"]["execution_mode"] == "DRY_RUN"

        # Upload 94-col AMZN dataset with settled + pending rows & weekly rows
        xlsx_bytes = _build_94col_xlsx_bytes(
            start_price=273.50,
            settled_days=55,
            pending_days=5,
            include_weekly_rows=True,
        )
        r_up = client.post(
            "/api/datasets/amzn/upload",
            files={
                "file": (
                    "amzn_perp_sched.xlsx",
                    xlsx_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert r_up.status_code == 200, r_up.text

        # Configure distinct per-slot min_rows (Slot 1 = 5, Slot 2 = 3, Weekly Slot 1 = 5)
        for cid, m_rows in (("daily_discovery_1", 5), ("daily_discovery_2", 3)):
            r_sc = client.post(
                "/api/priority-chains",
                json={
                    "timeframe": "daily",
                    "chain_id": cid,
                    "active_chain_id": "ens_ref3_aligned",
                    "order_mode": "strict",
                    "min_rows": m_rows,
                    "steps": [{"col_key": "s19", "mode": "exact", "tolerance": 0.0, "enabled": True}],
                },
            )
            assert r_sc.status_code == 200, r_sc.text

        r_wc = client.post(
            "/api/priority-chains",
            json={
                "timeframe": "weekly",
                "chain_id": "weekly_discovery_1",
                "active_chain_id": "weekly_ens_ref3_aligned",
                "order_mode": "strict",
                "min_rows": 5,
                "steps": [{"col_key": "s19", "mode": "exact", "tolerance": 0.0, "enabled": True}],
            },
        )
        assert r_wc.status_code == 200, r_wc.text

        ap = app.state.autopilot

        # Hard trap: legacy binary `_evaluate_timeframe_entry` MUST NEVER be invoked by AutoPilotScheduler!
        def _forbid_legacy_binary_eval(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("Legacy KXAMZND/KXAMZNW _evaluate_timeframe_entry was called!")

        monkeypatch.setattr(ap, "_evaluate_timeframe_entry", _forbid_legacy_binary_eval)

        # Track PRE_AUTOPILOT price sync guard calls without hitting external Yahoo Finance
        pre_autopilot_calls: List[bool] = []

        def _fake_price_sync(*, now_utc: Any = None, is_pre_autopilot: bool = False) -> Dict[str, Any]:
            pre_autopilot_calls.append(bool(is_pre_autopilot))
            return {"ok": True, "updated": False, "reason": "UP_TO_DATE"}

        if ap.price_updater is not None:
            monkeypatch.setattr(ap.price_updater, "maybe_run_scheduled_or_pre_autopilot", _fake_price_sync)

        # Mock deterministic KXAMZNPERP quote: AMZN share = $250.00 -> 0.02-share contract = $5.0000
        fake_quote = {
            "ok": True,
            "api_reachable": True,
            "api_error": None,
            "ticker": "KXAMZNPERP",
            "market_id": 101,
            "status": "open",
            "is_open": True,
            "is_pre_open": False,
            "contract_size": 0.02,
            "minimum_quantity": 0.01,
            "tick_size": 0.0001,
            "fractional_trading_enabled": True,
            "exchange_max_leverage": 4.9,
            "hard_cap_leverage": 2.5,
            "maker_fee_rate": 0.0002,
            "contract_mark_price": 5.0000,
            "share_price_usd": 250.00,
            "best_bid_contract": 4.9990,
            "best_ask_contract": 5.0010,
            "best_bid_share": 249.95,
            "best_ask_share": 250.05,
            "price_source": "KALSHI_MARGIN_ORDERBOOK",
            "kalshi_url": "https://kalshi.com/markets/kxamznperp",
        }
        monkeypatch.setattr(
            ap.kalshi_manager,
            "fetch_perp_market_snapshot",
            lambda **_kwargs: dict(fake_quote),
        )

        prof, pq_path = ap._resolve_active_profile_and_parquet()
        audit = ap.engine.get_dataset_audit(prof["id"], pq_path)
        first_pending_iso = str(audit["first_pending_date"])
        first_pending_dt = datetime.date.fromisoformat(first_pending_iso)
        week_mon = first_pending_dt - datetime.timedelta(days=first_pending_dt.weekday())
        prev_sun = week_mon - datetime.timedelta(days=1)
        prev_sat = week_mon - datetime.timedelta(days=2)

        # Verify per-slot saved min_rows are honored inside KXAMZNPERP snapshot evaluation
        snap_check = ap.build_weekly_perp_playbook_snapshot(
            profile_id="amzn",
            target_date=week_mon.isoformat(),
            base_budget_usd=100.0,
        )
        act_ctx = snap_check.get("active_day_context") or {}
        member_min_rows = act_ctx.get("member_min_rows") or {}
        assert member_min_rows.get("daily_discovery_1") == 5
        assert member_min_rows.get("daily_discovery_2") == 3

        # Enable Autopilot in DRY_RUN with $100 base budget
        r_cfg = client.post(
            "/api/autopilot/config",
            json={
                "enabled": True,
                "execution_mode": "DRY_RUN",
                "perp_base_budget_usd": 100.0,
                "perp_block_mode": "TWO_WAY_FLIP",
                "perp_zigzag_mode": "WEEKLY_TREND_OPEN",
            },
        )
        assert r_cfg.status_code == 200, r_cfg.text

        # 2. Closed-session & Full US Market Holiday guards: ZERO orders sent!
        closed_test_times = [
            # Saturday 12:00 ET
            datetime.datetime(prev_sat.year, prev_sat.month, prev_sat.day, 12, 0, tzinfo=ny_tz),
            # Sunday 17:30 ET (< 18:00 ET)
            datetime.datetime(prev_sun.year, prev_sun.month, prev_sun.day, 17, 30, tzinfo=ny_tz),
            # Sunday 18:02 ET (18:00..18:04 stabilization buffer)
            datetime.datetime(prev_sun.year, prev_sun.month, prev_sun.day, 18, 2, tzinfo=ny_tz),
            # Monday 17:30 ET (17:00..18:04 daily close/rollover buffer)
            datetime.datetime(week_mon.year, week_mon.month, week_mon.day, 17, 30, tzinfo=ny_tz),
            # Full US Market Holiday: Christmas Friday 2026-12-25 at 09:40 ET
            datetime.datetime(2026, 12, 25, 9, 40, tzinfo=ny_tz),
        ]
        for dt_closed_et in closed_test_times:
            res_closed = ap.run_once_sync(now_utc=dt_closed_et.astimezone(datetime.timezone.utc))
            assert res_closed["entry_evaluated"] is False
            assert res_closed["timeframes"]["perp"]["executed"] is False

        assert ap.perp_ledger.load()["trades_count"] == 0

        # 3. DRY_RUN active evaluation at Sunday 18:06 ET (for Monday) + consecutive-tick Idempotency at Monday 09:36 ET
        sun_1806_utc = datetime.datetime(
            prev_sun.year, prev_sun.month, prev_sun.day, 18, 6, tzinfo=ny_tz
        ).astimezone(datetime.timezone.utc)
        tick1_dry = ap.run_once_sync(now_utc=sun_1806_utc)
        assert tick1_dry["entry_evaluated"] is True
        assert any(pre_autopilot_calls), "PRE_AUTOPILOT price sync guard must run before evaluation"
        perp_out1 = tick1_dry["timeframes"]["perp"]
        assert perp_out1["ticker"] == "KXAMZNPERP"
        assert perp_out1["active_date"] == week_mon.isoformat()
        assert perp_out1["target_leverage"] <= 2.5

        if perp_out1["target_leverage"] > 0:
            assert perp_out1["executed"] is True
            expected_abs_contracts = round((100.0 * float(perp_out1["target_leverage"])) / 5.0, 2)
            assert abs(abs(float(perp_out1["target_contracts"])) - expected_abs_contracts) < 1e-6
            assert ap.perp_ledger.load()["trades_count"] == 1

            # Verify Tab 5 trade journal recorded the KXAMZNPERP execution
            reps = client.get("/api/reports/daily").json()["reports"]
            assert len(reps) >= 1
            assert reps[0]["series_ticker"] == "KXAMZNPERP"
            assert reps[0]["strategy_id"] == "KXAMZNPERP_WEEKLY_32_PLAYBOOK_V1"

        # Consecutive tick on Monday 09:36 ET morning check -> ZERO duplicate trades!
        mon_0936_utc = datetime.datetime(
            week_mon.year, week_mon.month, week_mon.day, 9, 36, tzinfo=ny_tz
        ).astimezone(datetime.timezone.utc)
        trades_before_tick2 = ap.perp_ledger.load()["trades_count"]
        tick2_dry = ap.run_once_sync(now_utc=mon_0936_utc)
        assert tick2_dry["entry_evaluated"] is True
        assert tick2_dry["timeframes"]["perp"]["executed"] is False
        assert tick2_dry["timeframes"]["perp"]["action"] in ("HOLD", "HOLD_ALIGNED")
        assert ap.perp_ledger.load()["trades_count"] == trades_before_tick2

        # Verify unified /api/autopilot/status telemetry after scheduler tick
        st_after = client.get("/api/autopilot/status").json()
        pt = st_after["perp_telemetry"]
        assert st_after["active_ticker"] == "KXAMZNPERP"
        assert pt["ticker"] == "KXAMZNPERP"
        assert pt["pattern_code"] == perp_out1["pattern_code"]
        assert pt["category"] in ("TREND_HOLD", "BLOCK_INFLECTION", "ZIGZAG_WEEKLY_OPEN")
        assert pt["next_check_et"] is not None

        # 4. LIVE mode Idempotency with pending `afp-*` resting order & isolated cancellation on target change
        live_state: Dict[str, Any] = {
            "current_contracts": 0.0,
            "raw_orders": [
                # Foreign ticker order & non-afp order MUST NEVER be returned as afp resting or canceled!
                {
                    "order_id": "ord-foreign-btc",
                    "client_order_id": "bfp-foreign-1",
                    "ticker": "KXBTCPERP",
                    "side": "bid",
                    "price": "950.0000",
                    "fill_count": "0.00",
                    "remaining_count": "5.00",
                },
                {
                    "order_id": "ord-manual-no-afp",
                    "client_order_id": "manual-order-99",
                    "ticker": "KXAMZNPERP",
                    "side": "bid",
                    "price": "4.9500",
                    "fill_count": "0.00",
                    "remaining_count": "10.00",
                },
            ],
        }
        placed_live_orders: List[Dict[str, Any]] = []
        canceled_live_order_ids: List[str] = []

        monkeypatch.setattr(
            ap.kalshi_manager,
            "get_public_status",
            lambda: {"connected": True, "env": "prod", "masked_key_id": "test****"},
        )

        def _fake_fetch_perp_account_state() -> Dict[str, Any]:
            # Mimics KalshiTradingManager.fetch_perp_account_state strict afp + KXAMZNPERP filter
            from backend.asset_config import has_amzn_afp_client_order_id, is_amzn_perp_ticker

            filtered_resting = [
                o
                for o in live_state["raw_orders"]
                if is_amzn_perp_ticker(o.get("ticker")) and has_amzn_afp_client_order_id(o.get("client_order_id"))
            ]
            return {
                "connected": True,
                "margin_enabled": True,
                "ticker": "KXAMZNPERP",
                "settled_funds_usd": 1000.0,
                "account_equity_usd": 1000.0,
                "available_balance_usd": 1000.0,
                "current_contracts": float(live_state["current_contracts"]),
                "entry_contract_price": 5.0,
                "unrealized_pnl_usd": 0.0,
                "margin_used_usd": 0.0,
                "resting_orders": filtered_resting,
                "error": None,
            }

        def _fake_place_perp_maker_first_order(*, side: str, count: float, snapshot: Any = None, client_order_id: Any = None) -> Dict[str, Any]:
            oid = f"ord-afp-{len(placed_live_orders) + 1}"
            cid = client_order_id or f"afp-perp-test-{len(placed_live_orders) + 1}"
            rec = {
                "order_id": oid,
                "client_order_id": cid,
                "ticker": "KXAMZNPERP",
                "side": side,
                "price": "4.9990" if side == "bid" else "5.0010",
                "fill_count": "0.00",
                "remaining_count": f"{count:.2f}",
            }
            placed_live_orders.append(rec)
            live_state["raw_orders"].append(rec)
            return {
                "ok": True,
                "execution_style": "MAKER_POST_ONLY",
                "request_payload": {"ticker": "KXAMZNPERP", "side": side, "count": f"{count:.2f}", "client_order_id": cid},
                "kalshi_response": {"order": rec},
            }

        def _fake_cancel_perp_order(order_id: str) -> Dict[str, Any]:
            target_ord = next((o for o in live_state["raw_orders"] if o["order_id"] == order_id), None)
            assert target_ord is not None, f"Order {order_id} not found"
            assert target_ord["ticker"] == "KXAMZNPERP", "Attempted to cancel non-KXAMZNPERP order!"
            assert str(target_ord["client_order_id"]).startswith("afp"), "Attempted to cancel non-afp order!"
            canceled_live_order_ids.append(order_id)
            live_state["raw_orders"] = [o for o in live_state["raw_orders"] if o["order_id"] != order_id]
            return {"ok": True, "canceled_order_id": order_id}

        monkeypatch.setattr(ap.kalshi_manager, "fetch_perp_account_state", _fake_fetch_perp_account_state)
        monkeypatch.setattr(ap.kalshi_manager, "place_perp_maker_first_order", _fake_place_perp_maker_first_order)
        monkeypatch.setattr(ap.kalshi_manager, "cancel_perp_order", _fake_cancel_perp_order)

        client.post(
            "/api/autopilot/config",
            json={
                "enabled": True,
                "execution_mode": "LIVE",
                "perp_base_budget_usd": 100.0,
            },
        )

        # LIVE Tick 1 (Monday 10:00 ET): submits 1 Maker-First `afp-*` resting order on KXAMZNPERP
        mon_1000_utc = datetime.datetime(
            week_mon.year, week_mon.month, week_mon.day, 10, 0, tzinfo=ny_tz
        ).astimezone(datetime.timezone.utc)
        live_tick1 = ap.run_once_sync(now_utc=mon_1000_utc)
        assert live_tick1["timeframes"]["perp"]["executed"] is True
        assert len(placed_live_orders) == 1
        assert canceled_live_order_ids == []

        # LIVE Tick 2 (Monday 10:05 ET while `ord-afp-1` is still resting on KXAMZNPERP for the exact same target):
        # MUST NOT cancel or place a duplicate order!
        mon_1005_utc = datetime.datetime(
            week_mon.year, week_mon.month, week_mon.day, 10, 5, tzinfo=ny_tz
        ).astimezone(datetime.timezone.utc)
        live_tick2 = ap.run_once_sync(now_utc=mon_1005_utc)
        assert live_tick2["timeframes"]["perp"]["executed"] is False
        assert live_tick2["timeframes"]["perp"]["action"] == "HOLD_RESTING_TARGET_PENDING"
        assert len(placed_live_orders) == 1
        assert canceled_live_order_ids == []

        # LIVE Tick 3: Target changes (base budget updated $100 -> $200):
        # MUST cancel ONLY `ord-afp-1` (leaving `ord-foreign-btc` and `ord-manual-no-afp` untouched!) and place `ord-afp-2`
        client.post("/api/autopilot/config", json={"perp_base_budget_usd": 200.0})
        mon_1010_utc = datetime.datetime(
            week_mon.year, week_mon.month, week_mon.day, 10, 10, tzinfo=ny_tz
        ).astimezone(datetime.timezone.utc)
        live_tick3 = ap.run_once_sync(now_utc=mon_1010_utc)
        assert live_tick3["timeframes"]["perp"]["executed"] is True
        assert canceled_live_order_ids == ["ord-afp-1"]
        assert len(placed_live_orders) == 2
        remaining_ids = {o["order_id"] for o in live_state["raw_orders"]}
        assert "ord-foreign-btc" in remaining_ids
        assert "ord-manual-no-afp" in remaining_ids
        assert "ord-afp-2" in remaining_ids




