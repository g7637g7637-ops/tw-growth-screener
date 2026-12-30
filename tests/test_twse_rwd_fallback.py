"""Unit tests for TWSE RWD MI_INDEX and BWIBBU_d fallbacks in growth_screener.py."""

from __future__ import annotations

import datetime as dt
import os
import sys
from typing import Any
from unittest import mock

import pytest

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

import growth_screener as gs


def _make_mi_index_payload(date_ymd: str = "20261230", *, missing_value_col: bool = False) -> dict[str, Any]:
    fields = [
        "證券代號",
        "證券名稱",
        "成交股數",
        "成交筆數",
        "成交金額",
        "開盤價",
        "最高價",
        "最低價",
        "收盤價",
        "漲跌(+/-)",
        "漲跌價差",
        "最後揭示買價",
        "最後揭示買量",
        "最後揭示賣價",
        "最後揭示賣量",
        "本益比",
    ]
    rows: list[list[Any]] = [
        [
            "2330",
            "台積電",
            "30,000,000",
            "25,000",
            "32,400,000,000",
            "1,075.00",
            "1,085.00",
            "1,070.00",
            "1,080.00",
            "<p style= color:green>-</p>",
            "5.00",
            "1,080.00",
            "100",
            "1,085.00",
            "200",
            "22.50",
        ]
    ]
    # Pad to >100 rows so the MI_INDEX table passes the sanity threshold.
    for i in range(105):
        code = f"{3000 + i}"
        rows.append([
            code,
            f"測試{i}",
            "1,000,000",
            "500",
            "100,000,000",
            "100.00",
            "101.00",
            "99.00",
            "100.50",
            "<p style= color:red>+</p>",
            "1.50",
            "100.00",
            "10",
            "100.50",
            "10",
            "15.00",
        ])

    if missing_value_col:
        idx = fields.index("成交金額")
        fields.pop(idx)
        rows = [r[:idx] + r[idx + 1 :] for r in rows]

    return {
        "stat": "OK",
        "date": date_ymd,
        "tables": [
            {"fields": ["指數", "收盤指數"], "data": [["加權指數", "23,000"]]},
            {"fields": fields, "data": rows},
        ],
    }


def _make_bwibbu_payload(date_ymd: str = "20261230", *, missing_pb_col: bool = False) -> dict[str, Any]:
    fields = ["證券代號", "證券名稱", "收盤價", "殖利率(%)", "股利年度", "本益比", "股價淨值比", "財報年/季"]
    rows: list[list[Any]] = [["2330", "台積電", "1,080.00", "1.52", 114, "22.50", "6.80", "115/3"]]
    for i in range(105):
        rows.append([f"{3000 + i}", f"測試{i}", "100.50", "3.10", 114, "15.00", "1.80", "115/3"])

    if missing_pb_col:
        idx = fields.index("股價淨值比")
        fields.pop(idx)
        rows = [r[:idx] + r[idx + 1 :] for r in rows]

    return {"stat": "OK", "date": date_ymd, "fields": fields, "data": rows}


def _make_openapi_day_rows(roc_date: str = "1151229", close: str = "1070.0") -> list[dict[str, Any]]:
    return [
        {
            "Date": roc_date,
            "Code": "2330",
            "Name": "台積電",
            "TradeVolume": "20000000",
            "TradeValue": "21400000000",
            "ClosingPrice": close,
            "Change": "2.00",
        }
    ]


def _make_openapi_pe_rows(roc_date: str = "1151229", pe: str = "21.0") -> list[dict[str, Any]]:
    return [
        {
            "Date": roc_date,
            "Code": "2330",
            "Name": "台積電",
            "PEratio": pe,
            "PBratio": "6.50",
            "DividendYield": "1.60",
        }
    ]


@pytest.mark.parametrize(
    ("sign_raw", "diff_raw", "expected"),
    [
        ("<p style= color:red>+</p>", "2.50", 2.5),
        ("<p style= color:green>-</p>", "5.00", -5.0),
        ("+", "1,234.5", 1234.5),
        ("-", "0.25", -0.25),
        (" ", "0.00", 0.0),
        ("<p>X</p>", "0.00", None),
        ("除息", "1.00", None),
        ("+", "--", None),
    ],
)
def test_parse_twse_rwd_change(sign_raw: Any, diff_raw: Any, expected: float | None) -> None:
    assert gs._parse_twse_rwd_change(sign_raw, diff_raw) == expected


def test_fetch_twse_rwd_daily_quotes_skips_weekend_and_holiday() -> None:
    called_urls: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> Any:
        called_urls.append(url)
        if "date=20261231" in url:
            return {"stat": "很抱歉，沒有符合條件的資料!"}
        if "date=20261230" in url:
            return _make_mi_index_payload("20261230")
        raise AssertionError(f"Unexpected URL: {url}")

    # 2027-01-02 is Saturday, 2027-01-01 is Friday (mocked? No, let's pass Thursday 2026-12-31).
    with (
        mock.patch.object(gs, "http_get_json", side_effect=fake_get),
        mock.patch.object(gs.time, "sleep"),
    ):
        rows, iso_date = gs.fetch_twse_rwd_daily_quotes(today_taipei=dt.date(2026, 12, 31))

    assert iso_date == "2026-12-30"
    assert len(rows) == 106
    r2330 = next(r for r in rows if r["Code"] == "2330")
    assert r2330["Date"] == "2026-12-30"
    assert r2330["ClosingPrice"] == "1,080.00"
    assert r2330["Change"] == -5.0
    assert any("date=20261231" in u for u in called_urls)
    assert any("date=20261230" in u for u in called_urls)


def test_fetch_twse_rwd_daily_quotes_short_circuits_when_up_to_date() -> None:
    with mock.patch.object(gs, "http_get_json") as mock_get:
        rows, iso_date = gs.fetch_twse_rwd_daily_quotes(
            today_taipei=dt.date(2026, 12, 30),
            min_date_iso="2026-12-30",
        )
    assert rows == []
    assert iso_date == ""
    mock_get.assert_not_called()


def test_fetch_twse_rwd_daily_quotes_skips_weekend_before_querying() -> None:
    called_urls: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> Any:
        called_urls.append(url)
        return _make_mi_index_payload("20261224")

    # 2026-12-27 is Sunday, 2026-12-26 is Saturday -> first HTTP call must be Friday 2026-12-25.
    with (
        mock.patch.object(gs, "http_get_json", side_effect=fake_get),
        mock.patch.object(gs.time, "sleep"),
    ):
        rows, iso_date = gs.fetch_twse_rwd_daily_quotes(today_taipei=dt.date(2026, 12, 27))

    assert iso_date == "2026-12-24"
    assert len(rows) == 106
    assert "date=20261225" in called_urls[0]
    assert not any("date=20261227" in u or "date=20261226" in u for u in called_urls)


def test_fetch_twse_rwd_daily_quotes_raises_on_schema_drift() -> None:
    with mock.patch.object(gs, "http_get_json", return_value=_make_mi_index_payload(missing_value_col=True)):
        with pytest.raises(ValueError, match="Schema drift detected"):
            gs.fetch_twse_rwd_daily_quotes(today_taipei=dt.date(2026, 12, 30))


def test_fetch_twse_rwd_bwibbu_cases() -> None:
    with mock.patch.object(gs, "http_get_json", return_value=_make_bwibbu_payload("20261230")):
        rows, iso_date = gs.fetch_twse_rwd_bwibbu("2026-12-30")
    assert iso_date == "2026-12-30"
    assert len(rows) == 106
    r2330 = next(r for r in rows if r["Code"] == "2330")
    assert r2330["PEratio"] == "22.50"
    assert r2330["PBratio"] == "6.80"
    assert r2330["DividendYield"] == "1.52"

    with mock.patch.object(gs, "http_get_json", return_value={"stat": "No data"}):
        assert gs.fetch_twse_rwd_bwibbu("2026-12-30") == ([], "")

    with mock.patch.object(gs, "http_get_json", return_value=_make_bwibbu_payload(missing_pb_col=True)):
        with pytest.raises(ValueError, match="Schema drift detected"):
            gs.fetch_twse_rwd_bwibbu("2026-12-30")


def test_parse_twse_universe_upgrades_lagged_openapi_and_anchors_t86() -> None:
    t86_dates_called: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> Any:
        if url == gs.TWSE_DAY_URL:
            return _make_openapi_day_rows("1151229", close="1070.0")
        if url == gs.TWSE_PE_URL:
            return _make_openapi_pe_rows("1151229", pe="21.0")
        if "afterTrading/MI_INDEX" in url and "date=20261230" in url:
            return _make_mi_index_payload("20261230")
        if "afterTrading/BWIBBU_d" in url and "date=20261230" in url:
            return _make_bwibbu_payload("20261230")
        if url in (gs.TWSE_MREV_URL, gs.TWSE_EPS_URL, gs.TWSE_INC_URL, gs.TWSE_CO_URL):
            return []
        if "fund/T86" in url:
            t86_dates_called.append(url)
            return {"stat": "No data"}
        raise AssertionError(f"Unexpected URL: {url}")

    with (
        mock.patch.object(gs, "http_get_json", side_effect=fake_get),
        mock.patch.object(gs.time, "sleep"),
    ):
        stocks, latest_date = gs.parse_twse_universe(today_taipei=dt.date(2026, 12, 30))

    assert latest_date == "2026-12-30"
    assert stocks["2330"]["trade_date"] == "2026-12-30"
    assert stocks["2330"]["close"] == pytest.approx(1080.0)
    assert stocks["2330"]["change"] == pytest.approx(-5.0)
    assert stocks["2330"]["pe"] == pytest.approx(22.5)
    assert stocks["2330"]["pb"] == pytest.approx(6.8)
    assert stocks["2330"]["div_yield"] == pytest.approx(1.52)
    assert "date=20261230" in t86_dates_called[0]


def test_parse_twse_universe_recovers_when_openapi_down() -> None:
    def fake_get(url: str, **kwargs: Any) -> Any:
        if url in (gs.TWSE_DAY_URL, gs.TWSE_PE_URL):
            raise RuntimeError("OpenAPI 503 outage")
        if "afterTrading/MI_INDEX" in url and "date=20261230" in url:
            return _make_mi_index_payload("20261230")
        if "afterTrading/BWIBBU_d" in url and "date=20261230" in url:
            return _make_bwibbu_payload("20261230")
        if url in (gs.TWSE_MREV_URL, gs.TWSE_EPS_URL, gs.TWSE_INC_URL, gs.TWSE_CO_URL):
            return []
        if "fund/T86" in url:
            return {"stat": "No data"}
        raise AssertionError(f"Unexpected URL: {url}")

    with (
        mock.patch.object(gs, "http_get_json", side_effect=fake_get),
        mock.patch.object(gs.time, "sleep"),
    ):
        stocks, latest_date = gs.parse_twse_universe(today_taipei=dt.date(2026, 12, 30))

    assert latest_date == "2026-12-30"
    assert stocks["2330"]["close"] == pytest.approx(1080.0)
    assert stocks["2330"]["pe"] == pytest.approx(22.5)


def test_parse_twse_universe_skips_rwd_when_openapi_current() -> None:
    called_urls: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> Any:
        called_urls.append(url)
        if url == gs.TWSE_DAY_URL:
            return _make_openapi_day_rows("1151230", close="1080.0")
        if url == gs.TWSE_PE_URL:
            return _make_openapi_pe_rows("1151230", pe="22.5")
        if url in (gs.TWSE_MREV_URL, gs.TWSE_EPS_URL, gs.TWSE_INC_URL, gs.TWSE_CO_URL):
            return []
        if "fund/T86" in url:
            return {"stat": "No data"}
        raise AssertionError(f"Unexpected URL: {url}")

    with (
        mock.patch.object(gs, "http_get_json", side_effect=fake_get),
        mock.patch.object(gs.time, "sleep"),
    ):
        stocks, latest_date = gs.parse_twse_universe(today_taipei=dt.date(2026, 12, 30))

    assert latest_date == "2026-12-30"
    assert stocks["2330"]["close"] == pytest.approx(1080.0)
    assert not any("MI_INDEX" in u or "BWIBBU_d" in u for u in called_urls)


def test_parse_twse_universe_keeps_openapi_pe_if_rwd_bwibbu_fails() -> None:
    def fake_get(url: str, **kwargs: Any) -> Any:
        if url == gs.TWSE_DAY_URL:
            return _make_openapi_day_rows("1151229", close="1070.0")
        if url == gs.TWSE_PE_URL:
            return _make_openapi_pe_rows("1151229", pe="21.0")
        if "afterTrading/MI_INDEX" in url and "date=20261230" in url:
            return _make_mi_index_payload("20261230")
        if "afterTrading/BWIBBU_d" in url:
            raise RuntimeError("BWIBBU_d timeout")
        if url in (gs.TWSE_MREV_URL, gs.TWSE_EPS_URL, gs.TWSE_INC_URL, gs.TWSE_CO_URL):
            return []
        if "fund/T86" in url:
            return {"stat": "No data"}
        raise AssertionError(f"Unexpected URL: {url}")

    with (
        mock.patch.object(gs, "http_get_json", side_effect=fake_get),
        mock.patch.object(gs.time, "sleep"),
    ):
        stocks, latest_date = gs.parse_twse_universe(today_taipei=dt.date(2026, 12, 30))

    assert latest_date == "2026-12-30"
    assert stocks["2330"]["close"] == pytest.approx(1080.0)
    assert stocks["2330"]["pe"] == pytest.approx(21.0)


def test_parse_twse_universe_fail_closed_when_both_day_sources_fail() -> None:
    def fake_get(url: str, **kwargs: Any) -> Any:
        raise RuntimeError("total TWSE outage")

    with (
        mock.patch.object(gs, "http_get_json", side_effect=fake_get),
        mock.patch.object(gs.time, "sleep"),
    ):
        with pytest.raises(RuntimeError, match="STOCK_DAY_ALL and RWD MI_INDEX"):
            gs.parse_twse_universe(today_taipei=dt.date(2026, 12, 30))
