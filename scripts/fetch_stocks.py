#!/usr/bin/env python3
"""
AI 스톡 인사이트 — 실시간 시장 데이터 수집 스크립트
=====================================================
1) Yahoo Finance 공개 차트 API(v8)에서 주요 한국/미국 종목(18개)의 최근 1년 일봉(OHLCV)과
   현재가·전일 대비·52주 최고/최저를 수집합니다.
2) 거시 지표 3종(^TNX 미국채 10년 금리, KRW=X 원/달러 환율, ^VIX 공포지수)의 최신 수치·전일 대비
   변화·최근 60거래일 추이를 수집해 data/stocks.json 의 `macro` 필드에 저장합니다.
3) 종목별 최신 뉴스 헤드라인 3~5건(Google News RSS → Yahoo Finance RSS 순)을 수집하고
   키워드 기반 뉴스 감성 점수(-100 ~ +100)를 계산해 각 종목의 `news` / `news_sentiment` 에 저장합니다.
   (Google News RSS 가 연속 실패하면 서킷 브레이커로 남은 종목의 호출을 건너뛰고,
    뉴스를 새로 받지 못한 종목은 기존 data/stocks.json 의 뉴스 데이터를 유지)

사용법:
    python3 scripts/fetch_stocks.py              # 전체 갱신
    python3 scripts/fetch_stocks.py --dry-run    # 저장 없이 결과만 확인
    python3 scripts/fetch_stocks.py --skip-news  # 뉴스 수집 생략(빠른 갱신)

출처: Yahoo Finance, Google News RSS
"""
from __future__ import annotations

import argparse
import email.utils
import json
import math
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_PATH = ROOT / "data" / "stocks.json"

KST = timezone(timedelta(hours=9))

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.5 Safari/605.1.15",
]

BASE_HOSTS = ["https://query1.finance.yahoo.com", "https://query2.finance.yahoo.com"]

# 뉴스 RSS 호출 정책
# - Google News RSS 는 장애 시 503 응답을 수십 초씩 돌려주는 일이 있어 재시도 없이 짧은 타임아웃만 둔다.
# - 뉴스 소스가 연속 실패하면(임계치) 이번 실행의 남은 종목은 그 소스 호출을 건너뛴다(서킷 브레이커).
NEWS_BREAKER_THRESHOLD = 3
GOOGLE_NEWS_TRIES = 1
GOOGLE_NEWS_TIMEOUT = 8
YAHOO_RSS_TRIES = 1
YAHOO_RSS_TIMEOUT = 8

# 종목 메타데이터: 한글명 · 영문명 · 티커 · 섹터 · 시장 · 뉴스 검색어
UNIVERSE = [
    {"ticker": "005930.KS", "name_ko": "삼성전자", "name_en": "Samsung Electronics", "sector": "반도체·전자", "market": "KR", "news_query": "삼성전자 주가"},
    {"ticker": "000660.KS", "name_ko": "SK하이닉스", "name_en": "SK hynix", "sector": "반도체", "market": "KR", "news_query": "SK하이닉스 주가"},
    {"ticker": "005380.KS", "name_ko": "현대차", "name_en": "Hyundai Motor", "sector": "자동차", "market": "KR", "news_query": "현대차 주가"},
    {"ticker": "035420.KS", "name_ko": "NAVER", "name_en": "NAVER", "sector": "인터넷·플랫폼", "market": "KR", "news_query": "네이버 NAVER 주가"},
    {"ticker": "035720.KS", "name_ko": "카카오", "name_en": "Kakao", "sector": "인터넷·플랫폼", "market": "KR", "news_query": "카카오 주가"},
    {"ticker": "373220.KS", "name_ko": "LG에너지솔루션", "name_en": "LG Energy Solution", "sector": "2차전지", "market": "KR", "news_query": "LG에너지솔루션 주가"},
    {"ticker": "005490.KS", "name_ko": "POSCO홀딩스", "name_en": "POSCO Holdings", "sector": "철강·소재", "market": "KR", "news_query": "POSCO홀딩스 주가"},
    {"ticker": "068270.KS", "name_ko": "셀트리온", "name_en": "Celltrion", "sector": "바이오·제약", "market": "KR", "news_query": "셀트리온 주가"},
    {"ticker": "AAPL", "name_ko": "애플", "name_en": "Apple", "sector": "빅테크·하드웨어", "market": "US", "news_query": "Apple stock"},
    {"ticker": "NVDA", "name_ko": "엔비디아", "name_en": "NVIDIA", "sector": "반도체·AI", "market": "US", "news_query": "NVIDIA stock"},
    {"ticker": "TSLA", "name_ko": "테슬라", "name_en": "Tesla", "sector": "전기차·모빌리티", "market": "US", "news_query": "Tesla stock"},
    {"ticker": "MSFT", "name_ko": "마이크로소프트", "name_en": "Microsoft", "sector": "소프트웨어·클라우드", "market": "US", "news_query": "Microsoft stock"},
    {"ticker": "AMZN", "name_ko": "아마존", "name_en": "Amazon", "sector": "이커머스·클라우드", "market": "US", "news_query": "Amazon stock"},
    {"ticker": "GOOGL", "name_ko": "구글(알파벳)", "name_en": "Alphabet (Google)", "sector": "인터넷·광고", "market": "US", "news_query": "Alphabet Google stock"},
    {"ticker": "META", "name_ko": "메타", "name_en": "Meta Platforms", "sector": "SNS·광고", "market": "US", "news_query": "Meta Platforms stock"},
    {"ticker": "AMD", "name_ko": "AMD", "name_en": "Advanced Micro Devices", "sector": "반도체·AI", "market": "US", "news_query": "AMD stock"},
    {"ticker": "SPY", "name_ko": "S&P 500 ETF", "name_en": "SPDR S&P 500 ETF Trust", "sector": "미국 지수 ETF", "market": "US", "news_query": "S&P 500 ETF SPY"},
    {"ticker": "QQQ", "name_ko": "나스닥 100 ETF", "name_en": "Invesco QQQ Trust", "sector": "미국 지수 ETF", "market": "US", "news_query": "Nasdaq 100 ETF QQQ"},
    # 한국 ETF
    {"ticker": "069500.KS", "name_ko": "KODEX 200", "name_en": "KODEX 200 ETF", "sector": "한국 지수 ETF", "market": "KR", "news_query": "KODEX 200 ETF"},
    {"ticker": "122630.KS", "name_ko": "KODEX 레버리지", "name_en": "KODEX Leverage ETF", "sector": "한국 레버리지 ETF", "market": "KR", "news_query": "KODEX 레버리지 ETF"},
    {"ticker": "252670.KS", "name_ko": "KODEX 200선물인버스2X", "name_en": "KODEX 200 Futures Inverse 2X", "sector": "한국 인버스 ETF", "market": "KR", "news_query": "KODEX 인버스 2X 곱버스"},
    {"ticker": "360750.KS", "name_ko": "TIGER 미국S&P500", "name_en": "TIGER US S&P 500 ETF", "sector": "한국 상장 미국 ETF", "market": "KR", "news_query": "TIGER 미국S&P500 ETF"},
    {"ticker": "133690.KS", "name_ko": "TIGER 미국나스닥100", "name_en": "TIGER US Nasdaq 100 ETF", "sector": "한국 상장 미국 ETF", "market": "KR", "news_query": "TIGER 미국나스닥100 ETF"},
    {"ticker": "091160.KS", "name_ko": "KODEX 반도체", "name_en": "KODEX Semiconductor ETF", "sector": "한국 테마 ETF", "market": "KR", "news_query": "KODEX 반도체 ETF"},
    # 미국 ETF · ETN
    {"ticker": "TQQQ", "name_ko": "TQQQ (나스닥 3배 ETF)", "name_en": "ProShares UltraPro QQQ", "sector": "미국 레버리지 ETF", "market": "US", "news_query": "TQQQ ETF"},
    {"ticker": "SOXL", "name_ko": "SOXL (반도체 3배 ETF)", "name_en": "Direxion Daily Semiconductor Bull 3X", "sector": "미국 레버리지 ETF", "market": "US", "news_query": "SOXL ETF"},
    {"ticker": "SCHD", "name_ko": "SCHD (미국 배당성장 ETF)", "name_en": "Schwab US Dividend Equity ETF", "sector": "미국 배당 ETF", "market": "US", "news_query": "SCHD ETF"},
    {"ticker": "TLT", "name_ko": "TLT (미국 장기국채 ETF)", "name_en": "iShares 20+ Year Treasury Bond ETF", "sector": "미국 채권 ETF", "market": "US", "news_query": "TLT Treasury ETF"},
    {"ticker": "GLD", "name_ko": "GLD (금 현물 ETF)", "name_en": "SPDR Gold Shares", "sector": "원자재 ETF", "market": "US", "news_query": "GLD gold ETF"},
    {"ticker": "VXX", "name_ko": "VXX (VIX 단기선물 ETN)", "name_en": "iPath Series B S&P 500 VIX ETN", "sector": "변동성 ETN", "market": "US", "news_query": "VXX VIX ETN"},
    {"ticker": "NRGU", "name_ko": "NRGU (미국 빅오일 3배 ETN)", "name_en": "MicroSectors US Big Oil 3X ETN", "sector": "에너지 레버리지 ETN", "market": "US", "news_query": "NRGU oil ETN"},
    # 국내 자산운용사 ETF (ACE · SOL · RISE)
    {"ticker": "360200.KS", "name_ko": "ACE 미국S&P500", "name_en": "ACE US S&P 500 ETF", "sector": "한국 상장 미국 ETF", "market": "KR", "news_query": "ACE 미국S&P500 ETF"},
    {"ticker": "367380.KS", "name_ko": "ACE 미국나스닥100", "name_en": "ACE US Nasdaq 100 ETF", "sector": "한국 상장 미국 ETF", "market": "KR", "news_query": "ACE 미국나스닥100 ETF"},
    {"ticker": "411060.KS", "name_ko": "ACE KRX금현물", "name_en": "ACE KRX Physical Gold ETF", "sector": "한국 원자재 ETF", "market": "KR", "news_query": "ACE KRX금현물 ETF"},
    {"ticker": "446720.KS", "name_ko": "SOL 미국배당다우존스", "name_en": "SOL US Dividend Equity ETF", "sector": "한국 배당 ETF", "market": "KR", "news_query": "SOL 미국배당다우존스 ETF"},
    {"ticker": "466920.KS", "name_ko": "SOL 조선TOP3플러스", "name_en": "SOL Shipbuilding TOP3 Plus ETF", "sector": "한국 테마 ETF", "market": "KR", "news_query": "SOL 조선TOP3플러스 ETF"},
    {"ticker": "379780.KS", "name_ko": "RISE 미국S&P500", "name_en": "RISE US S&P 500 ETF", "sector": "한국 상장 미국 ETF", "market": "KR", "news_query": "RISE 미국S&P500 ETF"},
    # 국내 증권사 ETN (네이버 금융 1년 일봉 수집)
    {"ticker": "530107.KS", "name_ko": "삼성 인버스 2X 코스닥150 선물 ETN", "name_en": "Samsung Inverse 2X KOSDAQ150 ETN", "sector": "국내 증권사 ETN", "market": "KR", "source": "naver", "news_query": "삼성 인버스 2X 코스닥150 ETN"},
    {"ticker": "530134.KS", "name_ko": "삼성 인버스2X WTI원유선물 ETN B", "name_en": "Samsung Inverse 2X WTI Crude ETN B", "sector": "국내 증권사 ETN", "market": "KR", "source": "naver", "news_query": "삼성 인버스2X WTI원유선물 ETN"},
    {"ticker": "530063.KS", "name_ko": "삼성 레버리지 구리 선물 ETN(H)", "name_en": "Samsung Leverage Copper Futures ETN", "sector": "국내 증권사 ETN", "market": "KR", "source": "naver", "news_query": "삼성 레버리지 구리 선물 ETN"},
    {"ticker": "530056.KS", "name_ko": "삼성 인버스 2X 금 선물 ETN(H)", "name_en": "Samsung Inverse 2X Gold Futures ETN", "sector": "국내 증권사 ETN", "market": "KR", "source": "naver", "news_query": "삼성 인버스 2X 금 선물 ETN"},
    {"ticker": "610089.KS", "name_ko": "메리츠 인버스 2X WTI원유 선물 ETN(H)", "name_en": "Meritz Inverse 2X WTI Crude ETN", "sector": "국내 증권사 ETN", "market": "KR", "source": "naver", "news_query": "메리츠 인버스 2X WTI원유 ETN"},
    {"ticker": "570117.KS", "name_ko": "한투 인버스2X WTI원유선물 ETN B", "name_en": "Korea Inv Inverse 2X WTI Crude ETN", "sector": "국내 증권사 ETN", "market": "KR", "source": "naver", "news_query": "한투 인버스2X WTI원유선물 ETN"},
]

# 거시 지표 3종
MACRO_UNIVERSE = [
    {"symbol": "^TNX", "name_ko": "미국채 10년 금리", "name_en": "US 10Y Treasury Yield", "unit": "%", "decimals": 3},
    {"symbol": "KRW=X", "name_ko": "원/달러 환율", "name_en": "USD/KRW", "unit": "원", "decimals": 2},
    {"symbol": "^VIX", "name_ko": "VIX 공포지수", "name_en": "CBOE Volatility Index", "unit": "pt", "decimals": 2},
]

# 뉴스 감성 키워드 (키워드 기반 단순 휴리스틱 · 투자 판단 근거 아님)
POS_EN = {
    "beat", "beats", "surge", "surges", "surged", "jump", "jumps", "jumped", "rally", "rallies", "rallied",
    "gain", "gains", "gained", "rise", "rises", "rising", "rose", "record", "high", "highs", "growth", "grow",
    "strong", "stronger", "bullish", "upgrade", "upgrades", "upgraded", "outperform", "profit", "profits",
    "boost", "boosts", "optimistic", "recovery", "rebound", "soar", "soars", "breakout", "win", "wins",
    "dividend", "expansion", "robust", "accelerates", "approve", "approved", "partnership", "boom",
    "catalyst", "catalysts", "undervalued", "upside", "buyback", "raises", "raised",
}
NEG_EN = {
    "miss", "misses", "missed", "fall", "falls", "falling", "fell", "drop", "drops", "dropped", "plunge",
    "plunges", "plunged", "slump", "slumps", "weak", "weakness", "bearish", "downgrade", "downgrades",
    "downgraded", "sell", "selloff", "loss", "losses", "cut", "cuts", "cutting", "concern", "concerns",
    "fear", "fears", "risk", "risks", "warning", "warn", "warns", "lawsuit", "probe", "investigation",
    "recall", "layoff", "layoffs", "bankruptcy", "crash", "tumble", "tumbles", "slide", "slides",
    "pressure", "headwind", "headwinds", "delay", "delays", "halt", "halts", "fine", "penalty", "ban",
    "bans", "sanction", "sanctions", "slashes", "slowdown", "shrinks", "drops", "underperform", "overvalued",
}
POS_KO = [
    "급등", "상승", "호조", "최고", "돌파", "강세", "매수", "상향", "흑자", "개선", "회복", "반등", "확대",
    "성장", "수혜", "유리", "긍정", "추월", "승인", "수주", "호재", "신고가", "사상 최대", "기대감", "훈풍",
    "상승세", "웃돌", "초과 달성", "분할 매수", "목표가 상향", "최대 실적",
]
NEG_KO = [
    "급락", "하락", "부진", "약세", "매도", "하향", "적자", "악화", "우려", "위험", "경고", "조사", "소송",
    "과징금", "제재", "규제", "감소", "축소", "지연", "차질", "손실", "불확실", "충격", "폭락", "논란",
    "리콜", "파업", "횡령", "먹튀", "하락세", "약세장", "목표가 하향", "실망", "쇼크",
]


def _request_bytes(url: str, tries: int = 3, timeout: int = 20) -> bytes:
    last_err: Exception | None = None
    for attempt in range(tries):
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENTS[attempt % len(USER_AGENTS)],
                "Accept": "application/json,text/plain,application/xml,text/xml,*/*",
                "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
                "Referer": "https://finance.yahoo.com/",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:  # 401/429 등은 다른 호스트로 재시도
            last_err = e
            if e.code in (401, 403, 429, 500, 502, 503):
                time.sleep(0.8 * (attempt + 1))
                continue
            break
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"요청 실패: {url} ({last_err})")


def _request_json(url: str, tries: int = 3) -> dict:
    return json.loads(_request_bytes(url, tries=tries).decode("utf-8", errors="replace"))


def fetch_chart(ticker: str, range_: str = "1y", interval: str = "1d") -> dict:
    qs = urllib.parse.urlencode({"range": range_, "interval": interval, "includePrePost": "false"})
    path = f"/v8/finance/chart/{urllib.parse.quote(ticker)}?{qs}"
    error: Exception | None = None
    for host in BASE_HOSTS:
        try:
            data = _request_json(host + path)
            res = data.get("chart", {}).get("result")
            if res:
                return res[0]
            error = RuntimeError(f"빈 응답: {data.get('chart', {}).get('error')}")
        except Exception as e:  # noqa: BLE001
            error = e
            time.sleep(0.4)
    raise RuntimeError(f"{ticker} 차트 조회 실패: {error}")


def _round(v, digits=4):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, digits)


def parse_stock(meta_row: dict, chart: dict) -> dict:
    meta = chart.get("meta", {})
    ts = chart.get("timestamp") or []
    quote = (chart.get("indicators", {}).get("quote") or [{}])[0]
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    volumes = quote.get("volume") or []

    reg_time = meta.get("regularMarketTime")
    gmtoff = int(meta.get("gmtoffset") or 0)  # 거래소 현지 시간대 오프셋(초)

    def ex_date(t: int) -> str:
        """거래소 현지 날짜(YYYY-MM-DD). 한국/미국 장의 날짜 경계를 거래소 기준으로 맞춘다."""
        return datetime.fromtimestamp(int(t) + gmtoff, tz=timezone.utc).strftime("%Y-%m-%d")

    reg_dt = datetime.fromtimestamp(int(reg_time), tz=timezone.utc).astimezone(KST) if reg_time else None
    as_of_date = ex_date(reg_time) if reg_time else None
    as_of = reg_dt.isoformat(timespec="seconds") if reg_dt else None
    mkt_price = _round(meta.get("regularMarketPrice"), 2)

    dates, o_arr, h_arr, l_arr, c_arr, v_arr = [], [], [], [], [], []
    pending = None  # 종가가 아직 비어 있는 마지막(당일) 행
    for i, t in enumerate(ts):
        c = closes[i] if i < len(closes) else None
        d = ex_date(t)
        o = opens[i] if i < len(opens) else None
        h = highs[i] if i < len(highs) else None
        l = lows[i] if i < len(lows) else None
        v = volumes[i] if i < len(volumes) else None
        if c is None:
            # 종가가 비어 있으면 당일 진행 중 행으로 보관 (아래에서 meta 시세로 보완)
            if o is not None or h is not None or l is not None:
                pending = {"date": d, "open": o, "high": h, "low": l, "volume": v}
            continue  # 휴장일/결측 행 제거
        dates.append(d)
        o_arr.append(_round(o if o is not None else c, 2))
        h_arr.append(_round(h if h is not None else c, 2))
        l_arr.append(_round(l if l is not None else c, 2))
        c_arr.append(_round(c, 2))
        v_arr.append(int(v or 0))

    # 거래소 시세(regularMarketPrice)가 일봉 마지막 종가보다 최신이면 그 날의 봉을 완성해 준다.
    # (장 마감 직후/자정 전후로 마지막 일봉의 close 가 null 로 내려오는 경우 보정)
    if mkt_price is not None and dates and (not dates[-1] == as_of_date or abs(c_arr[-1] - mkt_price) > 1e-6):
        src = pending if (pending and pending["date"] == as_of_date) else {}
        if dates[-1] == as_of_date:
            # 같은 날짜의 미완성 봉이 이미 있으면 그 OHLCV 를 보존한 채 종가만 최신 시세로 교체
            src = {"open": o_arr[-1], "high": h_arr[-1], "low": l_arr[-1], "volume": v_arr[-1]}
            dates.pop(); o_arr.pop(); h_arr.pop(); l_arr.pop(); c_arr.pop(); v_arr.pop()
        o_v = src.get("open") if src.get("open") is not None else mkt_price
        h_v = src.get("high") if src.get("high") is not None else meta.get("regularMarketDayHigh") or max(o_v, mkt_price)
        l_v = src.get("low") if src.get("low") is not None else meta.get("regularMarketDayLow") or min(o_v, mkt_price)
        v_v = src.get("volume") if src.get("volume") is not None else meta.get("regularMarketVolume")
        dates.append(as_of_date)
        o_arr.append(_round(o_v, 2))
        h_arr.append(_round(max(h_v, mkt_price), 2))
        l_arr.append(_round(min(l_v, mkt_price), 2))
        c_arr.append(mkt_price)
        v_arr.append(int(v_v or (v_arr[-1] if v_arr else 0)))

    if len(c_arr) < 30:
        raise RuntimeError(f"{meta_row['ticker']}: 수집된 일봉이 부족합니다 ({len(c_arr)}일)")

    last_close = c_arr[-1]
    prev_close = c_arr[-2] if len(c_arr) >= 2 else last_close

    price = mkt_price if mkt_price is not None else last_close
    price = _round(price, 2)

    change = _round(price - prev_close, 2)
    change_pct = _round((price / prev_close - 1.0) * 100.0, 2) if prev_close else 0.0

    high_52 = meta.get("fiftyTwoWeekHigh") or max(h_arr[-252:] or h_arr)
    low_52 = meta.get("fiftyTwoWeekLow") or min(l_arr[-252:] or l_arr)

    return {
        "ticker": meta_row["ticker"],
        "name_ko": meta_row["name_ko"],
        "name_en": meta_row["name_en"],
        "sector": meta_row["sector"],
        "market": meta_row["market"],
        "currency": meta.get("currency") or ("KRW" if meta_row["market"] == "KR" else "USD"),
        "exchange": meta.get("fullExchangeName") or meta.get("exchangeName"),
        "price": price,
        "prev_close": prev_close,
        "change": change,
        "change_pct": change_pct,
        "high_52w": _round(high_52, 2),
        "low_52w": _round(low_52, 2),
        "day_high": _round(meta.get("regularMarketDayHigh"), 2),
        "day_low": _round(meta.get("regularMarketDayLow"), 2),
        "volume": int(meta.get("regularMarketVolume") or v_arr[-1] or 0),
        "as_of": as_of,
        "dates": dates,
        "open": o_arr,
        "high": h_arr,
        "low": l_arr,
        "close": c_arr,
        "volumes": v_arr,
        "news": [],
        "news_sentiment": 0,
        "news_pos_hits": 0,
        "news_neg_hits": 0,
        "news_source": None,
    }


# ====================== 거시 지표 ======================
def fetch_naver_stock(meta_row: dict) -> dict:
    code = meta_row["ticker"].split(".")[0]
    url = f"https://fchart.stock.naver.com/sise.nhn?symbol={code}&timeframe=day&count=260&requestType=0"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENTS[0]})
    with urllib.request.urlopen(req, timeout=10) as resp:
        xml_text = resp.read().decode("euc-kr", errors="replace")
    root = ET.fromstring(xml_text)
    dates, o_arr, h_arr, l_arr, c_arr, v_arr = [], [], [], [], [], []
    for item in root.findall(".//item"):
        parts = (item.attrib.get("data") or "").split("|")
        if len(parts) < 6:
            continue
        raw_d, o_s, h_s, l_s, c_s, v_s = parts[:6]
        if len(raw_d) != 8:
            continue
        d = f"{raw_d[:4]}-{raw_d[4:6]}-{raw_d[6:8]}"
        c = _round(c_s, 2)
        if c is None or c <= 0:
            continue
        o = _round(o_s, 2) or c
        h = _round(h_s, 2) or c
        l = _round(l_s, 2) or c
        v = int(float(v_s or 0))
        dates.append(d)
        o_arr.append(o)
        h_arr.append(h)
        l_arr.append(l)
        c_arr.append(c)
        v_arr.append(v)

    if len(c_arr) < 30:
        raise RuntimeError(f"{meta_row['ticker']}: 네이버 금융 일봉 부족 ({len(c_arr)}일)")

    price = c_arr[-1]
    prev_close = c_arr[-2] if len(c_arr) >= 2 else price
    change = _round(price - prev_close, 2)
    change_pct = _round((price / prev_close - 1.0) * 100.0, 2) if prev_close else 0.0
    return {
        "ticker": meta_row["ticker"],
        "name_ko": meta_row["name_ko"],
        "name_en": meta_row["name_en"],
        "sector": meta_row["sector"],
        "market": meta_row["market"],
        "currency": "KRW",
        "exchange": "KRX",
        "price": price,
        "prev_close": prev_close,
        "change": change,
        "change_pct": change_pct,
        "high_52w": _round(max(h_arr[-252:] or h_arr), 2),
        "low_52w": _round(min(l_arr[-252:] or l_arr), 2),
        "day_high": h_arr[-1],
        "day_low": l_arr[-1],
        "volume": v_arr[-1],
        "as_of": f"{dates[-1]}T15:30:00+09:00",
        "dates": dates,
        "open": o_arr,
        "high": h_arr,
        "low": l_arr,
        "close": c_arr,
        "volumes": v_arr,
        "news": [],
        "news_sentiment": 0,
        "news_pos_hits": 0,
        "news_neg_hits": 0,
        "news_source": None,
    }


def fetch_macro(row: dict) -> dict:
    chart = fetch_chart(row["symbol"], range_="3mo", interval="1d")
    meta = chart.get("meta", {})
    ts = chart.get("timestamp") or []
    quote = (chart.get("indicators", {}).get("quote") or [{}])[0]
    closes = quote.get("close") or []
    reg_time = meta.get("regularMarketTime")
    gmtoff = int(meta.get("gmtoffset") or 0)

    def ex_date(t: int) -> str:
        return datetime.fromtimestamp(int(t) + gmtoff, tz=timezone.utc).strftime("%Y-%m-%d")

    as_of_date = ex_date(reg_time) if reg_time else None
    mkt_price = _round(meta.get("regularMarketPrice"), 4)

    dates, c_arr = [], []
    for i, t in enumerate(ts):
        c = closes[i] if i < len(closes) else None
        if c is None:
            continue
        dates.append(ex_date(t))
        c_arr.append(_round(c, 4))

    if mkt_price is not None and dates and (dates[-1] != as_of_date or abs(c_arr[-1] - mkt_price) > 1e-9):
        if dates[-1] == as_of_date:
            dates.pop(); c_arr.pop()
        dates.append(as_of_date)
        c_arr.append(mkt_price)

    if not c_arr:
        raise RuntimeError(f"{row['symbol']}: 거시 지표 값이 비어 있습니다")
    value = mkt_price if mkt_price is not None else c_arr[-1]
    prev_close = c_arr[-2] if len(c_arr) >= 2 else c_arr[-1]
    change = _round(value - prev_close, row["decimals"] if row["symbol"] != "^TNX" else 4)
    change_pct = _round((value / prev_close - 1.0) * 100.0, 2) if prev_close else 0.0
    as_of = datetime.fromtimestamp(int(reg_time), tz=timezone.utc).astimezone(KST).isoformat(timespec="seconds") if reg_time else None

    # 최근 60개 포인트만 보관 (스파크라인용)
    return {
        "symbol": row["symbol"],
        "name_ko": row["name_ko"],
        "name_en": row["name_en"],
        "unit": row["unit"],
        "decimals": row["decimals"],
        "value": _round(value, row["decimals"]),
        "prev_close": _round(prev_close, row["decimals"]),
        "change": change,
        "change_pct": change_pct,
        "as_of": as_of,
        "dates": dates[-60:],
        "close": c_arr[-60:],
    }


# ====================== 뉴스 & 감성 ======================
def _parse_pubdate(s: str | None) -> str | None:
    if not s:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
    except Exception:  # noqa: BLE001
        return None


def _parse_rss(xml_bytes: bytes, source: str, default_publisher: str | None = None) -> list[dict]:
    items = []
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return items
    for it in root.findall(".//item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        if not title or not link:
            continue
        publisher = (it.findtext("source") or "").strip() or default_publisher or ""
        # Google News 제목 끝의 " - 언론사" 접미사 제거
        if publisher and title.endswith(" - " + publisher):
            title = title[: -len(" - " + publisher)].strip()
        elif " - " in title and source == "google_news":
            head, tail = title.rsplit(" - ", 1)
            if 0 < len(tail) <= 24:
                title, publisher = head.strip(), (publisher or tail.strip())
        if not publisher:
            m = re.match(r"https?://([^/]+)", link)
            publisher = m.group(1).replace("www.", "") if m else ""
        published_at = _parse_pubdate(it.findtext("pubDate"))
        items.append({
            "title": title,
            "publisher": publisher,
            "link": link,
            "published_at": published_at,
            "source": source,
        })
    return items


def _google_news_url(query: str, market: str) -> str:
    if market == "KR":
        qs = urllib.parse.urlencode({"q": query, "hl": "ko", "gl": "KR", "ceid": "KR:ko"})
    else:
        qs = urllib.parse.urlencode({"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"})
    return "https://news.google.com/rss/search?" + qs


def _yahoo_rss_url(ticker: str) -> str:
    qs = urllib.parse.urlencode({"s": ticker, "region": "US", "lang": "en-US"})
    return "https://feeds.finance.yahoo.com/rss/2.0/headline?" + qs


def score_sentiment(titles: list[str]) -> tuple[int, int, int]:
    """키워드 기반 뉴스 감성 점수(-100~+100). 반환: (score, pos_hits, neg_hits)"""
    pos = neg = 0
    for title in titles:
        low = title.lower()
        words = set(re.findall(r"[a-z][a-z'\-]+", low))
        pos += len(words & POS_EN)
        neg += len(words & NEG_EN)
        for kw in POS_KO:
            if kw in title:
                pos += 1
        for kw in NEG_KO:
            if kw in title:
                neg += 1
    total = pos + neg
    if total == 0:
        return 0, 0, 0
    # 표본이 적을수록 0에 가깝게 완화(Bayesian damping): 100*(pos-neg)/(pos+neg+2)
    score = int(round(100.0 * (pos - neg) / (pos + neg + 2)))
    return max(-100, min(100, score)), pos, neg


class NewsCircuitBreaker:
    """뉴스 RSS 소스가 연속 실패하면 이번 실행의 남은 종목은 그 소스 호출을 건너뛴다."""

    def __init__(self, label: str, name: str, threshold: int = NEWS_BREAKER_THRESHOLD):
        self.label = label  # 로그 태그: news(google) / news(yahoo)
        self.name = name  # 사람이 읽는 소스 이름
        self.threshold = threshold
        self.consecutive_failures = 0
        self.tripped = False
        self.skipped = 0

    def allow(self) -> bool:
        if self.tripped:
            self.skipped += 1
            return False
        return True

    def record_success(self) -> None:
        self.consecutive_failures = 0

    def record_failure(self, ticker: str, err: Exception) -> None:
        self.consecutive_failures += 1
        print(f"[WARN] news({self.label}) {ticker}: {err}", file=sys.stderr)
        if not self.tripped and self.consecutive_failures >= self.threshold:
            self.tripped = True
            print(
                f"[WARN] {self.name} 연속 {self.consecutive_failures}회 실패 — 서킷 브레이커 발동. "
                f"이번 실행에서는 남은 종목의 {self.name} 호출을 건너뜁니다.",
                file=sys.stderr,
            )


def fetch_news(
    row: dict,
    limit: int = 5,
    breakers: tuple[NewsCircuitBreaker, NewsCircuitBreaker] | None = None,
) -> tuple[list[dict], str | None]:
    """Google News RSS 우선 → 실패/부족 시 Yahoo Finance RSS 보완. 실패 시 ([], None).

    breakers=(google, yahoo) 를 넘기면 연속 실패 시 서킷 브레이커가 열려 남은 종목의 호출을 건너뛴다.
    """
    items: list[dict] = []
    used_source: str | None = None
    google_breaker, yahoo_breaker = breakers if breakers else (None, None)
    query = row.get("news_query") or row["name_ko"]
    if google_breaker is None or google_breaker.allow():
        try:
            raw = _request_bytes(
                _google_news_url(query, row.get("market", "US")),
                tries=GOOGLE_NEWS_TRIES,
                timeout=GOOGLE_NEWS_TIMEOUT,
            )
            got = _parse_rss(raw, "google_news")
            if got:
                items.extend(got)
                used_source = "Google News RSS"
            if google_breaker is not None:
                google_breaker.record_success()
        except Exception as e:  # noqa: BLE001
            if google_breaker is not None:
                google_breaker.record_failure(row["ticker"], e)
            else:
                print(f"[WARN] news(google) {row['ticker']}: {e}", file=sys.stderr)
    if len(items) < 3 and (yahoo_breaker is None or yahoo_breaker.allow()):
        try:
            raw = _request_bytes(
                _yahoo_rss_url(row["ticker"]),
                tries=YAHOO_RSS_TRIES,
                timeout=YAHOO_RSS_TIMEOUT,
            )
            got = _parse_rss(raw, "yahoo_finance", default_publisher="Yahoo Finance")
            if got:
                items.extend(got)
                used_source = (used_source + " + Yahoo Finance RSS") if used_source else "Yahoo Finance RSS"
            if yahoo_breaker is not None:
                yahoo_breaker.record_success()
        except Exception as e:  # noqa: BLE001
            if yahoo_breaker is not None:
                yahoo_breaker.record_failure(row["ticker"], e)
            else:
                print(f"[WARN] news(yahoo) {row['ticker']}: {e}", file=sys.stderr)

    # 중복 제거(제목 기준) 후 최신순 정렬
    seen, dedup = set(), []
    for it in items:
        key = re.sub(r"\W+", "", it["title"].lower())[:80]
        if key in seen:
            continue
        seen.add(key)
        dedup.append(it)
    dedup.sort(key=lambda x: x.get("published_at") or "", reverse=True)
    return dedup[:limit], used_source


def _keep_previous_news(stock: dict, prev: dict | None) -> int:
    """새 뉴스를 받지 못했을 때 기존 data/stocks.json 의 뉴스 필드를 그대로 유지한다. 유지한 건수 반환."""
    if not prev:
        return 0
    stock["news"] = prev["news"]
    stock["news_sentiment"] = prev["news_sentiment"]
    stock["news_pos_hits"] = prev["news_pos_hits"]
    stock["news_neg_hits"] = prev["news_neg_hits"]
    stock["news_source"] = prev["news_source"]
    return len(stock["news"])


def _load_previous_news(out: Path) -> dict[str, dict]:
    """기존 data/stocks.json 에서 종목별 뉴스 필드만 읽어 둔다(뉴스 수집을 건너뛸 때 보존용)."""
    prev: dict[str, dict] = {}
    try:
        if not out.exists():
            return prev
        data = json.loads(out.read_text(encoding="utf-8"))
        for s in data.get("stocks", []):
            ticker = s.get("ticker")
            if not ticker or not s.get("news"):
                continue
            prev[ticker] = {
                "news": s["news"],
                "news_sentiment": s.get("news_sentiment") or 0,
                "news_pos_hits": s.get("news_pos_hits") or 0,
                "news_neg_hits": s.get("news_neg_hits") or 0,
                "news_source": s.get("news_source"),
            }
    except Exception as e:  # noqa: BLE001
        print(f"[WARN] 기존 뉴스 데이터를 읽지 못했습니다({out}): {e}", file=sys.stderr)
        return {}
    return prev


# ====================== main ======================
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Yahoo Finance 종목·거시 데이터 + 뉴스 감성 수집")
    ap.add_argument("--dry-run", action="store_true", help="파일을 저장하지 않고 결과만 출력")
    ap.add_argument("--skip-news", action="store_true", help="뉴스 수집을 건너뜀")
    ap.add_argument("--out", default=str(OUT_PATH), help="출력 JSON 경로")
    args = ap.parse_args(argv)

    stocks: list[dict] = []
    pairs: list[tuple[dict, dict]] = []
    failed: list[str] = []

    for row in UNIVERSE:
        ticker = row["ticker"]
        try:
            if row.get("source") == "naver":
                stock = fetch_naver_stock(row)
            else:
                chart = fetch_chart(ticker, range_="1y", interval="1d")
                stock = parse_stock(row, chart)
            stocks.append(stock)
            pairs.append((row, stock))
            print(
                f"[OK] {ticker:10s} {row['name_ko']:12s} "
                f"price={stock['price']:>12,.2f} {stock['currency']} "
                f"({stock['change_pct']:+.2f}%) bars={len(stock['close'])} "
                f"[{stock['dates'][0]} ~ {stock['dates'][-1]}]"
            )
        except Exception as e:  # noqa: BLE001
            failed.append(ticker)
            print(f"[FAIL] {ticker}: {e}", file=sys.stderr)
        time.sleep(0.25)

    if len(stocks) < 16:
        print(f"수집 성공 종목이 {len(stocks)}개뿐입니다. 최소 16개가 필요합니다.", file=sys.stderr)
        return 1

    # ---- 거시 지표 3종 ----
    macro: list[dict] = []
    for row in MACRO_UNIVERSE:
        try:
            m = fetch_macro(row)
            macro.append(m)
            print(f"[MACRO] {m['symbol']:6s} {m['name_ko']}: {m['value']} {m['unit']} ({m['change_pct']:+.2f}%)")
        except Exception as e:  # noqa: BLE001
            print(f"[FAIL] macro {row['symbol']}: {e}", file=sys.stderr)
        time.sleep(0.3)

    # ---- 종목별 뉴스 & 감성 ----
    out = Path(args.out)
    prev_news = _load_previous_news(out)
    kept = 0  # 새 뉴스를 못 받아 기존 뉴스를 유지한 종목 수
    if args.skip_news:
        # 뉴스 수집을 생략해도 기존 뉴스 데이터는 지우지 않는다.
        for row, stock in pairs:
            if _keep_previous_news(stock, prev_news.get(row["ticker"])):
                kept += 1
    else:
        breakers = (
            NewsCircuitBreaker("google", "Google News RSS"),
            NewsCircuitBreaker("yahoo", "Yahoo Finance RSS"),
        )
        for row, stock in pairs:
            try:
                news, news_source = fetch_news(row, limit=5, breakers=breakers)
            except Exception as e:  # noqa: BLE001
                news, news_source = [], None
                print(f"[WARN] news {row['ticker']}: {e}", file=sys.stderr)
            if news:
                score, pos_hits, neg_hits = score_sentiment([n["title"] for n in news])
                stock["news"] = news
                stock["news_sentiment"] = score
                stock["news_pos_hits"] = pos_hits
                stock["news_neg_hits"] = neg_hits
                stock["news_source"] = news_source
                top = news[0]["title"][:60]
                print(f"[NEWS] {row['ticker']:10s} {len(news)}건 · 감성 {score:+d} (긍 {pos_hits}/부 {neg_hits}) · {top}")
            else:
                n_prev = _keep_previous_news(stock, prev_news.get(row["ticker"]))
                if n_prev:
                    kept += 1
                    print(
                        f"[NEWS] {row['ticker']:10s} 0건 · 기존 뉴스 {n_prev}건 유지 "
                        f"(감성 {stock['news_sentiment']:+d}) · {stock['news'][0]['title'][:60]}"
                    )
                else:
                    print(f"[NEWS] {row['ticker']:10s} 0건 · 감성 +0 (긍 0/부 0) · (없음)")
            time.sleep(0.3)

    now = datetime.now(KST)
    payload = {
        "site": "AI 스톡 인사이트 (AI Stock Insight)",
        "updated_at": now.isoformat(timespec="seconds"),
        "updated_at_display": now.strftime("%Y-%m-%d %H:%M KST"),
        "source": "Yahoo Finance",
        "source_url": "https://finance.yahoo.com",
        "news_source": "Google News RSS / Yahoo Finance RSS",
        "range": "1y",
        "interval": "1d",
        "disclaimer": "과거 주가 데이터를 기반으로 한 통계적 시뮬레이션이며, 투자 권유나 수익 보장이 아닙니다.",
        "count": len(stocks),
        "macro": macro,
        "macro_updated_at": now.isoformat(timespec="seconds"),
        "stocks": stocks,
    }

    if args.dry_run:
        print(json.dumps({k: v for k, v in payload.items() if k not in ("stocks", "macro")}, ensure_ascii=False, indent=2))
        print(f"stocks: {len(stocks)}개, macro: {len(macro)}개, 뉴스: {sum(1 for s in stocks if s['news'])}개 종목, 실패: {failed or '없음'}")
        return 0

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    size_kb = out.stat().st_size / 1024
    print(f"\n저장 완료: {out} ({size_kb:.1f} KB) · 종목 {len(stocks)}개 · 거시 {len(macro)}개 · 뉴스 유지 {kept}개 · 갱신 {payload['updated_at_display']}")
    if failed:
        print(f"실패한 티커: {', '.join(failed)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
