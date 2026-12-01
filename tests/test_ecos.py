"""한국은행 ECOS 스냅샷 + 한국 RSS 날짜 파싱 테스트 (네트워크 없음)."""
from __future__ import annotations

import asyncio

from mbrief.sources import ecos, news_collector

SAMPLE_ROWS = [
    {"CLASS_NAME": "통화량", "KEYSTAT_NAME": "M1(협의통화, 평잔)", "DATA_VALUE": "1358413.9", "UNIT_NAME": "십억원", "CYCLE": "202609"},
    {"CLASS_NAME": "환율", "KEYSTAT_NAME": "원/달러 환율(종가)", "DATA_VALUE": "1324.8", "UNIT_NAME": "원", "CYCLE": "20261130"},
    {"CLASS_NAME": "환율", "KEYSTAT_NAME": "원/엔(100엔) 환율(매매기준율)", "DATA_VALUE": "835.39", "UNIT_NAME": "원", "CYCLE": "20261201"},
    {"CLASS_NAME": "금리", "KEYSTAT_NAME": "한국은행 기준금리", "DATA_VALUE": "2.5", "UNIT_NAME": "%", "CYCLE": "20261201"},
]


def test_select_rows_keeps_wanted_order_and_skips_others():
    picked = ecos.select_rows(SAMPLE_ROWS)
    names = [r["KEYSTAT_NAME"] for r in picked]
    assert names == ["한국은행 기준금리", "원/달러 환율(종가)", "원/엔(100엔) 환율(매매기준율)"]


def test_format_for_llm_marks_official_source_and_dates():
    text = ecos.format_for_llm(ecos.select_rows(SAMPLE_ROWS))
    assert "Bank of Korea ECOS" in text
    assert "원/달러 환율(종가): 1,324.8 원 (as of 2026-11-30)" in text
    assert "한국은행 기준금리: 2.5 % (as of 2026-12-01)" in text


def test_format_for_llm_empty_is_empty():
    assert ecos.format_for_llm([]) == ""


def test_invalid_key_falls_back_to_sample(monkeypatch):
    monkeypatch.setattr(ecos.settings, "ecos_api_key", "../../etc")
    assert ecos._api_key() == ecos.SAMPLE_KEY
    monkeypatch.setattr(ecos.settings, "ecos_api_key", "ABC123DEF456")
    assert ecos._api_key() == "ABC123DEF456"


def test_disabled_returns_empty_without_network(monkeypatch):
    monkeypatch.setattr(ecos.settings, "ecos_enabled", False)

    async def boom():
        raise AssertionError("network must not be called when disabled")

    monkeypatch.setattr(ecos, "fetch_rows", boom)
    assert asyncio.run(ecos.korea_macro_text()) == ""


def test_ecos_host_is_allowlisted():
    assert "ecos.bok.or.kr" in ecos.ALLOWED_HOSTS


def test_korean_feed_hosts_are_allowlisted():
    for host in ("www.yna.co.kr", "www.hankyung.com", "www.mk.co.kr"):
        assert host in news_collector.ALLOWED_HOSTS


def test_rss_date_with_colon_offset_keeps_timezone():
    # 매일경제 형식: "+09:00". 시간대를 잃으면 UTC 서버에서 9시간 미래 기사로 오판한다.
    with_colon = news_collector._parse_rss_date("Tue, 01 Dec 2026 13:54:47 +09:00")
    without_colon = news_collector._parse_rss_date("Tue, 01 Dec 2026 13:54:47 +0900")
    assert with_colon == without_colon
    assert with_colon == 1796100887  # 2026-12-01T04:54:47Z


def test_rss_date_gmt_unchanged():
    assert news_collector._parse_rss_date("Mon, 10 Aug 2026 00:25:00 GMT") == 1786321500
