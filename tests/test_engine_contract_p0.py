#!/usr/bin/env python3
"""Pytest unit tests for P0 silent error fixes, Fail-Closed enforcement, and Project 3 contract export."""

from __future__ import annotations

import argparse
import ast
import copy
import datetime as dt
import json
import logging
import os
import sys
from unittest import mock

import pytest
from pydantic import ValidationError

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

import export_engine_contract as eec
import growth_screener as gs


def _make_valid_scan_fixture() -> dict:
    return {
        "schema_version": "3.1",
        "engine_version": "3.1",
        "run_timestamp_taipei": "2026-12-27T15:33:46+08:00",
        "latest_trade_date": "2026-12-24",
        "twse_trade_date": "2026-12-24",
        "tpex_trade_date": "2026-12-24",
        "data_integrity": {
            "status": "OK",
            "min_finmind_coverage_required": 0.80,
            "finmind_mrev_coverage_pct": 100.0,
            "finmind_fin_coverage_pct": 100.0,
            "finmind_ocf_coverage_pct": 100.0,
            "finmind_inst20_coverage_pct": 97.1,
            "finmind_margin_coverage_pct": 97.1,
            "finmind_rate_limited_count": 0,
            "finmind_error_stocks": 0,
            "macro_degraded": False,
            "macro_degraded_endpoints": [],
        },
        "risk_filter_status": {
            "twse_punish": "OK (1 active)",
            "twse_notice": "OK (0 active)",
            "tpex_disposal": "OK (0 active)",
            "tpex_warning": "OK (0 active)",
        },
        "macro_liquidity": {
            "macro_degraded": False,
            "active_flags": ["FOREIGN_HEDGE_EXTREME", "RATE_HEADWIND_ACTIVE"],
        },
        "market_regime": {
            "regime": "DEFENSIVE_BEAR",
            "base_pick_cap": 0,
            "recommended_pick_cap": 0,
            "position_sizing": "CASH_0PCT",
            "macro_degraded": False,
            "warning": "DEFENSIVE_MARKET_REGIME",
        },
        "taiex_summary": {
            "date": "2026-12-24",
            "close": 23000.0,
        },
        "recommended_picks": [],
        "core_observation_top3": [
            {
                "code": "2330",
                "name": "台積電",
                "industry": "半導體業",
                "sub_industry": "SEMI_FOUNDRY_OSAT",
                "sub_industry_label": "晶圓代工／封測",
                "tier_label": "Tier 1",
                "close": 1080.0,
                "invalidation_price": 1020.0,
                "atr_20": 24.5,
                "atr20_pct": 2.27,
                "atr14_pct": 2.15,
                "high_20d": 1090.0,
                "high_52w": 1120.0,
                "is_attention_stock": False,
                "rev_yoy_blended": 35.2,
                "eps_growth_core_pct": 42.1,
                "gross_margin_pct": 57.8,
                "ocf_to_ni_ratio": 1.25,
                "foreign_20d_yi": 180.5,
                "scores": {
                    "total_score": 88.5,
                    "core_warnings": [],
                    "warnings": [],
                },
            }
        ],
        "top_finalists": [],
    }


# ---------------------------------------------------------------------------
# (a) P0 silent error fixes: _extract_code_from_dict & no except-pass AST check
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_row",
    [
        {"Code": ""},
        {"Code": "   "},
        {"Code": None},
        {"Code": ["2330"]},
        {"Code": {"nested": "2330"}},
        {"Code": True},
        {"Code": float("nan")},
        {"Code": float("inf")},
        {"Code": 23.5},
        "not-a-dict",
        None,
        12345,
    ],
)
def test_extract_code_from_dict_handles_empty_and_abnormal_types(bad_row, caplog):
    with caplog.at_level(logging.WARNING, logger="growth_screener"):
        result = gs._extract_code_from_dict(bad_row)
    assert result == ""
    assert any(rec.levelno == logging.WARNING for rec in caplog.records)


def test_extract_code_from_dict_coerces_int_with_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="growth_screener"):
        result = gs._extract_code_from_dict({"Code": 2330})
    assert result == "2330"
    assert any(rec.levelno == logging.WARNING and "int" in rec.message for rec in caplog.records)


def test_extract_code_from_dict_fallback_ignores_non_string_values():
    assert gs._extract_code_from_dict({"Note": ["2330"], "Flag": True, "Other": "6446 藥華藥"}) == "6446"


def test_fetch_risk_lists_twse_notice_empty_and_abnormal_rows(caplog):
    def fake_http_get_json(url, timeout=14, retries=1):
        if url == gs.TWSE_NOTICE_URL:
            return [
                {"Code": "", "Date": ""},
                {"Code": "   ", "Date": "115/12/24"},
                {"Code": ["bad"], "Date": "115/12/24"},
                {"Code": None, "Date": "115/12/24"},
                "malformed-entry",
                {"Code": "2330", "Date": "115/12/24"},
            ]
        return []

    with mock.patch.object(gs, "http_get_json", side_effect=fake_http_get_json):
        with caplog.at_level(logging.WARNING, logger="growth_screener"):
            res = gs.fetch_risk_lists("2026-12-24")

    assert res["status"]["twse_notice"] == "OK (1 active)"
    assert "2330" in res["attention_codes"]
    assert any(rec.levelno == logging.WARNING for rec in caplog.records)


def test_no_except_pass_in_growth_screener():
    path = os.path.join(PROJECT_DIR, "growth_screener.py")
    with open(path, "r", encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=path)

    bad_lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                bad_lines.append(node.lineno)
    assert bad_lines == [], f"Found forbidden 'except ...: pass' at line(s): {bad_lines}"


# ---------------------------------------------------------------------------
# (b) Fail-Closed enforcement
# ---------------------------------------------------------------------------


def test_fail_closed_finmind_coverage_degraded():
    scan = _make_valid_scan_fixture()
    scan["data_integrity"]["status"] = "DEGRADED"
    scan["data_integrity"]["finmind_mrev_coverage_pct"] = 50.0

    contract = eec.build_engine_contract(scan)
    assert contract.data_integrity == "FAIL"
    assert contract.candidates == []
    assert any("FinMind MRev" in r for r in contract.error_reasons)


def test_fail_closed_tpex_schema_drift_in_cmd_scan(tmp_path):
    scan_out = tmp_path / "scan.json"
    custom_contract = tmp_path / "custom_engine.json"
    default_dir = tmp_path / "default_out"

    args = argparse.Namespace(
        out=str(scan_out),
        config=os.path.join(PROJECT_DIR, "config", "v3_1_rules.json"),
        top_enrich=10,
        top_final=5,
        max_picks=3,
        max_per_industry=None,
        min_finmind_coverage=0.80,
        allow_degraded=False,
        finmind_token=None,
        cache_dir=None,
        export_engine_json=str(custom_contract),
        export_engine_dir=str(default_dir),
    )

    schema_err = "[TPEx_inst_2026/12/24] Schema drift detected! TPEx institutional arithmetic identity failed"
    with (
        mock.patch.object(gs, "parse_twse_universe", return_value=({"2330": {"code": "2330"}}, "2026-12-24")),
        mock.patch.object(gs, "parse_tpex_universe", side_effect=ValueError(schema_err)),
    ):
        with pytest.raises(SystemExit) as exc_info:
            gs.cmd_scan(args)

    assert exc_info.value.code == 2
    parsed_scan = json.loads(scan_out.read_text(encoding="utf-8"))
    assert parsed_scan["data_integrity"]["status"] == "FAIL"
    assert parsed_scan["recommended_picks"] == []
    assert parsed_scan["core_observation_top3"] == []

    contract_text = custom_contract.read_text(encoding="utf-8")
    contract = eec.ScreenerToEngineContract.model_validate_json(contract_text)
    assert contract.data_integrity == "FAIL"
    assert contract.candidates == []
    assert any("TPEx" in r and "arithmetic identity" in r for r in contract.error_reasons)

    default_file = default_dir / "screener_to_engine_20261224.json"
    assert default_file.exists()
    assert default_file.read_text(encoding="utf-8") == contract_text


@pytest.mark.parametrize(
    "mutator,expected_token",
    [
        (lambda s: s["core_observation_top3"][0].__setitem__("close", -5.0), "close"),
        (lambda s: s["core_observation_top3"][0].__setitem__("close", float("nan")), "close"),
        (lambda s: s["core_observation_top3"][0].__setitem__("atr_20", -2.0), "atr_20"),
        (lambda s: s["core_observation_top3"][0].__setitem__("atr_20", float("inf")), "atr_20"),
        (lambda s: s["core_observation_top3"][0].__setitem__("invalidation_price", 0.0), "invalidation_price"),
        (lambda s: s["taiex_summary"].__setitem__("close", float("nan")), "taiex_summary.close"),
    ],
)
def test_fail_closed_invalid_critical_market_fields(mutator, expected_token):
    scan = _make_valid_scan_fixture()
    mutator(scan)

    contract = eec.build_engine_contract(scan)
    assert contract.data_integrity == "FAIL"
    assert contract.candidates == []
    assert any(expected_token in r for r in contract.error_reasons)


def test_pydantic_rejects_fail_contract_with_non_empty_candidates():
    valid_cand = eec.CandidateContract(
        ticker="2330",
        name="台積電",
        asset_bucket="CORE_ANCHOR",
        correlation_cluster="TW_SEMI_ELECTRONICS",
        risk_filter_status="PASS",
        etf_premium_discount_pct=None,
        close_price=1080.0,
        atr_20=24.5,
        vcp_breakout_trigger=1090.0,
        structural_invalidation_price=1020.0,
        fundamental_thesis="AI先進製程產能滿載與毛利率維持高檔。",
        screener_score=88.5,
    )
    with pytest.raises(ValidationError):
        eec.ScreenerToEngineContract(
            schema_version="1.0.0",
            generated_at="2026-12-29T09:05:00+08:00",
            data_date="2026-12-28",
            data_integrity="FAIL",
            error_reasons=["TEST_FAILURE"],
            market_regime=eec.MarketRegimeContract(
                status="DEFENSIVE_BEAR",
                recommended_max_equity_exposure_pct=0.0,
                macro_liquidity_signal="STRESSED",
            ),
            candidates=[valid_cand],
        )


def test_pydantic_rejects_fail_contract_without_error_reasons():
    with pytest.raises(ValidationError):
        eec.ScreenerToEngineContract(
            schema_version="1.0.0",
            generated_at="2026-12-29T09:05:00+08:00",
            data_date="2026-12-28",
            data_integrity="FAIL",
            error_reasons=[],
            market_regime=eec.MarketRegimeContract(
                status="DEFENSIVE_BEAR",
                recommended_max_equity_exposure_pct=0.0,
                macro_liquidity_signal="STRESSED",
            ),
            candidates=[],
        )


# ---------------------------------------------------------------------------
# (c) Pydantic v2 schema validation & mapping rules
# ---------------------------------------------------------------------------


def test_export_real_20261224_scan_result_roundtrip(tmp_path):
    scan_path = os.path.join(PROJECT_DIR, "outputs", "scan_result.json")
    assert os.path.exists(scan_path), "Real scan_result.json fixture missing"
    scan_data = json.loads(open(scan_path, encoding="utf-8").read())
    rules = gs.load_rules_config(os.path.join(PROJECT_DIR, "config", "v3_1_rules.json"))

    out_path = tmp_path / "screener_to_engine_custom.json"
    default_dir = tmp_path / "output"
    contract, written = eec.export_engine_contract(
        scan_data,
        output_path=str(out_path),
        default_output_dir=str(default_dir),
        rules=rules,
    )
    assert len(written) == 2
    assert os.path.exists(out_path)
    assert os.path.exists(default_dir / "screener_to_engine_20261224.json")

    parsed = eec.ScreenerToEngineContract.model_validate_json(out_path.read_text(encoding="utf-8"))
    assert parsed.schema_version == "1.0.0"
    assert parsed.data_date == "2026-12-24"
    assert parsed.data_integrity == "PASS"
    assert parsed.error_reasons == []
    assert parsed.market_regime.status == "DEFENSIVE_BEAR"
    assert parsed.market_regime.recommended_max_equity_exposure_pct == 0.0
    assert parsed.market_regime.macro_liquidity_signal == "STRESSED"

    tickers = [c.ticker for c in parsed.candidates]
    assert tickers == ["6446", "6782", "6770"]
    for c in parsed.candidates:
        assert c.etf_premium_discount_pct is None
        assert c.atr_20 > 0.0
        assert c.vcp_breakout_trigger > c.structural_invalidation_price > 0.0
        assert len(c.fundamental_thesis) > 5

    by_ticker = {c.ticker: c for c in parsed.candidates}
    assert by_ticker["6446"].correlation_cluster == "TW_BIOTECH_HEALTHCARE"
    assert by_ticker["6782"].correlation_cluster == "TW_BIOTECH_HEALTHCARE"
    assert by_ticker["6770"].correlation_cluster == "TW_SEMI_ELECTRONICS"
    assert by_ticker["6770"].asset_bucket == "SEMI_GROWTH"
    assert contract.model_dump(mode="json") == parsed.model_dump(mode="json")


@pytest.mark.parametrize(
    "ticker,industry,sub_industry,expected_cluster",
    [
        ("009816", "", "", "TW_SEMI_ELECTRONICS"),
        ("00913", "", "", "TW_SEMI_ELECTRONICS"),
        ("009828", "", "", "TW_SEMI_ELECTRONICS"),
        ("2330", "半導體業", "SEMI_FOUNDRY_OSAT", "TW_SEMI_ELECTRONICS"),
        ("6770", "半導體業", "SEMI_FOUNDRY_OSAT", "TW_SEMI_ELECTRONICS"),
        ("2383", "電子零組件業", "ELEC_CCL_PCB", "TW_SEMI_ELECTRONICS"),
        ("6446", "生技醫療業", "BIOTECH_NEW_DRUG", "TW_BIOTECH_HEALTHCARE"),
        ("3167", "電機機械", "電機機械", "TW_INDUSTRIAL_MACHINERY"),
        ("00864B", "", "", "US_TREASURY_DEFENSIVE"),
    ],
)
def test_correlation_cluster_mapping(ticker, industry, sub_industry, expected_cluster):
    rules = gs.load_rules_config(os.path.join(PROJECT_DIR, "config", "v3_1_rules.json"))
    assert eec.map_correlation_cluster(ticker, industry, sub_industry, rules=rules) == expected_cluster


@pytest.mark.parametrize(
    "ticker,industry,sub_industry,expected_bucket",
    [
        ("009816", "", "", "CORE_BASE"),
        ("2330", "半導體業", "SEMI_FOUNDRY_OSAT", "CORE_ANCHOR"),
        ("00913", "", "", "SEMI_GROWTH"),
        ("6770", "半導體業", "SEMI_FOUNDRY_OSAT", "SEMI_GROWTH"),
        ("009828", "", "", "TACTICAL_SATELLITE"),
        ("6446", "生技醫療業", "BIOTECH_NEW_DRUG", "TACTICAL_SATELLITE"),
        ("00864B", "", "", "COMMODITY_DEFENSIVE"),
        ("00738U", "", "", "COMMODITY_DEFENSIVE"),
    ],
)
def test_asset_bucket_mapping(ticker, industry, sub_industry, expected_bucket):
    rules = gs.load_rules_config(os.path.join(PROJECT_DIR, "config", "v3_1_rules.json"))
    assert eec.map_asset_bucket(ticker, industry, sub_industry, rules=rules) == expected_bucket


def test_etf_premium_discount_only_for_etfs():
    scan = _make_valid_scan_fixture()
    scan["core_observation_top3"][0]["etf_premium_discount_pct"] = 9.99  # noisy value on stock
    etf_item = copy.deepcopy(scan["core_observation_top3"][0])
    etf_item.update({
        "code": "00738U",
        "name": "期元大道瓊白銀",
        "industry": "",
        "sub_industry": "",
        "sub_industry_label": "商品ETF",
        "close": 35.0,
        "invalidation_price": 32.0,
        "atr_20": 1.1,
        "high_20d": 36.0,
        "etf_premium_discount_pct": 1.45,
    })
    scan["core_observation_top3"].append(etf_item)

    contract = eec.build_engine_contract(scan)
    assert contract.data_integrity == "PASS"
    by_t = {c.ticker: c for c in contract.candidates}
    assert by_t["2330"].etf_premium_discount_pct is None
    assert by_t["00738U"].etf_premium_discount_pct == 1.45
    assert by_t["00738U"].asset_bucket == "COMMODITY_DEFENSIVE"


def test_risk_filter_status_mapping():
    assert eec.map_risk_filter_status({"is_attention_stock": False}) == "PASS"
    assert eec.map_risk_filter_status({"is_attention_stock": True}) == "ATTENTION"
    assert eec.map_risk_filter_status({"is_disposition_stock": True, "is_attention_stock": True}) == "DISPOSITION"
    assert eec.map_risk_filter_status({"is_altered_trading": True}) == "ALTERED_TRADING"


def test_cli_export_engine_json_dual_path(tmp_path):
    scan_out = tmp_path / "scan_pass.json"
    custom_contract = tmp_path / "custom" / "engine.json"
    default_dir = tmp_path / "default_out"

    mock_stock = {
        "code": "2330",
        "name": "台積電",
        "market": "TWSE",
        "industry": "半導體業",
        "trade_date": "2026-12-24",
        "close": 1080.0,
        "pb": 7.0,
        "pe": 22.0,
        "div_yield": 1.5,
        "avg_turnover_20d_yi": 300.0,
        "latest_tv_yi": 320.0,
        "mrev_yoy_pct": 35.0,
        "ytd_rev_yoy_pct": 32.0,
        "cum_net_inc_k": 1_000_000.0,
        "is_attention_stock": False,
        "is_altered_trading": False,
        "foreign_5d_shares": 10_000_000.0,
        "trust_5d_shares": 2_000_000.0,
        "dealer_5d_shares": 500_000.0,
        "total_inst_5d_shares": 12_500_000.0,
    }
    mock_yf = {
        "symbol": "2330.TW",
        "price_basis": "ADJUSTED",
        "yf_date": "2026-12-24",
        "yf_close": 1080.0,
        "yf_adj_close": 1080.0,
        "ma20": 1050.0,
        "ma60": 1030.0,
        "ma120": 1000.0,
        "ma60_slope_20d_pct": 2.0,
        "above_ma20_3d": True,
        "ma60_neg_slope_narrowing_5d": False,
        "bias_ma60_pct": 4.85,
        "ret_1d_pct": 1.0,
        "ret_5d_pct": 2.5,
        "ret_20d_pct": 4.0,
        "ret_60d_pct": 10.0,
        "ret_120d_pct": 18.0,
        "high_52w": 1120.0,
        "high_52w_ratio": 0.964,
        "high_20d": 1090.0,
        "low_20d": 1020.0,
        "avg_turnover_20d_yi": 300.0,
        "atr5_pct": 2.0,
        "atr14_pct": 2.2,
        "atr20_pct": 2.27,
        "atr_20": 24.5,
        "vcp_contraction_ratio": 0.88,
        "vol_ratio_5d_20d": 0.95,
        "latest_vol_ratio": 1.1,
        "close_in_range": 0.7,
        "is_distribution_bar": False,
        "is_vpa_breakout": False,
        "max_dd_60d_pct": -6.0,
        "_raw_price_by_date": {},
        "_adj_close_series": [],
    }
    mock_fm = {
        "fm_mrev_ok": True,
        "fm_fin_ok": True,
        "fm_ocf_ok": True,
        "fm_inst20_ok": True,
        "fm_margin_ok": True,
        "fm_mrev_status": "OK",
        "fm_fin_status": "OK",
        "fm_ocf_status": "OK",
        "fm_inst20_status": "OK",
        "fm_margin_status": "OK",
        "fm_errors": [],
        "rev_yoy_blended": 34.0,
        "rev_3m_accel_pp": 5.0,
        "rev_yoy_streak": 12,
        "rev_is_12m_high": True,
        "eps_growth_core_pct": 40.0,
        "q_eps_yoy_pct": 42.0,
        "ttm_eps_yoy_pct": 38.0,
        "q_gm_pct": 57.5,
        "gm_8q_median_pct": 54.0,
        "gm_vs_8q_median_pp": 3.5,
        "gm_yoy_diff_pp": 3.0,
        "q_om_pct": 47.0,
        "om_yoy_diff_pp": 4.0,
        "core_profit_ratio": 0.96,
        "ytd_ocf_yi": 12000.0,
        "ocf_to_ni_ratio": 1.2,
        "foreign_20d_yi": 120.0,
        "trust_20d_yi": 20.0,
        "total_inst_20d_yi": 140.0,
        "margin_20d_chg_pct": -1.5,
        "inst_horizon": "20D_FINMIND",
    }
    mock_macro = {
        "macro_degraded": False,
        "degraded_endpoints": [],
        "active_flags": [],
        "usd_twd": {"ok": True, "status": "OK"},
        "us10y": {"ok": True, "status": "OK"},
        "foreign_tx_oi": {"ok": True, "status": "OK", "net_short_contracts": 20000},
        "market_margin": {"ok": True, "status": "OK"},
    }
    mock_risk = {
        "disposition_codes": set(),
        "attention_codes": set(),
        "status": {
            "twse_punish": "OK (0 active)",
            "twse_notice": "OK (0 active)",
            "tpex_disposal": "OK (0 active)",
            "tpex_warning": "OK (0 active)",
        },
    }

    args = argparse.Namespace(
        out=str(scan_out),
        config=os.path.join(PROJECT_DIR, "config", "v3_1_rules.json"),
        top_enrich=5,
        top_final=5,
        max_picks=3,
        max_per_industry=None,
        min_finmind_coverage=0.80,
        allow_degraded=False,
        finmind_token=None,
        cache_dir=None,
        export_engine_json=str(custom_contract),
        export_engine_dir=str(default_dir),
    )

    with (
        mock.patch.object(gs, "parse_twse_universe", return_value=({"2330": copy.deepcopy(mock_stock)}, "2026-12-24")),
        mock.patch.object(gs, "parse_tpex_universe", return_value=({}, "2026-12-24")),
        mock.patch.object(gs, "fetch_risk_lists", return_value=mock_risk),
        mock.patch.object(gs, "apply_stage1_filters", return_value=([copy.deepcopy(mock_stock)], {
            "excluded_disposition": 0,
            "excluded_altered_trading": 0,
            "flagged_attention": 0,
            "stage1_passed": 1,
        })),
        mock.patch.object(gs, "fetch_macro_liquidity", return_value=mock_macro),
        mock.patch.object(gs, "fetch_yf_metrics", side_effect=lambda sym, rng="1y": {
            **copy.deepcopy(mock_yf),
            "symbol": sym,
            "yf_close": 23000.0 if sym == "^TWII" else 1080.0,
            "yf_adj_close": 23000.0 if sym == "^TWII" else 1080.0,
            "ma60": 22000.0 if sym == "^TWII" else 1030.0,
            "ma120": 21500.0 if sym == "^TWII" else 1000.0,
        }),
        mock.patch.object(gs, "fetch_finmind_enrichment", return_value=copy.deepcopy(mock_fm)),
    ):
        gs.cmd_scan(args)

    default_contract = default_dir / "screener_to_engine_20261224.json"
    assert custom_contract.exists()
    assert default_contract.exists()
    assert custom_contract.read_text(encoding="utf-8") == default_contract.read_text(encoding="utf-8")

    parsed = eec.ScreenerToEngineContract.model_validate_json(custom_contract.read_text(encoding="utf-8"))
    assert parsed.data_integrity == "PASS"
    assert parsed.market_regime.status == "BULL_TREND"
    assert parsed.market_regime.recommended_max_equity_exposure_pct == 100.0
    assert len(parsed.candidates) == 1
    c0 = parsed.candidates[0]
    assert c0.ticker == "2330"
    assert c0.asset_bucket == "CORE_ANCHOR"
    assert c0.correlation_cluster == "TW_SEMI_ELECTRONICS"
    assert c0.atr_20 == 24.5
    assert c0.vcp_breakout_trigger == 1090.0
    assert c0.etf_premium_discount_pct is None
