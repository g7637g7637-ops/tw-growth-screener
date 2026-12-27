# tw-growth-screener (v3.1)

臺股未來 6–12 個月成長股量化篩選與追蹤引擎（零相依 Python 3.12 標準函式庫，涵蓋上市 TWSE 與上櫃 TPEx 全市場）。

## 核心升級模組（M1 + M2 + M3 + G1）

- **M1 細分產業上限與 60 日相關性覆核**：二級細分產業上限 1 檔；一級產業上限 2 檔，但第 2 檔須滿足近 60 個交易日還原收盤價日報酬 `corr_60d < 0.65`。
- **M2 低基期縮尾與循環尖峰偵測**：EPS YoY 分母保護 `max(abs(eps_prev), max(0.50, 0.01 × bvps))`；由虧轉盈標記 `TURNAROUND_BASE` 並於橫斷面以第 75 百分位封頂；成長率縮尾 `[-50%, +150%]`；`peg_eps` 鎖定 `[0.30, 3.00]`；循環尖峰掛載 `CYCLICAL_PEAK_WARNING`（扣 2.0 分且禁入 Tier 1）。
- **M3 宏觀流動性與三段式體制狀態機**：監控 USD/TWD（`TWD=X`）、US10Y（`^TNX`）、外資台指期未平倉（TX）與大盤 20 日融資餘額變化；任一端點失敗標記 `macro_degraded = true` 並自動縮減開倉上限 1 檔；體制分級為 `DEFENSIVE_BEAR`（0 檔）、`CAUTIOUS_RECOVERY`（1–2 檔半倉）、`BULL_TREND`（3 檔正常倉位）。
- **G1 治理修補**：`v1.0` 舊紀錄隔離至 `legacy_v1_archive.json`、`record` 函式在 `recommended_pick_cap == 0` 時硬斷言禁寫、確定性 Tier 1/2/3 分層排序、臺股升降單位失效價與 8% 硬停損合規買價上限校準（`WIDE_STOP_WAIT_PULLBACK`）。

## 自動化流程（雙段架構）

1. **GitHub Actions（`.github/workflows/weekly_scan.yml`）**：每週六台灣時間 **08:40**（`00:40 UTC`）執行單元測試與零快取冷啟動全市場掃描，將結果提交至 `outputs/`（`run_meta.json`、`scan_result.json`、`track_result.json`、`weekly_report_v3_1.md`、`weekly_report_v3_1.html`、`scan_exit_code.txt`、`scan_stderr.log`）。
2. **Antigravity 排程**：每週六台灣時間 **09:00** 透過已連線的 GitHub API 讀取 `outputs/`，執行當週總經與基本面質化查證並發布 Google 文件週報（完全無需在背景沙盒直連外部財經 API）。

## 本地執行

```bash
python3 -m unittest discover -s tests -p "test_*.py" -v
python3 growth_screener.py scan --config config/v3_1_rules.json --out outputs/scan_result.json --top-enrich 35
python3 growth_screener.py track --history weekly_picks_history.json --out outputs/track_result.json
python3 report_generator.py --scan outputs/scan_result.json --track outputs/track_result.json \
  --history weekly_picks_history.json --archive legacy_v1_archive.json \
  --out-md outputs/weekly_report_v3_1.md --out-html outputs/weekly_report_v3_1.html
```

可選設定 `FINMIND_TOKEN` GitHub Secret 以提高 FinMind 查詢額度；未設定時預設 `--top-enrich 35`（約 177 次請求／次）亦在免費匿名滑動上限（300 次／小時）內安全運行。
