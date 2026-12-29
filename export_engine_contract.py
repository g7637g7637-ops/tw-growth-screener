#!/usr/bin/env python3
"""Standardized contract exporter from Project 1 (growth_screener.py) to Project 3 (position_risk_engine).

Outputs schema_version "1.0.0" JSON validated strictly via Pydantic v2.
Enforces Fail-Closed semantics: whenever data_integrity == "FAIL", candidates MUST be []
and error_reasons MUST be non-empty.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import math
import os
import sys
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

logger = logging.getLogger("export_engine_contract")

TAIPEI_TZ = dt.timezone(dt.timedelta(hours=8))

AssetBucket = Literal[
    "CORE_BASE",
    "CORE_ANCHOR",
    "SEMI_GROWTH",
    "TACTICAL_SATELLITE",
    "COMMODITY_DEFENSIVE",
]
RiskFilterStatus = Literal["PASS", "ATTENTION", "DISPOSITION", "ALTERED_TRADING"]
DataIntegrityStatus = Literal["PASS", "FAIL"]
MarketRegimeStatus = Literal[
    "BULL_TREND",
    "CAUTIOUS_RECOVERY",
    "DEFENSIVE_BEAR",
    "BULL",
    "CAUTIOUS",
    "DEFENSIVE",
]
MacroLiquiditySignal = Literal["SUPPORTIVE", "NEUTRAL", "TIGHTENING", "STRESSED", "DEGRADED"]

DEFAULT_ENGINE_CONTRACT_RULES: dict[str, Any] = {
    "schema_version": "1.0.0",
    "asset_bucket_overrides": {
        "CORE_BASE": ["009816", "0050", "006208", "00692", "00850"],
        "CORE_ANCHOR": ["2330"],
        "SEMI_GROWTH": ["00913", "00891", "00892", "00904", "00927", "00947"],
        "TACTICAL_SATELLITE": ["009828", "00733", "00935"],
        "COMMODITY_DEFENSIVE": ["00864B", "00679B", "00687B", "00719B", "00738U", "00642U", "00875", "00635U"],
    },
    "semi_electronics_tickers": ["009816", "00913", "009828", "2330"],
    "semi_electronics_sub_industries": [
        "SEMI_MEMORY_IC",
        "SEMI_FOUNDRY_OSAT",
        "SEMI_LOGIC_IP",
        "ELEC_CCL_PCB",
        "ELEC_POWER_THERMAL",
        "ELEC_CONNECTOR_PASSIVE",
    ],
    "semi_electronics_industries": [
        "半導體業",
        "電子零組件業",
        "電腦及週邊設備業",
        "通信網路業",
        "光電業",
        "其他電子業",
        "電子通路業",
        "資訊服務業",
    ],
}

US_TREASURY_ETFS = {"00864B", "00679B", "00687B", "00719B"}
COMMODITY_ETFS = {"00738U", "00642U", "00875", "00635U"}
RISK_OFF_MACRO_FLAGS = {"FX_OUTFLOW_PRESSURE", "RATE_HEADWIND_ACTIVE", "FOREIGN_HEDGE_EXTREME"}
RISK_ON_MACRO_FLAGS = {"FOREIGN_COVERING_SIGNAL", "MARGIN_WASHOUT_SIGNAL"}


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _tw_tick_size(price: float) -> float:
    if price < 10.0:
        return 0.01
    if price < 50.0:
        return 0.05
    if price < 100.0:
        return 0.1
    if price < 500.0:
        return 0.5
    if price < 1000.0:
        return 1.0
    return 5.0


def _round_to_tw_tick(price: float) -> float:
    step = _tw_tick_size(price)
    return round(round(price / step) * step, 2)


def _contract_cfg(rules: dict[str, Any] | None = None) -> dict[str, Any]:
    if rules and isinstance(rules.get("engine_contract"), dict):
        merged = dict(DEFAULT_ENGINE_CONTRACT_RULES)
        merged.update(rules["engine_contract"])
        return merged
    return DEFAULT_ENGINE_CONTRACT_RULES


class MarketRegimeContract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    status: MarketRegimeStatus
    recommended_max_equity_exposure_pct: float = Field(ge=0.0, le=100.0)
    macro_liquidity_signal: MacroLiquiditySignal


class CandidateContract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    ticker: str = Field(min_length=1)
    name: str = Field(min_length=1)
    asset_bucket: AssetBucket
    correlation_cluster: str = Field(min_length=1)
    risk_filter_status: RiskFilterStatus
    etf_premium_discount_pct: float | None = None
    close_price: float = Field(gt=0.0)
    atr_20: float = Field(ge=0.0)
    vcp_breakout_trigger: float = Field(gt=0.0)
    structural_invalidation_price: float = Field(gt=0.0)
    fundamental_thesis: str = Field(min_length=1)
    screener_score: float = Field(ge=0.0, le=100.0)

    @field_validator("ticker", "name", "correlation_cluster", "fundamental_thesis")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        s = value.strip()
        if not s:
            raise ValueError("Field must not be blank or whitespace-only.")
        return s

    @model_validator(mode="after")
    def _validate_price_ordering(self) -> "CandidateContract":
        if self.structural_invalidation_price >= self.vcp_breakout_trigger:
            raise ValueError(
                f"structural_invalidation_price ({self.structural_invalidation_price}) "
                f"must be strictly less than vcp_breakout_trigger ({self.vcp_breakout_trigger}) "
                f"for ticker {self.ticker}."
            )
        return self


class ScreenerToEngineContract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    schema_version: Literal["1.0.0"] = "1.0.0"
    generated_at: str
    data_date: str
    data_integrity: DataIntegrityStatus
    error_reasons: list[str] = Field(default_factory=list)
    market_regime: MarketRegimeContract
    candidates: list[CandidateContract] = Field(default_factory=list)

    @field_validator("generated_at")
    @classmethod
    def _validate_generated_at(cls, value: str) -> str:
        s = value.strip()
        dt.datetime.fromisoformat(s)
        return s

    @field_validator("data_date")
    @classmethod
    def _validate_data_date(cls, value: str) -> str:
        s = value.strip()
        dt.date.fromisoformat(s)
        return s

    @model_validator(mode="after")
    def _enforce_fail_closed(self) -> "ScreenerToEngineContract":
        if self.data_integrity == "FAIL":
            if len(self.candidates) > 0:
                raise ValueError(
                    "Fail-Closed violation: candidates must be empty when data_integrity == 'FAIL'."
                )
            if len(self.error_reasons) == 0:
                raise ValueError(
                    "Fail-Closed violation: error_reasons must be non-empty when data_integrity == 'FAIL'."
                )
        elif self.data_integrity == "PASS" and len(self.error_reasons) > 0:
            raise ValueError(
                "Contract consistency violation: error_reasons must be empty when data_integrity == 'PASS'."
            )
        return self


ScreenerInput = ScreenerToEngineContract


def is_etf_ticker(ticker: str) -> bool:
    return str(ticker).strip().upper().startswith("00")


def map_asset_bucket(
    ticker: str,
    industry: str = "",
    sub_industry: str = "",
    rules: dict[str, Any] | None = None,
) -> AssetBucket:
    cfg = _contract_cfg(rules)
    t_code = str(ticker).strip().upper()
    overrides = cfg.get("asset_bucket_overrides") or {}
    for bucket in ("CORE_BASE", "CORE_ANCHOR", "SEMI_GROWTH", "TACTICAL_SATELLITE", "COMMODITY_DEFENSIVE"):
        members = {str(x).strip().upper() for x in overrides.get(bucket, [])}
        if t_code in members:
            return bucket  # type: ignore[return-value]

    ind = str(industry).strip()
    sub = str(sub_industry).strip().upper()
    semi_subs = {str(x).strip().upper() for x in cfg.get("semi_electronics_sub_industries", [])}
    if sub in semi_subs or sub.startswith("SEMI_") or "半導體" in ind:
        return "SEMI_GROWTH"

    commodity_tokens = ("鋼鐵", "塑膠", "油電燃氣", "水泥", "黃金", "原油", "原物料", "債", "公債")
    if t_code in US_TREASURY_ETFS or t_code in COMMODITY_ETFS or any(tok in ind for tok in commodity_tokens):
        return "COMMODITY_DEFENSIVE"

    return "TACTICAL_SATELLITE"


def map_correlation_cluster(
    ticker: str,
    industry: str = "",
    sub_industry: str = "",
    rules: dict[str, Any] | None = None,
) -> str:
    cfg = _contract_cfg(rules)
    t_code = str(ticker).strip().upper()
    semi_tickers = {str(x).strip().upper() for x in cfg.get("semi_electronics_tickers", [])}
    semi_subs = {str(x).strip().upper() for x in cfg.get("semi_electronics_sub_industries", [])}
    semi_inds = {str(x).strip() for x in cfg.get("semi_electronics_industries", [])}
    ind = str(industry).strip()
    sub = str(sub_industry).strip().upper()

    if (
        t_code in semi_tickers
        or sub in semi_subs
        or sub.startswith("SEMI_")
        or sub.startswith("ELEC_")
        or ind in semi_inds
        or "半導體" in ind
        or "電子" in ind
    ):
        return "TW_SEMI_ELECTRONICS"

    if t_code in US_TREASURY_ETFS:
        return "US_TREASURY_DEFENSIVE"
    if t_code in COMMODITY_ETFS:
        return "COMMODITY_DEFENSIVE"
    if "生技" in ind or "醫療" in ind or sub.startswith(("BIOTECH_", "MEDTECH_", "CDMO_")):
        return "TW_BIOTECH_HEALTHCARE"
    if "電機機械" in ind or "電器電纜" in ind:
        return "TW_INDUSTRIAL_MACHINERY"
    if "金融" in ind:
        return "TW_FINANCIALS"
    if "航運" in ind:
        return "TW_SHIPPING_LOGISTICS"
    if any(tok in ind for tok in ("鋼鐵", "塑膠", "化學", "水泥", "油電燃氣", "玻璃陶瓷", "橡膠", "造紙")):
        return "TW_MATERIALS_ENERGY"
    if "建材營造" in ind or "營建" in ind:
        return "TW_CONSTRUCTION_PROPERTY"
    if any(tok in ind for tok in ("貿易百貨", "食品", "紡織", "觀光", "居家生活", "運動休閒")):
        return "TW_CONSUMER_RETAIL"
    return "TW_OTHER_EQUITIES"


def map_risk_filter_status(item: dict[str, Any]) -> RiskFilterStatus:
    scores = item.get("scores") if isinstance(item.get("scores"), dict) else {}
    warnings_set = set(scores.get("warnings") or []) | set(scores.get("core_warnings") or [])
    explicit = str(item.get("risk_filter_status", "")).strip().upper()
    if explicit in ("DISPOSITION", "ALTERED_TRADING", "ATTENTION", "PASS"):
        return explicit  # type: ignore[return-value]
    if item.get("is_disposition_stock") or "DISPOSITION" in warnings_set or "DISPOSITION_STOCK" in warnings_set:
        return "DISPOSITION"
    if item.get("is_altered_trading") or "ALTERED_TRADING" in warnings_set:
        return "ALTERED_TRADING"
    if item.get("is_attention_stock") or "ATTENTION_STOCK" in warnings_set:
        return "ATTENTION"
    return "PASS"


def map_market_regime(scan_data: dict[str, Any]) -> MarketRegimeContract:
    mr = scan_data.get("market_regime") if isinstance(scan_data.get("market_regime"), dict) else {}
    macro = scan_data.get("macro_liquidity") if isinstance(scan_data.get("macro_liquidity"), dict) else {}
    di = scan_data.get("data_integrity") if isinstance(scan_data.get("data_integrity"), dict) else {}

    raw_regime = str(mr.get("regime") or mr.get("status") or "DEFENSIVE_BEAR").strip().upper()
    if raw_regime not in ("BULL_TREND", "CAUTIOUS_RECOVERY", "DEFENSIVE_BEAR", "BULL", "CAUTIOUS", "DEFENSIVE"):
        raw_regime = "DEFENSIVE_BEAR"

    cap_raw = mr.get("recommended_pick_cap")
    cap = int(cap_raw) if _is_finite_number(cap_raw) else 0

    if raw_regime in ("DEFENSIVE_BEAR", "DEFENSIVE") or cap <= 0:
        max_exposure = 0.0
    elif raw_regime in ("CAUTIOUS_RECOVERY", "CAUTIOUS"):
        max_exposure = 60.0 if cap >= 2 else 35.0
    else:
        if cap >= 3:
            max_exposure = 100.0
        elif cap == 2:
            max_exposure = 70.0
        else:
            max_exposure = 40.0

    macro_degraded = bool(mr.get("macro_degraded", macro.get("macro_degraded", di.get("macro_degraded", False))))
    flags = {str(x).strip().upper() for x in (macro.get("active_flags") or [])}
    warning = str(mr.get("warning") or "").strip().upper()
    risk_off_count = len(flags & RISK_OFF_MACRO_FLAGS)
    risk_on_count = len(flags & RISK_ON_MACRO_FLAGS)

    if macro_degraded:
        liq_signal: MacroLiquiditySignal = "DEGRADED"
    elif risk_off_count >= 2 or warning == "DEFENSIVE_MACRO_CRISIS":
        liq_signal = "STRESSED"
    elif risk_off_count == 1 and "FOREIGN_COVERING_SIGNAL" not in flags:
        liq_signal = "TIGHTENING"
    elif risk_on_count > 0 and risk_off_count == 0:
        liq_signal = "SUPPORTIVE"
    else:
        liq_signal = "NEUTRAL"

    return MarketRegimeContract(
        status=raw_regime,  # type: ignore[arg-type]
        recommended_max_equity_exposure_pct=max_exposure,
        macro_liquidity_signal=liq_signal,
    )


def compute_candidate_atr_20(item: dict[str, Any], close_price: float) -> tuple[float | None, str | None]:
    ticker = str(item.get("code") or item.get("ticker") or "UNKNOWN").strip()
    if "atr_20" in item and item.get("atr_20") is not None:
        raw_atr = item["atr_20"]
        if not _is_finite_number(raw_atr) or float(raw_atr) < 0.0:
            return None, f"CRITICAL_MARKET_FIELD_INVALID: {ticker}.atr_20={raw_atr!r}"
        return round(float(raw_atr), 2), None

    if "atr20_pct" in item and item.get("atr20_pct") is not None:
        pct = item["atr20_pct"]
        if not _is_finite_number(pct) or float(pct) < 0.0:
            return None, f"CRITICAL_MARKET_FIELD_INVALID: {ticker}.atr20_pct={pct!r}"
        return round(close_price * float(pct) / 100.0, 2), None

    if "atr14_pct" in item and item.get("atr14_pct") is not None:
        pct = item["atr14_pct"]
        if not _is_finite_number(pct) or float(pct) < 0.0:
            return None, f"CRITICAL_MARKET_FIELD_INVALID: {ticker}.atr14_pct={pct!r}"
        return round(close_price * float(pct) / 100.0, 2), None

    return None, f"CRITICAL_MARKET_FIELD_MISSING: {ticker}.atr_20"


def compute_vcp_breakout_trigger(
    item: dict[str, Any],
    close_price: float,
    inv_price: float,
) -> tuple[float | None, str | None]:
    ticker = str(item.get("code") or item.get("ticker") or "UNKNOWN").strip()
    if "vcp_breakout_trigger" in item and item.get("vcp_breakout_trigger") is not None:
        explicit = item["vcp_breakout_trigger"]
        if not _is_finite_number(explicit) or float(explicit) <= 0.0:
            return None, f"CRITICAL_MARKET_FIELD_INVALID: {ticker}.vcp_breakout_trigger={explicit!r}"
        trig = _round_to_tw_tick(float(explicit))
    else:
        high_20d = item.get("high_20d")
        high_52w = item.get("high_52w")
        if _is_finite_number(high_20d) and float(high_20d) > close_price:
            base = float(high_20d)
        elif _is_finite_number(high_52w) and close_price < float(high_52w) <= close_price * 1.15:
            base = float(high_52w)
        else:
            base = close_price * 1.01
        trig = _round_to_tw_tick(base)

    floor_px = max(close_price, inv_price)
    if trig < floor_px or trig <= inv_price:
        trig = _round_to_tw_tick(floor_px + _tw_tick_size(floor_px))
    if trig <= inv_price:
        trig = round(inv_price + _tw_tick_size(inv_price), 2)

    if not _is_finite_number(trig) or trig <= 0.0:
        return None, f"CRITICAL_MARKET_FIELD_INVALID: {ticker}.vcp_breakout_trigger={trig!r}"
    return trig, None


def build_fundamental_thesis(item: dict[str, Any]) -> str:
    explicit = item.get("fundamental_thesis")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()

    ind_label = str(item.get("sub_industry_label") or item.get("industry") or "成長族群").strip()
    tier_label = str(item.get("tier_label") or "").strip()
    parts: list[str] = [f"{ind_label}{'（' + tier_label + '）' if tier_label else ''}"]

    rev_yoy = item.get("rev_yoy_blended")
    if not _is_finite_number(rev_yoy):
        rev_yoy = item.get("mrev_yoy_pct")
    if _is_finite_number(rev_yoy):
        parts.append(f"混合營收年增 {float(rev_yoy):+.1f}%")

    eps_g = item.get("eps_growth_core_pct")
    if _is_finite_number(eps_g):
        parts.append(f"核心EPS成長 {float(eps_g):+.1f}%")

    gm = item.get("gross_margin_pct")
    if _is_finite_number(gm):
        parts.append(f"毛利率 {float(gm):.1f}%")

    ocf_r = item.get("ocf_to_ni_ratio")
    if _is_finite_number(ocf_r):
        parts.append(f"OCF/淨利 {float(ocf_r):.2f}")

    inst_20 = item.get("total_inst_20d_yi")
    f_20 = item.get("foreign_20d_yi")
    if _is_finite_number(f_20) and float(f_20) != 0.0:
        parts.append(f"近20日外資{'買超' if float(f_20) > 0 else '賣超'} {abs(float(f_20)):.1f} 億")
    elif _is_finite_number(inst_20) and float(inst_20) != 0.0:
        parts.append(f"近20日法人{'買超' if float(inst_20) > 0 else '賣超'} {abs(float(inst_20)):.1f} 億")

    return "；".join(parts) + "。"


def _dedupe_errors(errors: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for err in errors:
        s = str(err).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _resolve_data_date(scan_data: dict[str, Any]) -> tuple[str, str | None]:
    raw = str(scan_data.get("latest_trade_date") or scan_data.get("data_date") or "").strip()
    if not raw:
        fallback = dt.datetime.now(TAIPEI_TZ).date().isoformat()
        return fallback, "MISSING_DATA_DATE: latest_trade_date is empty"
    try:
        dt.date.fromisoformat(raw)
        return raw, None
    except ValueError:
        fallback = dt.datetime.now(TAIPEI_TZ).date().isoformat()
        return fallback, f"INVALID_DATA_DATE: latest_trade_date={raw!r}"


def _build_fail_contract(
    generated_at: str,
    data_date: str,
    errors: list[str],
    market_regime: MarketRegimeContract | None = None,
) -> ScreenerToEngineContract:
    deduped = _dedupe_errors(errors) or ["UNKNOWN_FAIL_CLOSED_ERROR"]
    regime = market_regime or MarketRegimeContract(
        status="DEFENSIVE_BEAR",
        recommended_max_equity_exposure_pct=0.0,
        macro_liquidity_signal="DEGRADED",
    )
    return ScreenerToEngineContract(
        schema_version="1.0.0",
        generated_at=generated_at,
        data_date=data_date,
        data_integrity="FAIL",
        error_reasons=deduped,
        market_regime=regime,
        candidates=[],
    )


def build_engine_contract(
    scan_data: dict[str, Any],
    *,
    extra_error_reasons: list[str] | None = None,
    rules: dict[str, Any] | None = None,
    candidate_source: str = "core_observation_top3",
) -> ScreenerToEngineContract:
    now_iso = dt.datetime.now(TAIPEI_TZ).isoformat()
    if not isinstance(scan_data, dict):
        return _build_fail_contract(
            now_iso,
            dt.datetime.now(TAIPEI_TZ).date().isoformat(),
            ["INVALID_SCAN_PAYLOAD: scan_data must be a dict"] + list(extra_error_reasons or []),
        )

    raw_gen = str(scan_data.get("run_timestamp_taipei") or scan_data.get("generated_at") or "").strip()
    try:
        dt.datetime.fromisoformat(raw_gen)
        generated_at = raw_gen
    except ValueError:
        generated_at = now_iso

    data_date, date_err = _resolve_data_date(scan_data)
    errors: list[str] = list(extra_error_reasons or [])
    if date_err:
        errors.append(date_err)

    try:
        regime = map_market_regime(scan_data)
    except Exception as exc:
        logger.warning("Failed to map market_regime, defaulting to DEFENSIVE_BEAR: %s", exc)
        errors.append(f"MARKET_REGIME_MAPPING_FAILED: {exc}")
        regime = MarketRegimeContract(
            status="DEFENSIVE_BEAR",
            recommended_max_equity_exposure_pct=0.0,
            macro_liquidity_signal="DEGRADED",
        )

    di = scan_data.get("data_integrity") if isinstance(scan_data.get("data_integrity"), dict) else {}
    di_status = str(di.get("status") or "").strip().upper()
    if di_status != "OK":
        errors.append(f"DATA_INTEGRITY_NOT_OK: status={di_status or 'MISSING'}")

    for existing_err in di.get("error_reasons") or []:
        errors.append(str(existing_err))
    for schema_err in di.get("schema_errors") or []:
        errors.append(f"SCHEMA_VALIDATION_FAILED: {schema_err}")

    min_cov_raw = di.get("min_finmind_coverage_required", 0.80)
    min_cov_pct = (float(min_cov_raw) * 100.0) if _is_finite_number(min_cov_raw) else 80.0
    for key, label in (
        ("finmind_mrev_coverage_pct", "FinMind MRev"),
        ("finmind_fin_coverage_pct", "FinMind Fin"),
    ):
        cov_val = di.get(key)
        if cov_val is not None:
            if not _is_finite_number(cov_val):
                errors.append(f"FINMIND_COVERAGE_INVALID: {key}={cov_val!r}")
            elif float(cov_val) < min_cov_pct:
                errors.append(
                    f"FINMIND_COVERAGE_BELOW_THRESHOLD: {label} coverage {float(cov_val):.1f}% < {min_cov_pct:.1f}%"
                )

    taiex = scan_data.get("taiex_summary")
    if isinstance(taiex, dict):
        taiex_close = taiex.get("close")
        if taiex_close is not None and (not _is_finite_number(taiex_close) or float(taiex_close) <= 0.0):
            errors.append(f"CRITICAL_MARKET_FIELD_INVALID: taiex_summary.close={taiex_close!r}")

    if candidate_source == "top_finalists":
        raw_candidates = scan_data.get("top_finalists") or []
    elif candidate_source == "recommended_picks":
        raw_candidates = scan_data.get("recommended_picks") or []
    elif "core_observation_top3" in scan_data:
        raw_candidates = scan_data.get("core_observation_top3") or []
    else:
        raw_candidates = scan_data.get("recommended_picks") or []

    if not isinstance(raw_candidates, list):
        errors.append(f"INVALID_CANDIDATES_CONTAINER: expected list, got {type(raw_candidates).__name__}")
        raw_candidates = []

    validated_candidates: list[CandidateContract] = []
    for idx, item in enumerate(raw_candidates):
        if not isinstance(item, dict):
            errors.append(f"INVALID_CANDIDATE_ROW: index={idx} type={type(item).__name__}")
            continue
        ticker = str(item.get("code") or item.get("ticker") or "").strip()
        name = str(item.get("name") or "").strip()
        if not ticker:
            errors.append(f"CRITICAL_CANDIDATE_FIELD_MISSING: candidates[{idx}].ticker")
            continue
        if not name:
            errors.append(f"CRITICAL_CANDIDATE_FIELD_MISSING: {ticker}.name")
            continue

        close_raw = item.get("close") if "close" in item else item.get("close_price")
        if not _is_finite_number(close_raw) or float(close_raw) <= 0.0:
            errors.append(f"CRITICAL_MARKET_FIELD_INVALID: {ticker}.close={close_raw!r}")
            continue
        close_price = round(float(close_raw), 2)

        inv_raw = item.get("invalidation_price") if "invalidation_price" in item else item.get("structural_invalidation_price")
        if not _is_finite_number(inv_raw) or float(inv_raw) <= 0.0:
            errors.append(f"CRITICAL_MARKET_FIELD_INVALID: {ticker}.invalidation_price={inv_raw!r}")
            continue
        inv_price = round(float(inv_raw), 2)

        atr_20, atr_err = compute_candidate_atr_20(item, close_price)
        if atr_err or atr_20 is None:
            errors.append(atr_err or f"CRITICAL_MARKET_FIELD_MISSING: {ticker}.atr_20")
            continue

        vcp_trigger, vcp_err = compute_vcp_breakout_trigger(item, close_price, inv_price)
        if vcp_err or vcp_trigger is None:
            errors.append(vcp_err or f"CRITICAL_MARKET_FIELD_MISSING: {ticker}.vcp_breakout_trigger")
            continue

        scores = item.get("scores") if isinstance(item.get("scores"), dict) else {}
        score_raw = item.get("screener_score") if "screener_score" in item else scores.get("total_score")
        if not _is_finite_number(score_raw):
            errors.append(f"CRITICAL_MARKET_FIELD_INVALID: {ticker}.screener_score={score_raw!r}")
            continue
        screener_score = round(max(0.0, min(100.0, float(score_raw))), 2)

        etf_prem: float | None = None
        if is_etf_ticker(ticker):
            raw_prem = item.get("etf_premium_discount_pct")
            if raw_prem is not None:
                if not _is_finite_number(raw_prem):
                    errors.append(f"CRITICAL_MARKET_FIELD_INVALID: {ticker}.etf_premium_discount_pct={raw_prem!r}")
                    continue
                etf_prem = round(float(raw_prem), 4)

        ind = str(item.get("industry") or "")
        sub_ind = str(item.get("sub_industry") or "")
        try:
            cand = CandidateContract(
                ticker=ticker,
                name=name,
                asset_bucket=map_asset_bucket(ticker, ind, sub_ind, rules=rules),
                correlation_cluster=map_correlation_cluster(ticker, ind, sub_ind, rules=rules),
                risk_filter_status=map_risk_filter_status(item),
                etf_premium_discount_pct=etf_prem,
                close_price=close_price,
                atr_20=atr_20,
                vcp_breakout_trigger=vcp_trigger,
                structural_invalidation_price=inv_price,
                fundamental_thesis=build_fundamental_thesis(item),
                screener_score=screener_score,
            )
            validated_candidates.append(cand)
        except Exception as exc:
            errors.append(f"CANDIDATE_SCHEMA_VALIDATION_FAILED: {ticker}: {exc}")

    if errors:
        return _build_fail_contract(generated_at, data_date, errors, market_regime=regime)

    return ScreenerToEngineContract(
        schema_version="1.0.0",
        generated_at=generated_at,
        data_date=data_date,
        data_integrity="PASS",
        error_reasons=[],
        market_regime=regime,
        candidates=validated_candidates,
    )


def export_engine_contract(
    scan_data: dict[str, Any],
    output_path: str | None = None,
    default_output_dir: str = "output",
    extra_error_reasons: list[str] | None = None,
    rules: dict[str, Any] | None = None,
    candidate_source: str = "core_observation_top3",
) -> tuple[ScreenerToEngineContract, list[str]]:
    contract = build_engine_contract(
        scan_data,
        extra_error_reasons=extra_error_reasons,
        rules=rules,
        candidate_source=candidate_source,
    )
    payload_text = json.dumps(contract.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n"

    ymd = contract.data_date.replace("-", "")
    default_path = os.path.join(default_output_dir, f"screener_to_engine_{ymd}.json")
    targets: list[str] = [default_path]
    if output_path:
        if os.path.abspath(output_path) != os.path.abspath(default_path):
            targets.append(output_path)

    written: list[str] = []
    for path in targets:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(payload_text)
        written.append(path)

    return contract, written


def _load_rules_optional(config_path: str | None) -> dict[str, Any] | None:
    if config_path and os.path.exists(config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            return json.load(f)
    auto_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", "v3_1_rules.json")
    if os.path.exists(auto_path):
        with open(auto_path, "r", encoding="utf-8") as f:
            return json.load(f)
    return None


def main() -> None:
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")

    parser = argparse.ArgumentParser(
        description="Export Project 1 scan_result.json to Project 3 screener_to_engine JSON contract (v1.0.0)"
    )
    parser.add_argument("--scan", required=True, help="Path to growth_screener scan JSON")
    parser.add_argument("--out", default=None, help="Optional explicit output path")
    parser.add_argument(
        "--default-dir",
        default="output",
        help="Default directory for screener_to_engine_YYYYMMDD.json (default: output)",
    )
    parser.add_argument("--config", default=None, help="Optional path to config/v3_1_rules.json")
    parser.add_argument(
        "--candidate-source",
        choices=("core_observation_top3", "recommended_picks", "top_finalists"),
        default="core_observation_top3",
        help="Scan JSON list to map into contract candidates",
    )
    args = parser.parse_args()

    with open(args.scan, "r", encoding="utf-8") as f:
        scan_data = json.load(f)
    rules = _load_rules_optional(args.config)
    contract, written = export_engine_contract(
        scan_data,
        output_path=args.out,
        default_output_dir=args.default_dir,
        rules=rules,
        candidate_source=args.candidate_source,
    )
    print(
        f"DONE: Exported schema v{contract.schema_version} "
        f"(integrity={contract.data_integrity}, candidates={len(contract.candidates)}, "
        f"errors={len(contract.error_reasons)}) -> {', '.join(written)}",
        file=sys.stderr,
    )
    if contract.data_integrity == "FAIL":
        sys.exit(2)


if __name__ == "__main__":
    main()
