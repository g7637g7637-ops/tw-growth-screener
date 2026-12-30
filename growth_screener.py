#!/usr/bin/env python3
"""Taiwan Stock Market Weekly Top 3 Future Growth Stocks Screener & Tracker (v3.1 - M1+M2+M3+G1).

Zero-dependency Python 3 standard-library engine for:
 1. scan : Bulk-scan TWSE (上市) and TPEx (上櫃) common stocks with Stage-1
           hard guardrails (active disposition/altered-trading exclusion +
           Jan/Feb Lunar New Year combined-YTD safeguard), enrich Top N
           candidates via Yahoo Finance v8 (dividend/split-adjusted OHLC +
           VCP/VPA structure) & FinMind (revenue trend, quarterly EPS/margins,
           OCF cash flow quality, 20D daily-priced institutional flows, and
           20D margin balance crowding), evaluate 4 macro liquidity indicators
           & 3-state TAIEX market regime, apply M2 low-base floor/winsorization/
           PEG lock/cyclical-peak guard, score on the 5-pillar framework,
           classify Deterministic Tier 1/2/3, enforce M1 sub-industry & 60D
           correlation cap, calibrate G1 8% hard-stop entry max, and output JSON.
 2. track : Load weekly_picks_history.json and evaluate live dividend-adjusted
            total returns, TAIEX alpha, hit rates, and invalidation warnings.
 3. record : Upsert a week's finalized Top picks into weekly_picks_history.json
             with hard assertion forbidding writes when recommended_pick_cap == 0.

v3.1 Upgrades (M1 + M2 + M3 + G1, preserving all P0/P1 v2.0/v3.0 fixes):
 - M1: Level-2 sub-industry cap (1) + Level-1 industry cap (2 with corr_60d < 0.65).
 - M2: EPS base floor max(abs(eps_prev), max(0.50, 0.01 * bvps)), TURNAROUND_BASE
       75th-percentile rank cap, growth winsorization [-50%, +150%], peg_eps lock
       [0.30, 3.00], and CYCLICAL_PEAK_WARNING (-2.0 pts, barred from Tier 1).
 - M3: Macro liquidity overlay (USD/TWD, US10Y, Foreign TX Futures Net OI, Market
       20D Margin Balance) + macro_degraded cap reduction + 3-state market_regime
       (DEFENSIVE_BEAR / CAUTIOUS_RECOVERY / BULL_TREND).
 - G1: Ledger version isolation (legacy_v1_archive.json), engine_version &
       market_regime fields, hard assertion when cap == 0, Deterministic Tiering
       (Tier 1/2/3), stop_distance_pct & compliant_entry_max (8% hard stop).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import copy
import csv
import datetime as dt
import io
import json
import logging
import math
import os
import re
import ssl
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

logger = logging.getLogger("growth_screener")

ENGINE_VERSION = "3.1"
USER_AGENT = "Mozilla/5.0"
TAIPEI_TZ = dt.timezone(dt.timedelta(hours=8))

# TWSE & MOPS OpenAPI / RWD Endpoints
TWSE_DAY_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
TWSE_PE_URL = "https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL"
TWSE_RWD_MI_INDEX_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={ymd}&type=ALLBUT0999&response=json"
TWSE_RWD_BWIBBU_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d?date={ymd}&selectType=ALL&response=json"
TWSE_MREV_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"
TWSE_EPS_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap14_L"
TWSE_INC_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci"
TWSE_CO_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
TWSE_PUNISH_URL = "https://openapi.twse.com.tw/v1/announcement/punish"
TWSE_NOTICE_URL = "https://openapi.twse.com.tw/v1/announcement/notice"
TWSE_T86_URL = "https://www.twse.com.tw/rwd/zh/fund/T86?response=json&date={ymd}&selectType=ALLBUT0999"
TWSE_MI_MARGN_URL = "https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?response=json&date={ymd}&selectType=MS"

# TPEx & MOPS OTC Endpoints
TPEX_CLOSE_URL = "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date={ymd_slash}&id=&response=json"
TPEX_PE_URL = "https://www.tpex.org.tw/www/zh-tw/afterTrading/peQryDate?date={ymd_slash}&cate=&id=&response=json"
TPEX_INST_URL = "https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?type=Daily&sect=EW&date={ymd_slash}&id=&response=json"
TPEX_DISPOSAL_URL = "https://www.tpex.org.tw/openapi/v1/tpex_disposal_information"
TPEX_WARNING_URL = "https://www.tpex.org.tw/openapi/v1/tpex_trading_warning_information"
OTC_MREV_CSV = "https://mopsfin.twse.com.tw/opendata/t187ap05_O.csv"
OTC_EPS_CSV = "https://mopsfin.twse.com.tw/opendata/t187ap14_O.csv"
OTC_INC_CSV = "https://mopsfin.twse.com.tw/opendata/t187ap06_O_ci.csv"
OTC_CO_CSV = "https://mopsfin.twse.com.tw/opendata/t187ap03_O.csv"

# Yahoo Finance & FinMind
YF_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range={rng}&interval=1d"
FINMIND_URL = "https://api.finmindtrade.com/api/v4/data?dataset={dataset}&data_id={code}&start_date={start_date}"
FINMIND_NO_ID_URL = "https://api.finmindtrade.com/api/v4/data?dataset={dataset}&start_date={start_date}"

SSL_CTX = ssl.create_default_context()

DEFAULT_V3_1_RULES: dict[str, Any] = {
    "engine_version": ENGINE_VERSION,
    "m1_diversification": {
        "max_per_sub_industry": 1,
        "max_per_industry": 2,
        "corr_60d_max": 0.65,
        "corr_window_days": 60,
        "corr_min_overlap_days": 30,
        "sub_industry_map": {
            "BIOTECH_NEW_DRUG": ["6446", "1795", "4147", "4743", "6547", "4162", "6589", "4174", "6492", "4128"],
            "MEDTECH_CONSUMABLE": ["6782", "6491", "1565", "4107", "4126", "4736", "4163", "6733"],
            "CDMO_API": ["6472", "1789", "4119", "4746", "1762", "4105"],
            "SEMI_MEMORY_IC": ["3006", "2408", "2344", "2337", "2451", "3260", "8299", "8271", "5351", "4967", "4973", "6531", "3259"],
            "SEMI_FOUNDRY_OSAT": ["2330", "2303", "5347", "6770", "3711", "2449", "6239", "8150", "8110", "3374", "6510", "6223", "6683", "7769", "6515"],
            "SEMI_LOGIC_IP": ["2454", "3661", "3443", "3034", "2379", "5269", "5274", "3529", "6643", "6533", "3035", "4966", "4919", "6415", "6756", "3227", "3014", "8016", "3545", "2458", "6138"],
            "ELEC_CCL_PCB": ["2383", "6274", "6213", "6672", "2368", "3037", "3189", "8046", "2313", "5469", "4958", "3715", "2367", "3044", "6191", "5340", "1815", "8358", "5475"],
            "ELEC_POWER_THERMAL": ["2308", "2301", "3017", "3324", "3653", "2421", "6230", "8996", "6412", "2385", "3032", "6805"],
            "ELEC_CONNECTOR_PASSIVE": ["2327", "2492", "3533", "3023", "3665", "2059", "6271", "6121", "2456", "3026", "6285", "3526"],
        },
        "sub_industry_labels": {
            "BIOTECH_NEW_DRUG": "新藥研發",
            "MEDTECH_CONSUMABLE": "醫療耗材／隱形眼鏡",
            "CDMO_API": "原料藥／CDMO",
            "SEMI_MEMORY_IC": "記憶體／利基型 DRAM",
            "SEMI_FOUNDRY_OSAT": "晶圓代工／封測",
            "SEMI_LOGIC_IP": "邏輯 IC 設計／IP",
            "ELEC_CCL_PCB": "CCL／PCB",
            "ELEC_POWER_THERMAL": "電源／散熱",
            "ELEC_CONNECTOR_PASSIVE": "連接器／被動元件",
        },
    },
    "m2_winsor_peak": {
        "base_floor_abs": 0.50,
        "base_floor_bvps_ratio": 0.01,
        "turnaround_rank_cap": 0.75,
        "eps_growth_winsor_min_pct": -50.0,
        "eps_growth_winsor_max_pct": 150.0,
        "peg_eps_min": 0.30,
        "peg_eps_max": 3.00,
        "cyclical_peak_max_pe": 6.0,
        "cyclical_peak_gm_spread_pp": 15.0,
        "cyclical_peak_gm_lookback_q": 8,
        "cyclical_peak_gm_min_q": 4,
        "cyclical_peak_max_52w_ratio": 0.70,
        "cyclical_peak_penalty": 2.0,
    },
    "m3_macro_regime": {
        "fx_symbol": "TWD=X",
        "fx_outflow_20d_dep_pct": 1.5,
        "fx_bear_20d_dep_pct": 2.0,
        "us10y_symbol": "^TNX",
        "us10y_20d_surge_bps": 35.0,
        "us10y_high_level_pct": 4.50,
        "rate_sensitive_min_pe": 50.0,
        "rate_sensitive_min_pb": 10.0,
        "rate_sensitive_val_penalty": 1.5,
        "foreign_tx_hedge_extreme_short": 40000,
        "foreign_tx_bear_short": 45000,
        "foreign_tx_recovery_max_short": 35000,
        "foreign_tx_covering_5d_contracts": 8000,
        "market_margin_washout_20d_pct": -5.0,
        "cautious_above_ma20_days": 3,
        "cautious_ma60_slope_narrowing_days": 5,
        "macro_degraded_cap_reduction": 1,
        "regime_caps": {
            "DEFENSIVE_BEAR": 0,
            "CAUTIOUS_RECOVERY_MIN": 1,
            "CAUTIOUS_RECOVERY_MAX": 2,
            "BULL_TREND": 3,
        },
    },
    "g1_governance": {
        "tier2_max_core_warnings": 1,
        "tier2_excluded_warnings": ["NEGATIVE_OCF"],
        "tier2_max_vcp_ratio": 0.85,
        "hard_stop_pct": 0.08,
        "wide_stop_threshold_pct": 0.10,
        "above_ma60_support_buffer": 0.01,
        "below_ma60_swing_low_buffer": 0.02,
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if k.startswith("_"):
            continue
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_rules_config(config_path: str | None = None) -> dict[str, Any]:
    """Load externalized v3.1 rules JSON (falls back to embedded defaults if omitted/absent)."""
    if config_path:
        if not os.path.exists(config_path):
            raise FileNotFoundError(f"Rules config file not found: {config_path}")
        with open(config_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        return _deep_merge(DEFAULT_V3_1_RULES, loaded)

    script_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(script_dir, "config", "v3_1_rules.json"),
        os.path.join(script_dir, "v3_1_rules.json"),
    ]
    for path in candidates:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            return _deep_merge(DEFAULT_V3_1_RULES, loaded)
    return copy.deepcopy(DEFAULT_V3_1_RULES)


def round_to_tw_tick(price: float) -> float:
    """Round price to the nearest Taiwan stock exchange tick size."""
    if price < 10.0:
        step = 0.01
    elif price < 50.0:
        step = 0.05
    elif price < 100.0:
        step = 0.1
    elif price < 500.0:
        step = 0.5
    elif price < 1000.0:
        step = 1.0
    else:
        step = 5.0
    return round(round(price / step) * step, 2)


def resolve_sub_industry(code: str, fallback_industry: str, rules: dict[str, Any] | None = None) -> tuple[str, str]:
    """M1: Resolve level-2 sub_industry code and label, falling back to level-1 industry."""
    cfg = (rules or DEFAULT_V3_1_RULES)["m1_diversification"]
    sub_map = cfg.get("sub_industry_map") or {}
    sub_labels = cfg.get("sub_industry_labels") or {}
    code_s = str(code).strip()
    for sub_code, members in sub_map.items():
        if code_s in {str(x).strip() for x in members}:
            return sub_code, str(sub_labels.get(sub_code, sub_code))
    fb = (fallback_industry or "UNKNOWN").strip() or "UNKNOWN"
    return fb, fb


def compute_return_corr_60d(
    series_a: list[tuple[str, float]] | None,
    series_b: list[tuple[str, float]] | None,
    window: int = 60,
    min_overlap: int = 30,
) -> float | None:
    """M1: Compute Pearson correlation of daily adjusted-close returns over aligned window."""
    if not series_a or not series_b:
        return None
    map_a = {d: float(p) for d, p in series_a if p is not None and p > 0}
    map_b = {d: float(p) for d, p in series_b if p is not None and p > 0}
    common_dates = sorted(set(map_a.keys()) & set(map_b.keys()))
    if len(common_dates) < min_overlap + 1:
        return None
    # Need window+1 aligned closes to get exactly `window` daily return pairs
    dates = common_dates[-(window + 1) :]
    rets_a: list[float] = []
    rets_b: list[float] = []
    for i in range(1, len(dates)):
        d_prev, d_cur = dates[i - 1], dates[i]
        rets_a.append(map_a[d_cur] / map_a[d_prev] - 1.0)
        rets_b.append(map_b[d_cur] / map_b[d_prev] - 1.0)
    if len(rets_a) < min_overlap:
        return None
    mean_a = sum(rets_a) / len(rets_a)
    mean_b = sum(rets_b) / len(rets_b)
    num = sum((a - mean_a) * (b - mean_b) for a, b in zip(rets_a, rets_b))
    den_a = math.sqrt(sum((a - mean_a) ** 2 for a in rets_a))
    den_b = math.sqrt(sum((b - mean_b) ** 2 for b in rets_b))
    if den_a <= 1e-12 or den_b <= 1e-12:
        return None
    return num / (den_a * den_b)


class RateLimitError(RuntimeError):
    """Raised when an upstream API returns HTTP 402/429 or explicit quota limit."""


def http_get_text(
    url: str,
    timeout: int = 18,
    retries: int = 2,
    encoding: str = "utf-8",
    extra_headers: dict[str, str] | None = None,
) -> str:
    last_err: Exception | None = None
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json,text/csv,text/plain,*/*",
    }
    if extra_headers:
        headers.update(extra_headers)
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
                raw = resp.read()
                return raw.decode(encoding, errors="replace")
        except urllib.error.HTTPError as exc:
            if exc.code in (402, 429):
                raise RateLimitError(f"HTTP {exc.code} rate/quota limit for {url}") from exc
            last_err = exc
            if attempt < retries:
                time.sleep(0.8 * (attempt + 1))
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"GET failed for {url}: {last_err}")


def http_get_json(
    url: str,
    timeout: int = 18,
    retries: int = 2,
    extra_headers: dict[str, str] | None = None,
) -> Any:
    text = http_get_text(url, timeout=timeout, retries=retries, encoding="utf-8", extra_headers=extra_headers)
    return json.loads(text)


def http_get_csv_rows(url: str, timeout: int = 18, retries: int = 2) -> list[dict[str, str]]:
    text = http_get_text(url, timeout=timeout, retries=retries, encoding="utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    return [row for row in reader]


def to_float(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace(",", "").replace("%", "").replace("+", "")
    if s in ("", "-", "--", "---", "N/A", "NaN", "nan", "null", "None", "X", "除權息", "除權", "除息"):
        return None
    try:
        v = float(s)
        if math.isnan(v) or math.isinf(v):
            return None
        return v
    except ValueError:
        return None


def roc_to_iso(roc_str: str) -> str | None:
    s = str(roc_str).strip()
    digits = re.sub(r"[^0-9]", "", s)
    if len(digits) == 7:
        return f"{int(digits[:3]) + 1911:04d}-{digits[3:5]}-{digits[5:7]}"
    if len(digits) == 6:
        return f"{int(digits[:2]) + 1911:04d}-{digits[2:4]}-{digits[4:6]}"
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return None


def parse_flexible_date(date_str: str) -> dt.date | None:
    """Parse ROC (115/12/24, 1151224) or Gregorian (2026/12/24, 2026-12-24) date string."""
    s = str(date_str).strip()
    m_greg = re.search(r"(\d{4})[/\-](\d{1,2})[/\-](\d{1,2})", s)
    if m_greg:
        try:
            return dt.date(int(m_greg.group(1)), int(m_greg.group(2)), int(m_greg.group(3)))
        except ValueError:
            return None
    m_roc = re.search(r"(\d{2,3})[/\-](\d{1,2})[/\-](\d{1,2})", s)
    if m_roc:
        try:
            return dt.date(int(m_roc.group(1)) + 1911, int(m_roc.group(2)), int(m_roc.group(3)))
        except ValueError:
            return None
    iso = roc_to_iso(s)
    if iso:
        try:
            return dt.date.fromisoformat(iso)
        except ValueError:
            return None
    return None


def is_period_active(period_str: str, anchor_date: dt.date) -> bool:
    """Check whether a disposition period string (e.g. '115/12/21~115/12/31') covers anchor_date."""
    if not period_str:
        return True
    parts = re.split(r"[~～\-至到]", str(period_str))
    dates = [d for p in parts if (d := parse_flexible_date(p)) is not None]
    if len(dates) >= 2:
        start_d, end_d = min(dates[0], dates[-1]), max(dates[0], dates[-1])
        return start_d <= anchor_date <= end_d
    if len(dates) == 1:
        return 0 <= (anchor_date - dates[0]).days <= 14
    return True


def is_common_stock(code: str) -> bool:
    code = str(code).strip()
    return (
        len(code) == 4
        and code.isdigit()
        and not code.startswith("00")
        and not code.startswith("91")
    )


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def lin_score_opt(val: float | None, lo: float, hi: float, max_pts: float) -> float | None:
    """Return linear score in [0, max_pts], or None when input is missing."""
    if val is None:
        return None
    if hi == lo:
        return max_pts * 0.5
    frac = clamp((val - lo) / (hi - lo), 0.0, 1.0)
    return max_pts * frac


def lin_score(val: float | None, lo: float, hi: float, max_pts: float, default_frac: float = 0.0) -> float:
    res = lin_score_opt(val, lo, hi, max_pts)
    return (max_pts * default_frac) if res is None else res


def blended_rank_score(
    val: float | None,
    pct_rank: float | None,
    lo: float,
    hi: float,
    max_pts: float,
    rank_weight: float = 0.50,
) -> float | None:
    """P1-4: Blend cross-sectional percentile rank with bounded absolute linear score."""
    abs_pts = lin_score_opt(val, lo, hi, max_pts)
    if abs_pts is None:
        return None
    if pct_rank is None:
        return abs_pts
    rank_pts = clamp(pct_rank, 0.0, 1.0) * max_pts
    return (1.0 - rank_weight) * abs_pts + rank_weight * rank_pts


def compute_cross_sectional_ranks(
    stocks: list[dict[str, Any]],
    metric_specs: list[tuple[str, bool]],
) -> dict[str, dict[str, float]]:
    """P1-4: Compute average-tie percentile ranks in [0, 1] across qualified Stage-2 pool.

    metric_specs: list of (field_key, higher_is_better).
    Returns {code: {field_key: pct_rank}}. Skips ranking if fewer than 5 valid samples.
    """
    ranks_by_code: dict[str, dict[str, float]] = {st["code"]: {} for st in stocks}
    for key, higher_is_better in metric_specs:
        valid = [(st["code"], st.get(key)) for st in stocks if st.get(key) is not None]
        n = len(valid)
        if n < 5:
            continue
        # Sort ascending if higher_is_better, else descending
        valid.sort(key=lambda x: float(x[1]), reverse=not higher_is_better)
        i = 0
        while i < n:
            j = i
            while j + 1 < n and float(valid[j + 1][1]) == float(valid[i][1]):
                j += 1
            avg_pos = (i + j) / 2.0
            pct = avg_pos / (n - 1) if n > 1 else 0.5
            for k in range(i, j + 1):
                ranks_by_code[valid[k][0]][key] = pct
            i = j + 1
    return ranks_by_code


def weighted_pillar_score(
    components: list[tuple[str, float | None, float]],
    max_pts: float,
    min_valid_coverage: float = 0.50,
) -> tuple[float, list[str], float]:
    """Aggregate pillar sub-scores by re-normalizing only valid components."""
    total_weight = sum(w for _, _, w in components)
    if total_weight <= 0:
        return 0.0, [], 0.0
    valid_pts = 0.0
    valid_weight = 0.0
    missing: list[str] = []
    for name, pts, w in components:
        if pts is None:
            missing.append(name)
        else:
            valid_pts += pts
            valid_weight += w
    coverage = valid_weight / total_weight
    if valid_weight <= 0:
        return 0.0, missing, 0.0
    normalized = (valid_pts / valid_weight) * max_pts
    if coverage < min_valid_coverage:
        normalized *= coverage / min_valid_coverage
    return clamp(normalized, 0.0, max_pts), missing, coverage


def round_opt(val: float | None, ndigits: int = 2) -> float | None:
    if val is None:
        return None
    return round(val, ndigits)


def resolve_field_indices(
    fields: list[Any],
    spec: dict[str, list[str]],
    source_name: str,
    optional_keys: set[str] | None = None,
) -> dict[str, int | None]:
    """P0-5: Dynamically resolve column indices from API `fields` header names."""
    optional_keys = optional_keys or set()
    norm_fields = [re.sub(r"\s+", "", str(f)) for f in fields]
    resolved: dict[str, int | None] = {}
    missing: list[str] = []

    for key, patterns in spec.items():
        found_idx: int | None = None
        for pat in patterns:
            npat = re.sub(r"\s+", "", pat)
            for idx, nf in enumerate(norm_fields):
                if nf == npat:
                    found_idx = idx
                    break
            if found_idx is not None:
                break
        if found_idx is None:
            for pat in patterns:
                npat = re.sub(r"\s+", "", pat)
                for idx, nf in enumerate(norm_fields):
                    if npat in nf:
                        found_idx = idx
                        break
                if found_idx is not None:
                    break
        if found_idx is None and key not in optional_keys:
            missing.append(f"{key} (expected any of {patterns})")
        resolved[key] = found_idx

    if missing:
        raise ValueError(
            f"[{source_name}] Schema drift detected! Missing required columns: "
            f"{'; '.join(missing)}. Actual fields: {fields}"
        )
    return resolved


def resolve_tpex_inst_indices(
    fields: list[Any],
    rows: list[list[Any]],
    spec: dict[str, list[str]],
    source_name: str,
) -> dict[str, int]:
    """P0-5: Resolve TPEx dailyTrade columns dynamically or verify 24-col schema + row identities."""
    try:
        resolved = resolve_field_indices(fields, spec, source_name)
        if all(v is not None for v in resolved.values()):
            return {k: int(v) for k, v in resolved.items() if v is not None}
    except ValueError as exc:
        logger.debug(
            "[%s] Dynamic header resolution fell back to 24-col structural/arithmetic check: %s",
            source_name,
            exc,
        )

    norm_fields = [re.sub(r"\s+", "", str(f)) for f in fields]
    expected_triplets = ["買進股數", "賣出股數", "買賣超股數"] * 7
    layout_ok = (
        len(norm_fields) == 24
        and norm_fields[0] in ("代號", "證券代號")
        and norm_fields[1] in ("名稱", "證券名稱")
        and norm_fields[23] in ("三大法人買賣超股數合計", "三大法人買賣超股數")
        and norm_fields[2:23] == expected_triplets
    )
    if not layout_ok:
        raise ValueError(
            f"[{source_name}] Schema drift detected! Unexpected TPEx institutional header layout "
            f"(len={len(norm_fields)}). Actual fields: {fields}"
        )

    checked = 0
    mismatches: list[tuple[Any, ...]] = []
    for row in rows:
        if len(row) < 24:
            continue
        code = str(row[0]).strip()
        if not is_common_stock(code):
            continue
        vals = [to_float(row[i]) for i in (4, 7, 10, 13, 16, 19, 22, 23)]
        if any(v is None for v in vals):
            continue
        f_ex, f_dl, f_tot, trust, d_self, d_hdg, d_tot, tot = vals
        assert (
            f_ex is not None
            and f_dl is not None
            and f_tot is not None
            and trust is not None
            and d_self is not None
            and d_hdg is not None
            and d_tot is not None
            and tot is not None
        )
        if f_tot == 0.0 and trust == 0.0 and d_tot == 0.0 and tot == 0.0:
            continue
        checked += 1
        if (
            abs((f_ex + f_dl) - f_tot) > 1e-6
            or abs((d_self + d_hdg) - d_tot) > 1e-6
            or abs((f_tot + trust + d_tot) - tot) > 1e-6
        ):
            mismatches.append((code, f_ex, f_dl, f_tot, trust, d_self, d_hdg, d_tot, tot))
        if checked >= 25:
            break

    if checked == 0 or mismatches:
        raise ValueError(
            f"[{source_name}] Schema drift detected! TPEx institutional arithmetic identity failed "
            f"({len(mismatches)} mismatches out of {checked} sampled rows, sample={mismatches[:3]}). "
            f"Actual fields: {fields}"
        )

    return {"code": 0, "foreign": 10, "trust": 13, "dealer": 22, "total": 23}


def safe_row_get(row: list[Any], idx: int | None) -> Any:
    if idx is None or idx < 0 or idx >= len(row):
        return None
    return row[idx]


def _extract_code_from_dict(row: Any) -> str:
    if not isinstance(row, dict):
        logger.warning(
            "Skipping non-dict row in _extract_code_from_dict (type=%s): %r",
            type(row).__name__,
            row,
        )
        return ""
    for k in (
        "Code",
        "SecuritiesCompanyCode",
        "股票代號",
        "證券代號",
        "有價證券代號",
        "公司代號",
    ):
        if k not in row:
            continue
        v = row.get(k)
        if v is None:
            logger.warning("Null stock code in field %r (keys=%s)", k, list(row.keys()))
            continue
        if isinstance(v, bool) or isinstance(v, (list, dict, set, tuple)):
            logger.warning("Abnormal type %s for stock code field %r: %r", type(v).__name__, k, v)
            continue
        if isinstance(v, (int, float)):
            logger.warning("Non-string numeric type %s for stock code field %r: %r", type(v).__name__, k, v)
            if isinstance(v, float) and (not math.isfinite(v) or not v.is_integer()):
                continue
            cand = str(int(v))
            if is_common_stock(cand):
                return cand
            continue
        if isinstance(v, str):
            s = v.strip()
            if not s:
                logger.warning("Empty stock code string in field %r (keys=%s)", k, list(row.keys()))
                continue
            parts = s.split()
            if parts and is_common_stock(parts[0]):
                return parts[0]
            logger.warning("Unrecognized stock code value %r in field %r", s, k)
            continue
        logger.warning("Unsupported type %s for stock code field %r: %r", type(v).__name__, k, v)
    for v in row.values():
        if not isinstance(v, str):
            continue
        parts = v.strip().split()
        if parts and is_common_stock(parts[0]):
            return parts[0]
    return ""


def _extract_period_from_dict(row: dict[str, Any]) -> str:
    for k in (
        "DispositionPeriod",
        "處置起迄時間",
        "處置期間",
        "Date",
        "公布日期",
        "公告日期",
    ):
        v = row.get(k)
        if v:
            return str(v).strip()
    return ""


def fetch_risk_lists(anchor_date_iso: str) -> dict[str, Any]:
    """P0-3: Fetch active TWSE & TPEx disposition (處置股) and attention (注意股) lists."""
    anchor = dt.date.fromisoformat(anchor_date_iso) if anchor_date_iso else dt.datetime.now(TAIPEI_TZ).date()
    disposition_codes: set[str] = set()
    attention_codes: set[str] = set()
    status: dict[str, str] = {}

    endpoints = [
        ("twse_punish", TWSE_PUNISH_URL, "disposition"),
        ("twse_notice", TWSE_NOTICE_URL, "attention"),
        ("tpex_disposal", TPEX_DISPOSAL_URL, "disposition"),
        ("tpex_warning", TPEX_WARNING_URL, "attention"),
    ]

    for name, url, kind in endpoints:
        try:
            rows = http_get_json(url, timeout=14, retries=1)
            if not isinstance(rows, list):
                status[name] = "UNEXPECTED_FORMAT"
                logger.warning("Risk list %s returned unexpected format: %s", name, type(rows).__name__)
                continue
            matched = 0
            for r in rows:
                if not isinstance(r, dict):
                    logger.warning("Risk list %s skipped non-dict row (%s): %r", name, type(r).__name__, r)
                    continue
                code = _extract_code_from_dict(r)
                if not code:
                    continue
                period = _extract_period_from_dict(r)
                if kind == "disposition":
                    if is_period_active(period, anchor):
                        disposition_codes.add(code)
                        matched += 1
                else:
                    if is_period_active(period, anchor):
                        attention_codes.add(code)
                        matched += 1
            status[name] = f"OK ({matched} active)"
        except Exception as exc:
            status[name] = f"ERROR: {exc}"
            logger.warning("Risk list fetch failed for %s: %s", name, exc)
            print(f" WARNING: Risk list fetch failed for {name}: {exc}", file=sys.stderr)

    return {
        "disposition_codes": disposition_codes,
        "attention_codes": attention_codes,
        "status": status,
    }


def _detect_altered_trading(note_fields: list[Any]) -> bool:
    joined = " ".join(str(x) for x in note_fields if x)
    return any(tok in joined for tok in ("全額交割", "變更交易", "分盤集合競價"))


def _parse_twse_rwd_change(sign_raw: Any, diff_raw: Any) -> float | None:
    """Parse signed daily price change from TWSE RWD MI_INDEX HTML sign and diff columns."""
    sign = re.sub(r"<[^>]+>", "", str(sign_raw or "")).strip()
    if "X" in sign.upper() or "除" in sign:
        return None
    mag = to_float(diff_raw)
    if mag is None:
        return None
    if "-" in sign:
        return -abs(mag)
    if "+" in sign:
        return abs(mag)
    return mag


def _extract_max_iso_date(rows: list[dict[str, Any]], *, common_stocks_only: bool = False) -> str:
    """Return max ISO trade date from OpenAPI dict rows."""
    latest = ""
    for r in rows:
        if not isinstance(r, dict):
            continue
        if common_stocks_only and not is_common_stock(str(r.get("Code", "")).strip()):
            continue
        iso = roc_to_iso(r.get("Date", ""))
        if iso and iso > latest:
            latest = iso
    return latest


def fetch_twse_rwd_daily_quotes(
    today_taipei: dt.date | None = None,
    *,
    min_date_iso: str = "",
    lookback_days: int = 7,
) -> tuple[list[dict[str, Any]], str]:
    """Fetch latest TWSE daily quotes from RWD MI_INDEX, normalized to STOCK_DAY_ALL dict keys."""
    anchor = today_taipei or dt.datetime.now(TAIPEI_TZ).date()
    for offset in range(lookback_days):
        d = anchor - dt.timedelta(days=offset)
        if d.weekday() >= 5:
            continue
        if min_date_iso and d.isoformat() <= min_date_iso:
            break
        ymd = d.strftime("%Y%m%d")
        try:
            resp = http_get_json(TWSE_RWD_MI_INDEX_URL.format(ymd=ymd), timeout=15, retries=1)
            if isinstance(resp, dict) and str(resp.get("stat", "")).upper() == "OK":
                target_table: dict[str, Any] | None = None
                for tbl in resp.get("tables") or []:
                    if not isinstance(tbl, dict):
                        continue
                    fields = tbl.get("fields") or []
                    if "證券代號" in fields and "收盤價" in fields and len(tbl.get("data") or []) > 100:
                        target_table = tbl
                        break
                if target_table is not None:
                    fields = target_table.get("fields") or []
                    col = resolve_field_indices(
                        fields,
                        {
                            "code": ["證券代號", "股票代號"],
                            "name": ["證券名稱", "股票名稱"],
                            "close": ["收盤價"],
                            "volume": ["成交股數"],
                            "value": ["成交金額"],
                            "sign": ["漲跌(+/-)"],
                            "diff": ["漲跌價差"],
                        },
                        f"TWSE_RWD_MI_INDEX_{ymd}",
                        optional_keys={"sign", "diff"},
                    )
                    iso_date = roc_to_iso(str(resp.get("date") or "")) or d.isoformat()
                    normalized_rows: list[dict[str, Any]] = []
                    for row in target_table.get("data") or []:
                        code = str(safe_row_get(row, col["code"]) or "").strip()
                        if not code:
                            continue
                        sign_val = safe_row_get(row, col["sign"]) if col["sign"] is not None else None
                        diff_val = safe_row_get(row, col["diff"]) if col["diff"] is not None else None
                        normalized_rows.append(
                            {
                                "Date": iso_date,
                                "Code": code,
                                "Name": str(safe_row_get(row, col["name"]) or "").strip(),
                                "ClosingPrice": safe_row_get(row, col["close"]),
                                "TradeVolume": safe_row_get(row, col["volume"]),
                                "TradeValue": safe_row_get(row, col["value"]),
                                "Change": _parse_twse_rwd_change(sign_val, diff_val),
                            }
                        )
                    if normalized_rows:
                        return normalized_rows, iso_date
        except ValueError:
            raise
        except Exception as exc:
            logger.warning("TWSE RWD MI_INDEX fetch failed for %s: %s", ymd, exc)
        time.sleep(0.3)
    return [], ""


def fetch_twse_rwd_bwibbu(target_date_iso: str) -> tuple[list[dict[str, Any]], str]:
    """Fetch TWSE valuation ratios from RWD BWIBBU_d, normalized to BWIBBU_ALL dict keys."""
    ymd = re.sub(r"[^0-9]", "", str(target_date_iso or ""))
    if len(ymd) != 8:
        return [], ""
    try:
        resp = http_get_json(TWSE_RWD_BWIBBU_URL.format(ymd=ymd), timeout=15, retries=1)
        if not (isinstance(resp, dict) and str(resp.get("stat", "")).upper() == "OK"):
            return [], ""
        rows = resp.get("data") or []
        if len(rows) <= 100:
            return [], ""
        fields = resp.get("fields") or []
        col = resolve_field_indices(
            fields,
            {
                "code": ["證券代號", "股票代號"],
                "pe": ["本益比"],
                "pb": ["股價淨值比"],
                "div_yield": ["殖利率(%)", "殖利率"],
            },
            f"TWSE_RWD_BWIBBU_{ymd}",
        )
        iso_date = roc_to_iso(str(resp.get("date") or "")) or target_date_iso
        normalized_rows: list[dict[str, Any]] = []
        for row in rows:
            code = str(safe_row_get(row, col["code"]) or "").strip()
            if not code:
                continue
            normalized_rows.append(
                {
                    "Date": iso_date,
                    "Code": code,
                    "PEratio": safe_row_get(row, col["pe"]),
                    "PBratio": safe_row_get(row, col["pb"]),
                    "DividendYield": safe_row_get(row, col["div_yield"]),
                }
            )
        return normalized_rows, iso_date
    except ValueError:
        raise
    except Exception as exc:
        logger.warning("TWSE RWD BWIBBU_d fetch failed for %s: %s", ymd, exc)
        return [], ""


def parse_twse_universe(today_taipei: dt.date | None = None) -> tuple[dict[str, dict[str, Any]], str]:
    print("[1/7] Fetching TWSE bulk datasets...", file=sys.stderr)
    ref_today = today_taipei or dt.datetime.now(TAIPEI_TZ).date()

    day_rows: list[dict[str, Any]] = []
    openapi_day_date = ""
    try:
        raw_day = http_get_json(TWSE_DAY_URL)
        if not isinstance(raw_day, list):
            raise RuntimeError(f"Unexpected TWSE STOCK_DAY_ALL payload type: {type(raw_day).__name__}")
        day_rows = raw_day
        openapi_day_date = _extract_max_iso_date(day_rows, common_stocks_only=True)
    except Exception as exc:
        logger.warning("TWSE OpenAPI STOCK_DAY_ALL fetch failed: %s", exc)

    effective_day_date = openapi_day_date
    if not openapi_day_date or openapi_day_date < ref_today.isoformat():
        rwd_day_rows, rwd_day_date = fetch_twse_rwd_daily_quotes(
            today_taipei=ref_today,
            min_date_iso=openapi_day_date,
        )
        if rwd_day_rows and rwd_day_date and (not openapi_day_date or rwd_day_date > openapi_day_date):
            print(
                f" Using TWSE RWD MI_INDEX fallback date={rwd_day_date} ({len(rwd_day_rows)} rows) "
                f"instead of OpenAPI date={openapi_day_date or 'NONE'}",
                file=sys.stderr,
            )
            day_rows = rwd_day_rows
            effective_day_date = rwd_day_date

    if not day_rows:
        raise RuntimeError(
            "Failed to fetch TWSE daily quotes from both OpenAPI STOCK_DAY_ALL and RWD MI_INDEX."
        )

    pe_rows: list[dict[str, Any]] = []
    openapi_pe_date = ""
    try:
        raw_pe = http_get_json(TWSE_PE_URL)
        if not isinstance(raw_pe, list):
            raise RuntimeError(f"Unexpected TWSE BWIBBU_ALL payload type: {type(raw_pe).__name__}")
        pe_rows = raw_pe
        openapi_pe_date = _extract_max_iso_date(pe_rows)
    except Exception as exc:
        logger.warning("TWSE OpenAPI BWIBBU_ALL fetch failed: %s", exc)

    if effective_day_date and (not pe_rows or not openapi_pe_date or openapi_pe_date < effective_day_date):
        rwd_pe_rows, rwd_pe_date = fetch_twse_rwd_bwibbu(effective_day_date)
        if rwd_pe_rows and rwd_pe_date and (not openapi_pe_date or rwd_pe_date >= effective_day_date):
            print(
                f" Using TWSE RWD BWIBBU_d fallback date={rwd_pe_date} ({len(rwd_pe_rows)} rows) "
                f"instead of OpenAPI date={openapi_pe_date or 'NONE'}",
                file=sys.stderr,
            )
            pe_rows = rwd_pe_rows

    if not pe_rows:
        raise RuntimeError(
            "Failed to fetch TWSE valuation ratios from both OpenAPI BWIBBU_ALL and RWD BWIBBU_d."
        )

    mrev_rows = http_get_json(TWSE_MREV_URL)
    eps_rows = http_get_json(TWSE_EPS_URL)
    inc_rows = http_get_json(TWSE_INC_URL)
    co_rows = http_get_json(TWSE_CO_URL)

    latest_date = ""
    stocks: dict[str, dict[str, Any]] = {}

    for r in day_rows:
        code = str(r.get("Code", "")).strip()
        if not is_common_stock(code):
            continue
        iso = roc_to_iso(r.get("Date", ""))
        if iso and iso > latest_date:
            latest_date = iso
        close = to_float(r.get("ClosingPrice"))
        vol = to_float(r.get("TradeVolume"))
        val = to_float(r.get("TradeValue"))
        chg = to_float(r.get("Change"))
        if close is None or close <= 0:
            continue
        stocks[code] = {
            "code": code,
            "name": str(r.get("Name", "")).strip(),
            "market": "TWSE",
            "trade_date": iso,
            "close": close,
            "change": chg,
            "volume_shares": vol or 0.0,
            "trade_value_twd": val or 0.0,
            "industry": "",
            "shares": None,
            "pe": None,
            "pb": None,
            "div_yield": None,
            "mrev_ym": None,
            "mrev_k": None,
            "mrev_mom_pct": None,
            "mrev_yoy_pct": None,
            "ytd_rev_yoy_pct": None,
            "mrev_note": "",
            "is_altered_trading": False,
            "is_attention_stock": False,
            "lny_season_adjusted": False,
            "fin_period": None,
            "cum_eps": None,
            "cum_rev_k": None,
            "cum_op_inc_k": None,
            "cum_non_op_k": None,
            "cum_pretax_k": None,
            "cum_net_inc_k": None,
            "cum_gp_k": None,
            "gross_margin_pct": None,
            "op_margin_pct": None,
            "core_profit_ratio": None,
            "foreign_5d_shares": 0.0,
            "trust_5d_shares": 0.0,
            "dealer_5d_shares": 0.0,
            "total_inst_5d_shares": 0.0,
            "inst_days_found": 0,
        }

    for r in pe_rows:
        code = str(r.get("Code", "")).strip()
        if code in stocks:
            stocks[code]["pe"] = to_float(r.get("PEratio"))
            stocks[code]["pb"] = to_float(r.get("PBratio"))
            stocks[code]["div_yield"] = to_float(r.get("DividendYield"))

    for r in co_rows:
        code = str(r.get("公司代號", "")).strip()
        if code in stocks:
            stocks[code]["shares"] = to_float(r.get("已發行普通股數或TDR原股發行股數"))
            if _detect_altered_trading([r.get("備註"), r.get("特別股"), r.get("公司名稱")]):
                stocks[code]["is_altered_trading"] = True

    for r in mrev_rows:
        code = str(r.get("公司代號", "")).strip()
        if code in stocks:
            st = stocks[code]
            st["industry"] = str(r.get("產業別", "")).strip()
            st["mrev_ym"] = str(r.get("資料年月", "")).strip()
            st["mrev_k"] = to_float(r.get("營業收入-當月營收"))
            st["mrev_mom_pct"] = to_float(r.get("營業收入-上月比較增減(%)"))
            st["mrev_yoy_pct"] = to_float(r.get("營業收入-去年同月增減(%)"))
            st["ytd_rev_yoy_pct"] = to_float(r.get("累計營業收入-前期比較增減(%)"))
            st["mrev_note"] = str(r.get("備註", "")).strip()

    for r in eps_rows:
        code = str(r.get("公司代號", "")).strip()
        if code in stocks:
            st = stocks[code]
            if not st["industry"]:
                st["industry"] = str(r.get("產業別", "")).strip()
            yr = str(r.get("年度", "")).strip()
            q = str(r.get("季別", "")).strip()
            st["fin_period"] = f"{int(yr) + 1911}Q{q}" if yr.isdigit() else f"{yr}Q{q}"
            st["cum_eps"] = to_float(r.get("基本每股盈餘(元)"))
            st["cum_rev_k"] = to_float(r.get("營業收入"))
            st["cum_op_inc_k"] = to_float(r.get("營業利益"))
            st["cum_non_op_k"] = to_float(r.get("營業外收入及支出"))
            st["cum_net_inc_k"] = to_float(r.get("稅後淨利"))
            if st["cum_op_inc_k"] is not None and st["cum_non_op_k"] is not None:
                st["cum_pretax_k"] = st["cum_op_inc_k"] + st["cum_non_op_k"]

    for r in inc_rows:
        code = str(r.get("公司代號", "")).strip()
        if code in stocks:
            st = stocks[code]
            rev = to_float(r.get("營業收入")) or st["cum_rev_k"]
            gp = to_float(r.get("營業毛利（毛損）淨額")) or to_float(r.get("營業毛利（毛損）"))
            op = to_float(r.get("營業利益（損失）"))
            pretax = to_float(r.get("稅前淨利（淨損）"))
            if rev and rev > 0:
                st["cum_rev_k"] = rev
                if gp is not None:
                    st["cum_gp_k"] = gp
                    st["gross_margin_pct"] = (gp / rev) * 100.0
                if op is not None:
                    st["cum_op_inc_k"] = op
                    st["op_margin_pct"] = (op / rev) * 100.0
                if pretax is not None:
                    st["cum_pretax_k"] = pretax

    for st in stocks.values():
        if st["op_margin_pct"] is None and st["cum_rev_k"] and st["cum_rev_k"] > 0 and st["cum_op_inc_k"] is not None:
            st["op_margin_pct"] = (st["cum_op_inc_k"] / st["cum_rev_k"]) * 100.0
        if st["cum_pretax_k"] and st["cum_pretax_k"] > 0 and st["cum_op_inc_k"] is not None:
            st["core_profit_ratio"] = st["cum_op_inc_k"] / st["cum_pretax_k"]

    # Fetch 5D TWSE T86 for Stage-1 pre-ranking & Stage-2 fallback
    if latest_date:
        print(f"[2/7] Fetching 5D TWSE institutional flows (from {latest_date})...", file=sys.stderr)
        anchor = dt.date.fromisoformat(latest_date)
        inst_dates: list[str] = []
        t86_spec = {
            "code": ["證券代號", "股票代號"],
            "foreign_ex": ["外陸資買賣超股數(不含外資自營商)", "外陸資買賣超股數"],
            "foreign_dealer": ["外資自營商買賣超股數"],
            "trust": ["投信買賣超股數"],
            "dealer": ["自營商買賣超股數"],
            "total": ["三大法人買賣超股數"],
        }
        for offset in range(16):
            d = anchor - dt.timedelta(days=offset)
            if d.weekday() >= 5:
                continue
            ymd = d.strftime("%Y%m%d")
            try:
                resp = http_get_json(TWSE_T86_URL.format(ymd=ymd), timeout=12, retries=1)
                rows = resp.get("data") or []
                fields = resp.get("fields") or []
                if resp.get("stat") == "OK" and len(rows) > 100:
                    col = resolve_field_indices(
                        fields, t86_spec, f"TWSE_T86_{ymd}", optional_keys={"foreign_dealer"}
                    )
                    inst_dates.append(d.isoformat())
                    for row in rows:
                        code = str(safe_row_get(row, col["code"]) or "").strip()
                        if code not in stocks:
                            continue
                        f_ex = to_float(safe_row_get(row, col["foreign_ex"])) or 0.0
                        f_dl = to_float(safe_row_get(row, col["foreign_dealer"])) or 0.0
                        trust = to_float(safe_row_get(row, col["trust"])) or 0.0
                        dealer = to_float(safe_row_get(row, col["dealer"])) or 0.0
                        tot = to_float(safe_row_get(row, col["total"])) or 0.0
                        st = stocks[code]
                        st["foreign_5d_shares"] += f_ex + f_dl
                        st["trust_5d_shares"] += trust
                        st["dealer_5d_shares"] += dealer
                        st["total_inst_5d_shares"] += tot
                        st["inst_days_found"] += 1
                    if len(inst_dates) >= 5:
                        break
            except ValueError:
                raise
            except Exception as exc:
                logger.warning("TWSE T86 fetch failed for %s: %s", ymd, exc)
            time.sleep(0.35)
        print(f" TWSE T86 dates collected ({len(inst_dates)}): {inst_dates}", file=sys.stderr)

    return stocks, latest_date


def parse_tpex_universe(anchor_date_iso: str) -> tuple[dict[str, dict[str, Any]], str]:
    print("[3/7] Fetching TPEx bulk datasets & MOPS OTC CSVs...", file=sys.stderr)
    anchor = dt.date.fromisoformat(anchor_date_iso) if anchor_date_iso else dt.datetime.now(TAIPEI_TZ).date()

    tpex_date_iso = ""
    close_rows: list[list[Any]] = []
    close_fields: list[Any] = []
    for offset in range(8):
        d = anchor - dt.timedelta(days=offset)
        if d.weekday() >= 5:
            continue
        ymd_slash = d.strftime("%Y/%m/%d")
        try:
            resp = http_get_json(TPEX_CLOSE_URL.format(ymd_slash=ymd_slash), timeout=15, retries=1)
            tables = resp.get("tables") or []
            if tables and len(tables[0].get("data") or []) > 500:
                close_rows = tables[0]["data"]
                close_fields = tables[0].get("fields") or []
                tpex_date_iso = d.isoformat()
                break
        except Exception as exc:
            logger.warning("TPEx dailyQuotes fetch failed for %s: %s", ymd_slash, exc)
        time.sleep(0.3)

    if not tpex_date_iso:
        print(" WARNING: Could not fetch TPEx daily quotes.", file=sys.stderr)
        return {}, ""

    close_col = resolve_field_indices(
        close_fields,
        {
            "code": ["代號", "證券代號"],
            "name": ["名稱", "證券名稱"],
            "close": ["收盤"],
            "change": ["漲跌"],
            "volume": ["成交股數"],
            "value": ["成交金額(元)", "成交金額"],
            "shares": ["發行股數"],
        },
        f"TPEx_dailyQuotes_{tpex_date_iso}",
        optional_keys={"change", "shares"},
    )

    pe_rows: list[list[Any]] = []
    pe_fields: list[Any] = []
    try:
        ymd_slash = dt.date.fromisoformat(tpex_date_iso).strftime("%Y/%m/%d")
        pe_resp = http_get_json(TPEX_PE_URL.format(ymd_slash=ymd_slash), timeout=15, retries=1)
        tables = pe_resp.get("tables") or []
        if tables:
            pe_rows = tables[0].get("data") or []
            pe_fields = tables[0].get("fields") or []
    except Exception as exc:
        logger.warning("TPEx PE fetch failed: %s", exc)
        print(f" WARNING: TPEx PE fetch failed: {exc}", file=sys.stderr)

    mrev_rows = http_get_csv_rows(OTC_MREV_CSV)
    eps_rows = http_get_csv_rows(OTC_EPS_CSV)
    inc_rows = http_get_csv_rows(OTC_INC_CSV)
    co_rows = http_get_csv_rows(OTC_CO_CSV)

    stocks: dict[str, dict[str, Any]] = {}
    for row in close_rows:
        code = str(safe_row_get(row, close_col["code"]) or "").strip()
        if not is_common_stock(code):
            continue
        close = to_float(safe_row_get(row, close_col["close"]))
        if close is None or close <= 0:
            continue
        stocks[code] = {
            "code": code,
            "name": str(safe_row_get(row, close_col["name"]) or "").strip(),
            "market": "TPEx",
            "trade_date": tpex_date_iso,
            "close": close,
            "change": to_float(safe_row_get(row, close_col["change"])),
            "volume_shares": to_float(safe_row_get(row, close_col["volume"])) or 0.0,
            "trade_value_twd": to_float(safe_row_get(row, close_col["value"])) or 0.0,
            "industry": "",
            "shares": to_float(safe_row_get(row, close_col["shares"])),
            "pe": None,
            "pb": None,
            "div_yield": None,
            "mrev_ym": None,
            "mrev_k": None,
            "mrev_mom_pct": None,
            "mrev_yoy_pct": None,
            "ytd_rev_yoy_pct": None,
            "mrev_note": "",
            "is_altered_trading": False,
            "is_attention_stock": False,
            "lny_season_adjusted": False,
            "fin_period": None,
            "cum_eps": None,
            "cum_rev_k": None,
            "cum_op_inc_k": None,
            "cum_non_op_k": None,
            "cum_pretax_k": None,
            "cum_net_inc_k": None,
            "cum_gp_k": None,
            "gross_margin_pct": None,
            "op_margin_pct": None,
            "core_profit_ratio": None,
            "foreign_5d_shares": 0.0,
            "trust_5d_shares": 0.0,
            "dealer_5d_shares": 0.0,
            "total_inst_5d_shares": 0.0,
            "inst_days_found": 0,
        }

    if pe_rows and pe_fields:
        pe_col = resolve_field_indices(
            pe_fields,
            {
                "code": ["股票代號", "代號"],
                "pe": ["本益比"],
                "div_yield": ["殖利率"],
                "pb": ["股價淨值比"],
            },
            f"TPEx_PE_{tpex_date_iso}",
            optional_keys={"div_yield", "pb"},
        )
        for row in pe_rows:
            code = str(safe_row_get(row, pe_col["code"]) or "").strip()
            if code in stocks:
                stocks[code]["pe"] = to_float(safe_row_get(row, pe_col["pe"]))
                stocks[code]["div_yield"] = to_float(safe_row_get(row, pe_col["div_yield"]))
                stocks[code]["pb"] = to_float(safe_row_get(row, pe_col["pb"]))

    for r in co_rows:
        code = str(r.get("公司代號", "")).strip()
        if code in stocks:
            if not stocks[code]["shares"]:
                stocks[code]["shares"] = to_float(r.get("已發行普通股數或TDR原股發行股數"))
            if _detect_altered_trading([r.get("備註"), r.get("特別股"), r.get("公司名稱")]):
                stocks[code]["is_altered_trading"] = True

    for r in mrev_rows:
        code = str(r.get("公司代號", "")).strip()
        if code in stocks:
            st = stocks[code]
            st["industry"] = str(r.get("產業別", "")).strip()
            st["mrev_ym"] = str(r.get("資料年月", "")).strip()
            st["mrev_k"] = to_float(r.get("營業收入-當月營收"))
            st["mrev_mom_pct"] = to_float(r.get("營業收入-上月比較增減(%)"))
            st["mrev_yoy_pct"] = to_float(r.get("營業收入-去年同月增減(%)"))
            st["ytd_rev_yoy_pct"] = to_float(r.get("累計營業收入-前期比較增減(%)"))
            st["mrev_note"] = str(r.get("備註", "")).strip()

    for r in eps_rows:
        code = str(r.get("公司代號", "")).strip()
        if code in stocks:
            st = stocks[code]
            if not st["industry"]:
                st["industry"] = str(r.get("產業別", "")).strip()
            yr = str(r.get("年度", "")).strip()
            q = str(r.get("季別", "")).strip()
            st["fin_period"] = f"{int(yr) + 1911}Q{q}" if yr.isdigit() else f"{yr}Q{q}"
            st["cum_eps"] = to_float(r.get("基本每股盈餘(元)"))
            st["cum_rev_k"] = to_float(r.get("營業收入"))
            st["cum_op_inc_k"] = to_float(r.get("營業利益"))
            st["cum_non_op_k"] = to_float(r.get("營業外收入及支出"))
            st["cum_net_inc_k"] = to_float(r.get("稅後淨利"))
            if st["cum_op_inc_k"] is not None and st["cum_non_op_k"] is not None:
                st["cum_pretax_k"] = st["cum_op_inc_k"] + st["cum_non_op_k"]

    for r in inc_rows:
        code = str(r.get("公司代號", "")).strip()
        if code in stocks:
            st = stocks[code]
            rev = to_float(r.get("營業收入")) or st["cum_rev_k"]
            gp = to_float(r.get("營業毛利（毛損）淨額")) or to_float(r.get("營業毛利（毛損）"))
            op = to_float(r.get("營業利益（損失）"))
            pretax = to_float(r.get("稅前淨利（淨損）"))
            if rev and rev > 0:
                st["cum_rev_k"] = rev
                if gp is not None:
                    st["cum_gp_k"] = gp
                    st["gross_margin_pct"] = (gp / rev) * 100.0
                if op is not None:
                    st["cum_op_inc_k"] = op
                    st["op_margin_pct"] = (op / rev) * 100.0
                if pretax is not None:
                    st["cum_pretax_k"] = pretax

    for st in stocks.values():
        if st["op_margin_pct"] is None and st["cum_rev_k"] and st["cum_rev_k"] > 0 and st["cum_op_inc_k"] is not None:
            st["op_margin_pct"] = (st["cum_op_inc_k"] / st["cum_rev_k"]) * 100.0
        if st["cum_pretax_k"] and st["cum_pretax_k"] > 0 and st["cum_op_inc_k"] is not None:
            st["core_profit_ratio"] = st["cum_op_inc_k"] / st["cum_pretax_k"]

    print(f"[4/7] Fetching 5D TPEx institutional flows (from {tpex_date_iso})...", file=sys.stderr)
    inst_anchor = dt.date.fromisoformat(tpex_date_iso)
    inst_dates: list[str] = []
    tpex_inst_spec = {
        "code": ["代號", "證券代號"],
        "foreign": ["外資及陸資-買賣超股數", "外資及陸資買賣超股數", "外陸資-買賣超股數"],
        "trust": ["投信-買賣超股數", "投信買賣超股數"],
        "dealer": ["自營商-買賣超股數", "自營商買賣超股數"],
        "total": ["三大法人買賣超股數合計", "三大法人買賣超股數"],
    }
    for offset in range(16):
        d = inst_anchor - dt.timedelta(days=offset)
        if d.weekday() >= 5:
            continue
        ymd_slash = d.strftime("%Y/%m/%d")
        try:
            resp = http_get_json(TPEX_INST_URL.format(ymd_slash=ymd_slash), timeout=15, retries=1)
            tables = resp.get("tables") or []
            rows = tables[0].get("data") if tables else []
            fields = tables[0].get("fields") if tables else []
            if rows and len(rows) > 100:
                col = resolve_tpex_inst_indices(fields, rows, tpex_inst_spec, f"TPEx_inst_{ymd_slash}")
                inst_dates.append(d.isoformat())
                for row in rows:
                    code = str(safe_row_get(row, col["code"]) or "").strip()
                    if code not in stocks:
                        continue
                    foreign = to_float(safe_row_get(row, col["foreign"])) or 0.0
                    trust = to_float(safe_row_get(row, col["trust"])) or 0.0
                    dealer = to_float(safe_row_get(row, col["dealer"])) or 0.0
                    tot = to_float(safe_row_get(row, col["total"])) or 0.0
                    st = stocks[code]
                    st["foreign_5d_shares"] += foreign
                    st["trust_5d_shares"] += trust
                    st["dealer_5d_shares"] += dealer
                    st["total_inst_5d_shares"] += tot
                    st["inst_days_found"] += 1
                if len(inst_dates) >= 5:
                    break
        except ValueError:
            raise
        except Exception as exc:
            logger.warning("TPEx institutional flow fetch failed for %s: %s", ymd_slash, exc)
        time.sleep(0.35)
    print(f" TPEx inst dates collected ({len(inst_dates)}): {inst_dates}", file=sys.stderr)

    return stocks, tpex_date_iso


def _is_lny_month(mrev_ym: str | None) -> bool:
    """Return True if data month is January or February (Lunar New Year shift window)."""
    if not mrev_ym:
        return False
    digits = re.sub(r"[^0-9]", "", str(mrev_ym))
    if len(digits) >= 4:
        mm = digits[-2:]
        return mm in ("01", "02")
    return False


def apply_stage1_filters(
    stocks: list[dict[str, Any]],
    top_enrich: int,
    disposition_codes: set[str],
    attention_codes: set[str],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    passed: list[dict[str, Any]] = []
    excluded_disposition = 0
    excluded_altered = 0
    flagged_attention = 0

    for st in stocks:
        code = st["code"]
        if code in disposition_codes:
            excluded_disposition += 1
            continue
        if st.get("is_altered_trading"):
            excluded_altered += 1
            continue

        if code in attention_codes:
            st["is_attention_stock"] = True
            flagged_attention += 1

        close = st.get("close")
        shares = st.get("shares")
        tv = st.get("trade_value_twd") or 0.0
        mrev_yoy = st.get("mrev_yoy_pct")
        ytd_yoy = st.get("ytd_rev_yoy_pct")
        eps = st.get("cum_eps")
        op_inc = st.get("cum_op_inc_k")
        core_ratio = st.get("core_profit_ratio")
        gm = st.get("gross_margin_pct")
        om = st.get("op_margin_pct")
        pe = st.get("pe")

        if close is None or close < 15.0:
            continue
        if shares is None or shares <= 0:
            continue
        mcap_twd = close * shares
        if mcap_twd < 10_000_000_000:  # >= 100 億元
            continue
        if tv < 50_000_000:  # >= 5,000 萬元 latest-day turnover
            continue

        # P1-1: Jan/Feb Lunar New Year safeguard — allow combined YTD YoY >= 15%
        lny_window = _is_lny_month(st.get("mrev_ym"))
        if lny_window:
            if ytd_yoy is None or ytd_yoy < 15.0:
                continue
            st["lny_season_adjusted"] = True
        else:
            if mrev_yoy is None or mrev_yoy < 15.0:
                continue
            if ytd_yoy is None or ytd_yoy < 10.0:
                continue

        if eps is None or eps <= 0:
            continue
        if op_inc is None or op_inc <= 0:
            continue
        if core_ratio is not None and core_ratio < 0.60:
            continue
        if gm is not None and gm < 5.0:
            continue
        if om is not None and om < 3.0:
            continue
        if pe is None or pe <= 0 or pe > 85.0:
            continue

        st["mcap_yi"] = mcap_twd / 1e8
        st["latest_tv_yi"] = tv / 1e8
        st["foreign_5d_yi"] = (st["foreign_5d_shares"] * close) / 1e8
        st["trust_5d_yi"] = (st["trust_5d_shares"] * close) / 1e8
        st["total_inst_5d_yi"] = (st["total_inst_5d_shares"] * close) / 1e8

        eff_mrev = ytd_yoy if (lny_window and mrev_yoy is None) else (mrev_yoy if mrev_yoy is not None else ytd_yoy)
        inst_pct_tv = (st["total_inst_5d_yi"] / max(st["latest_tv_yi"], 0.1)) * 100.0
        blended_growth = 0.50 * min(eff_mrev or 0.0, 150.0) + 0.50 * min(ytd_yoy or 0.0, 120.0)
        pre = (
            lin_score(min(eff_mrev or 0.0, 150.0), 15.0, 100.0, 20.0)
            + lin_score(min(ytd_yoy or 0.0, 120.0), 10.0, 80.0, 18.0)
            + lin_score(st.get("mrev_mom_pct"), -10.0, 25.0, 6.0)
            + lin_score(gm, 10.0, 60.0, 10.0, default_frac=0.0)
            + lin_score(om, 5.0, 40.0, 14.0, default_frac=0.0)
            + lin_score(inst_pct_tv, -50.0, 120.0, 14.0)
            + (12.0 - lin_score(pe / max(blended_growth, 15.0), 0.3, 2.2, 12.0))
            + (6.0 if st["foreign_5d_yi"] > 0 and st["trust_5d_yi"] > 0 else 0.0)
        )
        if "建材營造" in (st.get("industry") or ""):
            pre -= 10.0
        if st.get("is_attention_stock"):
            pre -= 4.0
        st["stage1_prescore"] = pre
        passed.append(st)

    passed.sort(key=lambda x: x["stage1_prescore"], reverse=True)
    stats = {
        "stage1_passed": len(passed),
        "excluded_disposition": excluded_disposition,
        "excluded_altered_trading": excluded_altered,
        "flagged_attention": flagged_attention,
    }
    return passed[:top_enrich], stats


def fetch_yf_metrics(symbol: str, rng: str = "1y", include_series: bool = False) -> dict[str, Any] | None:
    """P0-2 + P1-4: Fetch adjusted OHLC + VCP volatility contraction & VPA close-in-range metrics."""
    try:
        url = YF_CHART_URL.format(symbol=urllib.parse.quote(symbol), rng=rng)
        data = http_get_json(url, timeout=14, retries=2)
        result = data["chart"]["result"][0]
        ts = result.get("timestamp") or []
        indicators = result.get("indicators") or {}
        q = (indicators.get("quote") or [{}])[0]
        adj_list = (indicators.get("adjclose") or [{}])[0].get("adjclose") or []

        closes_raw = q.get("close") or []
        highs_raw = q.get("high") or []
        lows_raw = q.get("low") or []
        vols_raw = q.get("volume") or []

        has_adj = len(adj_list) == len(ts) and any(x is not None for x in adj_list)
        if not has_adj:
            adj_list = [None] * len(ts)

        # Tuple: (date_iso, adj_h, adj_l, adj_c, raw_c, vol)
        bars: list[tuple[str, float, float, float, float, float]] = []
        for t, h, l, c, ac, v in zip(ts, highs_raw, lows_raw, closes_raw, adj_list, vols_raw):
            if c is None or h is None or l is None or c <= 0:
                continue
            raw_c = float(c)
            if has_adj and ac is not None and ac > 0:
                adj_c = float(ac)
                ratio = adj_c / raw_c
                adj_h = float(h) * ratio
                adj_l = float(l) * ratio
            else:
                adj_c = raw_c
                adj_h = float(h)
                adj_l = float(l)
            d_iso = dt.datetime.fromtimestamp(t, tz=TAIPEI_TZ).date().isoformat()
            bars.append((d_iso, adj_h, adj_l, adj_c, raw_c, float(v or 0.0)))

        if len(bars) < 25:
            return None

        adj_highs = [b[1] for b in bars]
        adj_lows = [b[2] for b in bars]
        adj_closes = [b[3] for b in bars]
        raw_closes = [b[4] for b in bars]
        vols = [b[5] for b in bars]

        last_date = bars[-1][0]
        last_adj_close = adj_closes[-1]
        last_raw_close = raw_closes[-1]

        def sma(arr: list[float], n: int, end_offset: int = 0) -> float | None:
            end = len(arr) - end_offset
            if end < n:
                return None
            return sum(arr[end - n : end]) / n

        def ret(n: int) -> float | None:
            if len(adj_closes) <= n or adj_closes[-1 - n] <= 0:
                return None
            return (adj_closes[-1] / adj_closes[-1 - n] - 1.0) * 100.0

        def atr_abs(n: int) -> float | None:
            trs_n: list[float] = []
            for i in range(max(1, len(bars) - n), len(bars)):
                prev_c = adj_closes[i - 1]
                tr = max(
                    adj_highs[i] - adj_lows[i],
                    abs(adj_highs[i] - prev_c),
                    abs(adj_lows[i] - prev_c),
                )
                trs_n.append(tr)
            if not trs_n:
                return None
            return sum(trs_n) / len(trs_n)

        def atr_pct(n: int) -> float | None:
            avg_tr = atr_abs(n)
            if avg_tr is None or last_adj_close <= 0:
                return None
            return (avg_tr / last_adj_close) * 100.0

        ma20 = sma(adj_closes, 20)
        ma60 = sma(adj_closes, 60)
        ma120 = sma(adj_closes, 120)
        ma60_prev20 = sma(adj_closes, 60, end_offset=20)
        ma60_slope_20d = ((ma60 / ma60_prev20 - 1.0) * 100.0) if (ma60 and ma60_prev20 and ma60_prev20 > 0) else None

        bias_ma60 = ((last_adj_close / ma60 - 1.0) * 100.0) if (ma60 and ma60 > 0) else None
        high_52w = max(adj_highs[-252:])
        high_52w_ratio = last_adj_close / high_52w if high_52w > 0 else None

        recent_tvs = [(rc * v) / 1e8 for rc, v in zip(raw_closes[-20:], vols[-20:])]
        avg_tv_20d = sum(recent_tvs) / len(recent_tvs) if recent_tvs else 0.0

        atr5_pct = atr_pct(5)
        atr14_pct = atr_pct(14)
        atr20_pct = atr_pct(20)
        px_scale = (last_raw_close / last_adj_close) if last_adj_close > 0 else 1.0
        atr20_adj = atr_abs(20)
        atr_20 = (atr20_adj * px_scale) if atr20_adj is not None else None

        # P1-4: VCP contraction ratio (ATR5 / ATR20) & VPA volume / close-in-range metrics
        vcp_contraction_ratio = (atr5_pct / atr20_pct) if (atr5_pct is not None and atr20_pct and atr20_pct > 0) else None
        avg_vol_20d = sum(vols[-20:]) / min(20, len(vols)) if vols else 0.0
        avg_vol_5d = sum(vols[-5:]) / min(5, len(vols)) if vols else 0.0
        vol_ratio_5d_20d = (avg_vol_5d / avg_vol_20d) if avg_vol_20d > 0 else None
        latest_vol_ratio = (vols[-1] / avg_vol_20d) if avg_vol_20d > 0 else None

        last_range = adj_highs[-1] - adj_lows[-1]
        close_in_range = ((adj_closes[-1] - adj_lows[-1]) / last_range) if last_range > 1e-9 else 0.5
        ret_1d_pct = ret(1)

        # Detect high-volume distribution bar (爆量長黑 / 長上影線出貨)
        is_distribution_bar = bool(
            latest_vol_ratio is not None
            and latest_vol_ratio >= 2.0
            and close_in_range <= 0.30
            and ret_1d_pct is not None
            and ret_1d_pct < 0.0
        )
        # Detect constructive breakout bar (帶量收高)
        is_vpa_breakout = bool(
            latest_vol_ratio is not None
            and latest_vol_ratio >= 1.3
            and close_in_range >= 0.70
            and ret_1d_pct is not None
            and ret_1d_pct > 0.0
        )

        # 60D Max Drawdown %
        window60 = adj_closes[-60:] if len(adj_closes) >= 60 else adj_closes
        peak = window60[0]
        max_dd = 0.0
        for c in window60:
            if c > peak:
                peak = c
            dd = (c / peak - 1.0) * 100.0 if peak > 0 else 0.0
            if dd < max_dd:
                max_dd = dd

        # G1: 20D swing low scaled to raw price basis (used when close <= ma60)
        adj_low_20d = min(adj_lows[-20:]) if len(adj_lows) >= 20 else min(adj_lows)
        low_20d = adj_low_20d * px_scale
        # Project 3 contract: 20D resistance high scaled to raw price basis (VCP breakout trigger)
        adj_high_20d = max(adj_highs[-20:]) if len(adj_highs) >= 20 else max(adj_highs)
        high_20d = adj_high_20d * px_scale

        # M3: Consecutive 3 trading days closing >= MA20
        above_ma20_3d = False
        if len(adj_closes) >= 22:
            checks: list[bool] = []
            for off in (0, 1, 2):
                m20_o = sma(adj_closes, 20, end_offset=off)
                c_o = adj_closes[-1 - off]
                checks.append(bool(m20_o is not None and c_o >= m20_o))
            above_ma20_3d = all(checks)

        # M3: MA60 negative 20D slope narrowing continuously for 5 trading days (s(5) < 0 and strictly increasing to s(0))
        ma60_neg_slope_narrowing_5d = False
        slopes_seq: list[float] = []
        for off in (5, 4, 3, 2, 1, 0):
            m_now = sma(adj_closes, 60, end_offset=off)
            m_prv = sma(adj_closes, 60, end_offset=off + 20)
            if m_now is not None and m_prv is not None and m_prv > 0:
                slopes_seq.append((m_now / m_prv - 1.0) * 100.0)
        if len(slopes_seq) == 6 and slopes_seq[0] < 0.0:
            ma60_neg_slope_narrowing_5d = all(slopes_seq[i] < slopes_seq[i + 1] for i in range(5))

        raw_price_by_date = {b[0]: b[4] for b in bars[-45:]}
        adj_close_series = [(b[0], b[3]) for b in bars[-80:]]

        out: dict[str, Any] = {
            "symbol": symbol,
            "price_basis": "ADJUSTED" if has_adj else "UNADJUSTED_FALLBACK",
            "yf_date": last_date,
            "yf_close": last_raw_close,
            "yf_adj_close": last_adj_close,
            "ma20": ma20,
            "ma60": ma60,
            "ma120": ma120,
            "ma60_slope_20d_pct": ma60_slope_20d,
            "above_ma20_3d": above_ma20_3d,
            "ma60_neg_slope_narrowing_5d": ma60_neg_slope_narrowing_5d,
            "bias_ma60_pct": bias_ma60,
            "ret_1d_pct": ret_1d_pct,
            "ret_5d_pct": ret(5),
            "ret_20d_pct": ret(20),
            "ret_60d_pct": ret(60),
            "ret_120d_pct": ret(120),
            "high_52w": high_52w,
            "high_52w_ratio": high_52w_ratio,
            "high_20d": high_20d,
            "low_20d": low_20d,
            "avg_turnover_20d_yi": avg_tv_20d,
            "atr5_pct": atr5_pct,
            "atr14_pct": atr14_pct,
            "atr20_pct": atr20_pct,
            "atr_20": atr_20,
            "vcp_contraction_ratio": vcp_contraction_ratio,
            "vol_ratio_5d_20d": vol_ratio_5d_20d,
            "latest_vol_ratio": latest_vol_ratio,
            "close_in_range": close_in_range,
            "is_distribution_bar": is_distribution_bar,
            "is_vpa_breakout": is_vpa_breakout,
            "max_dd_60d_pct": max_dd,
            "_raw_price_by_date": raw_price_by_date,
            "_adj_close_series": adj_close_series,
        }
        if include_series:
            out["adj_series"] = [(b[0], b[3], b[4]) for b in bars]
        return out
    except Exception as exc:
        logger.warning("Yahoo Finance fetch/parse failed for %s: %s", symbol, exc)
        return None


def _check_finmind_payload(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        raise RuntimeError("Unexpected FinMind response type")
    status_code = data.get("status")
    msg = str(data.get("msg", ""))
    if status_code in (402, 429) or "limit" in msg.lower() or "quota" in msg.lower():
        raise RateLimitError(f"FinMind quota/rate limit: status={status_code}, msg={msg}")
    if status_code is not None and status_code != 200:
        raise RuntimeError(f"FinMind error: status={status_code}, msg={msg}")
    return data.get("data") or []


def _finmind_fetch_dataset(
    dataset: str,
    code: str | None,
    start_date: str,
    token: str | None = None,
    cache_dir: str | None = None,
    anchor_date_iso: str = "",
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch a FinMind dataset with optional caching. Returns (rows, from_cache)."""
    cache_key = str(code).strip() if code else "MARKET"
    cache_path = None
    if cache_dir:
        os.makedirs(cache_dir, exist_ok=True)
        cache_path = os.path.join(cache_dir, f"{anchor_date_iso}_{dataset}_{cache_key}.json")
        if os.path.exists(cache_path):
            with open(cache_path, "r", encoding="utf-8") as f:
                return json.load(f), True

    if code:
        url = FINMIND_URL.format(dataset=dataset, code=code, start_date=start_date)
    else:
        url = FINMIND_NO_ID_URL.format(dataset=dataset, start_date=start_date)
    headers = {"Authorization": f"Bearer {token}"} if token else None
    data = http_get_json(url, timeout=14, retries=1, extra_headers=headers)
    rows = _check_finmind_payload(data)

    if cache_path and rows:
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False)
    return rows, False


def compute_eps_growth_m2(
    eps_curr: float | None,
    eps_prev: float | None,
    bvps: float | None = None,
    rules: dict[str, Any] | None = None,
) -> tuple[float | None, float | None, bool]:
    """M2: Compute EPS YoY with base floor max(abs(eps_prev), max(0.50, 0.01*bvps)) & turnaround flag.

    Returns (raw_yoy_pct, winsorized_yoy_pct, is_turnaround_base).
    """
    if eps_curr is None or eps_prev is None:
        return None, None, False
    m2_cfg = (rules or DEFAULT_V3_1_RULES)["m2_winsor_peak"]
    base_floor = max(
        float(m2_cfg["base_floor_abs"]),
        float(m2_cfg["base_floor_bvps_ratio"]) * max(float(bvps or 0.0), 0.0),
    )
    win_min = float(m2_cfg["eps_growth_winsor_min_pct"])
    win_max = float(m2_cfg["eps_growth_winsor_max_pct"])

    is_turnaround = False
    if eps_prev <= 0.0 and eps_curr > 0.0:
        is_turnaround = True
        denom = max(abs(eps_prev), base_floor)
        raw_yoy = ((eps_curr - eps_prev) / denom) * 100.0
    elif eps_prev > 0.0:
        denom = max(abs(eps_prev), base_floor)
        raw_yoy = ((eps_curr - eps_prev) / denom) * 100.0
    else:
        # Both <= 0 or worsened from <= 0
        denom = max(abs(eps_prev), base_floor)
        raw_yoy = ((eps_curr - eps_prev) / denom) * 100.0

    win_yoy = clamp(raw_yoy, win_min, win_max)
    return raw_yoy, win_yoy, is_turnaround


def fetch_finmind_enrichment(
    code: str,
    anchor_date_iso: str,
    raw_price_by_date: dict[str, float] | None = None,
    latest_close: float | None = None,
    cum_net_inc_k: float | None = None,
    bvps: float | None = None,
    finmind_token: str | None = None,
    cache_dir: str | None = None,
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """P0-1 + P1-2/3 + M2: Enrich via FinMind (MRev, Quarterly Fin/8Q-GM, OCF, 20D Inst, 20D Margin)."""
    r_all = rules or DEFAULT_V3_1_RULES
    m2_cfg = r_all["m2_winsor_peak"]
    win_min = float(m2_cfg["eps_growth_winsor_min_pct"])
    win_max = float(m2_cfg["eps_growth_winsor_max_pct"])
    gm_lookback = int(m2_cfg["cyclical_peak_gm_lookback_q"])
    gm_min_q = int(m2_cfg["cyclical_peak_gm_min_q"])

    out: dict[str, Any] = {
        "fm_mrev_ok": False,
        "fm_mrev_status": "EMPTY",
        "rev_yoy_streak": None,
        "rev_3m_accel_pp": None,
        "rev_is_12m_high": None,
        "rev_recent_yoy_seq": [],
        "fm_fin_ok": False,
        "fm_fin_status": "EMPTY",
        "fm_ocf_ok": False,
        "fm_ocf_status": "EMPTY",
        "fm_inst20_ok": False,
        "fm_inst20_status": "EMPTY",
        "fm_margin_ok": False,
        "fm_margin_status": "EMPTY",
        "fm_errors": [],
        "latest_q_date": None,
        "q_eps": None,
        "q_eps_prev_y": None,
        "q_eps_yoy_raw_pct": None,
        "q_eps_yoy_pct": None,
        "ttm_eps": None,
        "ttm_eps_yoy_raw_pct": None,
        "ttm_eps_yoy_pct": None,
        "eps_growth_core_pct": None,
        "is_turnaround_base": False,
        "q_gm_pct": None,
        "gm_8q_median_pct": None,
        "gm_vs_8q_median_pp": None,
        "gm_yoy_diff_pp": None,
        "q_om_pct": None,
        "om_yoy_diff_pp": None,
        "ocf_date": None,
        "ytd_ocf_yi": None,
        "ocf_to_ni_ratio": None,
        "ocf_pos_2q": None,
        "inst_horizon": "5D_FALLBACK",
        "foreign_20d_yi": None,
        "trust_20d_yi": None,
        "dealer_20d_yi": None,
        "total_inst_20d_yi": None,
        "inst_20d_days": 0,
        "margin_20d_chg_pct": None,
        "margin_latest_bal": None,
    }
    anchor = dt.date.fromisoformat(anchor_date_iso) if anchor_date_iso else dt.datetime.now(TAIPEI_TZ).date()
    price_map = raw_price_by_date or {}
    fallback_px = latest_close or 0.0

    # 1. Monthly revenue history (~25 months)
    mrev_start = (anchor - dt.timedelta(days=760)).isoformat()
    try:
        rows, from_cache = _finmind_fetch_dataset("TaiwanStockMonthRevenue", code, mrev_start, finmind_token, cache_dir, anchor_date_iso)
        if not from_cache:
            time.sleep(0.18)
        if rows:
            by_ym: dict[tuple[int, int], float] = {}
            for r in rows:
                y = r.get("revenue_year")
                m = r.get("revenue_month")
                rev = to_float(r.get("revenue"))
                if y and m and rev is not None:
                    by_ym[(int(y), int(m))] = rev
            yms = sorted(by_ym.keys())
            yoy_list: list[tuple[str, float]] = []
            for y, m in yms:
                prev = by_ym.get((y - 1, m))
                cur = by_ym[(y, m)]
                if prev and prev > 0:
                    yoy_list.append((f"{y:04d}-{m:02d}", (cur / prev - 1.0) * 100.0))
            if yoy_list:
                out["fm_mrev_ok"] = True
                out["fm_mrev_status"] = "OK"
                out["rev_recent_yoy_seq"] = [{"ym": ym, "yoy_pct": round(v, 2)} for ym, v in yoy_list[-6:]]
                streak = 0
                for _, v in reversed(yoy_list):
                    if v > 0:
                        streak += 1
                    else:
                        break
                out["rev_yoy_streak"] = streak
                if len(yoy_list) >= 6:
                    rec3 = sum(v for _, v in yoy_list[-3:]) / 3.0
                    pri3 = sum(v for _, v in yoy_list[-6:-3]) / 3.0
                    out["rev_3m_accel_pp"] = rec3 - pri3
                if len(yms) >= 12:
                    last_12 = [by_ym[k] for k in yms[-12:]]
                    out["rev_is_12m_high"] = by_ym[yms[-1]] >= max(last_12)
    except RateLimitError as exc:
        out["fm_mrev_status"] = "RATE_LIMITED"
        out["fm_errors"].append(f"mrev:{exc}")
    except Exception as exc:
        out["fm_mrev_status"] = "ERROR"
        out["fm_errors"].append(f"mrev:{exc}")

    # 2. Quarterly financial statements (~31 months for >= 8 full quarters TTM YoY & 8Q GM median)
    fin_start = (anchor - dt.timedelta(days=960)).isoformat()
    by_q: dict[str, dict[str, float]] = {}
    try:
        rows, from_cache = _finmind_fetch_dataset("TaiwanStockFinancialStatements", code, fin_start, finmind_token, cache_dir, anchor_date_iso)
        if not from_cache:
            time.sleep(0.18)
        if rows:
            for r in rows:
                qd = str(r.get("date", "")).strip()
                tp = str(r.get("type", "")).strip()
                val = to_float(r.get("value"))
                if qd and tp and val is not None:
                    by_q.setdefault(qd, {})[tp] = val
            qdates = sorted(by_q.keys())
            if qdates:
                out["fm_fin_ok"] = True
                out["fm_fin_status"] = "OK"
                lq = qdates[-1]
                out["latest_q_date"] = lq
                cur = by_q[lq]
                lq_y = int(lq[:4])
                prev_q = f"{lq_y - 1:04d}{lq[4:]}"
                prv = by_q.get(prev_q, {})

                eps_cur = cur.get("EPS")
                eps_prv = prv.get("EPS")
                out["q_eps"] = eps_cur
                out["q_eps_prev_y"] = eps_prv
                q_raw, q_win, q_turn = compute_eps_growth_m2(eps_cur, eps_prv, bvps=bvps, rules=r_all)
                out["q_eps_yoy_raw_pct"] = q_raw
                out["q_eps_yoy_pct"] = q_win
                if q_turn:
                    out["is_turnaround_base"] = True

                if len(qdates) >= 4:
                    last4_eps = [by_q[q].get("EPS") for q in qdates[-4:]]
                    if all(x is not None for x in last4_eps):
                        ttm_now = sum(x for x in last4_eps if x is not None)
                        out["ttm_eps"] = ttm_now
                        if len(qdates) >= 8:
                            prev4_eps = [by_q[q].get("EPS") for q in qdates[-8:-4]]
                            if all(x is not None for x in prev4_eps):
                                ttm_prev = sum(x for x in prev4_eps if x is not None)
                                ttm_raw, ttm_win, ttm_turn = compute_eps_growth_m2(ttm_now, ttm_prev, bvps=bvps, rules=r_all)
                                out["ttm_eps_yoy_raw_pct"] = ttm_raw
                                out["ttm_eps_yoy_pct"] = ttm_win
                                if ttm_turn:
                                    out["is_turnaround_base"] = True

                # M2: Pure EPS growth metric winsorized to [-50%, +150%]
                q_g = out["q_eps_yoy_pct"]
                ttm_g = out["ttm_eps_yoy_pct"]
                if q_g is not None and ttm_g is not None:
                    out["eps_growth_core_pct"] = clamp(0.5 * q_g + 0.5 * ttm_g, win_min, win_max)
                elif q_g is not None:
                    out["eps_growth_core_pct"] = clamp(q_g, win_min, win_max)
                elif ttm_g is not None:
                    out["eps_growth_core_pct"] = clamp(ttm_g, win_min, win_max)

                rev_c, gp_c, op_c = cur.get("Revenue"), cur.get("GrossProfit"), cur.get("OperatingIncome")
                rev_p, gp_p, op_p = prv.get("Revenue"), prv.get("GrossProfit"), prv.get("OperatingIncome")
                if rev_c and rev_c > 0 and gp_c is not None:
                    gm_c = (gp_c / rev_c) * 100.0
                    out["q_gm_pct"] = gm_c
                    if rev_p and rev_p > 0 and gp_p is not None:
                        gm_p = (gp_p / rev_p) * 100.0
                        out["gm_yoy_diff_pp"] = gm_c - gm_p
                if rev_c and rev_c > 0 and op_c is not None:
                    om_c = (op_c / rev_c) * 100.0
                    out["q_om_pct"] = om_c
                    if rev_p and rev_p > 0 and op_p is not None:
                        om_p = (op_p / rev_p) * 100.0
                        out["om_yoy_diff_pp"] = om_c - om_p

                # M2: 8-quarter gross margin median for cyclical peak detection
                gm_hist: list[float] = []
                for q in qdates[-gm_lookback:]:
                    rv_q = by_q[q].get("Revenue")
                    gp_q = by_q[q].get("GrossProfit")
                    if rv_q and rv_q > 0 and gp_q is not None:
                        gm_hist.append((gp_q / rv_q) * 100.0)
                if len(gm_hist) >= gm_min_q:
                    med_gm = float(statistics.median(gm_hist))
                    out["gm_8q_median_pct"] = med_gm
                    if out["q_gm_pct"] is not None:
                        out["gm_vs_8q_median_pp"] = out["q_gm_pct"] - med_gm
    except RateLimitError as exc:
        out["fm_fin_status"] = "RATE_LIMITED"
        out["fm_errors"].append(f"fin:{exc}")
    except Exception as exc:
        out["fm_fin_status"] = "ERROR"
        out["fm_errors"].append(f"fin:{exc}")

    # 3. P1-2: Cash Flow Statement (Operating Cash Flow / Net Income quality)
    ocf_start = (anchor - dt.timedelta(days=560)).isoformat()
    try:
        rows, from_cache = _finmind_fetch_dataset("TaiwanStockCashFlowsStatement", code, ocf_start, finmind_token, cache_dir, anchor_date_iso)
        if not from_cache:
            time.sleep(0.18)
        if rows:
            ocf_by_q: dict[str, float] = {}
            for r in rows:
                tp = str(r.get("type", "")).strip()
                if tp == "CashFlowsFromOperatingActivities":
                    qd = str(r.get("date", "")).strip()
                    val = to_float(r.get("value"))
                    if qd and val is not None:
                        ocf_by_q[qd] = val
            ocf_dates = sorted(ocf_by_q.keys())
            if ocf_dates:
                out["fm_ocf_ok"] = True
                out["fm_ocf_status"] = "OK"
                latest_ocf_d = ocf_dates[-1]
                ytd_ocf = ocf_by_q[latest_ocf_d]
                out["ocf_date"] = latest_ocf_d
                out["ytd_ocf_yi"] = ytd_ocf / 1e8
                if len(ocf_dates) >= 2:
                    out["ocf_pos_2q"] = (ocf_by_q[ocf_dates[-1]] > 0 and ocf_by_q[ocf_dates[-2]] > 0)
                else:
                    out["ocf_pos_2q"] = ytd_ocf > 0

                yr_prefix = latest_ocf_d[:4]
                ytd_ni_vals = [
                    by_q[q].get("IncomeAfterTaxes")
                    for q in sorted(by_q.keys())
                    if q.startswith(yr_prefix) and q <= latest_ocf_d and by_q[q].get("IncomeAfterTaxes") is not None
                ]
                ytd_ni = sum(x for x in ytd_ni_vals if x is not None) if ytd_ni_vals else None
                if (ytd_ni is None or ytd_ni <= 0) and cum_net_inc_k and cum_net_inc_k > 0:
                    ytd_ni = cum_net_inc_k * 1000.0
                if ytd_ni and ytd_ni > 0:
                    out["ocf_to_ni_ratio"] = ytd_ocf / ytd_ni
    except RateLimitError as exc:
        out["fm_ocf_status"] = "RATE_LIMITED"
        out["fm_errors"].append(f"ocf:{exc}")
    except Exception as exc:
        out["fm_ocf_status"] = "ERROR"
        out["fm_errors"].append(f"ocf:{exc}")

    # 4. P1-3: 20D daily-priced institutional flows
    chip_start = (anchor - dt.timedelta(days=45)).isoformat()
    try:
        rows, from_cache = _finmind_fetch_dataset(
            "TaiwanStockInstitutionalInvestorsBuySell", code, chip_start, finmind_token, cache_dir, anchor_date_iso
        )
        if not from_cache:
            time.sleep(0.18)
        if rows:
            by_day: dict[str, dict[str, float]] = {}
            for r in rows:
                d_iso = str(r.get("date", "")).strip()
                nm = str(r.get("name", "")).strip()
                net = (to_float(r.get("buy")) or 0.0) - (to_float(r.get("sell")) or 0.0)
                if not d_iso:
                    continue
                bucket = by_day.setdefault(d_iso, {"f": 0.0, "t": 0.0, "d": 0.0})
                if nm in ("Foreign_Investor", "Foreign_Dealer_Self"):
                    bucket["f"] += net
                elif nm == "Investment_Trust":
                    bucket["t"] += net
                elif nm in ("Dealer_self", "Dealer_Hedging"):
                    bucket["d"] += net
            recent_days = sorted(by_day.keys())[-20:]
            if len(recent_days) >= 10:
                f_yi = t_yi = d_yi = 0.0
                for d_iso in recent_days:
                    px = price_map.get(d_iso) or fallback_px
                    b = by_day[d_iso]
                    f_yi += (b["f"] * px) / 1e8
                    t_yi += (b["t"] * px) / 1e8
                    d_yi += (b["d"] * px) / 1e8
                out["fm_inst20_ok"] = True
                out["fm_inst20_status"] = "OK"
                out["inst_horizon"] = "20D_FINMIND"
                out["inst_20d_days"] = len(recent_days)
                out["foreign_20d_yi"] = f_yi
                out["trust_20d_yi"] = t_yi
                out["dealer_20d_yi"] = d_yi
                out["total_inst_20d_yi"] = f_yi + t_yi + d_yi
    except RateLimitError as exc:
        out["fm_inst20_status"] = "RATE_LIMITED"
        out["fm_errors"].append(f"inst20:{exc}")
    except Exception as exc:
        out["fm_inst20_status"] = "ERROR"
        out["fm_errors"].append(f"inst20:{exc}")

    # 5. P1-3: 20D Margin Purchase Balance (融資餘額變化 — 散戶追高反向濾網)
    try:
        rows, _ = _finmind_fetch_dataset(
            "TaiwanStockMarginPurchaseShortSale", code, chip_start, finmind_token, cache_dir, anchor_date_iso
        )
        if rows:
            m_series: list[tuple[str, float]] = []
            for r in rows:
                d_iso = str(r.get("date", "")).strip()
                bal = to_float(r.get("MarginPurchaseTodayBalance"))
                if d_iso and bal is not None:
                    m_series.append((d_iso, bal))
            m_series.sort(key=lambda x: x[0])
            if len(m_series) >= 10:
                out["fm_margin_ok"] = True
                out["fm_margin_status"] = "OK"
                latest_bal = m_series[-1][1]
                base_idx = max(0, len(m_series) - 20)
                base_bal = m_series[base_idx][1]
                out["margin_latest_bal"] = latest_bal
                if base_bal >= 100.0:  # Ignore tiny base (<100 lots) noise
                    out["margin_20d_chg_pct"] = (latest_bal / base_bal - 1.0) * 100.0
    except RateLimitError as exc:
        out["fm_margin_status"] = "RATE_LIMITED"
        out["fm_errors"].append(f"margin:{exc}")
    except Exception as exc:
        out["fm_margin_status"] = "ERROR"
        out["fm_errors"].append(f"margin:{exc}")

    return out


def _fetch_yf_close_series(symbol: str, rng: str = "3mo") -> list[tuple[str, float]]:
    url = YF_CHART_URL.format(symbol=urllib.parse.quote(symbol), rng=rng)
    data = http_get_json(url, timeout=14, retries=2)
    result = data["chart"]["result"][0]
    ts = result.get("timestamp") or []
    closes_raw = ((result.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    series: list[tuple[str, float]] = []
    for t, c in zip(ts, closes_raw):
        if c is None:
            continue
        fv = float(c)
        if fv <= 0:
            continue
        d_iso = dt.datetime.fromtimestamp(t, tz=TAIPEI_TZ).date().isoformat()
        series.append((d_iso, fv))
    return series


def _fetch_twse_market_margin_fallback(anchor_date_iso: str) -> dict[str, Any]:
    """Fallback market margin balance change from TWSE MI_MARGN when FinMind is unavailable."""
    anchor = dt.date.fromisoformat(anchor_date_iso) if anchor_date_iso else dt.datetime.now(TAIPEI_TZ).date()
    points: list[tuple[str, float]] = []
    for offset in range(45):
        d = anchor - dt.timedelta(days=offset)
        if d.weekday() >= 5:
            continue
        ymd = d.strftime("%Y%m%d")
        try:
            resp = http_get_json(TWSE_MI_MARGN_URL.format(ymd=ymd), timeout=12, retries=1)
            if resp.get("stat") != "OK":
                continue
            tables = resp.get("tables") or []
            target_val: float | None = None
            for tbl in tables:
                for row in tbl.get("data") or []:
                    if row and "融資金額" in str(row[0]):
                        # Last column is today's balance (in thousand TWD)
                        v = to_float(row[-1])
                        if v is not None and v > 0:
                            target_val = v * 1000.0
                            break
                if target_val is not None:
                    break
            if target_val is not None:
                points.append((d.isoformat(), target_val))
                if len(points) >= 21:
                    break
        except Exception as exc:
            logger.warning("TWSE MI_MARGN fallback failed for %s: %s", ymd, exc)
        time.sleep(0.25)
    points.sort(key=lambda x: x[0])
    if len(points) >= 21:
        latest_d, latest_v = points[-1]
        base_d, base_v = points[-21]
        return {
            "source": "TWSE_MI_MARGN_FALLBACK",
            "date": latest_d,
            "base_date": base_d,
            "balance_yi": round(latest_v / 1e8, 2),
            "base_balance_yi": round(base_v / 1e8, 2),
            "chg_20d_pct": round((latest_v / base_v - 1.0) * 100.0, 2),
            "days_collected": len(points),
        }
    raise RuntimeError(f"TWSE MI_MARGN fallback insufficient points ({len(points)} < 21)")


def fetch_macro_liquidity(
    anchor_date_iso: str,
    finmind_token: str | None = None,
    cache_dir: str | None = None,
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """M3: Fetch 4 public macro liquidity indicators (USD/TWD, US10Y, Foreign TX OI, Market Margin)."""
    cfg = (rules or DEFAULT_V3_1_RULES)["m3_macro_regime"]
    anchor = dt.date.fromisoformat(anchor_date_iso) if anchor_date_iso else dt.datetime.now(TAIPEI_TZ).date()
    start_45d = (anchor - dt.timedelta(days=50)).isoformat()

    degraded_endpoints: list[str] = []
    active_flags: list[str] = []

    # 1. USD/TWD FX momentum
    fx_sym = str(cfg.get("fx_symbol", "TWD=X"))
    usd_twd: dict[str, Any] = {"symbol": fx_sym, "ok": False, "status": "ERROR", "fx_outflow_pressure": False}
    try:
        series = _fetch_yf_close_series(fx_sym, rng="3mo")
        if len(series) < 21:
            raise RuntimeError(f"Insufficient USD/TWD bars ({len(series)})")
        closes = [p for _, p in series]
        last_d, last_c = series[-1]
        ma20 = sum(closes[-20:]) / 20.0
        base_20 = closes[-21]
        bias_ma20_pct = (last_c / ma20 - 1.0) * 100.0
        dep_20d_pct = (last_c / base_20 - 1.0) * 100.0
        below_ma20 = last_c < ma20
        outflow = dep_20d_pct > float(cfg["fx_outflow_20d_dep_pct"]) and last_c > ma20
        usd_twd = {
            "symbol": fx_sym,
            "ok": True,
            "status": "OK",
            "date": last_d,
            "close": round(last_c, 4),
            "ma20": round(ma20, 4),
            "bias_ma20_pct": round(bias_ma20_pct, 2),
            "dep_20d_pct": round(dep_20d_pct, 2),
            "below_ma20": bool(below_ma20),
            "fx_outflow_pressure": bool(outflow),
        }
        if outflow:
            active_flags.append("FX_OUTFLOW_PRESSURE")
    except Exception as exc:
        usd_twd["error"] = str(exc)
        logger.warning("Macro endpoint usd_twd failed: %s", exc)
        degraded_endpoints.append("usd_twd")

    # 2. US 10Y Treasury Yield
    us10y_sym = str(cfg.get("us10y_symbol", "^TNX"))
    us10y: dict[str, Any] = {"symbol": us10y_sym, "ok": False, "status": "ERROR", "rate_headwind_active": False}
    try:
        series = _fetch_yf_close_series(us10y_sym, rng="3mo")
        if len(series) < 21:
            raise RuntimeError(f"Insufficient US10Y bars ({len(series)})")
        closes = [p for _, p in series]
        last_d, last_lvl = series[-1]
        chg_20d_bps = (last_lvl - closes[-21]) * 100.0
        surge = chg_20d_bps > float(cfg["us10y_20d_surge_bps"])
        high_lvl = last_lvl > float(cfg["us10y_high_level_pct"])
        headwind = surge or high_lvl
        us10y = {
            "symbol": us10y_sym,
            "ok": True,
            "status": "OK",
            "date": last_d,
            "level_pct": round(last_lvl, 3),
            "chg_20d_bps": round(chg_20d_bps, 1),
            "surge_triggered": bool(surge),
            "high_level_triggered": bool(high_lvl),
            "rate_headwind_active": bool(headwind),
        }
        if headwind:
            active_flags.append("RATE_HEADWIND_ACTIVE")
    except Exception as exc:
        us10y["error"] = str(exc)
        logger.warning("Macro endpoint us10y failed: %s", exc)
        degraded_endpoints.append("us10y")

    # 3. Foreign TX Futures Net Open Interest (FinMind)
    foreign_tx: dict[str, Any] = {
        "source": "FinMind:TaiwanFuturesInstitutionalInvestors",
        "ok": False,
        "status": "ERROR",
        "foreign_hedge_extreme": False,
        "foreign_covering_signal": False,
    }
    try:
        rows, from_cache = _finmind_fetch_dataset(
            "TaiwanFuturesInstitutionalInvestors",
            "TX",
            start_45d,
            finmind_token,
            cache_dir,
            anchor_date_iso,
        )
        if not from_cache:
            time.sleep(0.18)
        exact_rows = [r for r in rows if str(r.get("institutional_investors", "")).strip() == "外資"]
        target_rows = exact_rows if exact_rows else [r for r in rows if "外資" in str(r.get("institutional_investors", ""))]
        by_day: dict[str, dict[str, float]] = {}
        for r in target_rows:
            d_iso = str(r.get("date", "")).strip()
            long_oi = to_float(r.get("long_open_interest_balance_volume"))
            short_oi = to_float(r.get("short_open_interest_balance_volume"))
            if not d_iso or long_oi is None or short_oi is None:
                continue
            bucket = by_day.setdefault(d_iso, {"long": 0.0, "short": 0.0})
            bucket["long"] += long_oi
            bucket["short"] += short_oi
        days_sorted = sorted(by_day.keys())
        if len(days_sorted) < 6:
            raise RuntimeError(f"Insufficient TX foreign OI days ({len(days_sorted)})")
        latest_d = days_sorted[-1]
        base5_d = days_sorted[-6]
        net_oi_latest = int(round(by_day[latest_d]["long"] - by_day[latest_d]["short"]))
        net_oi_5d_ago = int(round(by_day[base5_d]["long"] - by_day[base5_d]["short"]))
        net_short_latest = -net_oi_latest
        net_short_5d_ago = -net_oi_5d_ago
        covering_5d = net_short_5d_ago - net_short_latest
        hedge_extreme = net_short_latest > int(cfg["foreign_tx_hedge_extreme_short"])
        covering_sig = covering_5d > int(cfg["foreign_tx_covering_5d_contracts"])
        foreign_tx = {
            "source": "FinMind:TaiwanFuturesInstitutionalInvestors",
            "ok": True,
            "status": "OK",
            "date": latest_d,
            "base_5d_date": base5_d,
            "long_oi": int(round(by_day[latest_d]["long"])),
            "short_oi": int(round(by_day[latest_d]["short"])),
            "net_oi": net_oi_latest,
            "net_short_contracts": net_short_latest,
            "net_oi_5d_ago": net_oi_5d_ago,
            "covering_5d_contracts": covering_5d,
            "foreign_hedge_extreme": bool(hedge_extreme),
            "foreign_covering_signal": bool(covering_sig),
        }
        if hedge_extreme:
            active_flags.append("FOREIGN_HEDGE_EXTREME")
        if covering_sig:
            active_flags.append("FOREIGN_COVERING_SIGNAL")
    except RateLimitError as exc:
        foreign_tx["status"] = "RATE_LIMITED"
        foreign_tx["error"] = str(exc)
        logger.warning("Macro endpoint foreign_tx_oi rate-limited: %s", exc)
        degraded_endpoints.append("foreign_tx_oi")
    except Exception as exc:
        foreign_tx["error"] = str(exc)
        logger.warning("Macro endpoint foreign_tx_oi failed: %s", exc)
        degraded_endpoints.append("foreign_tx_oi")

    # 4. Market-Wide 20D Margin Balance Change (FinMind, fallback TWSE MI_MARGN)
    market_margin: dict[str, Any] = {
        "source": "FinMind:TaiwanStockTotalMarginPurchaseShortSale",
        "ok": False,
        "status": "ERROR",
        "margin_washout_signal": False,
    }
    try:
        rows, from_cache = _finmind_fetch_dataset(
            "TaiwanStockTotalMarginPurchaseShortSale",
            None,
            start_45d,
            finmind_token,
            cache_dir,
            anchor_date_iso,
        )
        if not from_cache:
            time.sleep(0.18)
        m_rows = [
            (str(r.get("date", "")).strip(), to_float(r.get("TodayBalance")))
            for r in rows
            if str(r.get("name", "")).strip() == "MarginPurchaseMoney"
        ]
        m_series = sorted([(d, v) for d, v in m_rows if d and v is not None and v > 0], key=lambda x: x[0])
        if len(m_series) < 21:
            raise RuntimeError(f"Insufficient market margin days ({len(m_series)})")
        latest_d, latest_v = m_series[-1]
        base_d, base_v = m_series[-21]
        chg_20d_pct = (latest_v / base_v - 1.0) * 100.0
        washout = chg_20d_pct < float(cfg["market_margin_washout_20d_pct"])
        market_margin = {
            "source": "FinMind:TaiwanStockTotalMarginPurchaseShortSale",
            "ok": True,
            "status": "OK",
            "date": latest_d,
            "base_date": base_d,
            "balance_yi": round(latest_v / 1e8, 2),
            "base_balance_yi": round(base_v / 1e8, 2),
            "chg_20d_pct": round(chg_20d_pct, 2),
            "days_collected": len(m_series),
            "margin_washout_signal": bool(washout),
        }
        if washout:
            active_flags.append("MARGIN_WASHOUT_SIGNAL")
    except RateLimitError as exc:
        logger.warning("Macro endpoint market_margin rate-limited, trying TWSE fallback: %s", exc)
        try:
            fb = _fetch_twse_market_margin_fallback(anchor_date_iso)
            washout = fb["chg_20d_pct"] < float(cfg["market_margin_washout_20d_pct"])
            market_margin = {**fb, "ok": True, "status": "OK_FALLBACK", "margin_washout_signal": bool(washout), "primary_error": str(exc)}
            if washout:
                active_flags.append("MARGIN_WASHOUT_SIGNAL")
        except Exception as fb_exc:
            market_margin["status"] = "RATE_LIMITED"
            market_margin["error"] = f"{exc} | fallback: {fb_exc}"
            logger.warning("Macro endpoint market_margin fallback failed after rate limit: %s", fb_exc)
            degraded_endpoints.append("market_margin")
    except Exception as exc:
        logger.warning("Macro endpoint market_margin failed, trying TWSE fallback: %s", exc)
        try:
            fb = _fetch_twse_market_margin_fallback(anchor_date_iso)
            washout = fb["chg_20d_pct"] < float(cfg["market_margin_washout_20d_pct"])
            market_margin = {**fb, "ok": True, "status": "OK_FALLBACK", "margin_washout_signal": bool(washout), "primary_error": str(exc)}
            if washout:
                active_flags.append("MARGIN_WASHOUT_SIGNAL")
        except Exception as fb_exc:
            market_margin["error"] = f"{exc} | fallback: {fb_exc}"
            logger.warning("Macro endpoint market_margin fallback failed: %s", fb_exc)
            degraded_endpoints.append("market_margin")

    return {
        "macro_degraded": len(degraded_endpoints) > 0,
        "degraded_endpoints": degraded_endpoints,
        "active_flags": active_flags,
        "usd_twd": usd_twd,
        "us10y": us10y,
        "foreign_tx_oi": foreign_tx,
        "market_margin": market_margin,
    }


def evaluate_market_regime(
    twii: dict[str, Any] | None,
    macro: dict[str, Any] | None = None,
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """M3: 3-state regime machine (DEFENSIVE_BEAR / CAUTIOUS_RECOVERY / BULL_TREND) with macro_degraded cap reduction."""
    cfg = (rules or DEFAULT_V3_1_RULES)["m3_macro_regime"]
    caps = cfg["regime_caps"]
    macro_info = macro or {}
    macro_degraded = bool(macro_info.get("macro_degraded", False))
    cap_red = int(cfg.get("macro_degraded_cap_reduction", 1)) if macro_degraded else 0

    fx = macro_info.get("usd_twd") or {}
    tx = macro_info.get("foreign_tx_oi") or {}

    fx_dep = fx.get("dep_20d_pct") if fx.get("ok") else None
    fx_below_ma20 = bool(fx.get("below_ma20", False)) if fx.get("ok") else False
    tx_net_short = tx.get("net_short_contracts") if tx.get("ok") else None
    tx_hedge_extreme = bool(tx.get("foreign_hedge_extreme", False)) if tx.get("ok") else False
    tx_covering = bool(tx.get("foreign_covering_signal", False)) if tx.get("ok") else False

    macro_bear_triggered = bool(
        fx_dep is not None
        and fx_dep > float(cfg["fx_bear_20d_dep_pct"])
        and tx_net_short is not None
        and tx_net_short > int(cfg["foreign_tx_bear_short"])
    )

    def _finalize(regime: str, base_cap: int, sizing: str, guidance: str, warning: str | None, triggers: list[str]) -> dict[str, Any]:
        final_cap = max(0, base_cap - cap_red)
        if macro_degraded:
            guidance = f"{guidance}（宏觀端點部分缺失 macro_degraded=true，開倉上限再縮減 {cap_red} 檔至 {final_cap} 檔）"
        return {
            "regime": regime,
            "base_pick_cap": base_cap,
            "recommended_pick_cap": final_cap,
            "position_sizing": sizing if final_cap > 0 else "CASH_0PCT",
            "macro_degraded": macro_degraded,
            "macro_degraded_cap_reduction": cap_red,
            "triggers": triggers,
            "guidance": guidance,
            "warning": warning,
        }

    # 1. Macro crisis override -> DEFENSIVE_BEAR
    if macro_bear_triggered:
        return _finalize(
            "DEFENSIVE_BEAR",
            int(caps["DEFENSIVE_BEAR"]),
            "CASH_0PCT",
            f"宏觀流動性惡化（USD/TWD 近20日貶幅 {fx_dep:+.2f}% ＞ +{cfg['fx_bear_20d_dep_pct']}% 且外資期貨淨空單 {tx_net_short:,} 口 ＞ {cfg['foreign_tx_bear_short']:,} 口），進入空頭防禦體制；建議空手觀望（0 檔）。",
            "DEFENSIVE_MACRO_CRISIS",
            ["MACRO_CRISIS_FX_AND_TX"],
        )

    if not twii:
        return _finalize(
            "CAUTIOUS_RECOVERY",
            int(caps["CAUTIOUS_RECOVERY_MIN"]),
            "HALF_SIZE",
            "TAIEX 基準資料缺失，採保守過渡體制控管部位（單檔半倉）。",
            "MISSING_TAIEX_BENCHMARK",
            ["MISSING_TAIEX_BENCHMARK"],
        )

    close = twii.get("yf_adj_close") or twii.get("yf_close")
    ma60 = twii.get("ma60")
    ma120 = twii.get("ma120")
    ma60_slope = twii.get("ma60_slope_20d_pct")
    above_ma20_3d = bool(twii.get("above_ma20_3d", False))
    slope_narrowing_5d = bool(twii.get("ma60_neg_slope_narrowing_5d", False))

    above_ma60 = (close is not None and ma60 is not None and close > ma60)
    above_ma120 = (close is not None and ma120 is not None and close > ma120)
    below_ma120 = (close is not None and ma120 is not None and close < ma120)
    ma60_falling = (ma60_slope is not None and ma60_slope < 0.0)
    ma60_non_neg = (ma60_slope is not None and ma60_slope >= 0.0)

    # 2. BULL_TREND: above MA60 & MA120, MA60 slope >= 0, and no FOREIGN_HEDGE_EXTREME
    if above_ma60 and above_ma120 and ma60_non_neg and not tx_hedge_extreme:
        return _finalize(
            "BULL_TREND",
            int(caps["BULL_TREND"]),
            "FULL_SIZE",
            "大盤站上季線與半年線、季線斜率翻正且無外資極端避險空單，可執行最多 3 檔正常配置。",
            None,
            ["ABOVE_MA60_AND_MA120", "MA60_SLOPE_NON_NEG", "NO_FOREIGN_HEDGE_EXTREME"],
        )

    # 3. CAUTIOUS_RECOVERY (explicit recovery signal)
    tx_recovery_ok = bool(
        (tx_net_short is not None and tx_net_short <= int(cfg["foreign_tx_recovery_max_short"]))
        or tx_covering
    )
    recovery_macro_ok = fx_below_ma20 or tx_recovery_ok
    if above_ma20_3d and slope_narrowing_5d and recovery_macro_ok:
        both_ok = fx_below_ma20 and tx_recovery_ok
        rec_cap = int(caps["CAUTIOUS_RECOVERY_MAX"] if both_ok else caps["CAUTIOUS_RECOVERY_MIN"])
        trigs = ["ABOVE_MA20_3D", "MA60_NEG_SLOPE_NARROWING_5D"]
        if fx_below_ma20:
            trigs.append("FX_BELOW_MA20")
        if tx_recovery_ok:
            trigs.append("TX_SHORT_EASING_OR_COVERING")
        return _finalize(
            "CAUTIOUS_RECOVERY",
            rec_cap,
            "HALF_SIZE",
            f"大盤連 3 日站穩月線、季線負斜率連 5 日收斂且宏觀流動性出現止穩訊號，屬過渡修復體制（上限 {rec_cap} 檔、單檔半倉）。",
            "CAUTIOUS_RECOVERY_REGIME",
            trigs,
        )

    # 4. Technical DEFENSIVE_BEAR: < MA120 and MA60 slope < 0
    if below_ma120 and ma60_falling:
        return _finalize(
            "DEFENSIVE_BEAR",
            int(caps["DEFENSIVE_BEAR"]),
            "CASH_0PCT",
            "大盤跌破半年線且季線斜率下彎，處於空頭防禦體制；建議空手觀望（0 檔），僅留作觀察名單。",
            "DEFENSIVE_MARKET_REGIME",
            ["BELOW_MA120", "MA60_SLOPE_NEG"],
        )

    # 5. Transitional consolidation fallback -> CAUTIOUS_RECOVERY (cap 1 or 2, half-size)
    if (not above_ma60) or tx_hedge_extreme:
        fb_cap = int(caps["CAUTIOUS_RECOVERY_MIN"])
        trigs = ["TRANSITIONAL_CONSOLIDATION"]
        if not above_ma60:
            trigs.append("BELOW_MA60")
        if tx_hedge_extreme:
            trigs.append("FOREIGN_HEDGE_EXTREME")
    else:
        fb_cap = int(caps["CAUTIOUS_RECOVERY_MAX"])
        trigs = ["TRANSITIONAL_CONSOLIDATION"]
    return _finalize(
        "CAUTIOUS_RECOVERY",
        fb_cap,
        "HALF_SIZE",
        f"大盤處於整理或避險過渡期（未達完整多頭條件），維持謹慎過渡體制（上限 {fb_cap} 檔、單檔半倉）。",
        "CAUTIOUS_RECOVERY_REGIME",
        trigs,
    )


def prepare_derived_metrics(
    st: dict[str, Any],
    twii: dict[str, Any] | None,
    rules: dict[str, Any] | None = None,
) -> None:
    """Pre-compute derived metrics before cross-sectional percentile ranking (P1 + M1 + M2)."""
    r_all = rules or DEFAULT_V3_1_RULES
    m2_cfg = r_all["m2_winsor_peak"]

    # 0. M1 sub-industry mapping & BVPS
    sub_code, sub_label = resolve_sub_industry(st.get("code", ""), st.get("industry", ""), r_all)
    st["sub_industry"] = sub_code
    st["sub_industry_label"] = sub_label

    close_px = st.get("close")
    pb_val = st.get("pb")
    if st.get("bvps") is None and close_px and close_px > 0 and pb_val and pb_val > 0:
        st["bvps"] = close_px / pb_val

    # 1. De-duplicated blended revenue YoY
    mrev = st.get("mrev_yoy_pct")
    ytd = st.get("ytd_rev_yoy_pct")
    if st.get("lny_season_adjusted") and ytd is not None:
        st["rev_yoy_blended"] = min(ytd, 150.0)
    elif mrev is not None and ytd is not None:
        st["rev_yoy_blended"] = 0.5 * min(mrev, 150.0) + 0.5 * min(ytd, 120.0)
    elif mrev is not None:
        st["rev_yoy_blended"] = min(mrev, 150.0)
    elif ytd is not None:
        st["rev_yoy_blended"] = min(ytd, 120.0)
    else:
        st["rev_yoy_blended"] = None

    # 2. Effective operating margin
    st["om_eff_pct"] = st.get("q_om_pct") if st.get("q_om_pct") is not None else st.get("op_margin_pct")

    # 3. Institutional flow ratio (% of turnover): prefer 20D FinMind, fallback to 5D bulk
    avg_tv = max(st.get("avg_turnover_20d_yi") or st.get("latest_tv_yi") or 1.0, 0.5)
    if st.get("fm_inst20_ok") and st.get("total_inst_20d_yi") is not None:
        days = max(st.get("inst_20d_days") or 20, 1)
        tot_tv_window = avg_tv * days
        st["inst_eff_ratio_pct"] = (st["total_inst_20d_yi"] / tot_tv_window) * 100.0
        st["trust_eff_ratio_pct"] = ((st.get("trust_20d_yi") or 0.0) / tot_tv_window) * 100.0
        st["inst_eff_f_yi"] = st.get("foreign_20d_yi") or 0.0
        st["inst_eff_t_yi"] = st.get("trust_20d_yi") or 0.0
        st["inst_eff_tot_yi"] = st.get("total_inst_20d_yi") or 0.0
    else:
        tot_tv_window = avg_tv * 5.0
        st["inst_eff_ratio_pct"] = ((st.get("total_inst_5d_yi") or 0.0) / tot_tv_window) * 100.0
        st["trust_eff_ratio_pct"] = ((st.get("trust_5d_yi") or 0.0) / tot_tv_window) * 100.0
        st["inst_eff_f_yi"] = st.get("foreign_5d_yi") or 0.0
        st["inst_eff_t_yi"] = st.get("trust_5d_yi") or 0.0
        st["inst_eff_tot_yi"] = st.get("total_inst_5d_yi") or 0.0

    # 4. Relative Strength vs TAIEX
    twii_r20 = twii.get("ret_20d_pct") if twii else 0.0
    twii_r60 = twii.get("ret_60d_pct") if twii else 0.0
    st["rs_20d_pct"] = (st["ret_20d_pct"] - (twii_r20 or 0.0)) if st.get("ret_20d_pct") is not None else None
    st["rs_60d_pct"] = (st["ret_60d_pct"] - (twii_r60 or 0.0)) if st.get("ret_60d_pct") is not None else None

    # 5. M2: Pure-EPS PEG locked to [0.30, 3.00] (no bonus for ultra-low cyclical PEG < 0.30)
    pe = st.get("pe")
    eps_g = st.get("eps_growth_core_pct")
    if pe is not None and pe > 0 and eps_g is not None and eps_g > 0:
        peg_raw = pe / clamp(eps_g, 10.0, 100.0)
        st["peg_eps"] = peg_raw
        st["peg_eps_raw"] = peg_raw
        st["peg_eps_scored"] = clamp(peg_raw, float(m2_cfg["peg_eps_min"]), float(m2_cfg["peg_eps_max"]))
    else:
        st["peg_eps"] = None
        st["peg_eps_raw"] = None
        st["peg_eps_scored"] = None


def compute_stop_calibration(st: dict[str, Any], rules: dict[str, Any] | None = None) -> dict[str, Any]:
    """G1: Compute invalidation_price, stop_distance_pct, compliant_entry_max (8% hard stop), and WIDE_STOP tag."""
    g1_cfg = (rules or DEFAULT_V3_1_RULES)["g1_governance"]
    hard_stop_pct = float(g1_cfg["hard_stop_pct"])
    wide_thresh = float(g1_cfg["wide_stop_threshold_pct"])
    above_buf = float(g1_cfg["above_ma60_support_buffer"])
    below_buf = float(g1_cfg["below_ma60_swing_low_buffer"])

    close_px = st.get("close") or st.get("yf_adj_close") or 0.0
    adj_close = st.get("yf_adj_close") or close_px
    ma60 = st.get("ma60")
    low_20d = st.get("low_20d")
    atr14_pct = st.get("atr14_pct")

    if close_px <= 0:
        return {
            "invalidation_price": None,
            "invalidation_basis": "MISSING_PRICE",
            "stop_distance_pct": None,
            "stop_distance_display_pct": None,
            "compliant_entry_max": None,
            "wide_stop_wait_pullback": False,
        }

    px_ratio = (close_px / adj_close) if (adj_close and adj_close > 0) else 1.0
    if ma60 is not None and ma60 > 0 and adj_close > ma60:
        ma60_raw = ma60 * px_ratio
        inv = round_to_tw_tick(ma60_raw * (1.0 - above_buf))
        basis = "MA60_SUPPORT_99PCT"
    elif low_20d is not None and 0 < low_20d < close_px:
        inv = round_to_tw_tick(min(low_20d * (1.0 - below_buf), close_px * 0.95))
        basis = "SWING_LOW_20D_98PCT"
    else:
        atr_buf = clamp(2.0 * ((atr14_pct or 4.0) / 100.0), 0.08, 0.15)
        inv = round_to_tw_tick(close_px * (1.0 - atr_buf))
        basis = "ATR_FALLBACK"

    stop_dist_raw = (inv - close_px) / close_px
    compliant_max = round(inv / (1.0 - hard_stop_pct), 2)
    wide_stop = abs(stop_dist_raw) > wide_thresh
    return {
        "invalidation_price": inv,
        "invalidation_basis": basis,
        "stop_distance_pct": round(stop_dist_raw, 4),
        "stop_distance_display_pct": round(stop_dist_raw * 100.0, 2),
        "compliant_entry_max": compliant_max,
        "wide_stop_wait_pullback": bool(wide_stop),
    }


def classify_tier(
    st: dict[str, Any],
    scores: dict[str, Any],
    rules: dict[str, Any] | None = None,
) -> tuple[int, str, str]:
    """G1: Deterministic Tier 1/2/3 classification separating core warnings from overlay/execution tags."""
    g1_cfg = (rules or DEFAULT_V3_1_RULES)["g1_governance"]
    core_warnings = list(scores.get("core_warnings") if scores.get("core_warnings") is not None else (scores.get("warnings") or []))
    adj_close = st.get("yf_adj_close") or st.get("close") or 0.0
    ma20 = st.get("ma20")
    ma60 = st.get("ma60")
    f20 = st.get("inst_eff_f_yi") or 0.0
    vcp = st.get("vcp_contraction_ratio")

    above_ma20 = bool(ma20 is not None and ma20 > 0 and adj_close > ma20)
    above_ma60 = bool(ma60 is not None and ma60 > 0 and adj_close > ma60)
    foreign_buy = f20 > 0.0
    has_peak = "CYCLICAL_PEAK_WARNING" in core_warnings

    # Tier 1: zero core warnings (no CYCLICAL_PEAK_WARNING), above MA20 & MA60, 20D foreign net buy
    if len(core_warnings) == 0 and not has_peak and above_ma20 and above_ma60 and foreign_buy:
        return 1, "Tier 1", "零核心警示、站上月季線、20日外資買超"

    # Tier 2: <= 1 core warning (not NEGATIVE_OCF), VCP < 0.85, 20D foreign net buy
    max_t2_warn = int(g1_cfg["tier2_max_core_warnings"])
    excl_t2 = set(g1_cfg["tier2_excluded_warnings"])
    max_vcp = float(g1_cfg["tier2_max_vcp_ratio"])
    if (
        len(core_warnings) <= max_t2_warn
        and not any(w in excl_t2 for w in core_warnings)
        and vcp is not None
        and vcp < max_vcp
        and foreign_buy
    ):
        return 2, "Tier 2", "至多1項非負OCF警示、VCP<0.85、20日外資買超"

    # Tier 3: secondary watchlist only
    reasons: list[str] = []
    if len(core_warnings) >= 2:
        reasons.append(f"多項核心警示({len(core_warnings)})")
    if "NEGATIVE_OCF" in core_warnings:
        reasons.append("NEGATIVE_OCF")
    if has_peak:
        reasons.append("CYCLICAL_PEAK_WARNING")
    if not foreign_buy:
        reasons.append("20日外資賣超")
    if not reasons:
        reasons.append("未達VCP收斂或均線門檻")
    return 3, "Tier 3", "／".join(reasons)


def compute_final_score(
    st: dict[str, Any],
    twii: dict[str, Any] | None,
    pct_ranks: dict[str, float] | None = None,
    macro: dict[str, Any] | None = None,
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """v3.1: 5-pillar score with M2 winsorization/PEG lock/peak guard, M3 rate sensitivity, and G1 stop calibration."""
    r_all = rules or DEFAULT_V3_1_RULES
    m2_cfg = r_all["m2_winsor_peak"]
    m3_cfg = r_all["m3_macro_regime"]
    ranks = pct_ranks or {}
    core_warnings: list[str] = []
    overlay_tags: list[str] = []
    missing_fields: list[str] = []

    if st.get("is_turnaround_base"):
        overlay_tags.append("TURNAROUND_BASE")

    if "建材營造" in (st.get("industry") or ""):
        core_warnings.append("LUMPY_CONSTRUCTION")
    if st.get("is_attention_stock"):
        core_warnings.append("ATTENTION_STOCK")

    # Pillar 1: Growth & Acceleration (30 pts — winsorized EPS core + turnaround 75th-pct cap)
    rev_blended = st.get("rev_yoy_blended")
    rev_accel = st.get("rev_3m_accel_pp")
    rev_streak = st.get("rev_yoy_streak")
    rev_12m_hi = st.get("rev_is_12m_high")
    eps_core = st.get("eps_growth_core_pct")

    win_min = float(m2_cfg["eps_growth_winsor_min_pct"])
    win_max = float(m2_cfg["eps_growth_winsor_max_pct"])
    eps_core_win = clamp(eps_core, win_min, win_max) if eps_core is not None else None
    eps_rank = ranks.get("eps_growth_core_pct")
    if st.get("is_turnaround_base") and eps_rank is not None:
        eps_rank = min(eps_rank, float(m2_cfg["turnaround_rank_cap"]))

    s_rev = blended_rank_score(rev_blended, ranks.get("rev_yoy_blended"), 12.0, 85.0, 9.0)
    s_accel = blended_rank_score(rev_accel, ranks.get("rev_3m_accel_pp"), -10.0, 25.0, 6.0)
    s_eps = blended_rank_score(eps_core_win, eps_rank, 0.0, 100.0, 12.0)
    s_streak = lin_score_opt(rev_streak, 1.0, 10.0, 2.0)
    s_12m_hi = (1.0 if rev_12m_hi else 0.0) if rev_12m_hi is not None else None

    pillar_growth, miss_g, cov_g = weighted_pillar_score(
        [
            ("rev_yoy_blended", s_rev, 9.0),
            ("rev_3m_accel", s_accel, 6.0),
            ("eps_growth_core", s_eps, 12.0),
            ("rev_yoy_streak", s_streak, 2.0),
            ("rev_is_12m_high", s_12m_hi, 1.0),
        ],
        30.0,
    )
    missing_fields.extend(miss_g)

    # Pillar 2: Profitability, Margin Expansion & Cash Flow Quality (20 pts)
    gm_diff = st.get("gm_yoy_diff_pp")
    om_diff = st.get("om_yoy_diff_pp")
    om_lvl = st.get("om_eff_pct")
    core_ratio = st.get("core_profit_ratio")
    ocf_ratio = st.get("ocf_to_ni_ratio")

    s_gm_exp = blended_rank_score(gm_diff, ranks.get("gm_yoy_diff_pp"), -3.0, 8.0, 5.5)
    s_om_lvl = blended_rank_score(om_lvl, ranks.get("om_eff_pct"), 5.0, 38.0, 3.5)
    s_om_exp = blended_rank_score(om_diff, ranks.get("om_yoy_diff_pp"), -2.5, 7.0, 3.0)
    s_core = lin_score_opt(core_ratio, 0.65, 1.02, 3.5)
    s_ocf = blended_rank_score(
        clamp(ocf_ratio, -0.5, 1.5) if ocf_ratio is not None else None,
        ranks.get("ocf_to_ni_ratio"),
        0.0,
        1.2,
        4.5,
    )

    pillar_margin, miss_m, cov_m = weighted_pillar_score(
        [
            ("gm_yoy_diff", s_gm_exp, 5.5),
            ("om_level", s_om_lvl, 3.5),
            ("om_yoy_diff", s_om_exp, 3.0),
            ("core_profit_ratio", s_core, 3.5),
            ("ocf_to_ni_ratio", s_ocf, 4.5),
        ],
        20.0,
    )
    missing_fields.extend(miss_m)

    # Pillar 3: Institutional Accumulation & Chip Structure (20 pts)
    inst_ratio_pct = st.get("inst_eff_ratio_pct")
    trust_ratio_pct = st.get("trust_eff_ratio_pct")
    f_yi = st.get("inst_eff_f_yi") or 0.0
    t_yi = st.get("inst_eff_t_yi") or 0.0
    tot_yi = st.get("inst_eff_tot_yi") or 0.0

    s_inst_tot = blended_rank_score(inst_ratio_pct, ranks.get("inst_eff_ratio_pct"), -5.0, 15.0, 10.0)
    dual_bonus = 4.0 if (f_yi > 0 and t_yi > 0) else (1.5 if (f_yi > 0 or t_yi > 0) else 0.0)
    s_trust = blended_rank_score(trust_ratio_pct, ranks.get("trust_eff_ratio_pct"), -2.0, 6.0, 6.0)

    pillar_inst, miss_i, _ = weighted_pillar_score(
        [
            ("inst_net_ratio", s_inst_tot, 10.0),
            ("dual_buy_bonus", dual_bonus, 4.0),
            ("trust_net_ratio", s_trust, 6.0),
        ],
        20.0,
    )
    missing_fields.extend(miss_i)

    # Pillar 4: Technical Trend, RS & VCP/VPA Structure (15 pts)
    adj_close = st.get("yf_adj_close") or st.get("close") or 0.0
    ma20 = st.get("ma20")
    ma60 = st.get("ma60")
    ma60_slope = st.get("ma60_slope_20d_pct")
    bias_ma60 = st.get("bias_ma60_pct")
    high52_ratio = st.get("high_52w_ratio")
    rs_60d = st.get("rs_60d_pct")
    vcp_ratio = st.get("vcp_contraction_ratio")
    close_in_range = st.get("close_in_range")

    s_ma: float | None = None
    if ma20 is not None or ma60 is not None:
        s_ma = 0.0
        if ma20 and adj_close > ma20:
            s_ma += 1.5
        if ma60 and adj_close > ma60:
            s_ma += 1.0
        if ma20 and ma60 and ma20 > ma60:
            s_ma += 1.0
        if ma60_slope is not None and ma60_slope > 0:
            s_ma += 1.0
    s_rs60 = blended_rank_score(rs_60d, ranks.get("rs_60d_pct"), -15.0, 35.0, 3.5)
    s_52w = lin_score_opt(high52_ratio, 0.65, 1.0, 3.0)

    s_vcp_vpa: float | None = None
    if vcp_ratio is not None or close_in_range is not None:
        s_vcp = lin_score_opt(-vcp_ratio if vcp_ratio is not None else None, -1.35, -0.55, 2.2) or 0.0
        s_cir = lin_score_opt(close_in_range, 0.20, 0.90, 1.2) or 0.0
        s_brk = 0.6 if st.get("is_vpa_breakout") else 0.0
        s_vcp_vpa = clamp(s_vcp + s_cir + s_brk, 0.0, 4.0)

    pillar_tech_raw, miss_t, _ = weighted_pillar_score(
        [
            ("ma_alignment", s_ma, 4.5),
            ("rs_60d", s_rs60, 3.5),
            ("high_52w_ratio", s_52w, 3.0),
            ("vcp_vpa_structure", s_vcp_vpa, 4.0),
        ],
        15.0,
    )
    missing_fields.extend(miss_t)

    tech_pen = 0.0
    if bias_ma60 is not None:
        if bias_ma60 > 50.0:
            tech_pen += 7.0
            core_warnings.append("EXTREME_OVERHEAT_BIAS50")
        elif bias_ma60 > 35.0:
            tech_pen += 4.0
            core_warnings.append("OVERHEAT_BIAS35")
    if st.get("is_distribution_bar"):
        tech_pen += 4.0
        core_warnings.append("DISTRIBUTION_BAR_WARNING")
    if high52_ratio is not None and high52_ratio < 0.72:
        core_warnings.append("DEEP_PULLBACK_FROM_52W_HIGH")
    pillar_tech = clamp(pillar_tech_raw - tech_pen, 0.0, 15.0)

    # Pillar 5: Pure-EPS Valuation [0.30, 3.00] & Risk Guardrail (15 pts — M2 + M3 RATE_SENSITIVE)
    peg_min = float(m2_cfg["peg_eps_min"])
    peg_max = float(m2_cfg["peg_eps_max"])
    peg_scored = st.get("peg_eps_scored")
    if peg_scored is None and st.get("peg_eps") is not None:
        peg_scored = clamp(float(st["peg_eps"]), peg_min, peg_max)
    peg_rank = ranks.get("peg_eps_scored") if "peg_eps_scored" in ranks else ranks.get("peg_eps")
    if peg_scored is not None:
        s_peg = blended_rank_score(-peg_scored, peg_rank, -peg_max, -peg_min, 8.0)
    elif eps_core is not None and eps_core <= 0:
        s_peg = 0.0
        core_warnings.append("EPS_GROWTH_NON_POSITIVE")
    else:
        s_peg = None

    atr_pct = st.get("atr14_pct")
    dd60 = st.get("max_dd_60d_pct")
    s_atr = blended_rank_score(-atr_pct if atr_pct is not None else None, ranks.get("atr14_pct"), -6.5, -1.8, 3.5)
    s_dd = blended_rank_score(dd60, ranks.get("max_dd_60d_pct"), -28.0, -6.0, 3.5)

    pillar_val_risk_raw, miss_v, _ = weighted_pillar_score(
        [
            ("peg_eps", s_peg, 8.0),
            ("atr14_pct", s_atr, 3.5),
            ("max_dd_60d_pct", s_dd, 3.5),
        ],
        15.0,
    )
    missing_fields.extend(miss_v)

    # M3: Rate sensitivity overlay deduction (-1.5 pts from valuation pillar when US10Y headwind active)
    pe = st.get("pe")
    pb = st.get("pb")
    us10y_info = (macro or {}).get("us10y") or {}
    rate_headwind = bool(us10y_info.get("rate_headwind_active", False))
    rate_pen = 0.0
    if (
        rate_headwind
        and pe is not None
        and pb is not None
        and pe > float(m3_cfg["rate_sensitive_min_pe"])
        and pb > float(m3_cfg["rate_sensitive_min_pb"])
    ):
        rate_pen = float(m3_cfg["rate_sensitive_val_penalty"])
        overlay_tags.append("RATE_SENSITIVE")
    pillar_val_risk = clamp(pillar_val_risk_raw - rate_pen, 0.0, 15.0)

    # Explicit risk & quality penalties
    penalty = 0.0
    if "LUMPY_CONSTRUCTION" in core_warnings:
        penalty += 10.0
    if "ATTENTION_STOCK" in core_warnings:
        penalty += 4.0

    # P1-2: Cash flow quality guardrail (exempt financial/insurance industries)
    ind = st.get("industry") or ""
    is_fin_sector = any(k in ind for k in ("金融", "保險", "金控"))
    if not is_fin_sector and st.get("fm_ocf_ok"):
        ytd_ocf_yi = st.get("ytd_ocf_yi")
        if ytd_ocf_yi is not None and ytd_ocf_yi < 0:
            penalty += 3.0
            core_warnings.append("NEGATIVE_OCF")
        elif ocf_ratio is not None and ocf_ratio < 0.50:
            core_warnings.append("WEAK_OCF_QUALITY")

    # P1-3: Margin purchase crowding penalty
    m_chg = st.get("margin_20d_chg_pct")
    if m_chg is not None:
        if m_chg > 25.0 and tot_yi <= 0:
            penalty += 4.0
            core_warnings.append("MARGIN_SURGE_RETAIL_CROWDING")
        elif m_chg > 35.0:
            penalty += 2.0
            core_warnings.append("HIGH_MARGIN_EXPANSION")

    # M2: Cyclical Peak Earnings Warning (deduct 2.0 pts & barred from Tier 1)
    q_gm = st.get("q_gm_pct")
    gm_med8 = st.get("gm_8q_median_pct")
    gm_spread = (q_gm - gm_med8) if (q_gm is not None and gm_med8 is not None) else st.get("gm_vs_8q_median_pp")
    is_cyclical_peak = bool(
        pe is not None
        and pe < float(m2_cfg["cyclical_peak_max_pe"])
        and gm_spread is not None
        and gm_spread > float(m2_cfg["cyclical_peak_gm_spread_pp"])
        and high52_ratio is not None
        and high52_ratio < float(m2_cfg["cyclical_peak_max_52w_ratio"])
    )
    if is_cyclical_peak:
        penalty += float(m2_cfg["cyclical_peak_penalty"])
        core_warnings.append("CYCLICAL_PEAK_WARNING")

    if missing_fields:
        core_warnings.append("DATA_INCOMPLETE")
        if not st.get("fm_mrev_ok") and not st.get("fm_fin_ok"):
            penalty += 5.0
            core_warnings.append("FINMIND_BOTH_MISSING")
        elif not st.get("fm_fin_ok") or not st.get("fm_mrev_ok"):
            penalty += 2.0

    total_score = clamp(
        pillar_growth + pillar_margin + pillar_inst + pillar_tech + pillar_val_risk - penalty,
        0.0,
        100.0,
    )

    if st.get("q_eps_yoy_pct") is not None and st["q_eps_yoy_pct"] < 0:
        core_warnings.append("LATEST_Q_EPS_YOY_NEG")
    if gm_diff is not None and gm_diff < -2.0:
        core_warnings.append("GM_YOY_CONTRACTION")
    if f_yi < 0 and t_yi < 0:
        core_warnings.append("INST_DUAL_SELL")

    # G1: Stop calibration & WIDE_STOP_WAIT_PULLBACK execution tag (kept out of core_warnings)
    stop_cal = compute_stop_calibration(st, rules=r_all)
    st.update(stop_cal)
    if stop_cal.get("wide_stop_wait_pullback"):
        overlay_tags.append("WIDE_STOP_WAIT_PULLBACK")

    all_tags = list(dict.fromkeys(core_warnings + overlay_tags))

    return {
        "total_score": round(total_score, 2),
        "growth_30": round(pillar_growth, 2),
        "margin_ocf_20": round(pillar_margin, 2),
        "inst_20": round(pillar_inst, 2),
        "tech_vcp_15": round(pillar_tech, 2),
        "val_risk_15": round(pillar_val_risk, 2),
        "rate_sensitive_penalty": round(rate_pen, 2),
        "penalty": round(penalty, 2),
        "growth_coverage_pct": round(cov_g * 100.0, 1),
        "margin_coverage_pct": round(cov_m * 100.0, 1),
        "missing_fields": missing_fields,
        "core_warnings": core_warnings,
        "overlay_tags": overlay_tags,
        "warnings": all_tags,
    }


def select_diversified_top_picks(
    finalists: list[dict[str, Any]],
    max_picks: int = 3,
    max_per_industry: int | None = None,
    rules: dict[str, Any] | None = None,
    series_by_code: dict[str, list[tuple[str, float]]] | None = None,
    allow_tier3: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """M1 + G1: Select Top N picks sorted by (tier, -total_score) with sub-industry cap 1 & industry cap 2 (corr_60d < 0.65)."""
    m1_cfg = (rules or DEFAULT_V3_1_RULES)["m1_diversification"]
    max_sub = int(m1_cfg["max_per_sub_industry"])
    max_ind = int(max_per_industry if max_per_industry is not None else m1_cfg["max_per_industry"])
    corr_max = float(m1_cfg["corr_60d_max"])
    corr_window = int(m1_cfg["corr_window_days"])
    corr_min_overlap = int(m1_cfg["corr_min_overlap_days"])
    s_map = series_by_code or {}

    finalists.sort(key=lambda x: (int(x.get("tier", 3)), -float(x["scores"]["total_score"]), str(x.get("code", ""))))

    selected: list[dict[str, Any]] = []
    sub_counts: dict[str, int] = {}
    selected_by_ind: dict[str, list[dict[str, Any]]] = {}

    for item in finalists:
        item["selected_top3"] = False
        item["sub_industry_capped_out"] = False
        item["industry_capped_out"] = False
        item["industry_corr_capped_out"] = False
        item["tier3_excluded"] = False
        item["corr_60d_with_peer"] = None

        if len(selected) >= max_picks:
            continue

        if not allow_tier3 and int(item.get("tier", 3)) >= 3:
            item["tier3_excluded"] = True
            continue

        ind = (item.get("industry") or "UNKNOWN").strip() or "UNKNOWN"
        sub = (item.get("sub_industry") or ind).strip() or ind

        if sub_counts.get(sub, 0) >= max_sub:
            item["sub_industry_capped_out"] = True
            continue

        peers = selected_by_ind.get(ind, [])
        if len(peers) >= max_ind:
            item["industry_capped_out"] = True
            continue

        if peers:
            # Check 60D adjusted-close daily return Pearson correlation against every existing peer in same industry
            corr_ok = True
            peer_info: dict[str, Any] | None = None
            for peer in peers:
                corr = compute_return_corr_60d(
                    s_map.get(peer["code"]),
                    s_map.get(item["code"]),
                    window=corr_window,
                    min_overlap=corr_min_overlap,
                )
                corr_rounded = round(corr, 4) if corr is not None else None
                peer_info = {
                    "peer_code": peer["code"],
                    "peer_name": peer.get("name", ""),
                    "corr_60d": corr_rounded,
                    "threshold": corr_max,
                }
                if corr is None or corr >= corr_max:
                    corr_ok = False
                    break
            item["corr_60d_with_peer"] = peer_info
            if not corr_ok:
                item["industry_corr_capped_out"] = True
                continue

        sub_counts[sub] = sub_counts.get(sub, 0) + 1
        selected_by_ind.setdefault(ind, []).append(item)
        item["selected_top3"] = True
        selected.append(item)

    return selected, finalists


def format_finalist(
    st: dict[str, Any],
    scores: dict[str, Any],
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tier_num, tier_label, tier_reason = classify_tier(st, scores, rules=rules)
    return {
        "code": st["code"],
        "name": st["name"],
        "market": st["market"],
        "industry": st.get("industry", ""),
        "sub_industry": st.get("sub_industry", st.get("industry", "")),
        "sub_industry_label": st.get("sub_industry_label", st.get("industry", "")),
        "tier": tier_num,
        "tier_label": tier_label,
        "tier_reason": tier_reason,
        "trade_date": st.get("trade_date"),
        "price_basis": st.get("price_basis", "UNADJUSTED"),
        "close": round_opt(st.get("close"), 2),
        "adj_close": round_opt(st.get("yf_adj_close"), 2),
        "invalidation_price": round_opt(st.get("invalidation_price"), 2),
        "invalidation_basis": st.get("invalidation_basis"),
        "stop_distance_pct": round_opt(st.get("stop_distance_pct"), 4),
        "stop_distance_display_pct": round_opt(st.get("stop_distance_display_pct"), 2),
        "compliant_entry_max": round_opt(st.get("compliant_entry_max"), 2),
        "wide_stop_wait_pullback": bool(st.get("wide_stop_wait_pullback", False)),
        "is_attention_stock": bool(st.get("is_attention_stock", False)),
        "lny_season_adjusted": bool(st.get("lny_season_adjusted", False)),
        "is_turnaround_base": bool(st.get("is_turnaround_base", False)),
        "bvps": round_opt(st.get("bvps"), 2),
        "mcap_yi": round_opt(st.get("mcap_yi"), 1),
        "latest_tv_yi": round_opt(st.get("latest_tv_yi"), 2),
        "avg_turnover_20d_yi": round_opt(st.get("avg_turnover_20d_yi"), 2),
        "mrev_ym": st.get("mrev_ym"),
        "mrev_yoy_pct": round_opt(st.get("mrev_yoy_pct"), 2),
        "mrev_mom_pct": round_opt(st.get("mrev_mom_pct"), 2),
        "ytd_rev_yoy_pct": round_opt(st.get("ytd_rev_yoy_pct"), 2),
        "rev_yoy_blended": round_opt(st.get("rev_yoy_blended"), 2),
        "rev_3m_accel_pp": round_opt(st.get("rev_3m_accel_pp"), 2),
        "rev_yoy_streak": st.get("rev_yoy_streak"),
        "rev_is_12m_high": st.get("rev_is_12m_high"),
        "rev_recent_yoy_seq": st.get("rev_recent_yoy_seq", []),
        "mrev_note": st.get("mrev_note", ""),
        "fin_period": st.get("fin_period"),
        "cum_eps": round_opt(st.get("cum_eps"), 2),
        "latest_q_date": st.get("latest_q_date"),
        "q_eps": round_opt(st.get("q_eps"), 2),
        "q_eps_prev_y": round_opt(st.get("q_eps_prev_y"), 2),
        "q_eps_yoy_raw_pct": round_opt(st.get("q_eps_yoy_raw_pct"), 2),
        "q_eps_yoy_pct": round_opt(st.get("q_eps_yoy_pct"), 2),
        "ttm_eps": round_opt(st.get("ttm_eps"), 2),
        "ttm_eps_yoy_raw_pct": round_opt(st.get("ttm_eps_yoy_raw_pct"), 2),
        "ttm_eps_yoy_pct": round_opt(st.get("ttm_eps_yoy_pct"), 2),
        "eps_growth_core_pct": round_opt(st.get("eps_growth_core_pct"), 2),
        "gross_margin_pct": round_opt(st.get("q_gm_pct") if st.get("q_gm_pct") is not None else st.get("gross_margin_pct"), 2),
        "gm_8q_median_pct": round_opt(st.get("gm_8q_median_pct"), 2),
        "gm_vs_8q_median_pp": round_opt(st.get("gm_vs_8q_median_pp"), 2),
        "gm_yoy_diff_pp": round_opt(st.get("gm_yoy_diff_pp"), 2),
        "op_margin_pct": round_opt(st.get("om_eff_pct"), 2),
        "om_yoy_diff_pp": round_opt(st.get("om_yoy_diff_pp"), 2),
        "core_profit_ratio": round_opt(st.get("core_profit_ratio"), 3),
        "ocf_date": st.get("ocf_date"),
        "ytd_ocf_yi": round_opt(st.get("ytd_ocf_yi"), 2),
        "ocf_to_ni_ratio": round_opt(st.get("ocf_to_ni_ratio"), 2),
        "ocf_pos_2q": st.get("ocf_pos_2q"),
        "inst_horizon": st.get("inst_horizon", "5D_FALLBACK"),
        "foreign_5d_yi": round_opt(st.get("foreign_5d_yi"), 2),
        "trust_5d_yi": round_opt(st.get("trust_5d_yi"), 2),
        "total_inst_5d_yi": round_opt(st.get("total_inst_5d_yi"), 2),
        "foreign_20d_yi": round_opt(st.get("foreign_20d_yi"), 2),
        "trust_20d_yi": round_opt(st.get("trust_20d_yi"), 2),
        "total_inst_20d_yi": round_opt(st.get("total_inst_20d_yi"), 2),
        "inst_eff_ratio_pct": round_opt(st.get("inst_eff_ratio_pct"), 2),
        "margin_20d_chg_pct": round_opt(st.get("margin_20d_chg_pct"), 2),
        "pe": round_opt(st.get("pe"), 2),
        "pb": round_opt(st.get("pb"), 2),
        "div_yield": round_opt(st.get("div_yield"), 2),
        "peg_eps": round_opt(st.get("peg_eps_raw"), 2),
        "peg_eps_scored": round_opt(st.get("peg_eps_scored"), 2),
        "ma20": round_opt(st.get("ma20"), 2),
        "ma60": round_opt(st.get("ma60"), 2),
        "ma120": round_opt(st.get("ma120"), 2),
        "ma60_slope_20d_pct": round_opt(st.get("ma60_slope_20d_pct"), 2),
        "bias_ma60_pct": round_opt(st.get("bias_ma60_pct"), 2),
        "ret_20d_pct": round_opt(st.get("ret_20d_pct"), 2),
        "ret_60d_pct": round_opt(st.get("ret_60d_pct"), 2),
        "ret_120d_pct": round_opt(st.get("ret_120d_pct"), 2),
        "rs_20d_pct": round_opt(st.get("rs_20d_pct"), 2),
        "rs_60d_pct": round_opt(st.get("rs_60d_pct"), 2),
        "high_52w": round_opt(st.get("high_52w"), 2),
        "high_52w_ratio": round_opt(st.get("high_52w_ratio"), 3),
        "atr14_pct": round_opt(st.get("atr14_pct"), 2),
        "atr20_pct": round_opt(st.get("atr20_pct"), 2),
        "atr_20": round_opt(st.get("atr_20"), 2),
        "high_20d": round_opt(st.get("high_20d"), 2),
        "vcp_contraction_ratio": round_opt(st.get("vcp_contraction_ratio"), 3),
        "latest_vol_ratio": round_opt(st.get("latest_vol_ratio"), 2),
        "close_in_range": round_opt(st.get("close_in_range"), 3),
        "is_distribution_bar": bool(st.get("is_distribution_bar", False)),
        "is_vpa_breakout": bool(st.get("is_vpa_breakout", False)),
        "max_dd_60d_pct": round_opt(st.get("max_dd_60d_pct"), 2),
        "scores": scores,
        "fm_mrev_ok": st.get("fm_mrev_ok", False),
        "fm_fin_ok": st.get("fm_fin_ok", False),
        "fm_ocf_ok": st.get("fm_ocf_ok", False),
        "fm_inst20_ok": st.get("fm_inst20_ok", False),
        "fm_margin_ok": st.get("fm_margin_ok", False),
    }


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def validate_critical_market_integrity(
    scan_output: dict[str, Any],
    extra_errors: list[str] | None = None,
) -> list[str]:
    """Fail-Closed validator checking schema errors, FinMind coverage, and NaN/Inf/negative market fields."""
    errors: list[str] = [str(e).strip() for e in (extra_errors or []) if str(e).strip()]
    di = scan_output.get("data_integrity") if isinstance(scan_output.get("data_integrity"), dict) else {}
    di_status = str(di.get("status") or "").strip().upper()
    min_req = di.get("min_finmind_coverage_required", 0.80)
    min_pct = (float(min_req) * 100.0) if _is_finite_number(min_req) else 80.0

    if di_status in ("DEGRADED", "FAIL"):
        errors.append(f"DATA_INTEGRITY_{di_status}: scan data_integrity status is {di_status}")
    for key, label in (
        ("finmind_mrev_coverage_pct", "FinMind MRev"),
        ("finmind_fin_coverage_pct", "FinMind Fin"),
    ):
        cov_val = di.get(key)
        if cov_val is not None:
            if not _is_finite_number(cov_val):
                errors.append(f"FINMIND_COVERAGE_INVALID: {key}={cov_val!r}")
            elif float(cov_val) < min_pct:
                errors.append(
                    f"FINMIND_COVERAGE_BELOW_THRESHOLD: {label} {float(cov_val):.1f}% < {min_pct:.1f}%"
                )

    latest_date = str(scan_output.get("latest_trade_date") or "").strip()
    if not latest_date:
        errors.append("MISSING_DATA_DATE: latest_trade_date is empty")

    taiex = scan_output.get("taiex_summary")
    if isinstance(taiex, dict):
        t_close = taiex.get("close")
        if t_close is None or not _is_finite_number(t_close) or float(t_close) <= 0.0:
            errors.append(f"CRITICAL_MARKET_FIELD_INVALID: taiex_summary.close={t_close!r}")

    core_codes = {
        str(x.get("code") or "").strip()
        for x in (list(scan_output.get("recommended_picks") or []) + list(scan_output.get("core_observation_top3") or []))
        if isinstance(x, dict)
    }
    seen_codes: set[str] = set()
    for bucket_name in ("recommended_picks", "core_observation_top3", "top_finalists"):
        for item in scan_output.get(bucket_name) or []:
            if not isinstance(item, dict):
                errors.append(f"CRITICAL_MARKET_FIELD_INVALID: {bucket_name} contains non-dict entry")
                continue
            code = str(item.get("code") or "").strip() or "UNKNOWN"
            if code in seen_codes:
                continue
            seen_codes.add(code)

            close_val = item.get("close")
            if not _is_finite_number(close_val) or float(close_val) <= 0.0:
                errors.append(f"CRITICAL_MARKET_FIELD_INVALID: {code}.close={close_val!r}")

            inv_val = item.get("invalidation_price")
            if code in core_codes or inv_val is not None:
                if not _is_finite_number(inv_val) or float(inv_val) <= 0.0:
                    errors.append(f"CRITICAL_MARKET_FIELD_INVALID: {code}.invalidation_price={inv_val!r}")

            for atr_key in ("atr_20", "atr20_pct", "atr14_pct"):
                atr_val = item.get(atr_key)
                if atr_val is not None and (not _is_finite_number(atr_val) or float(atr_val) < 0.0):
                    errors.append(f"CRITICAL_MARKET_FIELD_INVALID: {code}.{atr_key}={atr_val!r}")

            scores = item.get("scores") if isinstance(item.get("scores"), dict) else {}
            tot_score = scores.get("total_score")
            if not _is_finite_number(tot_score):
                errors.append(f"CRITICAL_MARKET_FIELD_INVALID: {code}.scores.total_score={tot_score!r}")

    deduped: list[str] = []
    seen_err: set[str] = set()
    for e in errors:
        if e not in seen_err:
            seen_err.add(e)
            deduped.append(e)
    return deduped


def _export_engine_contract_if_requested(
    output: dict[str, Any],
    args: argparse.Namespace,
    rules: dict[str, Any],
    extra_error_reasons: list[str] | None = None,
) -> None:
    export_path = getattr(args, "export_engine_json", None)
    if not export_path:
        return
    import export_engine_contract as eec

    default_dir = getattr(args, "export_engine_dir", "output") or "output"
    contract, written = eec.export_engine_contract(
        output,
        output_path=export_path,
        default_output_dir=default_dir,
        extra_error_reasons=extra_error_reasons,
        rules=rules,
    )
    print(
        f"Contract v{contract.schema_version} exported "
        f"(integrity={contract.data_integrity}, candidates={len(contract.candidates)}) -> {', '.join(written)}",
        file=sys.stderr,
    )


def _is_critical_non_coverage_error(err: str) -> bool:
    return not (
        err.startswith("DATA_INTEGRITY_DEGRADED:")
        or err.startswith("FINMIND_COVERAGE_BELOW_THRESHOLD:")
    )



def cmd_scan(args: argparse.Namespace) -> None:
    rules = load_rules_config(args.config)
    engine_ver = str(rules.get("engine_version") or ENGINE_VERSION)
    date_ctx = {"twse_date": "", "tpex_date": ""}
    try:
        _execute_scan(args, rules, engine_ver, date_ctx)
    except ValueError as exc:
        err_msg = f"SCHEMA_VALIDATION_FAILED: {exc}"
        logger.error("FAIL-CLOSED schema validation failure: %s", exc)
        latest_date = max(d for d in [date_ctx["twse_date"], date_ctx["tpex_date"]] if d) if (date_ctx["twse_date"] or date_ctx["tpex_date"]) else ""
        fail_output = {
            "schema_version": engine_ver,
            "engine_version": engine_ver,
            "config_loaded": args.config or "config/v3_1_rules.json (auto/default)",
            "run_date_taipei": dt.datetime.now(TAIPEI_TZ).date().isoformat(),
            "run_timestamp_taipei": dt.datetime.now(TAIPEI_TZ).isoformat(),
            "latest_trade_date": latest_date,
            "twse_trade_date": date_ctx["twse_date"],
            "tpex_trade_date": date_ctx["tpex_date"],
            "data_integrity": {
                "status": "FAIL",
                "min_finmind_coverage_required": args.min_finmind_coverage,
                "error_reasons": [err_msg],
                "schema_errors": [str(exc)],
                "macro_degraded": False,
                "macro_degraded_endpoints": [],
            },
            "risk_filter_status": {},
            "macro_liquidity": {"macro_degraded": False, "degraded_endpoints": [], "active_flags": []},
            "market_regime": {
                "regime": "DEFENSIVE_BEAR",
                "base_pick_cap": 0,
                "recommended_pick_cap": 0,
                "position_sizing": "CASH_0PCT",
                "macro_degraded": False,
                "macro_degraded_cap_reduction": 0,
                "triggers": ["SCHEMA_VALIDATION_FAILED"],
                "guidance": f"資料結構或恆等式校驗失敗（Fail-Closed）：{exc}",
                "warning": "FAIL_CLOSED_SCHEMA_ERROR",
            },
            "taiex_summary": None,
            "universe_stats": {},
            "selection_rules": {},
            "recommended_picks": [],
            "core_observation_top3": [],
            "top_finalists": [],
        }
        out_parent = os.path.dirname(os.path.abspath(args.out))
        if out_parent:
            os.makedirs(out_parent, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(fail_output, f, ensure_ascii=False, indent=2)
        _export_engine_contract_if_requested(fail_output, args, rules, extra_error_reasons=[err_msg])
        print(f"CRITICAL: FAIL-CLOSED {err_msg}", file=sys.stderr)
        sys.exit(2)


def _execute_scan(
    args: argparse.Namespace,
    rules: dict[str, Any],
    engine_ver: str,
    date_ctx: dict[str, str],
) -> None:
    twse_map, twse_date = parse_twse_universe()
    date_ctx["twse_date"] = twse_date
    tpex_map, tpex_date = parse_tpex_universe(twse_date)
    date_ctx["tpex_date"] = tpex_date
    latest_date = max(d for d in [twse_date, tpex_date] if d) if (twse_date or tpex_date) else ""

    print("[5/8] Fetching TWSE & TPEx disposition/attention risk lists...", file=sys.stderr)
    risk_lists = fetch_risk_lists(latest_date)
    print(f" Risk lists status: {risk_lists['status']}", file=sys.stderr)

    all_stocks = list(twse_map.values()) + list(tpex_map.values())
    stage1_top, s1_stats = apply_stage1_filters(
        all_stocks,
        args.top_enrich,
        risk_lists["disposition_codes"],
        risk_lists["attention_codes"],
    )
    print(
        f"[6/8] Universe: TWSE={len(twse_map)}, TPEx={len(tpex_map)} | "
        f"Excluded disp={s1_stats['excluded_disposition']}, altered={s1_stats['excluded_altered_trading']} | "
        f"Stage-1 passed={s1_stats['stage1_passed']}, enriching top {len(stage1_top)}...",
        file=sys.stderr,
    )

    fm_token = args.finmind_token or os.environ.get("FINMIND_TOKEN")
    print("[7/8] Fetching macro liquidity indicators (USD/TWD, US10Y, Foreign TX OI, Market Margin)...", file=sys.stderr)
    macro_liquidity = fetch_macro_liquidity(
        latest_date,
        finmind_token=fm_token,
        cache_dir=args.cache_dir,
        rules=rules,
    )
    print(
        f" Macro status: degraded={macro_liquidity['macro_degraded']} | flags={macro_liquidity['active_flags']}",
        file=sys.stderr,
    )

    twii = fetch_yf_metrics("^TWII", rng="1y")
    market_regime = evaluate_market_regime(twii, macro=macro_liquidity, rules=rules)
    print(
        f" Market Regime: {market_regime['regime']} (base_cap={market_regime['base_pick_cap']}, "
        f"cap={market_regime['recommended_pick_cap']}, sizing={market_regime['position_sizing']})",
        file=sys.stderr,
    )

    def _yf_worker(st: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        suffix = ".TW" if st["market"] == "TWSE" else ".TWO"
        return st["code"], fetch_yf_metrics(f"{st['code']}{suffix}", rng="1y")

    yf_results: dict[str, dict[str, Any] | None] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for code, res in ex.map(_yf_worker, stage1_top):
            yf_results[code] = res
    yf_hits = sum(1 for v in yf_results.values() if v is not None)
    print(f" YF enriched (adjusted + VCP/VPA + 60D series): {yf_hits}/{len(stage1_top)} | TAIEX={'OK' if twii else 'MISSING'}", file=sys.stderr)

    print("[8/8] Enriching Stage-2 finalists via FinMind (MRev, Fin/8Q-GM, OCF, 20D Inst, 20D Margin)...", file=sys.stderr)

    enriched_pool: list[dict[str, Any]] = []
    series_by_code: dict[str, list[tuple[str, float]]] = {}
    fm_mrev_hits = 0
    fm_fin_hits = 0
    fm_ocf_hits = 0
    fm_inst20_hits = 0
    fm_margin_hits = 0
    fm_rate_limited = 0
    fm_errors = 0
    stage2_liquidity_filtered = 0

    for st in stage1_top:
        ym = yf_results.get(st["code"])
        if ym:
            st.update(ym)
            if ym.get("_adj_close_series"):
                series_by_code[st["code"]] = ym["_adj_close_series"]
            if (st.get("avg_turnover_20d_yi") or 0.0) < 1.0:
                stage2_liquidity_filtered += 1
                continue

        close_px = st.get("close")
        pb_val = st.get("pb")
        bvps = (close_px / pb_val) if (close_px and close_px > 0 and pb_val and pb_val > 0) else None
        st["bvps"] = bvps

        fm = fetch_finmind_enrichment(
            st["code"],
            latest_date,
            raw_price_by_date=st.get("_raw_price_by_date"),
            latest_close=st.get("close"),
            cum_net_inc_k=st.get("cum_net_inc_k"),
            bvps=bvps,
            finmind_token=fm_token,
            cache_dir=args.cache_dir,
            rules=rules,
        )
        st.update(fm)
        if fm.get("fm_mrev_ok"):
            fm_mrev_hits += 1
        if fm.get("fm_fin_ok"):
            fm_fin_hits += 1
        if fm.get("fm_ocf_ok"):
            fm_ocf_hits += 1
        if fm.get("fm_inst20_ok"):
            fm_inst20_hits += 1
        if fm.get("fm_margin_ok"):
            fm_margin_hits += 1
        if any(
            fm.get(k) == "RATE_LIMITED"
            for k in ("fm_mrev_status", "fm_fin_status", "fm_ocf_status", "fm_inst20_status", "fm_margin_status")
        ):
            fm_rate_limited += 1
        if fm.get("fm_errors"):
            fm_errors += 1

        prepare_derived_metrics(st, twii, rules=rules)
        enriched_pool.append(st)

    # P1-4 + M2: Compute cross-sectional percentile ranks across qualified pool using winsorized metrics & locked PEG
    rank_specs = [
        ("rev_yoy_blended", True),
        ("rev_3m_accel_pp", True),
        ("eps_growth_core_pct", True),
        ("gm_yoy_diff_pp", True),
        ("om_eff_pct", True),
        ("om_yoy_diff_pp", True),
        ("ocf_to_ni_ratio", True),
        ("inst_eff_ratio_pct", True),
        ("trust_eff_ratio_pct", True),
        ("rs_60d_pct", True),
        ("peg_eps_scored", False),  # Lower PEG is better (clamped [0.30, 3.00])
        ("atr14_pct", False),       # Lower volatility is better
        ("max_dd_60d_pct", True),   # Less negative drawdown is better
    ]
    ranks_by_code = compute_cross_sectional_ranks(enriched_pool, rank_specs)

    # M2: Cap TURNAROUND_BASE stocks at 75th percentile on EPS growth ranks
    turnaround_cap = float(rules["m2_winsor_peak"]["turnaround_rank_cap"])
    for st in enriched_pool:
        if st.get("is_turnaround_base"):
            r_map = ranks_by_code.get(st["code"], {})
            if "eps_growth_core_pct" in r_map:
                r_map["eps_growth_core_pct"] = min(r_map["eps_growth_core_pct"], turnaround_cap)
            if "ttm_eps_yoy_pct" in r_map:
                r_map["ttm_eps_yoy_pct"] = min(r_map["ttm_eps_yoy_pct"], turnaround_cap)

    finalists: list[dict[str, Any]] = []
    for st in enriched_pool:
        scores = compute_final_score(
            st,
            twii,
            ranks_by_code.get(st["code"]),
            macro=macro_liquidity,
            rules=rules,
        )
        finalists.append(format_finalist(st, scores, rules=rules))

    qualified_n = len(finalists)
    mrev_cov = (fm_mrev_hits / qualified_n) if qualified_n > 0 else 1.0
    fin_cov = (fm_fin_hits / qualified_n) if qualified_n > 0 else 1.0
    ocf_cov = (fm_ocf_hits / qualified_n) if qualified_n > 0 else 1.0
    inst20_cov = (fm_inst20_hits / qualified_n) if qualified_n > 0 else 1.0
    margin_cov = (fm_margin_hits / qualified_n) if qualified_n > 0 else 1.0
    macro_rate_limited = sum(
        1
        for k in ("usd_twd", "us10y", "foreign_tx_oi", "market_margin")
        if (macro_liquidity.get(k) or {}).get("status") == "RATE_LIMITED"
    )
    # Gate strictly on core fundamental datasets (MRev & Fin)
    is_degraded = qualified_n > 0 and (mrev_cov < args.min_finmind_coverage or fin_cov < args.min_finmind_coverage)

    # G1: Deterministic Tiering sort (Tier ASC, total_score DESC, code ASC)
    finalists.sort(key=lambda x: (x["tier"], -x["scores"]["total_score"], x["code"]))

    effective_max_ind = (
        args.max_per_industry
        if args.max_per_industry is not None
        else int(rules["m1_diversification"]["max_per_industry"])
    )
    selection_rules_override = copy.deepcopy(rules)
    selection_rules_override["m1_diversification"]["max_per_industry"] = effective_max_ind

    # Core Observation Top 3 strictly excludes Tier 3 & enforces M1 sub-industry + 60D corr < 0.65
    core_observation_top3, finalists = select_diversified_top_picks(
        finalists,
        max_picks=args.max_picks,
        rules=selection_rules_override,
        series_by_code=series_by_code,
        allow_tier3=False,
    )

    effective_pick_cap = min(args.max_picks, market_regime["recommended_pick_cap"])
    recommended_picks = core_observation_top3[:effective_pick_cap] if effective_pick_cap > 0 else []
    rec_codes = {x["code"] for x in recommended_picks}
    for item in finalists:
        item["recommended_pick"] = item["code"] in rec_codes

    top_finalists = finalists[: args.top_final]

    taiex_summary = None
    if twii:
        taiex_summary = {
            "date": twii.get("yf_date"),
            "close": round_opt(twii.get("yf_close"), 2),
            "ma20": round_opt(twii.get("ma20"), 2),
            "ma60": round_opt(twii.get("ma60"), 2),
            "ma120": round_opt(twii.get("ma120"), 2),
            "ma60_slope_20d_pct": round_opt(twii.get("ma60_slope_20d_pct"), 2),
            "above_ma20_3d": bool(twii.get("above_ma20_3d", False)),
            "ma60_neg_slope_narrowing_5d": bool(twii.get("ma60_neg_slope_narrowing_5d", False)),
            "ret_5d_pct": round_opt(twii.get("ret_5d_pct"), 2),
            "ret_20d_pct": round_opt(twii.get("ret_20d_pct"), 2),
            "ret_60d_pct": round_opt(twii.get("ret_60d_pct"), 2),
            "ret_120d_pct": round_opt(twii.get("ret_120d_pct"), 2),
            "high_52w": round_opt(twii.get("high_52w"), 2),
            "high_52w_ratio": round_opt(twii.get("high_52w_ratio"), 3),
        }

    m1_cfg = rules["m1_diversification"]
    output = {
        "schema_version": engine_ver,
        "engine_version": engine_ver,
        "config_loaded": args.config or "config/v3_1_rules.json (auto/default)",
        "run_date_taipei": dt.datetime.now(TAIPEI_TZ).date().isoformat(),
        "run_timestamp_taipei": dt.datetime.now(TAIPEI_TZ).isoformat(),
        "latest_trade_date": latest_date,
        "twse_trade_date": twse_date,
        "tpex_trade_date": tpex_date,
        "data_integrity": {
            "status": "DEGRADED" if is_degraded else "OK",
            "min_finmind_coverage_required": args.min_finmind_coverage,
            "finmind_mrev_coverage_pct": round(mrev_cov * 100.0, 1),
            "finmind_fin_coverage_pct": round(fin_cov * 100.0, 1),
            "finmind_ocf_coverage_pct": round(ocf_cov * 100.0, 1),
            "finmind_inst20_coverage_pct": round(inst20_cov * 100.0, 1),
            "finmind_margin_coverage_pct": round(margin_cov * 100.0, 1),
            "finmind_rate_limited_count": fm_rate_limited + macro_rate_limited,
            "finmind_error_stocks": fm_errors,
            "macro_degraded": bool(macro_liquidity["macro_degraded"]),
            "macro_degraded_endpoints": list(macro_liquidity["degraded_endpoints"]),
            "cross_sectional_rank_active": qualified_n >= 5,
        },
        "risk_filter_status": risk_lists["status"],
        "macro_liquidity": macro_liquidity,
        "market_regime": market_regime,
        "taiex_summary": taiex_summary,
        "universe_stats": {
            "twse_common_stocks": len(twse_map),
            "tpex_common_stocks": len(tpex_map),
            "total_scanned": len(all_stocks),
            "excluded_disposition": s1_stats["excluded_disposition"],
            "excluded_altered_trading": s1_stats["excluded_altered_trading"],
            "flagged_attention": s1_stats["flagged_attention"],
            "stage1_passed": s1_stats["stage1_passed"],
            "stage2_enriched": len(stage1_top),
            "stage2_liquidity_filtered": stage2_liquidity_filtered,
            "stage2_qualified": qualified_n,
            "finmind_mrev_enriched": fm_mrev_hits,
            "finmind_fin_enriched": fm_fin_hits,
            "finmind_ocf_enriched": fm_ocf_hits,
            "finmind_inst20_enriched": fm_inst20_hits,
            "finmind_margin_enriched": fm_margin_hits,
        },
        "selection_rules": {
            "max_picks_requested": args.max_picks,
            "effective_pick_cap": effective_pick_cap,
            "max_per_sub_industry": int(m1_cfg["max_per_sub_industry"]),
            "max_per_industry": effective_max_ind,
            "corr_60d_max": float(m1_cfg["corr_60d_max"]),
        },
        "recommended_picks": recommended_picks,
        "core_observation_top3": core_observation_top3,
        "top_finalists": top_finalists,
    }

    integrity_errors = validate_critical_market_integrity(output)
    output["data_integrity"]["error_reasons"] = integrity_errors
    critical_non_cov = [e for e in integrity_errors if _is_critical_non_coverage_error(e)]
    if critical_non_cov:
        output["data_integrity"]["status"] = "FAIL"
        output["recommended_picks"] = []
        output["core_observation_top3"] = []

    out_parent = os.path.dirname(os.path.abspath(args.out))
    if out_parent:
        os.makedirs(out_parent, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    _export_engine_contract_if_requested(output, args, rules, extra_error_reasons=integrity_errors)

    if critical_non_cov:
        msg = f"CRITICAL: FAIL-CLOSED market integrity failure: {'; '.join(critical_non_cov[:5])}"
        logger.error(msg)
        print(msg, file=sys.stderr)
        sys.exit(2)

    if is_degraded:
        msg = (
            f"CRITICAL: FinMind core coverage degraded "
            f"(mrev={mrev_cov*100:.1f}%, fin={fin_cov*100:.1f}%, "
            f"rate_limited={fm_rate_limited + macro_rate_limited}, required>={args.min_finmind_coverage*100:.0f}%)."
        )
        logger.error(msg)
        print(msg, file=sys.stderr)
        if not args.allow_degraded:
            print("ABORTING with exit code 2 (use --allow-degraded to override).", file=sys.stderr)
            sys.exit(2)

    print(
        f"DONE: v{engine_ver} Saved {len(recommended_picks)} recommended pick(s), "
        f"{len(core_observation_top3)} core observation(s), & {len(top_finalists)} finalists to {args.out}",
        file=sys.stderr,
    )


def _lookup_series_price(series: list[tuple[str, float, float]], target_date: str | None) -> tuple[float | None, float | None]:
    if not series or not target_date:
        return None, None
    best: tuple[float, float] | None = None
    for d_iso, adj_c, raw_c in series:
        if d_iso <= target_date:
            best = (adj_c, raw_c)
        else:
            break
    if best is None:
        return None, None
    return best


def cmd_track(args: argparse.Namespace) -> None:
    """P0-2: Track historical picks using dividend/split-adjusted total returns (1y lookback)."""
    with open(args.history, "r", encoding="utf-8") as f:
        history = json.load(f)

    weeks = history.get("weeks") or []
    if not weeks:
        out = {
            "as_of_date": dt.datetime.now(TAIPEI_TZ).date().isoformat(),
            "weeks_tracked": 0,
            "summary": "首次基準建檔，尚無歷史績效紀錄",
            "records": [],
        }
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print("DONE: 0 weeks in history.", file=sys.stderr)
        return

    twii = fetch_yf_metrics("^TWII", rng="1y", include_series=True)
    twii_now = twii.get("yf_adj_close") if twii else None
    twii_date = twii.get("yf_date") if twii else None
    twii_series = twii.get("adj_series", []) if twii else []

    unique_symbols: dict[str, str] = {}
    for w in weeks:
        for p in w.get("picks") or []:
            code = str(p.get("code", "")).strip()
            mkt = str(p.get("market", "TWSE")).strip()
            suffix = ".TWO" if mkt.upper() == "TPEX" else ".TW"
            unique_symbols[code] = f"{code}{suffix}"

    latest_data: dict[str, dict[str, Any]] = {}
    for code, sym in unique_symbols.items():
        ym = fetch_yf_metrics(sym, rng="1y", include_series=True)
        if ym:
            latest_data[code] = ym

    records: list[dict[str, Any]] = []
    all_rets: list[float] = []
    all_alphas: list[float] = []
    pos_count = 0
    beat_count = 0
    invalidation_alerts = 0

    for w in weeks:
        w_date = w.get("week_date")
        t_date = w.get("trade_date") or w_date
        t_base_adj, _ = _lookup_series_price(twii_series, t_date)
        t_base = t_base_adj or to_float(w.get("taiex_close"))
        taiex_ret = ((twii_now / t_base - 1.0) * 100.0) if (twii_now and t_base and t_base > 0) else None
        week_picks_out: list[dict[str, Any]] = []
        for p in w.get("picks") or []:
            code = str(p.get("code", "")).strip()
            entry_raw = to_float(p.get("entry_price"))
            inv = to_float(p.get("invalidation_price"))
            cur_info = latest_data.get(code)
            cur_raw_px = cur_info["yf_close"] if cur_info else None
            cur_adj_px = cur_info["yf_adj_close"] if cur_info else None

            entry_adj = None
            if cur_info:
                entry_adj, _ = _lookup_series_price(cur_info.get("adj_series", []), t_date)
            if cur_adj_px and entry_adj and entry_adj > 0:
                ret_pct = (cur_adj_px / entry_adj - 1.0) * 100.0
                return_basis = "TOTAL_RETURN_ADJ"
            elif cur_raw_px and entry_raw and entry_raw > 0:
                ret_pct = (cur_raw_px / entry_raw - 1.0) * 100.0
                return_basis = "PRICE_ONLY_FALLBACK"
            else:
                ret_pct = None
                return_basis = "MISSING"

            raw_ret_pct = ((cur_raw_px / entry_raw - 1.0) * 100.0) if (cur_raw_px and entry_raw and entry_raw > 0) else None
            alpha_pct = (ret_pct - taiex_ret) if (ret_pct is not None and taiex_ret is not None) else None
            status = "NORMAL"
            if cur_raw_px is not None and inv is not None and inv > 0 and cur_raw_px < inv:
                status = "WATCH_INVALIDATION"
                invalidation_alerts += 1
            if ret_pct is not None:
                all_rets.append(ret_pct)
                if ret_pct > 0:
                    pos_count += 1
            if alpha_pct is not None:
                all_alphas.append(alpha_pct)
                if alpha_pct > 0:
                    beat_count += 1
            week_picks_out.append({
                "rank": p.get("rank"),
                "code": code,
                "name": p.get("name"),
                "market": p.get("market"),
                "industry": p.get("industry"),
                "entry_price": round_opt(entry_raw, 2),
                "entry_adj_price": round_opt(entry_adj, 2),
                "current_price": round_opt(cur_raw_px, 2),
                "current_adj_price": round_opt(cur_adj_px, 2),
                "price_date": cur_info["yf_date"] if cur_info else None,
                "return_basis": return_basis,
                "return_pct": round_opt(ret_pct, 2),
                "raw_return_pct": round_opt(raw_ret_pct, 2),
                "taiex_return_pct": round_opt(taiex_ret, 2),
                "alpha_pct": round_opt(alpha_pct, 2),
                "invalidation_price": round_opt(inv, 2),
                "status": status,
            })
        records.append({
            "week_date": w_date,
            "trade_date": t_date,
            "taiex_base": round_opt(t_base, 2),
            "taiex_current": round_opt(twii_now, 2),
            "taiex_return_pct": round_opt(taiex_ret, 2),
            "report_doc_url": w.get("report_doc_url"),
            "picks": week_picks_out,
        })

    n = len(all_rets)
    out = {
        "schema_version": ENGINE_VERSION,
        "as_of_date": dt.datetime.now(TAIPEI_TZ).date().isoformat(),
        "taiex_latest_date": twii_date,
        "taiex_latest_close": round_opt(twii_now, 2),
        "weeks_tracked": len(weeks),
        "total_pick_instances": n,
        "avg_return_pct": round_opt(sum(all_rets) / n, 2) if n else None,
        "avg_alpha_pct": round_opt(sum(all_alphas) / len(all_alphas), 2) if all_alphas else None,
        "positive_hit_rate_pct": round_opt(pos_count / n * 100.0, 1) if n else None,
        "beat_taiex_rate_pct": round_opt(beat_count / len(all_alphas) * 100.0, 1) if all_alphas else None,
        "invalidation_alerts": invalidation_alerts,
        "records": records,
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"DONE: Tracked {len(weeks)} week(s), {n} pick(s) -> {args.out}", file=sys.stderr)


def migrate_legacy_v1_history(
    source_history: dict[str, Any],
    archive_filename: str = "legacy_v1_archive.json",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """G1: Isolate legacy v1.0/v2.0 history records from the v3.1 tracking ledger."""
    now_iso = dt.datetime.now(TAIPEI_TZ).isoformat()
    legacy_weeks = []
    v3_weeks = []
    for w in source_history.get("weeks") or []:
        ev = str(w.get("engine_version") or source_history.get("schema_version") or "1.0")
        if ev.startswith("3."):
            v3_weeks.append(w)
        else:
            item = copy.deepcopy(w)
            item.setdefault("engine_version", ev)
            legacy_weeks.append(item)

    archive_doc = {
        "schema_version": "1.0-archive",
        "archived_engine_version": str(source_history.get("schema_version") or "1.0"),
        "archived_at": now_iso,
        "archived_reason": "Isolated v1.0 baseline records from v3.1 backtest ledger",
        "strategy": source_history.get("strategy", ""),
        "original_updated_at": source_history.get("updated_at"),
        "weeks": legacy_weeks,
    }
    clean_history = {
        "schema_version": ENGINE_VERSION,
        "engine_version": ENGINE_VERSION,
        "strategy": source_history.get("strategy", "臺股未來6-12個月前3名成長股（均衡動能成長型）"),
        "legacy_archive": archive_filename,
        "weeks": v3_weeks,
        "updated_at": now_iso,
    }
    return clean_history, archive_doc


def record_picks_to_history(
    history: dict[str, Any],
    entry: dict[str, Any],
    scan_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """G1: Upsert finalized picks into ledger with hard assertion forbidding writes when cap == 0."""
    week_date = entry.get("week_date")
    if not week_date:
        raise ValueError("picks JSON must contain 'week_date'")

    regime_info = (scan_data or {}).get("market_regime") or {}
    cap = regime_info.get("recommended_pick_cap")
    if cap is None:
        cap = entry.get("recommended_pick_cap")

    regime = regime_info.get("regime") or entry.get("market_regime")
    if cap == 0 or regime == "DEFENSIVE_BEAR":
        raise ValueError(
            f"LEDGER_WRITE_FORBIDDEN: Refusing to write picks for week_date={week_date} "
            f"when market_regime={regime!r}, recommended_pick_cap={cap!r}."
        )
    if not regime:
        raise ValueError(
            "LEDGER_VALIDATION_ERROR: 'market_regime' must be provided via picks JSON or --scan."
        )

    picks = entry.get("picks")
    if not isinstance(picks, list) or len(picks) == 0:
        raise ValueError("LEDGER_VALIDATION_ERROR: 'picks' must be a non-empty list.")

    engine_ver = str(
        entry.get("engine_version")
        or (scan_data or {}).get("engine_version")
        or (scan_data or {}).get("schema_version")
        or ENGINE_VERSION
    )
    record_entry = copy.deepcopy(entry)
    record_entry["engine_version"] = engine_ver
    record_entry["market_regime"] = regime
    if cap is not None:
        record_entry["recommended_pick_cap"] = cap

    updated = copy.deepcopy(history)
    updated["schema_version"] = ENGINE_VERSION
    updated["engine_version"] = ENGINE_VERSION
    weeks: list[dict[str, Any]] = updated.get("weeks") or []
    weeks = [w for w in weeks if w.get("week_date") != week_date]
    weeks.append(record_entry)
    weeks.sort(key=lambda w: str(w.get("week_date", "")))
    updated["weeks"] = weeks
    updated["updated_at"] = dt.datetime.now(TAIPEI_TZ).isoformat()
    return updated


def cmd_record(args: argparse.Namespace) -> None:
    with open(args.history, "r", encoding="utf-8") as f:
        history = json.load(f)
    with open(args.picks, "r", encoding="utf-8") as f:
        entry = json.load(f)
    scan_data = None
    if args.scan:
        with open(args.scan, "r", encoding="utf-8") as f:
            scan_data = json.load(f)

    updated = record_picks_to_history(history, entry, scan_data=scan_data)
    with open(args.history, "w", encoding="utf-8") as f:
        json.dump(updated, f, ensure_ascii=False, indent=2)
    print(
        f"DONE: Upserted week_date={entry['week_date']} "
        f"(engine={updated['weeks'][-1]['engine_version']}, regime={updated['weeks'][-1]['market_regime']}). "
        f"Total weeks={len(updated['weeks'])}",
        file=sys.stderr,
    )


def main() -> None:
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            stream=sys.stderr,
            format="%(levelname)s %(name)s: %(message)s",
        )
    parser = argparse.ArgumentParser(description="TWSE+TPEx Weekly Growth Stock Screener (v3.1 M1+M2+M3+G1)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="Scan TWSE+TPEx and output diversified top picks & finalists")
    p_scan.add_argument("--out", required=True, help="Output JSON path")
    p_scan.add_argument("--config", default=None, help="Path to v3_1_rules.json (auto-discovered if omitted)")
    p_scan.add_argument("--top-enrich", type=int, default=35, help="Stage-1 top N to enrich (default 35 for free quota)")
    p_scan.add_argument("--top-final", type=int, default=15, help="Final top N pool to output")
    p_scan.add_argument("--max-picks", type=int, default=3, help="Max recommended picks (before regime cap)")
    p_scan.add_argument("--max-per-industry", type=int, default=None, help="Override level-1 industry cap (default from config: 2)")
    p_scan.add_argument(
        "--min-finmind-coverage",
        type=float,
        default=0.80,
        help="Minimum FinMind core dataset coverage ratio (0-1) required before aborting",
    )
    p_scan.add_argument(
        "--allow-degraded",
        action="store_true",
        help="Do not exit non-zero when FinMind coverage falls below threshold",
    )
    p_scan.add_argument("--finmind-token", default=None, help="Optional FinMind API token (or set FINMIND_TOKEN env)")
    p_scan.add_argument("--cache-dir", default=None, help="Optional local directory to cache FinMind JSON responses")
    p_scan.add_argument(
        "--export-engine-json",
        default=None,
        help="Export Project-3 Position & Risk Engine contract JSON (schema v1.0.0); also writes output/screener_to_engine_YYYYMMDD.json by default",
    )
    p_scan.add_argument(
        "--export-engine-dir",
        default="output",
        help="Default directory for date-stamped screener_to_engine_YYYYMMDD.json when --export-engine-json is enabled (default: output)",
    )
    p_scan.set_defaults(func=cmd_scan)

    p_track = sub.add_parser("track", help="Evaluate historical picks performance (dividend-adjusted)")
    p_track.add_argument("--history", required=True, help="weekly_picks_history.json path")
    p_track.add_argument("--out", required=True, help="Output track JSON path")
    p_track.set_defaults(func=cmd_track)

    p_rec = sub.add_parser("record", help="Upsert a week's finalized picks (blocked when cap == 0)")
    p_rec.add_argument("--history", required=True, help="weekly_picks_history.json path")
    p_rec.add_argument("--picks", required=True, help="JSON file with one week entry")
    p_rec.add_argument("--scan", default=None, help="Optional scan JSON to enforce market_regime/cap assertion")
    p_rec.set_defaults(func=cmd_record)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
