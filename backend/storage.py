"""Persistent profile, dataset Parquet path, and Priority Formula Bank storage manager."""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .asset_config import (
    ASSET_CODE,
    DAILY_SERIES_TICKER,
    DEFAULT_GOOGLE_SHEET_URL,
    DEFAULT_PROFILE_ID,
    DEFAULT_PROFILE_NAME,
    DEFAULT_SHEET_TAB,
    FORBIDDEN_FOREIGN_SERIES_PREFIXES,
    WEEKLY_SERIES_TICKER,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SEEDS_DIR = PROJECT_ROOT / "seeds"


def resolve_data_dir() -> Path:
    """
    Use DATA_DIR env var if set, else /app/data when running in container (/app writable),
    else <PROJECT_ROOT>/data for local dev/pytest.
    """
    env_dir = os.environ.get("DATA_DIR", "").strip()
    if env_dir:
        p = Path(env_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p
    app_dir = Path("/app")
    if app_dir.exists() and os.access(app_dir, os.W_OK):
        p = app_dir / "data"
        p.mkdir(parents=True, exist_ok=True)
        return p
    p = PROJECT_ROOT / "data"
    p.mkdir(parents=True, exist_ok=True)
    return p


DEFAULT_AMZN_PROFILE: Dict[str, Any] = {
    "id": DEFAULT_PROFILE_ID,
    "name": DEFAULT_PROFILE_NAME,
    "symbol": ASSET_CODE,
    "spreadsheet_url": DEFAULT_GOOGLE_SHEET_URL,
    "spreadsheet_id": "",
    "sheet_tab": DEFAULT_SHEET_TAB,
    "gid": None,
    "kalshi_daily_series": DAILY_SERIES_TICKER,
    "kalshi_weekly_series": WEEKLY_SERIES_TICKER,
    "is_default": True,
    "created_at": "2026-12-25T00:00:00+00:00",
    "last_synced_at": None,
    "last_sync_source": None,
}


# Priority Formula Bank baseline rules for 94-Column Amazon (AMZN) dataset (ready for direct .xlsx upload & optimizer)
DEFAULT_SAVED_FORMULAS: List[Dict[str, Any]] = [
    {
        "id": "amzn-prio-1",
        "priority": 1,
        "name": "اولویت ۱ · قفل نزولی هوا-خاک و ۲ سیاره برگشتی",
        "description": "ELE-PRIM-2 = 5 AIR + ELE-PRIM-4 = 9 EARTH + Retro_Count = 2",
        "enabled": True,
        "expected_dir": "DOWN",
        "filters": [
            {"col_key": "ELE-PRIM-2", "mode": "categorical", "values": ["5 AIR"], "negate": False, "enabled": True},
            {"col_key": "ELE-PRIM-4", "mode": "categorical", "values": ["9 EARTH"], "negate": False, "enabled": True},
            {"col_key": "Retro_Count", "mode": "categorical", "values": ["2"], "negate": False, "enabled": True},
        ],
        "created_at": "2026-12-25T00:00:00+00:00",
    },
    {
        "id": "amzn-prio-2",
        "priority": 2,
        "name": "اولویت ۲ · جهش صعودی آتش اولیه ۶ و زوایای سخت",
        "description": "ELE-PRIM-1 = 6 FIRE + Hard_Soft_Regime = HARD_DOMINANT + Venus_Pol = -",
        "enabled": True,
        "expected_dir": "UP",
        "filters": [
            {"col_key": "ELE-PRIM-1", "mode": "categorical", "values": ["6 FIRE"], "negate": False, "enabled": True},
            {"col_key": "Hard_Soft_Regime", "mode": "categorical", "values": ["HARD_DOMINANT"], "negate": False, "enabled": True},
            {"col_key": "Venus_Pol", "mode": "categorical", "values": ["-"], "negate": False, "enabled": True},
        ],
        "created_at": "2026-12-25T00:00:00+00:00",
    },
    {
        "id": "amzn-prio-3",
        "priority": 3,
        "name": "اولویت ۳ · صعودی خاک نهایی ۲ و کانال C منفی متعادل",
        "description": "ELE-FINAL-4 = 2 EARTH + Channel_C_Sign = - + Hard_Soft_Regime = BALANCED",
        "enabled": True,
        "expected_dir": "UP",
        "filters": [
            {"col_key": "ELE-FINAL-4", "mode": "categorical", "values": ["2 EARTH"], "negate": False, "enabled": True},
            {"col_key": "Channel_C_Sign", "mode": "categorical", "values": ["-"], "negate": False, "enabled": True},
            {"col_key": "Hard_Soft_Regime", "mode": "categorical", "values": ["BALANCED"], "negate": False, "enabled": True},
        ],
        "created_at": "2026-12-25T00:00:00+00:00",
    },
    {
        "id": "amzn-prio-4",
        "priority": 4,
        "name": "اولویت ۴ · صعودی سه‌شنبه متعادل با ۳ برگشتی",
        "description": "Weekday = TUE + Fast5_Polarity = BALANCED + Retro_Count = 3",
        "enabled": True,
        "expected_dir": "UP",
        "filters": [
            {"col_key": "Weekday", "mode": "categorical", "values": ["TUE"], "negate": False, "enabled": True},
            {"col_key": "Fast5_Polarity", "mode": "categorical", "values": ["BALANCED"], "negate": False, "enabled": True},
            {"col_key": "Retro_Count", "mode": "categorical", "values": ["3"], "negate": False, "enabled": True},
        ],
        "created_at": "2026-12-25T00:00:00+00:00",
    },
    {
        "id": "amzn-prio-5",
        "priority": 5,
        "name": "اولویت ۵ · صعودی حاکم خاکی و قدرت نجومی EXTREME",
        "description": "ELE-PRIM-4 = 5 EARTH + Ruler_Elem = Earth + Astro_Power_Tier = EXTREME",
        "enabled": True,
        "expected_dir": "UP",
        "filters": [
            {"col_key": "ELE-PRIM-4", "mode": "categorical", "values": ["5 EARTH"], "negate": False, "enabled": True},
            {"col_key": "Ruler_Elem", "mode": "categorical", "values": ["Earth"], "negate": False, "enabled": True},
            {"col_key": "Astro_Power_Tier", "mode": "categorical", "values": ["EXTREME"], "negate": False, "enabled": True},
        ],
        "created_at": "2026-12-25T00:00:00+00:00",
    },
    {
        "id": "amzn-prio-6",
        "priority": 6,
        "name": "اولویت ۶ · صعودی پنج‌شنبه خاک ۳ و آتش دوم",
        "description": "Weekday = THU + ELE-FINAL-4 = 3 EARTH + Dom_Elem_2 = Fire",
        "enabled": True,
        "expected_dir": "UP",
        "filters": [
            {"col_key": "Weekday", "mode": "categorical", "values": ["THU"], "negate": False, "enabled": True},
            {"col_key": "ELE-FINAL-4", "mode": "categorical", "values": ["3 EARTH"], "negate": False, "enabled": True},
            {"col_key": "Dom_Elem_2", "mode": "categorical", "values": ["Fire"], "negate": False, "enabled": True},
        ],
        "created_at": "2026-12-25T00:00:00+00:00",
    },
    {
        "id": "amzn-prio-7",
        "priority": 7,
        "name": "اولویت ۷ · نزولی هم‌عنصر ۴ با ۵ سیاره سریع هوایی",
        "description": "Same_Count = 4 + Hard_Soft_Regime = BALANCED + Fast5_Dom_Elem = Air",
        "enabled": True,
        "expected_dir": "DOWN",
        "filters": [
            {"col_key": "Same_Count", "mode": "categorical", "values": ["4"], "negate": False, "enabled": True},
            {"col_key": "Hard_Soft_Regime", "mode": "categorical", "values": ["BALANCED"], "negate": False, "enabled": True},
            {"col_key": "Fast5_Dom_Elem", "mode": "categorical", "values": ["Air"], "negate": False, "enabled": True},
        ],
        "created_at": "2026-12-25T00:00:00+00:00",
    },
    {
        "id": "amzn-prio-8",
        "priority": 8,
        "name": "اولویت ۸ · نزولی خلأ آب و آتش با خاک اولیه ۹",
        "description": "ELE-P-3 = 0 WATER + ELE-FINAL-1 = 0 FIRE + ELE-PRIM-4 = 9 EARTH",
        "enabled": True,
        "expected_dir": "DOWN",
        "filters": [
            {"col_key": "ELE-P-3", "mode": "categorical", "values": ["0 WATER"], "negate": False, "enabled": True},
            {"col_key": "ELE-FINAL-1", "mode": "categorical", "values": ["0 FIRE"], "negate": False, "enabled": True},
            {"col_key": "ELE-PRIM-4", "mode": "categorical", "values": ["9 EARTH"], "negate": False, "enabled": True},
        ],
        "created_at": "2026-12-25T00:00:00+00:00",
    },
]


class StorageManager:
    """Manages persistent JSON configs and Parquet dataset files under DATA_DIR (/app/data)."""

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        self._lock = threading.RLock()
        self.data_dir = data_dir or resolve_data_dir()
        self.datasets_dir = self.data_dir / "datasets"
        self.profiles_file = self.data_dir / "profiles.json"
        self.formulas_file = self.data_dir / "saved_formulas.json"
        self.chains_file = self.data_dir / "priority_chains.json"
        self.ensure_initialized()

    def ensure_initialized(self) -> None:
        with self._lock:
            self.datasets_dir.mkdir(parents=True, exist_ok=True)

            # Auto-upgrade or auto-repair any uploaded Amazon (AMZN) Parquet files in datasets_dir
            # (rebuilds numeric split-adjusted 2012-2017 n89/n90 prices & WEEKLY settlement from preserved s01..s94)
            for pq_file in self.datasets_dir.glob("*.parquet"):
                try:
                    from .weekly_aggregator import ensure_parquet_price_and_weekly_repaired
                    ensure_parquet_price_and_weekly_repaired(pq_file)
                except Exception:
                    continue

            # Seed profiles.json with clean AMZN profile (empty spreadsheet_url — never syncs foreign sheets!)
            if not self.profiles_file.exists():
                self._write_json_atomic(
                    self.profiles_file,
                    {
                        "active_profile_id": DEFAULT_PROFILE_ID,
                        "profiles": [DEFAULT_AMZN_PROFILE],
                    },
                )

            # Seed saved_formulas.json
            if not self.formulas_file.exists():
                seed_formulas_path = SEEDS_DIR / "saved_formulas.json"
                if seed_formulas_path.exists():
                    shutil.copy2(seed_formulas_path, self.formulas_file)
                else:
                    self._write_json_atomic(self.formulas_file, DEFAULT_SAVED_FORMULAS)

            # Seed or auto-upgrade priority_chains.json (preserving 100% of discovery slots & user custom-* chains!)
            from .smart_narrowing import (
                ALL_DISCOVERY_SLOT_IDS,
                DEFAULT_PRIORITY_CHAINS,
                DEFAULT_WEEKLY_PRIORITY_CHAINS,
                ENSEMBLE_SPECS_BY_ID,
                PRIORITY_CHAINS_SCHEMA_VERSION,
            )

            if not self.chains_file.exists():
                seeded = self._normalize_and_order_chains([])
                self._write_json_atomic(
                    self.chains_file,
                    {
                        "schema_version": PRIORITY_CHAINS_SCHEMA_VERSION,
                        "active_chain_id": DEFAULT_PRIORITY_CHAINS[0]["id"],
                        "active_weekly_chain_id": DEFAULT_WEEKLY_PRIORITY_CHAINS[0]["id"],
                        "chains": seeded,
                    },
                )
            else:
                try:
                    with open(self.chains_file, "r", encoding="utf-8") as f:
                        c_state = json.load(f)
                    cur_ver = int(c_state.get("schema_version", 1))
                    raw_chains = c_state.get("chains") or []
                    existing_ids = {str(c.get("id") or "") for c in raw_chains}
                    missing_disc = set(ALL_DISCOVERY_SLOT_IDS.keys()) - existing_ids
                    if cur_ver < PRIORITY_CHAINS_SCHEMA_VERSION or missing_disc:
                        merged = self._normalize_and_order_chains(raw_chains)
                        valid_daily_ids = {
                            c["id"] for c in merged if c.get("timeframe") == "daily"
                        } | {
                            eid for eid, esp in ENSEMBLE_SPECS_BY_ID.items() if esp["timeframe"] == "daily"
                        }
                        valid_weekly_ids = {
                            c["id"] for c in merged if c.get("timeframe") == "weekly"
                        } | {
                            eid for eid, esp in ENSEMBLE_SPECS_BY_ID.items() if esp["timeframe"] == "weekly"
                        }
                        prev_daily_active = self.resolve_chain_alias(c_state.get("active_chain_id")) or ""
                        if prev_daily_active not in valid_daily_ids:
                            prev_daily_active = DEFAULT_PRIORITY_CHAINS[0]["id"]
                        prev_weekly_active = self.resolve_chain_alias(c_state.get("active_weekly_chain_id")) or ""
                        if prev_weekly_active not in valid_weekly_ids:
                            prev_weekly_active = DEFAULT_WEEKLY_PRIORITY_CHAINS[0]["id"]

                        self._write_json_atomic(
                            self.chains_file,
                            {
                                "schema_version": PRIORITY_CHAINS_SCHEMA_VERSION,
                                "active_chain_id": prev_daily_active,
                                "active_weekly_chain_id": prev_weekly_active,
                                "chains": merged,
                            },
                        )
                except json.JSONDecodeError:
                    try:
                        shutil.copy2(self.chains_file, self.chains_file.with_suffix(".corrupt.bak"))
                    except OSError:
                        pass
                    seeded = self._normalize_and_order_chains([])
                    self._write_json_atomic(
                        self.chains_file,
                        {
                            "schema_version": PRIORITY_CHAINS_SCHEMA_VERSION,
                            "active_chain_id": DEFAULT_PRIORITY_CHAINS[0]["id"],
                            "active_weekly_chain_id": DEFAULT_WEEKLY_PRIORITY_CHAINS[0]["id"],
                            "chains": seeded,
                        },
                    )

    @staticmethod
    def _write_json_atomic(target: Path, data: Any) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_name: Optional[str] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(target.parent),
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as tf:
                tmp_name = tf.name
                json.dump(data, tf, ensure_ascii=False, indent=2)
                tf.flush()
                os.fsync(tf.fileno())
            os.replace(tmp_name, target)
            try:
                dir_fd = os.open(str(target.parent), os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
        except Exception:
            if tmp_name and os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
            raise

    def parquet_path(self, profile_id: str) -> Path:
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", profile_id.strip().lower())
        return self.datasets_dir / f"{safe_id}.parquet"

    # ---- Profiles ----
    def load_profiles_state(self) -> Dict[str, Any]:
        self.ensure_initialized()
        with open(self.profiles_file, "r", encoding="utf-8") as f:
            state = json.load(f)
        profiles = state.get("profiles") or [DEFAULT_AMZN_PROFILE]
        active_id = state.get("active_profile_id") or profiles[0]["id"]
        if not any(p["id"] == active_id for p in profiles):
            active_id = profiles[0]["id"]
        for p in profiles:
            p["has_parquet"] = self.parquet_path(p["id"]).exists()
            cur_d = str(p.get("kalshi_daily_series") or "").strip().upper()
            cur_w = str(p.get("kalshi_weekly_series") or "").strip().upper()
            if not cur_d or any(cur_d.startswith(fb) for fb in FORBIDDEN_FOREIGN_SERIES_PREFIXES):
                p["kalshi_daily_series"] = DAILY_SERIES_TICKER
            if not cur_w or any(cur_w.startswith(fb) for fb in FORBIDDEN_FOREIGN_SERIES_PREFIXES):
                p["kalshi_weekly_series"] = WEEKLY_SERIES_TICKER
        return {"active_profile_id": active_id, "profiles": profiles}

    def get_profile(self, profile_id: Optional[str] = None) -> Dict[str, Any]:
        state = self.load_profiles_state()
        pid = profile_id or state["active_profile_id"]
        for p in state["profiles"]:
            if p["id"] == pid:
                return p
        raise KeyError(f"پروفایل داده '{pid}' یافت نشد.")

    def set_active_profile(self, profile_id: str) -> Dict[str, Any]:
        state = self.load_profiles_state()
        if not any(p["id"] == profile_id for p in state["profiles"]):
            raise KeyError(f"پروفایل داده '{profile_id}' وجود ندارد.")
        state["active_profile_id"] = profile_id
        self._write_json_atomic(self.profiles_file, state)
        return self.load_profiles_state()

    def upsert_profile(
        self,
        name: str,
        spreadsheet_url: str = "",
        sheet_tab: str = "",
        profile_id: Optional[str] = None,
        symbol: Optional[str] = None,
        gid: Optional[str] = None,
        kalshi_daily_series: Optional[str] = None,
        kalshi_weekly_series: Optional[str] = None,
    ) -> Dict[str, Any]:
        from .ingestion import parse_spreadsheet_id_and_gid

        clean_url = (spreadsheet_url or "").strip()
        if clean_url:
            spreadsheet_id, resolved_gid = parse_spreadsheet_id_and_gid(clean_url, gid)
        else:
            spreadsheet_id, resolved_gid = "", (gid.strip() if gid else None)

        for cand_series in (kalshi_daily_series, kalshi_weekly_series):
            if cand_series:
                cs_up = cand_series.strip().upper()
                if any(cs_up.startswith(fb) for fb in FORBIDDEN_FOREIGN_SERIES_PREFIXES):
                    raise ValueError(
                        f"در سرویس آمازون (AMZN) استفاده از سری‌های دارایی‌های دیگر ({cs_up}) به دلیل ایزولاسیون اکانت مشترک کالشی مجاز نیست."
                    )

        state = self.load_profiles_state()
        profiles = state["profiles"]

        if profile_id:
            slug = re.sub(r"[^a-zA-Z0-9_-]", "_", profile_id.strip().lower())
        else:
            base = re.sub(r"[^a-zA-Z0-9]+", "_", (symbol or name).strip().lower()).strip("_") or "dataset"
            slug = base
            counter = 2
            while any(p["id"] == slug for p in profiles):
                slug = f"{base}_{counter}"
                counter += 1

        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        existing = next((p for p in profiles if p["id"] == slug), None)
        sym_clean = (symbol or (existing.get("symbol") if existing else None) or ASSET_CODE).strip()
        default_daily = DAILY_SERIES_TICKER
        default_weekly = WEEKLY_SERIES_TICKER

        if existing:
            existing["name"] = name.strip()
            existing["symbol"] = sym_clean
            existing["spreadsheet_url"] = clean_url
            existing["spreadsheet_id"] = spreadsheet_id
            existing["sheet_tab"] = (sheet_tab or "").strip()
            existing["gid"] = resolved_gid
            if kalshi_daily_series is not None:
                existing["kalshi_daily_series"] = kalshi_daily_series.strip().upper() or default_daily
            if kalshi_weekly_series is not None:
                existing["kalshi_weekly_series"] = kalshi_weekly_series.strip().upper() or default_weekly
        else:
            existing = {
                "id": slug,
                "name": name.strip(),
                "symbol": sym_clean,
                "spreadsheet_url": clean_url,
                "spreadsheet_id": spreadsheet_id,
                "sheet_tab": (sheet_tab or "").strip(),
                "gid": resolved_gid,
                "kalshi_daily_series": (kalshi_daily_series or default_daily).strip().upper(),
                "kalshi_weekly_series": (kalshi_weekly_series or default_weekly).strip().upper(),
                "is_default": slug == DEFAULT_PROFILE_ID,
                "created_at": now_iso,
                "last_synced_at": None,
                "last_sync_source": None,
            }
            profiles.append(existing)

        state["active_profile_id"] = slug
        self._write_json_atomic(self.profiles_file, state)
        existing["has_parquet"] = self.parquet_path(slug).exists()
        return existing

    def update_profile_sync_meta(self, profile_id: str, source: str) -> None:
        state = self.load_profiles_state()
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        for p in state["profiles"]:
            if p["id"] == profile_id:
                p["last_synced_at"] = now_iso
                p["last_sync_source"] = source
                break
        self._write_json_atomic(self.profiles_file, state)

    def delete_profile(self, profile_id: str) -> Dict[str, Any]:
        if profile_id == DEFAULT_PROFILE_ID:
            raise ValueError("پروفایل پیش‌فرض AMZN قابل حذف نیست.")
        state = self.load_profiles_state()
        state["profiles"] = [p for p in state["profiles"] if p["id"] != profile_id]
        if state["active_profile_id"] == profile_id:
            state["active_profile_id"] = DEFAULT_PROFILE_ID
        self._write_json_atomic(self.profiles_file, state)
        pq_path = self.parquet_path(profile_id)
        if pq_path.exists():
            pq_path.unlink()
        return self.load_profiles_state()

    # ---- Priority Formula Bank ----
    def load_formulas(self) -> List[Dict[str, Any]]:
        self.ensure_initialized()
        with open(self.formulas_file, "r", encoding="utf-8") as f:
            items = json.load(f)
        items.sort(key=lambda x: int(x.get("priority", 999)))
        for idx, item in enumerate(items, start=1):
            item["priority"] = idx
        return items

    def save_formulas(self, formulas: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        for idx, item in enumerate(formulas, start=1):
            item["priority"] = idx
        self._write_json_atomic(self.formulas_file, formulas)
        return formulas

    def add_formula(
        self,
        name: str,
        filters: List[Dict[str, Any]],
        description: str = "",
        expected_dir: Optional[str] = None,
    ) -> Dict[str, Any]:
        formulas = self.load_formulas()
        new_item = {
            "id": f"formula-{uuid.uuid4().hex[:8]}",
            "priority": len(formulas) + 1,
            "name": name.strip() or f"فرمول اولویت {len(formulas) + 1}",
            "description": description.strip(),
            "enabled": True,
            "expected_dir": expected_dir,
            "filters": filters,
            "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        formulas.append(new_item)
        self.save_formulas(formulas)
        return new_item

    def update_formula(self, formula_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
        formulas = self.load_formulas()
        target = next((f for f in formulas if f["id"] == formula_id), None)
        if not target:
            raise KeyError(f"فرمول '{formula_id}' یافت نشد.")
        for k in ("name", "description", "enabled", "expected_dir", "filters"):
            if k in patch and patch[k] is not None:
                target[k] = patch[k]
        self.save_formulas(formulas)
        return target

    def delete_formula(self, formula_id: str) -> List[Dict[str, Any]]:
        formulas = [f for f in self.load_formulas() if f["id"] != formula_id]
        return self.save_formulas(formulas)

    def reorder_formulas(self, ordered_ids: List[str]) -> List[Dict[str, Any]]:
        formulas = self.load_formulas()
        by_id = {f["id"]: f for f in formulas}
        reordered: List[Dict[str, Any]] = []
        for fid in ordered_ids:
            if fid in by_id:
                reordered.append(by_id.pop(fid))
        for remaining in formulas:
            if remaining["id"] in by_id:
                reordered.append(remaining)
        return self.save_formulas(reordered)

    def reset_default_formulas(self) -> List[Dict[str, Any]]:
        import copy
        return self.save_formulas(copy.deepcopy(DEFAULT_SAVED_FORMULAS))

    # ---- Smart Priority Chains (Isolated by timeframe: 'daily' | 'weekly', with Locked Built-ins & Discovery Slots 1 & 2) ----
    @staticmethod
    def resolve_chain_alias(raw_id: Optional[str], timeframe: Optional[str] = None) -> Optional[str]:
        if raw_id is None:
            return None
        clean = str(raw_id).strip()
        if not clean:
            return None
        up = clean.upper().replace("_", "-")
        is_wk = str(timeframe or "daily").strip().lower() == "weekly"
        alias_map = {
            "DISC-1": "weekly_discovery_1" if is_wk else "daily_discovery_1",
            "DISCOVERY-1": "weekly_discovery_1" if is_wk else "daily_discovery_1",
            "DISC-2": "weekly_discovery_2" if is_wk else "daily_discovery_2",
            "DISCOVERY-2": "weekly_discovery_2" if is_wk else "daily_discovery_2",
            "DAILY-DISC-1": "daily_discovery_1",
            "DAILY-DISCOVERY-1": "daily_discovery_1",
            "DAILY-DISC-2": "daily_discovery_2",
            "DAILY-DISCOVERY-2": "daily_discovery_2",
            "WEEKLY-DISC-1": "weekly_discovery_1",
            "WEEKLY-DISCOVERY-1": "weekly_discovery_1",
            "WEEKLY-DISC-2": "weekly_discovery_2",
            "WEEKLY-DISCOVERY-2": "weekly_discovery_2",
            "ENS-BASE3-UNION": "ens_base3_union",
            "ENS-BASE3-ALIGNED": "ens_base3_aligned",
            "ENS-REF3-UNION": "ens_ref3_union",
            "ENS-REF3-ALIGNED": "ens_ref3_aligned",
            "ENS-BASE5-UNION": "ens_base5_union",
            "ENS-BASE5-ALIGNED": "ens_base5_aligned",
            "W-ENS-BASE3-UNION": "weekly_ens_base3_union",
            "W-ENS-BASE3-ALIGNED": "weekly_ens_base3_aligned",
            "W-ENS-REF3-UNION": "weekly_ens_ref3_union",
            "W-ENS-REF3-ALIGNED": "weekly_ens_ref3_aligned",
            "W-ENS-BASE5-UNION": "weekly_ens_base5_union",
            "W-ENS-BASE5-ALIGNED": "weekly_ens_base5_aligned",
        }
        return alias_map.get(up, clean)

    @staticmethod
    def _resolve_min_rows(
        min_rows_val: Optional[Any],
        min_samples_val: Optional[Any],
        fallback: int,
    ) -> int:
        for candidate in (min_rows_val, min_samples_val):
            if candidate is not None:
                try:
                    return max(1, int(candidate))
                except (TypeError, ValueError):
                    continue
        return max(1, int(fallback))

    @staticmethod
    def _normalize_step_dicts(raw_steps: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for s in raw_steps or []:
            if not isinstance(s, dict):
                continue
            col_key = str(s.get("col_key") or "").strip()
            if not col_key:
                continue
            try:
                tol = max(0.0, float(s.get("tolerance") or 0.0))
            except (TypeError, ValueError):
                tol = 0.0
            raw_mode = str(s.get("mode") or "").strip().lower()
            if raw_mode in ("exact", "range"):
                mode = raw_mode
            else:
                mode = "range" if tol > 0.0 else "exact"
            if mode == "exact":
                tol = 0.0
            step_item: Dict[str, Any] = {
                "col_key": col_key,
                "mode": mode,
                "tolerance": tol,
                "enabled": bool(s.get("enabled", True)),
            }
            if s.get("label") is not None:
                step_item["label"] = s.get("label")
            out.append(step_item)
        return out

    @classmethod
    def _attach_min_rows_parity(cls, chain_dict: Dict[str, Any], tf: str) -> Dict[str, Any]:
        default_min = 4 if tf == "weekly" else 5
        resolved_min = cls._resolve_min_rows(
            chain_dict.get("min_rows"),
            chain_dict.get("min_samples"),
            default_min,
        )
        chain_dict["min_samples"] = resolved_min
        chain_dict["min_rows"] = resolved_min
        return chain_dict

    @classmethod
    def _normalize_and_order_chains(cls, raw_chains: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        import copy
        from .smart_narrowing import (
            ALL_BUILTIN_CHAIN_IDS,
            ALL_DISCOVERY_SLOT_IDS,
            ALL_ENSEMBLE_CHAIN_IDS,
            DEFAULT_PRIORITY_CHAINS,
            DEFAULT_WEEKLY_PRIORITY_CHAINS,
            DISCOVERY_SLOT_SPECS,
            build_default_discovery_slot,
            build_discovery_slot_title,
            build_empty_discovery_slot,
        )

        disc_by_id: Dict[str, Dict[str, Any]] = {}
        custom_daily: List[Dict[str, Any]] = []
        custom_weekly: List[Dict[str, Any]] = []
        seen_custom: set[str] = set()

        for ch in raw_chains or []:
            c_copy = copy.deepcopy(ch)
            cid = cls.resolve_chain_alias(c_copy.get("id")) or ""
            if not cid or cid in ALL_BUILTIN_CHAIN_IDS or cid in ALL_ENSEMBLE_CHAIN_IDS or c_copy.get("is_ensemble"):
                # Built-ins and virtual ensembles are never stored as custom chains in priority_chains.json
                continue
            if cid in ALL_DISCOVERY_SLOT_IDS:
                tf_key, slot_num, _, badge_code = ALL_DISCOVERY_SLOT_IDS[cid]
                steps_list = cls._normalize_step_dicts(c_copy.get("steps"))
                is_emp = bool(c_copy.get("is_empty", False)) or len(steps_list) == 0
                if is_emp:
                    if bool(c_copy.get("user_cleared", False)):
                        slot_dict = build_empty_discovery_slot(cid)
                    else:
                        slot_dict = build_default_discovery_slot(cid)
                    disc_by_id[cid] = cls._attach_min_rows_parity(slot_dict, tf_key)
                else:
                    slot_min = cls._resolve_min_rows(
                        c_copy.get("min_rows"),
                        c_copy.get("min_samples"),
                        4 if tf_key == "weekly" else 5,
                    )
                    disc_by_id[cid] = {
                        "id": cid,
                        "timeframe": tf_key,
                        "locked_builtin": False,
                        "is_discovery_slot": True,
                        "discovery_slot": slot_num,
                        "is_empty": False,
                        "slot_type": f"discovery_{slot_num}",
                        "name": build_discovery_slot_title(cid, steps_list, c_copy.get("name")),
                        "method_badge": str(c_copy.get("method_badge") or badge_code),
                        "order_mode": str(c_copy.get("order_mode") or "priority"),
                        "min_samples": slot_min,
                        "min_rows": slot_min,
                        "max_cap": c_copy.get("max_cap"),
                        "steps": steps_list,
                    }
                continue

            if cid in seen_custom:
                continue
            seen_custom.add(cid)
            ch_tf = "weekly" if str(c_copy.get("timeframe") or "daily").strip().lower() == "weekly" else "daily"
            c_copy["id"] = cid
            c_copy["timeframe"] = ch_tf
            c_copy["locked_builtin"] = False
            c_copy["is_discovery_slot"] = False
            c_copy["is_empty"] = False
            c_copy["slot_type"] = "custom"
            c_copy["order_mode"] = str(c_copy.get("order_mode") or "priority")
            c_copy["steps"] = cls._normalize_step_dicts(c_copy.get("steps"))
            cls._attach_min_rows_parity(c_copy, ch_tf)
            if ch_tf == "weekly":
                custom_weekly.append(c_copy)
            else:
                custom_daily.append(c_copy)

        daily_out: List[Dict[str, Any]] = [
            cls._attach_min_rows_parity(c, "daily") for c in copy.deepcopy(DEFAULT_PRIORITY_CHAINS)
        ]
        for slot_id, _, _, _ in DISCOVERY_SLOT_SPECS["daily"]:
            daily_out.append(
                cls._attach_min_rows_parity(
                    disc_by_id.get(slot_id) or build_default_discovery_slot(slot_id),
                    "daily",
                )
            )
        daily_out.extend(custom_daily)

        weekly_out: List[Dict[str, Any]] = [
            cls._attach_min_rows_parity(c, "weekly") for c in copy.deepcopy(DEFAULT_WEEKLY_PRIORITY_CHAINS)
        ]
        for slot_id, _, _, _ in DISCOVERY_SLOT_SPECS["weekly"]:
            weekly_out.append(
                cls._attach_min_rows_parity(
                    disc_by_id.get(slot_id) or build_default_discovery_slot(slot_id),
                    "weekly",
                )
            )
        weekly_out.extend(custom_weekly)

        return daily_out + weekly_out

    def load_chains_state(self, timeframe: str = "daily") -> Dict[str, Any]:
        from .smart_narrowing import build_virtual_ensemble_chains

        with self._lock:
            self.ensure_initialized()
            tf = "weekly" if str(timeframe or "daily").strip().lower() == "weekly" else "daily"
            with open(self.chains_file, "r", encoding="utf-8") as f:
                state = json.load(f)

            persisted_chains = self._normalize_and_order_chains(state.get("chains") or [])
            daily_ens = [
                self._attach_min_rows_parity(c, "daily") for c in build_virtual_ensemble_chains("daily")
            ]
            weekly_ens = [
                self._attach_min_rows_parity(c, "weekly") for c in build_virtual_ensemble_chains("weekly")
            ]
            daily_chains = [c for c in persisted_chains if c["timeframe"] == "daily"] + daily_ens
            weekly_chains = [c for c in persisted_chains if c["timeframe"] == "weekly"] + weekly_ens
            all_chains = daily_chains + weekly_chains

            daily_active_id = self.resolve_chain_alias(state.get("active_chain_id")) or daily_chains[0]["id"]
            daily_active = next((c for c in daily_chains if c["id"] == daily_active_id), daily_chains[0])

            weekly_active_id = self.resolve_chain_alias(state.get("active_weekly_chain_id")) or weekly_chains[0]["id"]
            weekly_active = next((c for c in weekly_chains if c["id"] == weekly_active_id), weekly_chains[0])

            tf_chains = weekly_chains if tf == "weekly" else daily_chains
            tf_active = weekly_active if tf == "weekly" else daily_active

            return {
                "timeframe": tf,
                "active_chain_id": tf_active["id"],
                "active_daily_chain_id": daily_active["id"],
                "active_weekly_chain_id": weekly_active["id"],
                "active_chain": tf_active,
                "chains": tf_chains,
                "all_chains": all_chains,
            }

    def _verify_chains_disk_write(
        self,
        *,
        expected_daily_active: str,
        expected_weekly_active: str,
        expected_saved_chain_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Read back `/app/data/priority_chains.json` immediately after atomic `os.replace` to confirm disk persistence."""
        st_stat = self.chains_file.stat()
        with open(self.chains_file, "r", encoding="utf-8") as f:
            on_disk = json.load(f)
        disk_daily = self.resolve_chain_alias(on_disk.get("active_chain_id"))
        disk_weekly = self.resolve_chain_alias(on_disk.get("active_weekly_chain_id"))
        disk_ids = {self.resolve_chain_alias(c.get("id")) for c in (on_disk.get("chains") or [])}
        verified = (
            st_stat.st_size > 0
            and disk_daily == expected_daily_active
            and disk_weekly == expected_weekly_active
            and (
                expected_saved_chain_id is None
                or expected_saved_chain_id in disk_ids
            )
        )
        if not verified:
            raise IOError(f"تأیید نوشتن اتمیک روی دیسک ناموفق بود: {self.chains_file}")
        return {
            "persisted": True,
            "disk_verified": True,
            "chains_file": str(self.chains_file),
            "chains_file_size_bytes": int(st_stat.st_size),
            "saved_chain_id": expected_saved_chain_id,
            "saved_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }

    def save_chain_or_activate(
        self,
        chain_id: Optional[str] = None,
        active_chain_id: Optional[str] = None,
        name: Optional[str] = None,
        method_badge: Optional[str] = None,
        order_mode: Optional[str] = None,
        min_samples: Optional[int] = None,
        min_rows: Optional[int] = None,
        max_cap: Optional[int] = None,
        steps: Optional[List[Dict[str, Any]]] = None,
        reset_defaults: bool = False,
        delete_chain_id: Optional[str] = None,
        timeframe: str = "daily",
    ) -> Dict[str, Any]:
        from .smart_narrowing import (
            ALL_BUILTIN_CHAIN_IDS,
            ALL_DISCOVERY_SLOT_IDS,
            ALL_ENSEMBLE_CHAIN_IDS,
            DEFAULT_PRIORITY_CHAINS,
            DEFAULT_WEEKLY_PRIORITY_CHAINS,
            ENSEMBLE_SPECS_BY_ID,
            PRIORITY_CHAINS_SCHEMA_VERSION,
            build_discovery_slot_title,
            build_empty_discovery_slot,
        )

        with self._lock:
            tf = "weekly" if str(timeframe or "daily").strip().lower() == "weekly" else "daily"
            norm_chain_id = self.resolve_chain_alias(chain_id)
            norm_active_id = self.resolve_chain_alias(active_chain_id)
            norm_delete_id = self.resolve_chain_alias(delete_chain_id)
            eff_min_input = (
                max(1, int(min_rows))
                if min_rows is not None
                else (max(1, int(min_samples)) if min_samples is not None else None)
            )
            clean_steps = self._normalize_step_dicts(steps) if steps is not None else None

            full_state = self.load_chains_state(timeframe=tf)
            all_chains: List[Dict[str, Any]] = list(full_state["all_chains"])
            daily_active_id = full_state["active_daily_chain_id"]
            weekly_active_id = full_state["active_weekly_chain_id"]

            if reset_defaults:
                other_tf_chains = [c for c in all_chains if c.get("timeframe") != tf and not c.get("is_ensemble")]
                normalized = self._normalize_and_order_chains(other_tf_chains)
                if tf == "weekly":
                    weekly_active_id = DEFAULT_WEEKLY_PRIORITY_CHAINS[0]["id"]
                else:
                    daily_active_id = DEFAULT_PRIORITY_CHAINS[0]["id"]
                self._write_json_atomic(
                    self.chains_file,
                    {
                        "schema_version": PRIORITY_CHAINS_SCHEMA_VERSION,
                        "active_chain_id": daily_active_id,
                        "active_weekly_chain_id": weekly_active_id,
                        "chains": normalized,
                    },
                )
                disk_meta = self._verify_chains_disk_write(
                    expected_daily_active=daily_active_id,
                    expected_weekly_active=weekly_active_id,
                )
                return {**self.load_chains_state(timeframe=tf), **disk_meta}

            if norm_delete_id:
                del_id = norm_delete_id
                if del_id in ALL_BUILTIN_CHAIN_IDS or del_id in ALL_ENSEMBLE_CHAIN_IDS:
                    raise ValueError("فرمول‌های پایه و توافقی قفل هستند و قابل حذف نمی‌باشند.")

                if del_id in ALL_DISCOVERY_SLOT_IDS:
                    slot_tf, _, _, _ = ALL_DISCOVERY_SLOT_IDS[del_id]
                    all_chains = [
                        build_empty_discovery_slot(del_id) if c["id"] == del_id else c
                        for c in all_chains
                    ]
                    if slot_tf == "weekly" and weekly_active_id == del_id:
                        weekly_active_id = DEFAULT_WEEKLY_PRIORITY_CHAINS[0]["id"]
                    elif slot_tf == "daily" and daily_active_id == del_id:
                        daily_active_id = DEFAULT_PRIORITY_CHAINS[0]["id"]
                    eff_tf = slot_tf
                else:
                    target_del = next((c for c in all_chains if c["id"] == del_id), None)
                    if target_del and (target_del.get("locked_builtin") or target_del.get("is_ensemble")):
                        raise ValueError("فرمول قفل‌شده قابل حذف نمی‌باشد.")
                    eff_tf = str(target_del.get("timeframe") if target_del else tf).lower()
                    all_chains = [c for c in all_chains if c["id"] != del_id]

                normalized = self._normalize_and_order_chains(all_chains)
                rem_daily_ids = {c["id"] for c in normalized if c.get("timeframe") == "daily"} | {
                    eid for eid, esp in ENSEMBLE_SPECS_BY_ID.items() if esp["timeframe"] == "daily"
                }
                rem_weekly_ids = {c["id"] for c in normalized if c.get("timeframe") == "weekly"} | {
                    eid for eid, esp in ENSEMBLE_SPECS_BY_ID.items() if esp["timeframe"] == "weekly"
                }
                if daily_active_id not in rem_daily_ids:
                    daily_active_id = DEFAULT_PRIORITY_CHAINS[0]["id"]
                if weekly_active_id not in rem_weekly_ids:
                    weekly_active_id = DEFAULT_WEEKLY_PRIORITY_CHAINS[0]["id"]

                self._write_json_atomic(
                    self.chains_file,
                    {
                        "schema_version": PRIORITY_CHAINS_SCHEMA_VERSION,
                        "active_chain_id": daily_active_id,
                        "active_weekly_chain_id": weekly_active_id,
                        "chains": normalized,
                    },
                )
                disk_meta = self._verify_chains_disk_write(
                    expected_daily_active=daily_active_id,
                    expected_weekly_active=weekly_active_id,
                )
                return {
                    **self.load_chains_state(timeframe=eff_tf if eff_tf in ("daily", "weekly") else tf),
                    **disk_meta,
                }

            has_mutation = any(
                v is not None for v in (clean_steps, name, method_badge, eff_min_input, order_mode, max_cap)
            )
            act_only_target = norm_chain_id or norm_active_id

            # Pure activation request (no mutation fields passed)
            if act_only_target and not has_mutation:
                target_ch = next((c for c in all_chains if c["id"] == act_only_target), None)
                if target_ch is None:
                    raise KeyError(f"فرمول اولویت '{act_only_target}' یافت نشد.")
                eff_tf = "weekly" if str(target_ch.get("timeframe") or tf).lower() == "weekly" else "daily"
                if eff_tf == "weekly":
                    weekly_active_id = act_only_target
                else:
                    daily_active_id = act_only_target
                self._write_json_atomic(
                    self.chains_file,
                    {
                        "schema_version": PRIORITY_CHAINS_SCHEMA_VERSION,
                        "active_chain_id": daily_active_id,
                        "active_weekly_chain_id": weekly_active_id,
                        "chains": self._normalize_and_order_chains(all_chains),
                    },
                )
                disk_meta = self._verify_chains_disk_write(
                    expected_daily_active=daily_active_id,
                    expected_weekly_active=weekly_active_id,
                )
                return {**self.load_chains_state(timeframe=eff_tf), **disk_meta}

            # Strict lock guard: built-in base formulas & virtual ensembles can NEVER be overwritten!
            if norm_chain_id and (
                norm_chain_id in ALL_BUILTIN_CHAIN_IDS or norm_chain_id in ALL_ENSEMBLE_CHAIN_IDS
            ):
                raise ValueError(
                    "فرمول‌های پایه و توافقی قفل هستند و قابل بازنویسی نمی‌باشند؛ تغییرات را در «فرمول کشف ۱»، «فرمول کشف ۲» یا «فرمول جدید» ذخیره کنید."
                )

            # Saving into permanent Discovery Slot 1 or Discovery Slot 2
            if norm_chain_id and norm_chain_id in ALL_DISCOVERY_SLOT_IDS:
                slot_tf, slot_num, _, badge_code = ALL_DISCOVERY_SLOT_IDS[norm_chain_id]
                existing_slot = (
                    next((c for c in all_chains if c["id"] == norm_chain_id), None)
                    or build_empty_discovery_slot(norm_chain_id)
                )
                eff_steps = (
                    clean_steps
                    if clean_steps is not None
                    else self._normalize_step_dicts(existing_slot.get("steps"))
                )
                is_emp = len(eff_steps) == 0
                if is_emp:
                    updated_slot = self._attach_min_rows_parity(
                        build_empty_discovery_slot(norm_chain_id),
                        slot_tf,
                    )
                else:
                    slot_min = self._resolve_min_rows(
                        eff_min_input,
                        existing_slot.get("min_rows") if existing_slot.get("min_rows") is not None else existing_slot.get("min_samples"),
                        4 if slot_tf == "weekly" else 5,
                    )
                    updated_slot = {
                        "id": norm_chain_id,
                        "timeframe": slot_tf,
                        "locked_builtin": False,
                        "is_discovery_slot": True,
                        "discovery_slot": slot_num,
                        "is_empty": False,
                        "slot_type": f"discovery_{slot_num}",
                        "name": build_discovery_slot_title(norm_chain_id, eff_steps, name),
                        "method_badge": badge_code,
                        "order_mode": order_mode or existing_slot.get("order_mode") or "priority",
                        "min_samples": slot_min,
                        "min_rows": slot_min,
                        "max_cap": (
                            (int(max_cap) if int(max_cap) > 0 else None)
                            if max_cap is not None
                            else existing_slot.get("max_cap")
                        ),
                        "steps": eff_steps,
                    }
                all_chains = [updated_slot if c["id"] == norm_chain_id else c for c in all_chains]
                normalized = self._normalize_and_order_chains(all_chains)
                valid_tf_ids = {
                    c["id"] for c in normalized if c.get("timeframe") == slot_tf
                } | {
                    eid for eid, esp in ENSEMBLE_SPECS_BY_ID.items() if esp["timeframe"] == slot_tf
                }
                desired_active = (
                    norm_active_id
                    if (norm_active_id and norm_active_id in valid_tf_ids)
                    else norm_chain_id
                )
                if slot_tf == "weekly":
                    weekly_active_id = desired_active
                else:
                    daily_active_id = desired_active

                self._write_json_atomic(
                    self.chains_file,
                    {
                        "schema_version": PRIORITY_CHAINS_SCHEMA_VERSION,
                        "active_chain_id": daily_active_id,
                        "active_weekly_chain_id": weekly_active_id,
                        "chains": normalized,
                    },
                )
                disk_meta = self._verify_chains_disk_write(
                    expected_daily_active=daily_active_id,
                    expected_weekly_active=weekly_active_id,
                    expected_saved_chain_id=norm_chain_id,
                )
                return {**self.load_chains_state(timeframe=slot_tf), **disk_meta}

            # Updating an existing custom chain or appending a brand-new custom chain (+ فرمول جدید)
            prefix = "custom-w" if tf == "weekly" else "custom"
            cid = norm_chain_id or f"{prefix}-{uuid.uuid4().hex[:6]}"
            existing = next((c for c in all_chains if c["id"] == cid), None)
            if existing:
                if existing.get("locked_builtin"):
                    raise ValueError("فرمول پایه قفل است و قابل بازنویسی نمی‌باشد.")
                eff_tf = "weekly" if str(existing.get("timeframe") or tf).lower() == "weekly" else "daily"
                if name is not None:
                    existing["name"] = name
                if method_badge is not None:
                    existing["method_badge"] = method_badge
                if order_mode is not None:
                    existing["order_mode"] = order_mode
                if eff_min_input is not None:
                    existing["min_samples"] = int(eff_min_input)
                    existing["min_rows"] = int(eff_min_input)
                if max_cap is not None:
                    existing["max_cap"] = int(max_cap) if int(max_cap) > 0 else None
                if clean_steps is not None:
                    existing["steps"] = clean_steps
                tf = eff_tf
            else:
                same_tf_custom_count = sum(
                    1
                    for c in all_chains
                    if c.get("timeframe") == tf
                    and not c.get("locked_builtin")
                    and not c.get("is_discovery_slot")
                )
                next_disc_num = 3 + same_tf_custom_count
                eff_steps = clean_steps or []
                preview_cols = [
                    str(s.get("col_key") or "").replace("ELE-", "")
                    for s in eff_steps
                    if s.get("col_key")
                ][:4]
                preview_str = (" · " + " ← ".join(preview_cols)) if preview_cols else ""
                default_name = f"➕ فرمول کشف {next_disc_num}{preview_str}"
                default_badge = f"W-DISC-{next_disc_num}" if tf == "weekly" else f"DISC-{next_disc_num}"
                resolved_min = self._resolve_min_rows(eff_min_input, None, 4 if tf == "weekly" else 5)
                all_chains.append(
                    {
                        "id": cid,
                        "timeframe": tf,
                        "locked_builtin": False,
                        "is_discovery_slot": False,
                        "is_empty": False,
                        "slot_type": "custom",
                        "name": name or default_name,
                        "method_badge": method_badge or default_badge,
                        "order_mode": order_mode or "priority",
                        "min_samples": resolved_min,
                        "min_rows": resolved_min,
                        "max_cap": int(max_cap) if max_cap else None,
                        "steps": eff_steps,
                    }
                )

            normalized = self._normalize_and_order_chains(all_chains)
            valid_tf_ids = {
                c["id"] for c in normalized if c.get("timeframe") == tf
            } | {
                eid for eid, esp in ENSEMBLE_SPECS_BY_ID.items() if esp["timeframe"] == tf
            }
            desired_active = (
                norm_active_id if (norm_active_id and norm_active_id in valid_tf_ids) else cid
            )
            if tf == "weekly":
                weekly_active_id = desired_active
            else:
                daily_active_id = desired_active

            self._write_json_atomic(
                self.chains_file,
                {
                    "schema_version": PRIORITY_CHAINS_SCHEMA_VERSION,
                    "active_chain_id": daily_active_id,
                    "active_weekly_chain_id": weekly_active_id,
                    "chains": normalized,
                },
            )
            disk_meta = self._verify_chains_disk_write(
                expected_daily_active=daily_active_id,
                expected_weekly_active=weekly_active_id,
                expected_saved_chain_id=cid,
            )
            return {**self.load_chains_state(timeframe=tf), **disk_meta}


