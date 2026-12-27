#!/usr/bin/env python3
"""Taiwan Growth Stock Weekly Report Generator (v3.1 - Markdown & HTML).

Zero-dependency Python 3 stdlib generator rendering:
 - Chapter 1: Macro Liquidity Monitoring Table (USD/TWD, US10Y, Foreign TX OI, Market 20D Margin)
              + 3-state market_regime + data_integrity + risk_filter_status
 - Chapter 2: Core Observation Overview Table with Tier, sub_industry (corr_60d),
              invalidation_price, stop_distance_pct, compliant_entry_max (8% hard stop),
              and WIDE_STOP_WAIT_PULLBACK / RATE_SENSITIVE / CYCLICAL_PEAK_WARNING tags
 - Chapter 3: Core Observation Stock Profiles & Tier 3 Secondary Watchlist
 - Chapter 4: v3.1 Governance & Quantitative Guardrails (M1/M2/M3/G1)
 - Chapter 5: v3.1 Tracking Ledger Status (isolated from legacy_v1_archive.json)
 - Chapter 6: Methodology & Disclaimer
"""

from __future__ import annotations

import argparse
import html
import json
import os
from typing import Any


def _fmt_num(val: Any, digits: int = 2, suffix: str = "", signed: bool = False) -> str:
    if val is None:
        return "—"
    try:
        fv = float(val)
    except (TypeError, ValueError):
        return str(val)
    fmt = f"{{:+,.{digits}f}}" if signed else f"{{:,.{digits}f}}"
    return f"{fmt.format(fv)}{suffix}"


def _fmt_int(val: Any, suffix: str = "", signed: bool = False) -> str:
    if val is None:
        return "—"
    try:
        iv = int(round(float(val)))
    except (TypeError, ValueError):
        return str(val)
    fmt = "{:+,d}" if signed else "{:,d}"
    return f"{fmt.format(iv)}{suffix}"


def _escape_md_cell(text: str) -> str:
    return str(text).replace("|", "／").replace("\n", " ")


def _format_tags(item: dict[str, Any]) -> str:
    sc = item.get("scores") or {}
    core_w = sc.get("core_warnings") or []
    overlay = sc.get("overlay_tags") or []
    tags = list(dict.fromkeys(list(core_w) + list(overlay)))
    return "、".join(f"`{t}`" for t in tags) if tags else "無警示"


def _format_tags_html(item: dict[str, Any]) -> str:
    sc = item.get("scores") or {}
    core_w = set(sc.get("core_warnings") or [])
    overlay = sc.get("overlay_tags") or []
    tags = list(dict.fromkeys(list(sc.get("core_warnings") or []) + list(overlay)))
    if not tags:
        return '<span class="badge badge-ok">無警示</span>'
    parts = []
    for t in tags:
        if t in ("CYCLICAL_PEAK_WARNING", "NEGATIVE_OCF", "DISTRIBUTION_BAR_WARNING", "MARGIN_SURGE_RETAIL_CROWDING"):
            cls = "badge-danger"
        elif t in core_w:
            cls = "badge-warn"
        elif t == "WIDE_STOP_WAIT_PULLBACK":
            cls = "badge-info"
        elif t == "RATE_SENSITIVE":
            cls = "badge-purple"
        else:
            cls = "badge-neutral"
        parts.append(f'<span class="badge {cls}">{html.escape(t)}</span>')
    return " ".join(parts)


def _format_sub_ind_with_corr(item: dict[str, Any]) -> str:
    sub = item.get("sub_industry") or item.get("industry") or "—"
    label = item.get("sub_industry_label") or ""
    base = f"{sub}（{label}）" if label and label != sub else str(sub)
    peer = item.get("corr_60d_with_peer")
    if isinstance(peer, dict) and peer.get("corr_60d") is not None:
        base += f"／vs {peer.get('peer_code')} corr60={float(peer['corr_60d']):.3f}"
    return base


def _format_stop_summary(item: dict[str, Any]) -> str:
    inv = _fmt_num(item.get("invalidation_price"), 2)
    dist = item.get("stop_distance_display_pct")
    if dist is None and item.get("stop_distance_pct") is not None:
        dist = float(item["stop_distance_pct"]) * 100.0
    dist_s = _fmt_num(dist, 2, "%", signed=True)
    comp = _fmt_num(item.get("compliant_entry_max"), 2)
    flag = "（`WIDE_STOP_WAIT_PULLBACK`）" if item.get("wide_stop_wait_pullback") else ""
    return f"失效 {inv}／距現價 {dist_s}／8%合規買價上限 **{comp}**{flag}"


def _build_macro_rows(macro: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    fx = macro.get("usd_twd") or {}
    us10y = macro.get("us10y") or {}
    tx = macro.get("foreign_tx_oi") or {}
    mg = macro.get("market_margin") or {}

    if fx.get("ok"):
        fx_val = f"收盤 {_fmt_num(fx.get('close'), 3)}｜20MA {_fmt_num(fx.get('ma20'), 3)}（乖離 {_fmt_num(fx.get('bias_ma20_pct'), 2, '%', signed=True)}）"
        fx_chg = f"近 20 日貶幅 {_fmt_num(fx.get('dep_20d_pct'), 2, '%', signed=True)}"
        fx_sig = "`FX_OUTFLOW_PRESSURE`" if fx.get("fx_outflow_pressure") else ("跌破 20MA（壓力緩解）" if fx.get("below_ma20") else "中性觀察")
    else:
        fx_val, fx_chg, fx_sig = f"抓取異常（{fx.get('status', 'ERROR')}）", "—", "`MACRO_DEGRADED`"

    if us10y.get("ok"):
        y_val = f"水位 {_fmt_num(us10y.get('level_pct'), 3, '%')}"
        y_chg = f"近 20 日變動 {_fmt_num(us10y.get('chg_20d_bps'), 1, ' bps', signed=True)}"
        y_sig = "`RATE_HEADWIND_ACTIVE`（PE>50且PB>10扣1.5分）" if us10y.get("rate_headwind_active") else "中性（未觸發利率逆風）"
    else:
        y_val, y_chg, y_sig = f"抓取異常（{us10y.get('status', 'ERROR')}）", "—", "`MACRO_DEGRADED`"

    if tx.get("ok"):
        tx_val = f"多單 {_fmt_int(tx.get('long_oi'))} 口／空單 {_fmt_int(tx.get('short_oi'))} 口｜淨口數 **{_fmt_int(tx.get('net_oi'), signed=True)}** 口"
        tx_chg = f"近 5 日空單縮減 {_fmt_int(tx.get('covering_5d_contracts'), ' 口', signed=True)}"
        sigs = []
        if tx.get("foreign_hedge_extreme"):
            sigs.append("`FOREIGN_HEDGE_EXTREME`")
        if tx.get("foreign_covering_signal"):
            sigs.append("`FOREIGN_COVERING_SIGNAL`")
        tx_sig = "、".join(sigs) if sigs else "中性區間"
    else:
        tx_val, tx_chg, tx_sig = f"抓取異常（{tx.get('status', 'ERROR')}）", "—", "`MACRO_DEGRADED`"

    if mg.get("ok"):
        mg_val = f"餘額 {_fmt_num(mg.get('balance_yi'), 1, ' 億元')}（基準日 {mg.get('base_date', '—')}：{_fmt_num(mg.get('base_balance_yi'), 1, ' 億元')}）"
        mg_chg = f"近 20 日變化 **{_fmt_num(mg.get('chg_20d_pct'), 2, '%', signed=True)}**"
        mg_sig = "籌碼沉澱訊號（減幅 > 5%）" if mg.get("margin_washout_signal") else "中性（未達 5% 清洗門檻）"
    else:
        mg_val, mg_chg, mg_sig = f"抓取異常（{mg.get('status', 'ERROR')}）", "—", "`MACRO_DEGRADED`"

    return [
        ("USD/TWD 匯率動能（`TWD=X`）", fx_val, fx_chg, fx_sig),
        ("美債 10 年期殖利率（`^TNX`）", y_val, y_chg, y_sig),
        ("外資台指期未平倉淨口數（TX）", tx_val, tx_chg, tx_sig),
        ("大盤 20 日融資餘額變化", mg_val, mg_chg, mg_sig),
    ]


def render_markdown(
    scan: dict[str, Any],
    track: dict[str, Any] | None = None,
    ledger_meta: dict[str, Any] | None = None,
) -> str:
    ver = scan.get("engine_version") or scan.get("schema_version") or "3.1"
    trade_date = scan.get("latest_trade_date") or "—"
    run_date = scan.get("run_date_taipei") or trade_date
    di = scan.get("data_integrity") or {}
    macro = scan.get("macro_liquidity") or {}
    regime = scan.get("market_regime") or {}
    taiex = scan.get("taiex_summary") or {}
    univ = scan.get("universe_stats") or {}
    rf = scan.get("risk_filter_status") or {}
    sel_rules = scan.get("selection_rules") or {}

    rec_picks = scan.get("recommended_picks") or []
    core_obs = scan.get("core_observation_top3") or []
    top_fin = scan.get("top_finalists") or []
    core_codes = {x.get("code") for x in core_obs}
    tier3_watch = [x for x in top_fin if int(x.get("tier", 3)) >= 3 or x.get("code") not in core_codes]

    regime_name = regime.get("regime", "UNKNOWN")
    rec_cap = regime.get("recommended_pick_cap", 0)
    is_bear = regime_name == "DEFENSIVE_BEAR" or rec_cap == 0

    title = (
        f"{run_date} 臺股未來成長股週報（v{ver} 防禦觀望）"
        if is_bear
        else f"{run_date} 臺股未來前3名成長股週報（v{ver}）"
    )

    lines: list[str] = []
    lines.append(f"# {title}")
    lines.append("")
    lines.append(
        f"基準交易日：{trade_date} • 引擎版本：v{ver}（M1+M2+M3+G1 升級版） • "
        f"週期：未來 6–12 個月 • 掃描範圍：上市 {_fmt_int(univ.get('twse_common_stocks'))} 檔 ＋ "
        f"上櫃 {_fmt_int(univ.get('tpex_common_stocks'))} 檔（共 {_fmt_int(univ.get('total_scanned'))} 檔普通股）"
    )
    lines.append("")
    lines.append("---")
    lines.append("")

    # Risk endpoint alert banner (defensive branch 2)
    rf_errors = [k for k, v in rf.items() if "ERROR" in str(v) or "UNEXPECTED" in str(v)]
    if rf_errors:
        lines.append(
            f"> **風險濾網端點警示**：以下公開端點出現異常（{', '.join(rf_errors)}），請人工複核候選股之處置／注意／全額交割狀態。"
        )
        lines.append("")

    if di.get("macro_degraded"):
        lines.append(
            f"> **宏觀端點降級警示**：`macro_degraded = true`（異常端點：{', '.join(di.get('macro_degraded_endpoints') or [])}），"
            f"系統已自動縮減開倉上限 1 檔。"
        )
        lines.append("")

    if is_bear:
        obs_names = "、".join(f"**{x['code']} {x['name']}**" for x in core_obs) if core_obs else "無符合條件標的"
        lines.append(
            f"**空頭防禦體制決策摘要（建議空手觀望 0 檔）**：大盤收盤 **{_fmt_num(taiex.get('close'), 2)} 點**，"
            f"低於季線（{_fmt_num(taiex.get('ma60'), 2)} 點）與半年線（{_fmt_num(taiex.get('ma120'), 2)} 點），"
            f"季線 20 日斜率 {_fmt_num(taiex.get('ma60_slope_20d_pct'), 2, '%', signed=True)}。"
            f"系統判定 `market_regime = {regime_name}`（`recommended_pick_cap = {rec_cap}`，部位建議：`{regime.get('position_sizing', 'CASH_0PCT')}`）。"
            f"**本週明確建議空手觀望（新開倉 0 檔）**；以下核心觀察名單（{obs_names}）僅供後續追蹤，**禁止寫入 `weekly_picks_history.json` 實盤帳本**。"
        )
    else:
        lines.append(
            f"**本週體制決策摘要**：`market_regime = {regime_name}`（`recommended_pick_cap = {rec_cap}`，"
            f"部位建議：`{regime.get('position_sizing', 'HALF_SIZE')}`）。{regime.get('guidance', '')}"
        )
    lines.append("")

    # Chapter 1
    lines.append("## 一、本週總經、宏觀流動性監控表、大盤體制與資料完整性")
    lines.append("")
    lines.append("### 1.1 宏觀流動性監控表（M3 四項公開指標）")
    lines.append("")
    lines.append("| 監控指標 | 最新水準與均線／多空結構 | 動能變化 | 訊號與體制影響 |")
    lines.append("| --- | --- | --- | --- |")
    for name, val, chg, sig in _build_macro_rows(macro):
        lines.append(f"| {_escape_md_cell(name)} | {_escape_md_cell(val)} | {_escape_md_cell(chg)} | {_escape_md_cell(sig)} |")
    lines.append("")

    lines.append("### 1.2 三段式大盤體制與系統資料完整性檢核")
    lines.append("")
    lines.append("| 檢核項目 | 狀態／數值 | 說明 |")
    lines.append("| --- | --- | --- |")
    lines.append(
        f"| 資料完整性（`data_integrity.status`） | **{di.get('status', '—')}**（橫斷面排名：`{di.get('cross_sectional_rank_active')}`） | "
        f"最低覆蓋門檻 {_fmt_num((di.get('min_finmind_coverage_required') or 0.8)*100, 0, '%')}；"
        f"限流 `{di.get('finmind_rate_limited_count', 0)}` 次、錯誤股數 `{di.get('finmind_error_stocks', 0)}` 檔 |"
    )
    lines.append(
        f"| FinMind 五項覆蓋率 | `mrev` {_fmt_num(di.get('finmind_mrev_coverage_pct'), 1, '%')}／"
        f"`fin` {_fmt_num(di.get('finmind_fin_coverage_pct'), 1, '%')}／"
        f"`ocf` {_fmt_num(di.get('finmind_ocf_coverage_pct'), 1, '%')}／"
        f"`inst20` {_fmt_num(di.get('finmind_inst20_coverage_pct'), 1, '%')}／"
        f"`margin` {_fmt_num(di.get('finmind_margin_coverage_pct'), 1, '%')} | "
        f"第二階段合格池 `stage2_qualified = {_fmt_int(univ.get('stage2_qualified'))}` 檔 |"
    )
    lines.append(
        f"| 宏觀端點健康度（`macro_degraded`） | **`{di.get('macro_degraded', False)}`** | "
        f"觸發旗標：{'、'.join(f'`{x}`' for x in (macro.get('active_flags') or [])) or '無'} |"
    )
    lines.append(
        f"| 三段式體制（`market_regime`） | **`{regime_name}`**（上限 **{rec_cap}** 檔／`{regime.get('position_sizing', '—')}`） | "
        f"{_escape_md_cell(regime.get('guidance', '—'))} |"
    )
    rf_ok_n = sum(1 for v in rf.values() if str(v).startswith("OK"))
    lines.append(
        f"| 風險濾網端點（`risk_filter_status`） | **{rf_ok_n} / {len(rf)} 正常** | "
        f"排除處置股 **{_fmt_int(univ.get('excluded_disposition'))}** 檔、全額交割 **{_fmt_int(univ.get('excluded_altered_trading'))}** 檔、"
        f"標記注意股 **{_fmt_int(univ.get('flagged_attention'))}** 檔 |"
    )
    lines.append(
        f"| 產業分散與相關性規則（M1） | 細分產業上限 **{sel_rules.get('max_per_sub_industry', 1)}**／一級產業上限 **{sel_rules.get('max_per_industry', 2)}** | "
        f"同一級產業第 2 檔須滿足 `corr_60d < {sel_rules.get('corr_60d_max', 0.65)}` |"
    )
    lines.append("")

    # Chapter 2
    lines.append("## 二、本週建議配置與核心觀察名單總覽")
    lines.append("")
    if is_bear:
        lines.append(
            "**本週建議新開倉檔數：0 檔（空手觀望）**，`recommended_picks = []`。"
            "以下列出符合 Deterministic Tiering（僅限 Tier 1／Tier 2）及 M1 雙層配額之 **核心觀察名單**；"
            "Tier 3 標的僅列次級備選。"
        )
    else:
        lines.append(
            f"**本週建議新開倉上限：{len(rec_picks)} 檔**（體制上限 {rec_cap} 檔，單檔部位 `{regime.get('position_sizing', '—')}`）。"
        )
    lines.append("")
    lines.append(
        "| 序位 | Tier 層級 | 代號／名稱（市場／一級產業） | 細分產業（含同產業 `corr_60d`） | 收盤價（PE／PEG原始→計分） | "
        "總分（G／M+OCF／I／T+VCP／V+R／扣分） | 20 日外資／VCP | 距失效價幅度與 8% 合規買價上限 | 警示與覆核標籤 |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")

    for idx, item in enumerate(core_obs, 1):
        sc = item.get("scores") or {}
        pen = float(sc.get("penalty") or 0.0)
        pen_str = f"−{_fmt_num(pen, 1)}" if pen > 0 else "0.0"
        score_str = (
            f"**{_fmt_num(sc.get('total_score'), 2)}** "
            f"（{_fmt_num(sc.get('growth_30'), 1)}／{_fmt_num(sc.get('margin_ocf_20'), 1)}／"
            f"{_fmt_num(sc.get('inst_20'), 1)}／{_fmt_num(sc.get('tech_vcp_15'), 1)}／"
            f"{_fmt_num(sc.get('val_risk_15'), 1)}／{pen_str}）"
        )
        peg_str = f"{_fmt_num(item.get('peg_eps'), 2)}→**{_fmt_num(item.get('peg_eps_scored'), 2)}**"
        f20_str = f"外 {_fmt_num(item.get('foreign_20d_yi'), 2, '億', signed=True)}／VCP {_fmt_num(item.get('vcp_contraction_ratio'), 3)}"
        lines.append(
            f"| 觀察 {idx} | **{item.get('tier_label', '—')}** | "
            f"{item.get('code')} {item.get('name')}（{item.get('market')}／{item.get('industry')}） | "
            f"{_escape_md_cell(_format_sub_ind_with_corr(item))} | "
            f"{_fmt_num(item.get('close'), 2)}（{_fmt_num(item.get('pe'), 2)}×／{peg_str}） | "
            f"{score_str} | {f20_str} | {_escape_md_cell(_format_stop_summary(item))} | "
            f"{_escape_md_cell(_format_tags(item))} |"
        )
    lines.append("")

    # Secondary Watchlist (Tier 3 / excluded from Core Top 3)
    lines.append("### 2.1 次級備選觀察名單（Tier 3 與配額／警示排除對照）")
    lines.append("")
    lines.append(
        "| Tier 層級 | 代號／名稱 | 一級／細分產業 | 總分 | PEG（原始→計分） | 20 日外資 | 距失效價幅度／8%合規買價上限 | 標籤與降級原因 |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for item in tier3_watch:
        sc = item.get("scores") or {}
        peg_str = f"{_fmt_num(item.get('peg_eps'), 2)}→{_fmt_num(item.get('peg_eps_scored'), 2)}"
        lines.append(
            f"| {item.get('tier_label', '—')} | {item.get('code')} {item.get('name')} | "
            f"{item.get('industry')}／{item.get('sub_industry')} | **{_fmt_num(sc.get('total_score'), 2)}** | "
            f"{peg_str} | {_fmt_num(item.get('foreign_20d_yi'), 2, '億', signed=True)} | "
            f"{_fmt_num(item.get('stop_distance_display_pct'), 2, '%', signed=True)}／{_fmt_num(item.get('compliant_entry_max'), 2)} | "
            f"{_escape_md_cell(_format_tags(item))}（{_escape_md_cell(item.get('tier_reason', ''))}） |"
        )
    lines.append("")

    # Chapter 3
    lines.append("## 三、核心觀察標的重點量化摘要")
    lines.append("")
    for idx, item in enumerate(core_obs, 1):
        sc = item.get("scores") or {}
        lines.append(f"### {idx}. {item['code']} {item['name']}（{item.get('tier_label')}｜{item.get('sub_industry')}）")
        lines.append("")
        lines.append(
            f"- **量化總分**：**{_fmt_num(sc.get('total_score'), 2)}**（成長 {_fmt_num(sc.get('growth_30'), 2)}、"
            f"獲利與現金流 {_fmt_num(sc.get('margin_ocf_20'), 2)}、20 日法人 {_fmt_num(sc.get('inst_20'), 2)}、"
            f"趨勢與 VCP/VPA {_fmt_num(sc.get('tech_vcp_15'), 2)}、估值與風控 {_fmt_num(sc.get('val_risk_15'), 2)}"
            f"{'，含 `RATE_SENSITIVE` 扣 1.5 分' if sc.get('rate_sensitive_penalty') else ''}）。"
        )
        lines.append(
            f"- **EPS 與估值保護（M2）**：最新單季 EPS {_fmt_num(item.get('q_eps'), 2)} 元（去年同期 {_fmt_num(item.get('q_eps_prev_y'), 2)} 元），"
            f"核心 EPS 成長率 {_fmt_num(item.get('eps_growth_core_pct'), 2, '%', signed=True)}，"
            f"純 EPS `peg_eps` 原始 {_fmt_num(item.get('peg_eps'), 2)} → 計分 **{_fmt_num(item.get('peg_eps_scored'), 2)}**，"
            f"毛利率 {_fmt_num(item.get('gross_margin_pct'), 2, '%')}（近 8 季中位數 {_fmt_num(item.get('gm_8q_median_pct'), 2, '%')}）。"
        )
        lines.append(
            f"- **籌碼與現金流**：前三季 OCF {_fmt_num(item.get('ytd_ocf_yi'), 2, ' 億', signed=True)}（`ocf_to_ni = {_fmt_num(item.get('ocf_to_ni_ratio'), 2)}`）；"
            f"20 日外資 {_fmt_num(item.get('foreign_20d_yi'), 2, ' 億', signed=True)}、投信 {_fmt_num(item.get('trust_20d_yi'), 2, ' 億', signed=True)}、"
            f"融資 {_fmt_num(item.get('margin_20d_chg_pct'), 2, '%', signed=True)}。"
        )
        lines.append(
            f"- **停損紀律校準（G1）**：收盤 {_fmt_num(item.get('close'), 2)} 元，失效價 **{_fmt_num(item.get('invalidation_price'), 2)}** 元"
            f"（`{item.get('invalidation_basis')}`），距失效價 **{_fmt_num(item.get('stop_distance_display_pct'), 2, '%', signed=True)}**，"
            f"符合 8% 硬停損之最高合規買價上限為 **{_fmt_num(item.get('compliant_entry_max'), 2)}** 元。"
        )
        peer = item.get("corr_60d_with_peer")
        if isinstance(peer, dict) and peer.get("corr_60d") is not None:
            lines.append(
                f"- **細分產業與相關性覆核（M1）**：與同產業之 {peer.get('peer_code')} {peer.get('peer_name')} 近 60 日還原報酬相關係數 "
                f"`corr_60d = {float(peer['corr_60d']):.4f}`（門檻 < {peer.get('threshold', 0.65)}，**通過**）。"
            )
        lines.append(f"- **標籤狀態**：{_format_tags(item)}。")
        lines.append("")

    # Chapter 4 & 5
    lines.append("## 四、追蹤帳本隔離與實盤紀錄狀態（G1）")
    lines.append("")
    l_meta = ledger_meta or {}
    v3_weeks = (track or {}).get("weeks_tracked", l_meta.get("v3_weeks_count", 0))
    archive_count = l_meta.get("legacy_v1_weeks_count", 1)
    lines.append(
        f"- **v3.1 正式帳本 `weekly_picks_history.json`**：已寫入週次 **{v3_weeks}** 筆"
        f"{'（本週 `DEFENSIVE_BEAR` / `recommended_pick_cap = 0`，硬斷言禁止寫入）' if is_bear else ''}。"
    )
    lines.append(
        f"- **v1.0 歷史封存 `legacy_v1_archive.json`**：已完整遷移隔離 **{archive_count}** 筆 `v1.0` 基準紀錄，避免污染 v3.x 量化回測。"
    )
    if track and (track.get("weeks_tracked") or 0) > 0:
        lines.append(
            f"- **已追蹤績效（`TOTAL_RETURN_ADJ`）**：平均報酬 {_fmt_num(track.get('avg_return_pct'), 2, '%', signed=True)}、"
            f"平均 Alpha {_fmt_num(track.get('avg_alpha_pct'), 2, '%', signed=True)}、勝率 {_fmt_num(track.get('positive_hit_rate_pct'), 1, '%')}、"
            f"失效警示 {_fmt_int(track.get('invalidation_alerts'))} 檔。"
        )
    else:
        lines.append("- **已追蹤績效（`TOTAL_RETURN_ADJ`）**：尚無 v3.1 實盤進場紀錄（0 筆）。")
    lines.append("")

    lines.append("## 五、v3.1 方法論與免責聲明")
    lines.append("")
    lines.append(
        "- **M1（細分產業與相關性覆核）**：二級細分產業上限 1 檔；一級產業上限放寬至 2 檔，但須滿足近 60 日還原收盤價日報酬 `corr_60d < 0.65`。"
    )
    lines.append(
        "- **M2（低基期縮尾與循環尖峰）**：EPS YoY 分母保護 `max(abs(eps_prev), max(0.50, 0.01 × bvps))`；"
        "轉盈股標記 `TURNAROUND_BASE` 並以第 75 百分位封頂；成長率縮尾 `[-50%, +150%]`；`peg_eps` 有效計分區間鎖定 `[0.30, 3.00]`；"
        "滿足 `PE < 6.0`、單季毛利率高於 8 季中位數 15 pp 以上且現價低於 52 週高點 0.70 倍時掛載 `CYCLICAL_PEAK_WARNING`（扣 2.0 分且禁入 Tier 1）。"
    )
    lines.append(
        "- **M3（宏觀流動性與三段式體制）**：監控 USD/TWD、US10Y、外資台指期未平倉淨口數與大盤 20 日融資餘額變化；"
        "任一端點異常標記 `macro_degraded = true` 並減倉 1 檔；體制分級為 `DEFENSIVE_BEAR`（0 檔）、`CAUTIOUS_RECOVERY`（1–2 檔半倉）、`BULL_TREND`（3 檔正常倉位）。"
    )
    lines.append(
        "- **G1（治理修補）**：帳本隔離與硬斷言、確定性 Tier 1/2/3 分層排序、失效價與 8% 合規買價上限校準（距失效價 > 10% 標記 `WIDE_STOP_WAIT_PULLBACK`）。"
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(
        "免責聲明：本週報係彙整公開市場資料（TWSE、TPEx、MOPS、FinMind、Yahoo Finance）進行量化分析，僅供研究參考，不構成任何投資建議或買賣要約。"
    )
    lines.append("")
    lines.append(f"*資料基準：{trade_date} 臺股收盤｜引擎：v{ver}（M1+M2+M3+G1）｜排程：每週六台灣時間 09:00*")
    return "\n".join(lines) + "\n"


def render_html(
    scan: dict[str, Any],
    track: dict[str, Any] | None = None,
    ledger_meta: dict[str, Any] | None = None,
) -> str:
    ver = scan.get("engine_version") or scan.get("schema_version") or "3.1"
    trade_date = scan.get("latest_trade_date") or "—"
    run_date = scan.get("run_date_taipei") or trade_date
    di = scan.get("data_integrity") or {}
    macro = scan.get("macro_liquidity") or {}
    regime = scan.get("market_regime") or {}
    taiex = scan.get("taiex_summary") or {}
    core_obs = scan.get("core_observation_top3") or []
    top_fin = scan.get("top_finalists") or []
    core_codes = {x.get("code") for x in core_obs}
    tier3_watch = [x for x in top_fin if int(x.get("tier", 3)) >= 3 or x.get("code") not in core_codes]
    regime_name = regime.get("regime", "UNKNOWN")
    rec_cap = regime.get("recommended_pick_cap", 0)
    is_bear = regime_name == "DEFENSIVE_BEAR" or rec_cap == 0

    macro_tr = []
    for name, val, chg, sig in _build_macro_rows(macro):
        clean = lambda s: html.escape(s.replace("**", "").replace("`", ""))
        macro_tr.append(
            f"<tr><td><strong>{clean(name)}</strong></td><td>{clean(val)}</td><td>{clean(chg)}</td><td>{clean(sig)}</td></tr>"
        )

    core_tr = []
    for idx, item in enumerate(core_obs, 1):
        sc = item.get("scores") or {}
        tier_cls = "tier-1" if item.get("tier") == 1 else ("tier-2" if item.get("tier") == 2 else "tier-3")
        stop_txt = (
            f"失效 {_fmt_num(item.get('invalidation_price'), 2)}<br>"
            f"距現價 <strong>{_fmt_num(item.get('stop_distance_display_pct'), 2, '%', signed=True)}</strong><br>"
            f"合規上限 <strong>{_fmt_num(item.get('compliant_entry_max'), 2)}</strong>"
        )
        core_tr.append(
            f"<tr>"
            f"<td>觀察 {idx}</td>"
            f"<td><span class='tier {tier_cls}'>{html.escape(str(item.get('tier_label', '—')))}</span></td>"
            f"<td><strong>{html.escape(str(item.get('code')))} {html.escape(str(item.get('name')))}</strong><br>"
            f"<small>{html.escape(str(item.get('market')))}／{html.escape(str(item.get('industry')))}</small></td>"
            f"<td>{html.escape(_format_sub_ind_with_corr(item))}</td>"
            f"<td>{_fmt_num(item.get('close'), 2)}<br><small>PE {_fmt_num(item.get('pe'), 2)}×｜PEG {_fmt_num(item.get('peg_eps'), 2)}→<strong>{_fmt_num(item.get('peg_eps_scored'), 2)}</strong></small></td>"
            f"<td><strong>{_fmt_num(sc.get('total_score'), 2)}</strong><br><small>G {_fmt_num(sc.get('growth_30'), 1)}／M {_fmt_num(sc.get('margin_ocf_20'), 1)}／I {_fmt_num(sc.get('inst_20'), 1)}／T {_fmt_num(sc.get('tech_vcp_15'), 1)}／V {_fmt_num(sc.get('val_risk_15'), 1)}</small></td>"
            f"<td>外 {_fmt_num(item.get('foreign_20d_yi'), 2, '億', signed=True)}<br><small>VCP {_fmt_num(item.get('vcp_contraction_ratio'), 3)}</small></td>"
            f"<td>{stop_txt}</td>"
            f"<td>{_format_tags_html(item)}</td>"
            f"</tr>"
        )

    t3_tr = []
    for item in tier3_watch:
        sc = item.get("scores") or {}
        t3_tr.append(
            f"<tr>"
            f"<td><span class='tier tier-3'>{html.escape(str(item.get('tier_label', '—')))}</span></td>"
            f"<td><strong>{html.escape(str(item.get('code')))} {html.escape(str(item.get('name')))}</strong></td>"
            f"<td>{html.escape(str(item.get('industry')))}／{html.escape(str(item.get('sub_industry')))}</td>"
            f"<td><strong>{_fmt_num(sc.get('total_score'), 2)}</strong></td>"
            f"<td>{_fmt_num(item.get('peg_eps'), 2)}→{_fmt_num(item.get('peg_eps_scored'), 2)}</td>"
            f"<td>{_fmt_num(item.get('foreign_20d_yi'), 2, '億', signed=True)}</td>"
            f"<td>{_fmt_num(item.get('stop_distance_display_pct'), 2, '%', signed=True)}／{_fmt_num(item.get('compliant_entry_max'), 2)}</td>"
            f"<td>{_format_tags_html(item)}<br><small>{html.escape(str(item.get('tier_reason', '')))}</small></td>"
            f"</tr>"
        )

    banner_cls = "banner-bear" if is_bear else "banner-ok"
    banner_title = "空頭防禦體制：建議空手觀望（0 檔）" if is_bear else f"體制狀態：{regime_name}（上限 {rec_cap} 檔）"
    l_meta = ledger_meta or {}
    v3_weeks = (track or {}).get("weeks_tracked", l_meta.get("v3_weeks_count", 0))
    archive_count = l_meta.get("legacy_v1_weeks_count", 1)

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(run_date)} 臺股未來成長股週報（v{html.escape(ver)}）</title>
<style>
  body {{ font-family: "Noto Sans TC", "PingFang TC", "Microsoft JhengHei", system-ui, sans-serif; background: #f6f8f7; color: #1f2933; margin: 0; padding: 24px; line-height: 1.55; }}
  .container {{ max-width: 1220px; margin: 0 auto; background: #fff; border-radius: 12px; box-shadow: 0 2px 14px rgba(0,0,0,.06); padding: 28px 34px; }}
  h1 {{ color: #137333; margin: 0 0 6px; font-size: 26px; }}
  h2 {{ color: #137333; border-bottom: 2px solid #e3ebe6; padding-bottom: 6px; margin-top: 28px; font-size: 19px; }}
  h3 {{ color: #065a82; margin-top: 20px; font-size: 15px; }}
  .meta {{ color: #52606d; font-size: 13px; margin-bottom: 18px; }}
  .banner-bear {{ background: #fdf2f2; border-left: 5px solid #c53030; padding: 14px 16px; border-radius: 6px; margin-bottom: 20px; }}
  .banner-ok {{ background: #eef7f1; border-left: 5px solid #137333; padding: 14px 16px; border-radius: 6px; margin-bottom: 20px; }}
  table {{ width: 100%; border-collapse: collapse; margin: 12px 0 20px; font-size: 13px; }}
  th {{ background: #137333; color: #fff; text-align: left; padding: 9px 10px; font-weight: 600; }}
  td {{ border-bottom: 1px solid #e6ece8; padding: 9px 10px; vertical-align: top; }}
  tr:nth-child(even) td {{ background: #fafcfb; }}
  .tier {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; font-weight: 700; }}
  .tier-1 {{ background: #dcfce7; color: #166534; }}
  .tier-2 {{ background: #fef3c7; color: #92400e; }}
  .tier-3 {{ background: #f3f4f6; color: #4b5563; }}
  .badge {{ display: inline-block; padding: 2px 6px; margin: 1px 2px 1px 0; border-radius: 4px; font-size: 11px; font-weight: 600; }}
  .badge-ok {{ background: #dcfce7; color: #166534; }}
  .badge-danger {{ background: #fee2e2; color: #991b1b; }}
  .badge-warn {{ background: #ffedd5; color: #9a3412; }}
  .badge-info {{ background: #dbeafe; color: #1e40af; }}
  .badge-purple {{ background: #f3e8ff; color: #6b21a8; }}
  .badge-neutral {{ background: #e5e7eb; color: #374151; }}
  .footer {{ margin-top: 26px; padding-top: 12px; border-top: 1px solid #e3ebe6; color: #6b7280; font-size: 12px; }}
</style>
</head>
<body>
<div class="container">
  <h1>{html.escape(run_date)} 臺股未來成長股週報（v{html.escape(ver)}）</h1>
  <div class="meta">基準交易日：{html.escape(str(trade_date))} • 引擎版本：v{html.escape(ver)}（M1+M2+M3+G1） • 大盤收盤：{_fmt_num(taiex.get('close'), 2)} 點 • macro_degraded：{html.escape(str(di.get('macro_degraded', False)))}</div>
  <div class="{banner_cls}">
    <strong>{html.escape(banner_title)}</strong><br>
    {html.escape(str(regime.get('guidance', '')))}
  </div>

  <h2>一、宏觀流動性監控表（M3 四項公開指標）</h2>
  <table>
    <thead><tr><th>監控指標</th><th>最新水準與結構</th><th>動能變化</th><th>訊號與影響</th></tr></thead>
    <tbody>{''.join(macro_tr)}</tbody>
  </table>

  <h2>二、核心觀察名單總覽（Tier 層級／細分產業／8% 合規買價上限）</h2>
  <table>
    <thead><tr><th>序位</th><th>Tier</th><th>代號／名稱</th><th>細分產業（corr_60d）</th><th>收盤／PE／PEG</th><th>總分（五構面）</th><th>20日外資／VCP</th><th>距失效價與合規買價上限</th><th>標籤</th></tr></thead>
    <tbody>{''.join(core_tr)}</tbody>
  </table>

  <h3>2.1 次級備選觀察名單（Tier 3）</h3>
  <table>
    <thead><tr><th>Tier</th><th>代號／名稱</th><th>一級／細分產業</th><th>總分</th><th>PEG</th><th>20日外資</th><th>距失效價／合規上限</th><th>標籤與原因</th></tr></thead>
    <tbody>{''.join(t3_tr)}</tbody>
  </table>

  <h2>三、帳本隔離狀態（G1）</h2>
  <ul>
    <li>v3.1 正式帳本 <code>weekly_picks_history.json</code>：寫入 <strong>{v3_weeks}</strong> 筆。</li>
    <li>v1.0 封存帳本 <code>legacy_v1_archive.json</code>：隔離 <strong>{archive_count}</strong> 筆舊版基準紀錄。</li>
    <li>FinMind 覆蓋率：mrev {_fmt_num(di.get('finmind_mrev_coverage_pct'), 1, '%')}／fin {_fmt_num(di.get('finmind_fin_coverage_pct'), 1, '%')}／ocf {_fmt_num(di.get('finmind_ocf_coverage_pct'), 1, '%')}／inst20 {_fmt_num(di.get('finmind_inst20_coverage_pct'), 1, '%')}／margin {_fmt_num(di.get('finmind_margin_coverage_pct'), 1, '%')}（限流 {di.get('finmind_rate_limited_count', 0)} 次）。</li>
  </ul>

  <div class="footer">免責聲明：本週報係彙整公開市場資料（TWSE、TPEx、MOPS、FinMind、Yahoo Finance）進行量化分析，僅供研究參考，不構成投資建議。</div>
</div>
</body>
</html>
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate v3.1 Markdown and HTML weekly growth stock reports")
    parser.add_argument("--scan", required=True, help="Path to scan JSON")
    parser.add_argument("--track", default=None, help="Optional path to track JSON")
    parser.add_argument("--history", default=None, help="Optional path to weekly_picks_history.json")
    parser.add_argument("--archive", default=None, help="Optional path to legacy_v1_archive.json")
    parser.add_argument("--out-md", required=True, help="Output Markdown path")
    parser.add_argument("--out-html", required=True, help="Output HTML path")
    args = parser.parse_args()

    with open(args.scan, "r", encoding="utf-8") as f:
        scan = json.load(f)
    track = None
    if args.track and os.path.exists(args.track):
        with open(args.track, "r", encoding="utf-8") as f:
            track = json.load(f)
    ledger_meta: dict[str, Any] = {}
    if args.history and os.path.exists(args.history):
        with open(args.history, "r", encoding="utf-8") as f:
            ledger_meta["v3_weeks_count"] = len((json.load(f)).get("weeks") or [])
    if args.archive and os.path.exists(args.archive):
        with open(args.archive, "r", encoding="utf-8") as f:
            ledger_meta["legacy_v1_weeks_count"] = len((json.load(f)).get("weeks") or [])

    md_text = render_markdown(scan, track=track, ledger_meta=ledger_meta)
    html_text = render_html(scan, track=track, ledger_meta=ledger_meta)
    with open(args.out_md, "w", encoding="utf-8") as f:
        f.write(md_text)
    with open(args.out_html, "w", encoding="utf-8") as f:
        f.write(html_text)
    print(f"DONE: Generated {args.out_md} ({len(md_text)} chars) and {args.out_html} ({len(html_text)} chars)")


if __name__ == "__main__":
    main()
