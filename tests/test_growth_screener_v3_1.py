#!/usr/bin/env python3
"""Unit tests for TWSE+TPEx Growth Screener v3.1 (M1, M2, M3, G1 boundary conditions)."""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

import growth_screener as gs
import report_generator as rg


def _make_series_from_returns(rets: list[float], start_px: float = 100.0) -> list[tuple[str, float]]:
    base = dt.date(2026, 9, 1)
    out = [(base.isoformat(), start_px)]
    px = start_px
    for i, r in enumerate(rets, 1):
        px *= 1.0 + r
        out.append(((base + dt.timedelta(days=i)).isoformat(), px))
    return out


def _base_stock(code: str, name: str, industry: str, **overrides) -> dict:
    st = {
        "code": code,
        "name": name,
        "market": "TWSE",
        "industry": industry,
        "close": 100.0,
        "yf_adj_close": 100.0,
        "ma20": 95.0,
        "ma60": 90.0,
        "ma120": 85.0,
        "ma60_slope_20d_pct": 2.0,
        "bias_ma60_pct": 11.1,
        "high_52w_ratio": 0.90,
        "low_20d": 91.0,
        "ret_20d_pct": 5.0,
        "ret_60d_pct": 15.0,
        "rs_60d_pct": 15.0,
        "vcp_contraction_ratio": 0.80,
        "close_in_range": 0.70,
        "is_vpa_breakout": False,
        "is_distribution_bar": False,
        "atr14_pct": 3.0,
        "max_dd_60d_pct": -10.0,
        "avg_turnover_20d_yi": 10.0,
        "latest_tv_yi": 10.0,
        "pe": 20.0,
        "pb": 3.0,
        "mrev_yoy_pct": 40.0,
        "ytd_rev_yoy_pct": 35.0,
        "rev_3m_accel_pp": 10.0,
        "rev_yoy_streak": 6,
        "rev_is_12m_high": True,
        "eps_growth_core_pct": 50.0,
        "q_eps_yoy_pct": 50.0,
        "ttm_eps_yoy_pct": 50.0,
        "is_turnaround_base": False,
        "q_gm_pct": 40.0,
        "gm_8q_median_pct": 38.0,
        "gm_vs_8q_median_pp": 2.0,
        "gm_yoy_diff_pp": 3.0,
        "q_om_pct": 20.0,
        "om_yoy_diff_pp": 2.0,
        "core_profit_ratio": 0.95,
        "fm_mrev_ok": True,
        "fm_fin_ok": True,
        "fm_ocf_ok": True,
        "fm_inst20_ok": True,
        "fm_margin_ok": True,
        "ytd_ocf_yi": 50.0,
        "ocf_to_ni_ratio": 1.1,
        "inst_20d_days": 20,
        "foreign_20d_yi": 15.0,
        "trust_20d_yi": 5.0,
        "total_inst_20d_yi": 20.0,
        "margin_20d_chg_pct": -2.0,
        "is_attention_stock": False,
    }
    st.update(overrides)
    return st


class TestRulesConfig(unittest.TestCase):
    def test_load_v3_1_rules_json(self):
        cfg_path = os.path.join(PROJECT_DIR, "config", "v3_1_rules.json")
        rules = gs.load_rules_config(cfg_path)
        self.assertEqual(rules["engine_version"], "3.1")
        self.assertEqual(rules["m1_diversification"]["max_per_sub_industry"], 1)
        self.assertEqual(rules["m1_diversification"]["max_per_industry"], 2)
        self.assertAlmostEqual(rules["m1_diversification"]["corr_60d_max"], 0.65)
        self.assertAlmostEqual(rules["m2_winsor_peak"]["peg_eps_min"], 0.30)
        self.assertAlmostEqual(rules["m2_winsor_peak"]["peg_eps_max"], 3.00)
        self.assertAlmostEqual(rules["m2_winsor_peak"]["cyclical_peak_penalty"], 2.0)

    def test_missing_explicit_config_raises(self):
        with self.assertRaises(FileNotFoundError):
            gs.load_rules_config("/nonexistent/path/rules.json")


class TestM1Diversification(unittest.TestCase):
    def setUp(self):
        self.rules = gs.load_rules_config(os.path.join(PROJECT_DIR, "config", "v3_1_rules.json"))

    def test_sub_industry_mapping_and_fallback(self):
        self.assertEqual(gs.resolve_sub_industry("6446", "生技醫療業", self.rules)[0], "BIOTECH_NEW_DRUG")
        self.assertEqual(gs.resolve_sub_industry("6782", "生技醫療業", self.rules)[0], "MEDTECH_CONSUMABLE")
        self.assertEqual(gs.resolve_sub_industry("3006", "半導體業", self.rules)[0], "SEMI_MEMORY_IC")
        self.assertEqual(gs.resolve_sub_industry("2383", "電子零組件業", self.rules)[0], "ELEC_CCL_PCB")
        # Unmapped falls back to original level-1 industry
        self.assertEqual(gs.resolve_sub_industry("9999", "觀光餐旅", self.rules)[0], "觀光餐旅")

    def test_sub_industry_cap_1_blocks_second_same_sub(self):
        s1 = {"code": "6446", "name": "藥華藥", "industry": "生技醫療業", "sub_industry": "BIOTECH_NEW_DRUG", "tier": 1, "scores": {"total_score": 70.0}}
        s2 = {"code": "1795", "name": "美時", "industry": "生技醫療業", "sub_industry": "BIOTECH_NEW_DRUG", "tier": 1, "scores": {"total_score": 68.0}}
        rets_a = [0.01 * math.sin(i) for i in range(60)]
        rets_b = [0.01 * math.cos(i) for i in range(60)]
        selected, finalists = gs.select_diversified_top_picks(
            [s1, s2], max_picks=3, rules=self.rules,
            series_by_code={"6446": _make_series_from_returns(rets_a), "1795": _make_series_from_returns(rets_b)},
        )
        self.assertEqual([x["code"] for x in selected], ["6446"])
        self.assertTrue(finalists[1]["sub_industry_capped_out"])

    def test_industry_cap_2_corr_pass_and_reject_and_third_cap(self):
        rets_1 = [0.01 * math.sin(i * 0.7) for i in range(60)]
        rets_low = [0.01 * math.cos(i * 1.9) for i in range(60)]
        rets_high = [r * 1.02 + 0.0001 for r in rets_1]  # corr ~ 1.0
        s_map = {
            "6446": _make_series_from_returns(rets_1),
            "6782": _make_series_from_returns(rets_low),
            "6472": _make_series_from_returns(rets_low),
            "6491": _make_series_from_returns(rets_high),
        }
        corr_low = gs.compute_return_corr_60d(s_map["6446"], s_map["6782"])
        corr_high = gs.compute_return_corr_60d(s_map["6446"], s_map["6491"])
        self.assertLess(corr_low, 0.65)
        self.assertGreaterEqual(corr_high, 0.65)

        items = [
            {"code": "6446", "name": "藥華藥", "industry": "生技醫療業", "sub_industry": "BIOTECH_NEW_DRUG", "tier": 1, "scores": {"total_score": 70.0}},
            {"code": "6491", "name": "晶碩", "industry": "生技醫療業", "sub_industry": "MEDTECH_CONSUMABLE", "tier": 1, "scores": {"total_score": 69.0}},
            {"code": "6782", "name": "視陽", "industry": "生技醫療業", "sub_industry": "CDMO_API", "tier": 1, "scores": {"total_score": 68.0}},
            {"code": "6472", "name": "保瑞", "industry": "生技醫療業", "sub_industry": "OTHER_BIO", "tier": 1, "scores": {"total_score": 67.0}},
        ]
        # 6491 rejected due to high corr (>= 0.65); 6782 accepted (< 0.65); 6472 rejected due to industry cap=2
        items[2]["sub_industry"] = "MEDTECH_CONSUMABLE"
        selected, finalists = gs.select_diversified_top_picks(items, max_picks=3, rules=self.rules, series_by_code=s_map)
        self.assertEqual([x["code"] for x in selected], ["6446", "6782"])
        by_code = {x["code"]: x for x in finalists}
        self.assertTrue(by_code["6491"]["industry_corr_capped_out"])
        self.assertLess(by_code["6782"]["corr_60d_with_peer"]["corr_60d"], 0.65)
        self.assertTrue(by_code["6472"]["industry_capped_out"])


class TestM2WinsorAndPeak(unittest.TestCase):
    def setUp(self):
        self.rules = gs.load_rules_config(os.path.join(PROJECT_DIR, "config", "v3_1_rules.json"))

    def test_base_floor_and_winsorization(self):
        # bvps=106.90 -> floor=max(0.50, 1.069)=1.069; eps_prev=0.05 < floor
        raw, win, turn = gs.compute_eps_growth_m2(36.79, 0.05, bvps=106.90, rules=self.rules)
        self.assertFalse(turn)
        self.assertAlmostEqual(raw, (36.79 - 0.05) / 1.069 * 100.0, places=2)
        self.assertEqual(win, 150.0)

        # Low bvps=20.0 -> floor=max(0.50, 0.20)=0.50
        raw2, win2, turn2 = gs.compute_eps_growth_m2(1.0, -0.10, bvps=20.0, rules=self.rules)
        self.assertTrue(turn2)
        self.assertAlmostEqual(raw2, (1.0 - (-0.10)) / 0.50 * 100.0, places=2)
        self.assertEqual(win2, 150.0)

        # Lower winsorization bound -50%
        raw3, win3, turn3 = gs.compute_eps_growth_m2(0.10, 2.00, bvps=20.0, rules=self.rules)
        self.assertFalse(turn3)
        self.assertLess(raw3, -50.0)
        self.assertEqual(win3, -50.0)

    def test_peg_locked_at_030_and_300(self):
        s_low = _base_stock("3006", "晶豪科", "半導體業", pe=2.62, eps_growth_core_pct=150.0)
        s_cap = _base_stock("9001", "測試股", "半導體業", pe=30.0, eps_growth_core_pct=100.0)
        s_hi = _base_stock("9002", "高估股", "半導體業", pe=80.0, eps_growth_core_pct=15.0)
        gs.prepare_derived_metrics(s_low, None, rules=self.rules)
        gs.prepare_derived_metrics(s_cap, None, rules=self.rules)
        gs.prepare_derived_metrics(s_hi, None, rules=self.rules)
        self.assertAlmostEqual(s_low["peg_eps_raw"], 0.0262, places=4)
        self.assertEqual(s_low["peg_eps_scored"], 0.30)
        self.assertEqual(s_cap["peg_eps_scored"], 0.30)
        self.assertEqual(s_hi["peg_eps_scored"], 3.00)

        # Scoring parity: 0.03 gets NO bonus over 0.30
        sc_low = gs.compute_final_score(s_low, None, {"peg_eps_scored": 0.5}, rules=self.rules)
        sc_cap = gs.compute_final_score(s_cap, None, {"peg_eps_scored": 0.5}, rules=self.rules)
        self.assertEqual(sc_low["val_risk_15"], sc_cap["val_risk_15"])

    def test_cyclical_peak_warning_penalty_and_tier1_block(self):
        s_normal = _base_stock("3006", "晶豪科", "半導體業", pe=5.5, q_gm_pct=50.0, gm_8q_median_pct=30.0, high_52w_ratio=0.65)
        s_clean = _base_stock("3006", "晶豪科", "半導體業", pe=7.5, q_gm_pct=50.0, gm_8q_median_pct=30.0, high_52w_ratio=0.65)
        sc_peak = gs.compute_final_score(s_normal, None, {}, rules=self.rules)
        sc_clean = gs.compute_final_score(s_clean, None, {}, rules=self.rules)
        self.assertIn("CYCLICAL_PEAK_WARNING", sc_peak["core_warnings"])
        self.assertNotIn("CYCLICAL_PEAK_WARNING", sc_clean["core_warnings"])
        self.assertAlmostEqual(sc_peak["penalty"] - sc_clean["penalty"], 2.0, places=2)
        self.assertAlmostEqual(sc_clean["total_score"] - sc_peak["total_score"], 2.0, places=2)
        # Even if above MA20/MA60 & foreign net buy, peak warning bars Tier 1
        tier_num, _, _ = gs.classify_tier(s_normal, sc_peak, rules=self.rules)
        self.assertNotEqual(tier_num, 1)


class TestM3MacroAndRegime(unittest.TestCase):
    def setUp(self):
        self.rules = gs.load_rules_config(os.path.join(PROJECT_DIR, "config", "v3_1_rules.json"))

    def test_rate_sensitive_deducts_1_5_from_valuation(self):
        macro_hot = {"us10y": {"ok": True, "rate_headwind_active": True}}
        macro_calm = {"us10y": {"ok": True, "rate_headwind_active": False}}
        st_exp = _base_stock("6446", "藥華藥", "生技醫療業", pe=65.0, pb=14.5)
        st_low = _base_stock("6782", "視陽", "生技醫療業", pe=19.2, pb=4.7)
        gs.prepare_derived_metrics(st_exp, None, rules=self.rules)
        gs.prepare_derived_metrics(st_low, None, rules=self.rules)

        sc_hot = gs.compute_final_score(st_exp, None, {}, macro=macro_hot, rules=self.rules)
        sc_calm = gs.compute_final_score(st_exp, None, {}, macro=macro_calm, rules=self.rules)
        sc_low = gs.compute_final_score(st_low, None, {}, macro=macro_hot, rules=self.rules)

        self.assertIn("RATE_SENSITIVE", sc_hot["overlay_tags"])
        self.assertNotIn("RATE_SENSITIVE", sc_hot["core_warnings"])
        self.assertAlmostEqual(sc_calm["val_risk_15"] - sc_hot["val_risk_15"], 1.5, places=2)
        self.assertNotIn("RATE_SENSITIVE", sc_low["overlay_tags"])

    def test_three_state_regime_machine_all_paths(self):
        # 1a. Technical DEFENSIVE_BEAR
        twii_bear = {"yf_close": 38040.0, "ma60": 42645.0, "ma120": 43983.0, "ma60_slope_20d_pct": -5.76, "above_ma20_3d": False, "ma60_neg_slope_narrowing_5d": False}
        r1 = gs.evaluate_market_regime(twii_bear, {"macro_degraded": False}, rules=self.rules)
        self.assertEqual(r1["regime"], "DEFENSIVE_BEAR")
        self.assertEqual(r1["recommended_pick_cap"], 0)

        # 1b. Macro crisis DEFENSIVE_BEAR even if technically bullish
        twii_bull = {"yf_close": 45000.0, "ma60": 42000.0, "ma120": 40000.0, "ma60_slope_20d_pct": 2.5}
        macro_crisis = {
            "macro_degraded": False,
            "usd_twd": {"ok": True, "dep_20d_pct": 2.5, "below_ma20": False},
            "foreign_tx_oi": {"ok": True, "net_short_contracts": 48000, "foreign_hedge_extreme": True, "foreign_covering_signal": False},
        }
        r2 = gs.evaluate_market_regime(twii_bull, macro_crisis, rules=self.rules)
        self.assertEqual(r2["regime"], "DEFENSIVE_BEAR")
        self.assertEqual(r2["recommended_pick_cap"], 0)

        # 2. CAUTIOUS_RECOVERY (1 macro signal -> cap 1 half-size; 2 signals -> cap 2 half-size)
        twii_rec = {"yf_close": 39500.0, "ma60": 42000.0, "ma120": 43000.0, "ma60_slope_20d_pct": -1.5, "above_ma20_3d": True, "ma60_neg_slope_narrowing_5d": True}
        macro_one = {
            "macro_degraded": False,
            "usd_twd": {"ok": True, "dep_20d_pct": -0.5, "below_ma20": True},
            "foreign_tx_oi": {"ok": True, "net_short_contracts": 42000, "foreign_hedge_extreme": True, "foreign_covering_signal": False},
        }
        r3 = gs.evaluate_market_regime(twii_rec, macro_one, rules=self.rules)
        self.assertEqual(r3["regime"], "CAUTIOUS_RECOVERY")
        self.assertEqual(r3["recommended_pick_cap"], 1)
        self.assertEqual(r3["position_sizing"], "HALF_SIZE")

        macro_both = {
            "macro_degraded": False,
            "usd_twd": {"ok": True, "dep_20d_pct": -0.5, "below_ma20": True},
            "foreign_tx_oi": {"ok": True, "net_short_contracts": 32000, "foreign_hedge_extreme": False, "foreign_covering_signal": True},
        }
        r4 = gs.evaluate_market_regime(twii_rec, macro_both, rules=self.rules)
        self.assertEqual(r4["regime"], "CAUTIOUS_RECOVERY")
        self.assertEqual(r4["recommended_pick_cap"], 2)

        # 3. BULL_TREND -> cap 3; with macro_degraded -> cap reduced to 2
        macro_bull = {
            "macro_degraded": False,
            "usd_twd": {"ok": True, "dep_20d_pct": -0.2, "below_ma20": True},
            "foreign_tx_oi": {"ok": True, "net_short_contracts": 25000, "foreign_hedge_extreme": False, "foreign_covering_signal": False},
        }
        r5 = gs.evaluate_market_regime(twii_bull, macro_bull, rules=self.rules)
        self.assertEqual(r5["regime"], "BULL_TREND")
        self.assertEqual(r5["recommended_pick_cap"], 3)
        self.assertEqual(r5["position_sizing"], "FULL_SIZE")

        macro_deg = dict(macro_bull, macro_degraded=True)
        r6 = gs.evaluate_market_regime(twii_bull, macro_deg, rules=self.rules)
        self.assertEqual(r6["regime"], "BULL_TREND")
        self.assertEqual(r6["base_pick_cap"], 3)
        self.assertEqual(r6["recommended_pick_cap"], 2)

    def test_fetch_macro_liquidity_flags_and_degraded(self):
        fx_series = [(f"2026-11-{i:02d}", 31.0 if i == 1 else (32.5 if i == 22 else 32.0)) for i in range(1, 23)]
        tnx_series = [(f"2026-11-{i:02d}", 4.2 if i == 1 else 4.65) for i in range(1, 23)]
        tx_rows = [
            {"date": f"2026-12-{d:02d}", "institutional_investors": "外資", "long_open_interest_balance_volume": 5000, "short_open_interest_balance_volume": s}
            for d, s in [(10, 60000), (11, 58000), (12, 56000), (13, 54000), (14, 52000), (15, 50000)]
        ]
        def _fake_yf(sym, rng="3mo"):
            if sym == "TWD=X":
                return fx_series
            return tnx_series
        def _fake_fm(ds, code, start_date, token=None, cache_dir=None, anchor_date_iso=""):
            if ds == "TaiwanFuturesInstitutionalInvestors":
                return tx_rows, True
            raise RuntimeError("boom")

        with mock.patch.object(gs, "_fetch_yf_close_series", side_effect=_fake_yf), \
             mock.patch.object(gs, "_finmind_fetch_dataset", side_effect=_fake_fm), \
             mock.patch.object(gs, "_fetch_twse_market_margin_fallback", side_effect=RuntimeError("fb boom")):
            m = gs.fetch_macro_liquidity("2026-12-24", rules=self.rules)

        self.assertTrue(m["usd_twd"]["fx_outflow_pressure"])
        self.assertIn("FX_OUTFLOW_PRESSURE", m["active_flags"])
        self.assertTrue(m["us10y"]["rate_headwind_active"])
        self.assertTrue(m["foreign_tx_oi"]["foreign_hedge_extreme"])
        self.assertTrue(m["foreign_tx_oi"]["foreign_covering_signal"])
        self.assertTrue(m["macro_degraded"])
        self.assertIn("market_margin", m["degraded_endpoints"])


class TestG1Governance(unittest.TestCase):
    def setUp(self):
        self.rules = gs.load_rules_config(os.path.join(PROJECT_DIR, "config", "v3_1_rules.json"))

    def test_stop_calibration_6446_exact(self):
        st = _base_stock("6446", "藥華藥", "生技醫療業", close=1440.0, yf_adj_close=1440.0, ma60=1232.17)
        cal = gs.compute_stop_calibration(st, rules=self.rules)
        self.assertEqual(cal["invalidation_price"], 1220.0)
        self.assertAlmostEqual(cal["stop_distance_pct"], -0.1528, places=4)
        self.assertAlmostEqual(cal["stop_distance_display_pct"], -15.28, places=2)
        self.assertAlmostEqual(cal["compliant_entry_max"], 1326.09, places=2)
        self.assertTrue(cal["wide_stop_wait_pullback"])

        sc = gs.compute_final_score(st, None, {}, macro={"us10y": {"rate_headwind_active": True}}, rules=self.rules)
        self.assertIn("WIDE_STOP_WAIT_PULLBACK", sc["overlay_tags"])
        self.assertNotIn("WIDE_STOP_WAIT_PULLBACK", sc["core_warnings"])

    def test_deterministic_tiering_and_tier3_excluded(self):
        # Tier 1 allows overlay tags like RATE_SENSITIVE & WIDE_STOP_WAIT_PULLBACK
        t1 = _base_stock("6446", "藥華藥", "生技醫療業", close=1440.0, yf_adj_close=1440.0, ma20=1274.0, ma60=1232.17, pe=65.7, pb=14.6, foreign_20d_yi=49.86)
        gs.prepare_derived_metrics(t1, None, rules=self.rules)
        sc_t1 = gs.compute_final_score(t1, None, {}, macro={"us10y": {"rate_headwind_active": True}}, rules=self.rules)
        f_t1 = gs.format_finalist(t1, sc_t1, rules=self.rules)
        self.assertEqual(f_t1["tier"], 1)

        # Tier 2: 1 non-NEGATIVE_OCF warning + VCP < 0.85 + foreign buy
        t2 = _base_stock("6770", "力積電", "半導體業", close=46.65, yf_adj_close=46.65, ma20=49.0, ma60=58.0, high_52w_ratio=0.50, vcp_contraction_ratio=0.81, foreign_20d_yi=5.46)
        gs.prepare_derived_metrics(t2, None, rules=self.rules)
        sc_t2 = gs.compute_final_score(t2, None, {}, rules=self.rules)
        f_t2 = gs.format_finalist(t2, sc_t2, rules=self.rules)
        self.assertEqual(f_t2["tier"], 2)

        # Tier 3: foreign sell despite zero warnings
        t3_sell = _base_stock("2451", "創見", "半導體業", foreign_20d_yi=-28.2)
        gs.prepare_derived_metrics(t3_sell, None, rules=self.rules)
        sc_t3_s = gs.compute_final_score(t3_sell, None, {}, rules=self.rules)
        f_t3_s = gs.format_finalist(t3_sell, sc_t3_s, rules=self.rules)
        self.assertEqual(f_t3_s["tier"], 3)

        # Tier 3: NEGATIVE_OCF cannot enter Tier 2
        t3_ocf = _base_stock("8299", "群聯", "半導體業", ytd_ocf_yi=-114.8, vcp_contraction_ratio=0.70, foreign_20d_yi=10.0)
        gs.prepare_derived_metrics(t3_ocf, None, rules=self.rules)
        sc_t3_o = gs.compute_final_score(t3_ocf, None, {}, rules=self.rules)
        f_t3_o = gs.format_finalist(t3_ocf, sc_t3_o, rules=self.rules)
        self.assertEqual(f_t3_o["tier"], 3)

        # Selector places Tier 1 > Tier 2 and excludes Tier 3 from core top 3 even if higher score
        f_t3_s["scores"]["total_score"] = 99.0
        selected, _ = gs.select_diversified_top_picks([f_t3_s, f_t2, f_t1], max_picks=3, rules=self.rules, allow_tier3=False)
        self.assertEqual([x["code"] for x in selected], ["6446", "6770"])

    def test_record_hard_assertion_forbids_cap_zero(self):
        hist = {"schema_version": "3.1", "engine_version": "3.1", "weeks": []}
        entry = {"week_date": "2026-12-27", "trade_date": "2026-12-24", "picks": [{"code": "6446"}]}
        scan_bear = {"engine_version": "3.1", "market_regime": {"regime": "DEFENSIVE_BEAR", "recommended_pick_cap": 0}}
        with self.assertRaises(ValueError) as ctx:
            gs.record_picks_to_history(hist, entry, scan_data=scan_bear)
        self.assertIn("LEDGER_WRITE_FORBIDDEN", str(ctx.exception))
        self.assertEqual(len(hist["weeks"]), 0)

        # Also forbids when entry itself carries recommended_pick_cap=0
        entry_zero = dict(entry, recommended_pick_cap=0, market_regime="CAUTIOUS_RECOVERY")
        with self.assertRaises(ValueError):
            gs.record_picks_to_history(hist, entry_zero)

        # Valid write records engine_version & market_regime
        scan_ok = {"engine_version": "3.1", "market_regime": {"regime": "BULL_TREND", "recommended_pick_cap": 3}}
        updated = gs.record_picks_to_history(hist, entry, scan_data=scan_ok)
        self.assertEqual(len(updated["weeks"]), 1)
        self.assertEqual(updated["weeks"][0]["engine_version"], "3.1")
        self.assertEqual(updated["weeks"][0]["market_regime"], "BULL_TREND")

    def test_legacy_v1_migration_isolation(self):
        src = {
            "schema_version": "1.0",
            "strategy": "demo",
            "weeks": [{"week_date": "2026-12-27", "picks": [{"code": "6446"}]}],
        }
        clean, archive = gs.migrate_legacy_v1_history(src)
        self.assertEqual(clean["schema_version"], "3.1")
        self.assertEqual(len(clean["weeks"]), 0)
        self.assertEqual(len(archive["weeks"]), 1)
        self.assertEqual(archive["archived_engine_version"], "1.0")

    def test_report_generator_outputs_required_sections(self):
        scan = {
            "engine_version": "3.1",
            "latest_trade_date": "2026-12-24",
            "run_date_taipei": "2026-12-27",
            "data_integrity": {"status": "OK", "macro_degraded": False, "finmind_mrev_coverage_pct": 100.0, "finmind_fin_coverage_pct": 100.0, "finmind_ocf_coverage_pct": 100.0, "finmind_inst20_coverage_pct": 100.0, "finmind_margin_coverage_pct": 97.1, "finmind_rate_limited_count": 0, "finmind_error_stocks": 0, "cross_sectional_rank_active": True, "min_finmind_coverage_required": 0.8},
            "risk_filter_status": {"twse_punish": "OK"},
            "macro_liquidity": {
                "macro_degraded": False, "active_flags": ["FOREIGN_HEDGE_EXTREME"],
                "usd_twd": {"ok": True, "close": 32.98, "ma20": 32.7, "bias_ma20_pct": 0.86, "dep_20d_pct": 1.1, "below_ma20": False, "fx_outflow_pressure": False},
                "us10y": {"ok": True, "level_pct": 5.028, "chg_20d_bps": 12.0, "rate_headwind_active": True},
                "foreign_tx_oi": {"ok": True, "long_oi": 6071, "short_oi": 105555, "net_oi": -99484, "covering_5d_contracts": 2451, "foreign_hedge_extreme": True, "foreign_covering_signal": False},
                "market_margin": {"ok": True, "balance_yi": 4203.95, "base_balance_yi": 4344.84, "base_date": "2026-11-26", "chg_20d_pct": -3.24, "margin_washout_signal": False},
            },
            "market_regime": {"regime": "DEFENSIVE_BEAR", "recommended_pick_cap": 0, "position_sizing": "CASH_0PCT", "guidance": "空手觀望"},
            "taiex_summary": {"close": 38040.02, "ma60": 42644.99, "ma120": 43983.49, "ma60_slope_20d_pct": -5.76},
            "universe_stats": {"twse_common_stocks": 1084, "tpex_common_stocks": 871, "total_scanned": 1955, "excluded_disposition": 10, "excluded_altered_trading": 0, "flagged_attention": 16, "stage2_qualified": 35},
            "selection_rules": {"max_per_sub_industry": 1, "max_per_industry": 2, "corr_60d_max": 0.65},
            "recommended_picks": [],
            "core_observation_top3": [{
                "code": "6446", "name": "藥華藥", "market": "TWSE", "industry": "生技醫療業",
                "sub_industry": "BIOTECH_NEW_DRUG", "sub_industry_label": "新藥研發",
                "tier": 1, "tier_label": "Tier 1", "close": 1440.0, "pe": 65.72, "peg_eps": 0.93, "peg_eps_scored": 0.93,
                "invalidation_price": 1220.0, "invalidation_basis": "MA60_SUPPORT_99PCT",
                "stop_distance_pct": -0.1528, "stop_distance_display_pct": -15.28, "compliant_entry_max": 1326.09,
                "wide_stop_wait_pullback": True, "foreign_20d_yi": 49.86, "vcp_contraction_ratio": 1.179,
                "scores": {"total_score": 65.5, "growth_30": 16.8, "margin_ocf_20": 14.4, "inst_20": 17.7, "tech_vcp_15": 11.0, "val_risk_15": 5.6, "penalty": 0.0, "rate_sensitive_penalty": 1.5, "core_warnings": [], "overlay_tags": ["RATE_SENSITIVE", "WIDE_STOP_WAIT_PULLBACK"]},
            }],
            "top_finalists": [],
        }
        md = rg.render_markdown(scan)
        ht = rg.render_html(scan)
        for token in ("宏觀流動性監控表", "USD/TWD", "US10Y" if "US10Y" in md else "美債 10 年期", "外資台指期", "大盤 20 日融資", "Tier 層級", "細分產業", "1,326.09", "WIDE_STOP_WAIT_PULLBACK"):
            self.assertIn(token, md)
        self.assertIn("1,326.09", ht)
        self.assertNotIn("$$", md)


if __name__ == "__main__":
    unittest.main()
