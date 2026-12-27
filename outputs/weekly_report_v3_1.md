# 2026-12-27 臺股未來成長股週報（v3.1 防禦觀望）

基準交易日：2026-12-24 • 引擎版本：v3.1（M1+M2+M3+G1 升級版） • 週期：未來 6–12 個月 • 掃描範圍：上市 1,084 檔 ＋ 上櫃 871 檔（共 1,955 檔普通股）

---

**空頭防禦體制決策摘要（建議空手觀望 0 檔）**：大盤收盤 **38,040.02 點**，低於季線（42,644.99 點）與半年線（43,983.49 點），季線 20 日斜率 -5.76%。系統判定 `market_regime = DEFENSIVE_BEAR`（`recommended_pick_cap = 0`，部位建議：`CASH_0PCT`）。**本週明確建議空手觀望（新開倉 0 檔）**；以下核心觀察名單（**6446 藥華藥**、**6782 視陽**、**6770 力積電**）僅供後續追蹤，**禁止寫入 `weekly_picks_history.json` 實盤帳本**。

## 一、本週總經、宏觀流動性監控表、大盤體制與資料完整性

### 1.1 宏觀流動性監控表（M3 四項公開指標）

| 監控指標 | 最新水準與均線／多空結構 | 動能變化 | 訊號與體制影響 |
| --- | --- | --- | --- |
| USD/TWD 匯率動能（`TWD=X`） | 收盤 32.983｜20MA 33.012（乖離 -0.09%） | 近 20 日貶幅 +0.20% | 跌破 20MA（壓力緩解） |
| 美債 10 年期殖利率（`^TNX`） | 水位 5.028% | 近 20 日變動 +18.0 bps | `RATE_HEADWIND_ACTIVE`（PE>50且PB>10扣1.5分） |
| 外資台指期未平倉淨口數（TX） | 多單 6,071 口／空單 105,555 口｜淨口數 **-99,484** 口 | 近 5 日空單縮減 +2,451 口 | `FOREIGN_HEDGE_EXTREME` |
| 大盤 20 日融資餘額變化 | 餘額 4,203.9 億元（基準日 2026-11-26：4,344.8 億元） | 近 20 日變化 **-3.24%** | 中性（未達 5% 清洗門檻） |

### 1.2 三段式大盤體制與系統資料完整性檢核

| 檢核項目 | 狀態／數值 | 說明 |
| --- | --- | --- |
| 資料完整性（`data_integrity.status`） | **OK**（橫斷面排名：`True`） | 最低覆蓋門檻 80%；限流 `0` 次、錯誤股數 `1` 檔 |
| FinMind 五項覆蓋率 | `mrev` 100.0%／`fin` 100.0%／`ocf` 100.0%／`inst20` 97.1%／`margin` 97.1% | 第二階段合格池 `stage2_qualified = 35` 檔 |
| 宏觀端點健康度（`macro_degraded`） | **`False`** | 觸發旗標：`RATE_HEADWIND_ACTIVE`、`FOREIGN_HEDGE_EXTREME` |
| 三段式體制（`market_regime`） | **`DEFENSIVE_BEAR`**（上限 **0** 檔／`CASH_0PCT`） | 大盤跌破半年線且季線斜率下彎，處於空頭防禦體制；建議空手觀望（0 檔），僅留作觀察名單。 |
| 風險濾網端點（`risk_filter_status`） | **4 / 4 正常** | 排除處置股 **10** 檔、全額交割 **0** 檔、標記注意股 **16** 檔 |
| 產業分散與相關性規則（M1） | 細分產業上限 **1**／一級產業上限 **2** | 同一級產業第 2 檔須滿足 `corr_60d < 0.65` |

## 二、本週建議配置與核心觀察名單總覽

**本週建議新開倉檔數：0 檔（空手觀望）**，`recommended_picks = []`。以下列出符合 Deterministic Tiering（僅限 Tier 1／Tier 2）及 M1 雙層配額之 **核心觀察名單**；Tier 3 標的僅列次級備選。

| 序位 | Tier 層級 | 代號／名稱（市場／一級產業） | 細分產業（含同產業 `corr_60d`） | 收盤價（PE／PEG原始→計分） | 總分（G／M+OCF／I／T+VCP／V+R／扣分） | 20 日外資／VCP | 距失效價幅度與 8% 合規買價上限 | 警示與覆核標籤 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 觀察 1 | **Tier 1** | 6446 藥華藥（TWSE／生技醫療業） | BIOTECH_NEW_DRUG（新藥研發） | 1,440.00（65.72×／0.93→**0.93**） | **65.58** （16.8／14.4／17.8／11.0／5.6／0.0） | 外 +49.86億／VCP 1.179 | 失效 1,220.00／距現價 -15.28%／8%合規買價上限 **1,326.09**（`WIDE_STOP_WAIT_PULLBACK`） | `RATE_SENSITIVE`、`WIDE_STOP_WAIT_PULLBACK` |
| 觀察 2 | **Tier 1** | 6782 視陽（TWSE／生技醫療業） | MEDTECH_CONSUMABLE（醫療耗材／隱形眼鏡）／vs 6446 corr60=0.126 | 361.00（19.25×／0.35→**0.35**） | **64.05** （10.6／10.4／19.6／12.4／11.0／0.0） | 外 +2.87億／VCP 1.024 | 失效 284.00／距現價 -21.33%／8%合規買價上限 **308.70**（`WIDE_STOP_WAIT_PULLBACK`） | `WIDE_STOP_WAIT_PULLBACK` |
| 觀察 3 | **Tier 2** | 6770 力積電（TWSE／半導體業） | SEMI_FOUNDRY_OSAT（晶圓代工／封測） | 46.65（9.42×／0.09→**0.30**） | **58.99** （23.2／17.2／6.8／2.6／9.2／0.0） | 外 +5.46億／VCP 0.811 | 失效 40.55／距現價 -13.08%／8%合規買價上限 **44.08**（`WIDE_STOP_WAIT_PULLBACK`） | `DEEP_PULLBACK_FROM_52W_HIGH`、`TURNAROUND_BASE`、`WIDE_STOP_WAIT_PULLBACK` |

### 2.1 次級備選觀察名單（Tier 3 與配額／警示排除對照）

| Tier 層級 | 代號／名稱 | 一級／細分產業 | 總分 | PEG（原始→計分） | 20 日外資 | 距失效價幅度／8%合規買價上限 | 標籤與降級原因 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Tier 3 | 2451 創見 | 半導體業／SEMI_MEMORY_IC | **70.55** | 0.04→0.30 | -28.21億 | -14.79%／275.54 | `WIDE_STOP_WAIT_PULLBACK`（20日外資賣超） |
| Tier 3 | 3006 晶豪科 | 半導體業／SEMI_MEMORY_IC | **63.21** | 0.03→0.30 | +17.60億 | -15.05%／171.74 | `DEEP_PULLBACK_FROM_52W_HIGH`、`CYCLICAL_PEAK_WARNING`、`TURNAROUND_BASE`、`WIDE_STOP_WAIT_PULLBACK`（多項核心警示(2)／CYCLICAL_PEAK_WARNING） |
| Tier 3 | 3260 威剛 | 半導體業／SEMI_MEMORY_IC | **62.67** | 0.03→0.30 | -30.96億 | -8.58%／335.87 | `DEEP_PULLBACK_FROM_52W_HIGH`、`NEGATIVE_OCF`（多項核心警示(2)／NEGATIVE_OCF／20日外資賣超） |
| Tier 3 | 8299 群聯 | 半導體業／SEMI_MEMORY_IC | **61.25** | 0.05→0.30 | — | -19.25%／1,413.04 | `DEEP_PULLBACK_FROM_52W_HIGH`、`NEGATIVE_OCF`、`CYCLICAL_PEAK_WARNING`、`WIDE_STOP_WAIT_PULLBACK`（多項核心警示(3)／NEGATIVE_OCF／CYCLICAL_PEAK_WARNING） |
| Tier 3 | 2344 華邦電 | 半導體業／SEMI_MEMORY_IC | **61.17** | 0.06→0.30 | -28.51億 | -11.31%／94.57 | `DEEP_PULLBACK_FROM_52W_HIGH`、`TURNAROUND_BASE`、`WIDE_STOP_WAIT_PULLBACK`（20日外資賣超） |
| Tier 3 | 2408 南亞科 | 半導體業／SEMI_MEMORY_IC | **59.05** | 0.05→0.30 | -91.85億 | -5.56%／277.17 | `DEEP_PULLBACK_FROM_52W_HIGH`、`CYCLICAL_PEAK_WARNING`、`TURNAROUND_BASE`（多項核心警示(2)／CYCLICAL_PEAK_WARNING／20日外資賣超） |
| Tier 3 | 2337 旺宏 | 半導體業／SEMI_MEMORY_IC | **58.03** | 0.06→0.30 | -4.62億 | -12.46%／56.52 | `DEEP_PULLBACK_FROM_52W_HIGH`、`CYCLICAL_PEAK_WARNING`、`TURNAROUND_BASE`、`WIDE_STOP_WAIT_PULLBACK`（多項核心警示(2)／CYCLICAL_PEAK_WARNING／20日外資賣超） |
| Tier 3 | 6672 騰輝電子-KY | 電子零組件業／ELEC_CCL_PCB | **57.84** | 0.27→0.30 | -13.83億 | -10.40%／304.35 | `DEEP_PULLBACK_FROM_52W_HIGH`、`WEAK_OCF_QUALITY`、`WIDE_STOP_WAIT_PULLBACK`（多項核心警示(2)／20日外資賣超） |
| Tier 3 | 5289 宜鼎 | 電腦及週邊設備業／電腦及週邊設備業 | **56.90** | 0.03→0.30 | -9.77億 | -20.79%／700.00 | `DEEP_PULLBACK_FROM_52W_HIGH`、`WEAK_OCF_QUALITY`、`CYCLICAL_PEAK_WARNING`、`WIDE_STOP_WAIT_PULLBACK`（多項核心警示(3)／CYCLICAL_PEAK_WARNING／20日外資賣超） |
| Tier 3 | 5351 鈺創 | 半導體業／SEMI_MEMORY_IC | **55.53** | 0.06→0.30 | +1.49億 | -12.15%／79.35 | `DEEP_PULLBACK_FROM_52W_HIGH`、`CYCLICAL_PEAK_WARNING`、`TURNAROUND_BASE`、`WIDE_STOP_WAIT_PULLBACK`（多項核心警示(2)／CYCLICAL_PEAK_WARNING） |
| Tier 3 | 2383 台光電 | 電子零組件業／ELEC_CCL_PCB | **55.36** | 0.35→0.35 | -168.49億 | -6.92%／3,288.04 | `DEEP_PULLBACK_FROM_52W_HIGH`、`WEAK_OCF_QUALITY`（多項核心警示(2)／20日外資賣超） |
| Tier 3 | 3167 大量 | 電機機械／電機機械 | **55.18** | 0.22→0.30 | +16.58億 | -8.80%／478.80 | `DEEP_PULLBACK_FROM_52W_HIGH`、`WEAK_OCF_QUALITY`（多項核心警示(2)） |

## 三、核心觀察標的重點量化摘要

### 1. 6446 藥華藥（Tier 1｜BIOTECH_NEW_DRUG）

- **量化總分**：**65.58**（成長 16.80、獲利與現金流 14.44、20 日法人 17.76、趨勢與 VCP/VPA 10.97、估值與風控 5.61，含 `RATE_SENSITIVE` 扣 1.5 分）。
- **EPS 與估值保護（M2）**：最新單季 EPS 7.08 元（去年同期 3.99 元），核心 EPS 成長率 +70.68%，純 EPS `peg_eps` 原始 0.93 → 計分 **0.93**，毛利率 96.84%（近 8 季中位數 88.87%）。
- **籌碼與現金流**：前三季 OCF +84.03 億（`ocf_to_ni = 1.11`）；20 日外資 +49.86 億、投信 +35.10 億、融資 +4.70%。
- **停損紀律校準（G1）**：收盤 1,440.00 元，失效價 **1,220.00** 元（`MA60_SUPPORT_99PCT`），距失效價 **-15.28%**，符合 8% 硬停損之最高合規買價上限為 **1,326.09** 元。
- **標籤狀態**：`RATE_SENSITIVE`、`WIDE_STOP_WAIT_PULLBACK`。

### 2. 6782 視陽（Tier 1｜MEDTECH_CONSUMABLE）

- **量化總分**：**64.05**（成長 10.59、獲利與現金流 10.40、20 日法人 19.59、趨勢與 VCP/VPA 12.44、估值與風控 11.04）。
- **EPS 與估值保護（M2）**：最新單季 EPS 6.32 元（去年同期 4.06 元），核心 EPS 成長率 +55.57%，純 EPS `peg_eps` 原始 0.35 → 計分 **0.35**，毛利率 46.67%（近 8 季中位數 46.39%）。
- **籌碼與現金流**：前三季 OCF +10.56 億（`ocf_to_ni = 1.13`）；20 日外資 +2.87 億、投信 +3.14 億、融資 -6.10%。
- **停損紀律校準（G1）**：收盤 361.00 元，失效價 **284.00** 元（`MA60_SUPPORT_99PCT`），距失效價 **-21.33%**，符合 8% 硬停損之最高合規買價上限為 **308.70** 元。
- **細分產業與相關性覆核（M1）**：與同產業之 6446 藥華藥 近 60 日還原報酬相關係數 `corr_60d = 0.1258`（門檻 < 0.65，**通過**）。
- **標籤狀態**：`WIDE_STOP_WAIT_PULLBACK`。

### 3. 6770 力積電（Tier 2｜SEMI_FOUNDRY_OSAT）

- **量化總分**：**58.99**（成長 23.21、獲利與現金流 17.18、20 日法人 6.80、趨勢與 VCP/VPA 2.61、估值與風控 9.20）。
- **EPS 與估值保護（M2）**：最新單季 EPS 1.38 元（去年同期 -0.65 元），核心 EPS 成長率 +150.00%，純 EPS `peg_eps` 原始 0.09 → 計分 **0.30**，毛利率 47.55%（近 8 季中位數 0.77%）。
- **籌碼與現金流**：前三季 OCF +248.20 億（`ocf_to_ni = 1.03`）；20 日外資 +5.46 億、投信 -2.15 億、融資 -0.03%。
- **停損紀律校準（G1）**：收盤 46.65 元，失效價 **40.55** 元（`SWING_LOW_20D_98PCT`），距失效價 **-13.08%**，符合 8% 硬停損之最高合規買價上限為 **44.08** 元。
- **標籤狀態**：`DEEP_PULLBACK_FROM_52W_HIGH`、`TURNAROUND_BASE`、`WIDE_STOP_WAIT_PULLBACK`。

## 四、追蹤帳本隔離與實盤紀錄狀態（G1）

- **v3.1 正式帳本 `weekly_picks_history.json`**：已寫入週次 **0** 筆（本週 `DEFENSIVE_BEAR` / `recommended_pick_cap = 0`，硬斷言禁止寫入）。
- **v1.0 歷史封存 `legacy_v1_archive.json`**：已完整遷移隔離 **1** 筆 `v1.0` 基準紀錄，避免污染 v3.x 量化回測。
- **已追蹤績效（`TOTAL_RETURN_ADJ`）**：尚無 v3.1 實盤進場紀錄（0 筆）。

## 五、v3.1 方法論與免責聲明

- **M1（細分產業與相關性覆核）**：二級細分產業上限 1 檔；一級產業上限放寬至 2 檔，但須滿足近 60 日還原收盤價日報酬 `corr_60d < 0.65`。
- **M2（低基期縮尾與循環尖峰）**：EPS YoY 分母保護 `max(abs(eps_prev), max(0.50, 0.01 × bvps))`；轉盈股標記 `TURNAROUND_BASE` 並以第 75 百分位封頂；成長率縮尾 `[-50%, +150%]`；`peg_eps` 有效計分區間鎖定 `[0.30, 3.00]`；滿足 `PE < 6.0`、單季毛利率高於 8 季中位數 15 pp 以上且現價低於 52 週高點 0.70 倍時掛載 `CYCLICAL_PEAK_WARNING`（扣 2.0 分且禁入 Tier 1）。
- **M3（宏觀流動性與三段式體制）**：監控 USD/TWD、US10Y、外資台指期未平倉淨口數與大盤 20 日融資餘額變化；任一端點異常標記 `macro_degraded = true` 並減倉 1 檔；體制分級為 `DEFENSIVE_BEAR`（0 檔）、`CAUTIOUS_RECOVERY`（1–2 檔半倉）、`BULL_TREND`（3 檔正常倉位）。
- **G1（治理修補）**：帳本隔離與硬斷言、確定性 Tier 1/2/3 分層排序、失效價與 8% 合規買價上限校準（距失效價 > 10% 標記 `WIDE_STOP_WAIT_PULLBACK`）。

---

免責聲明：本週報係彙整公開市場資料（TWSE、TPEx、MOPS、FinMind、Yahoo Finance）進行量化分析，僅供研究參考，不構成任何投資建議或買賣要約。

*資料基準：2026-12-24 臺股收盤｜引擎：v3.1（M1+M2+M3+G1）｜排程：每週六台灣時間 09:00*
