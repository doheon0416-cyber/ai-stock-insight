#!/usr/bin/env python3
"""
AI 스톡 인사이트 — 수학/지표 교차 검증 스크립트
================================================================
프론트엔드가 실제로 쓰는 JS 모듈(assets/math.js)을 Node.js 로 실행한 결과와,
이 스크립트 안에 독립적으로 구현한 Python 계산을 필드 단위로 대조합니다.

검증 항목 (전 종목 · 2가지 가중치 세트)
  - 20일/60일 이동평균(MA20/MA60) 시계열 전체
  - RSI(14) · MACD(12,26,9) 라인/시그널/히스토그램 시계열 전체
  - 연환산 변동성(60일) · 52주 가격 위치 시계열 전체
  - 거시 여건 점수(금리·VIX·환율) · 뉴스 감성 → 0~100 점수
  - AI 4요소 점수(추세·모멘텀·변동성·가격위치) + 거시·뉴스 = 종합 점수(0~100) · 의견 · 시장 국면
  - 백테스트: 누적 수익률 · 단순 보유 수익률 · 최대 낙폭(MDD) · 매매 승률 ·
              방향 적중률 · 거래 횟수 · 신호 횟수 · 시장 노출 · 자산곡선 전체

사용법:
    python3 scripts/verify_math.py                  # 검증 실행 (허용 오차 1e-9)
    python3 scripts/verify_math.py --node /path/to/node
    python3 scripts/verify_math.py --tol 1e-9 --report scripts/verify_math_report.json

종료 코드: 0 = 모든 값이 허용 오차 내 일치, 1 = 불일치 또는 실행 오류
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA = ROOT / "data" / "stocks.json"
DEFAULT_MATH = ROOT / "assets" / "math.js"
RUNNER = Path(__file__).resolve().parent / "verify_math_runner.js"
DEFAULT_REPORT = Path(__file__).resolve().parent / "verify_math_report.json"

TRADING_DAYS = 252.0
ENTRY_SCORE, EXIT_SCORE, ENTRY_RSI_MAX, EXIT_RSI_MIN = 60.0, 45.0, 70.0, 75.0
WEIGHT_SETS = {
    "balanced": {"trend": 30, "mom": 20, "vol": 15, "pos": 15, "macro": 10, "news": 10},
    "momentum": {"trend": 25, "mom": 40, "vol": 5, "pos": 15, "macro": 5, "news": 10},
    "stable": {"trend": 15, "mom": 10, "vol": 35, "pos": 20, "macro": 15, "news": 5},
}


# ====================== 독립 구현 (Python) ======================
def isnum(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and not math.isnan(v) and not math.isinf(v)


def clamp(v, a, b):
    return max(a, min(b, v))


def js_round(x: float) -> float:
    """JavaScript Math.round 와 동일: .5 는 +∞ 방향으로 올림."""
    return math.floor(x + 0.5)


def sma_series(arr, period):
    n = len(arr)
    out = [None] * n
    s = 0.0
    for i in range(n):
        s += arr[i]
        if i >= period:
            s -= arr[i - period]
        if i >= period - 1:
            out[i] = s / period
    return out


def ema_series(arr, period):
    n = len(arr)
    out = [None] * n
    first = -1
    for i in range(n):
        if isnum(arr[i]):
            first = i
            break
    if first < 0:
        return out
    k = 2.0 / (period + 1)
    prev = arr[first]
    out[first] = prev
    for i in range(first + 1, n):
        v = arr[i] if isnum(arr[i]) else prev
        prev = v * k + prev * (1 - k)
        out[i] = prev
    return out


def rsi_series(closes, period=14):
    n = len(closes)
    out = [None] * n
    if n <= period:
        return out
    gain = 0.0
    loss = 0.0
    for i in range(1, period + 1):
        d = closes[i] - closes[i - 1]
        if d > 0:
            gain += d
        else:
            loss -= d
    avg_g = gain / period
    avg_l = loss / period
    out[period] = 100.0 if avg_l == 0 else 100 - 100 / (1 + avg_g / avg_l)
    for i in range(period + 1, n):
        d = closes[i] - closes[i - 1]
        g = d if d > 0 else 0.0
        l = -d if d < 0 else 0.0
        avg_g = (avg_g * (period - 1) + g) / period
        avg_l = (avg_l * (period - 1) + l) / period
        out[i] = 100.0 if avg_l == 0 else 100 - 100 / (1 + avg_g / avg_l)
    return out


def compute_series(stock):
    c = stock["close"]
    n = len(c)
    ma20 = sma_series(c, 20)
    ma60 = sma_series(c, 60)
    rsi = rsi_series(c, 14)
    e12 = ema_series(c, 12)
    e26 = ema_series(c, 26)
    macd = [e12[i] - e26[i] for i in range(n)]
    signal = ema_series(macd, 9)
    hist = [macd[i] - signal[i] for i in range(n)]

    logret = [None] * n
    for i in range(1, n):
        if c[i] > 0 and c[i - 1] > 0:
            logret[i] = math.log(c[i] / c[i - 1])
    vol = [None] * n
    for i in range(61, n):
        s = 0.0
        s2 = 0.0
        cnt = 0
        for j in range(i - 59, i + 1):
            r = logret[j]
            if isnum(r):
                s += r
                s2 += r * r
                cnt += 1
        if cnt > 2:
            m = s / cnt
            varr = (s2 - cnt * m * m) / (cnt - 1)
            vol[i] = math.sqrt(max(varr, 0.0)) * math.sqrt(TRADING_DAYS)
    highs = stock.get("high") or c
    lows = stock.get("low") or c
    pos = [None] * n
    for i in range(n):
        start = max(0, i - 251)
        hi, lo = -math.inf, math.inf
        for j in range(start, i + 1):
            if highs[j] > hi:
                hi = highs[j]
            if lows[j] < lo:
                lo = lows[j]
        pos[i] = ((c[i] - lo) / (hi - lo) * 100.0) if hi > lo else 50.0
    return {"ma20": ma20, "ma60": ma60, "rsi": rsi, "macd": macd, "signal": signal, "hist": hist, "vol": vol, "pos": pos}


def factor_values_at(stock, series, i):
    c = stock["close"]
    p = c[i]
    ma20, ma60, rsi = series["ma20"][i], series["ma60"][i], series["rsi"][i]
    vol, pos, macd, sig = series["vol"][i], series["pos"][i], series["macd"][i], series["signal"][i]
    if not all(isnum(v) for v in (p, ma20, ma60, rsi, vol, pos, macd, sig)):
        return None
    d20 = (p / ma20 - 1) * 100
    d60 = (p / ma60 - 1) * 100
    prev_ma = series["ma20"][i - 10] if i >= 10 else None
    if not isnum(prev_ma):
        prev_ma = ma20
    slope = (ma20 / prev_ma - 1) * 100
    f_trend = clamp(50 + d20 * 5 + d60 * 3 + slope * 8, 0, 100)
    rsi_comp = clamp((rsi - 30) / 40 * 100, 0, 100)
    if rsi > 75:
        rsi_comp = clamp(rsi_comp - (rsi - 75) * 2.5, 0, 100)
    if rsi < 30:
        rsi_comp = clamp(rsi_comp - (30 - rsi) * 1.0, 0, 100)
    macd_pct = (macd - sig) / p * 100
    macd_comp = clamp(50 + macd_pct * 120, 0, 100)
    f_mom = 0.6 * rsi_comp + 0.4 * macd_comp
    f_vol = clamp(100 - (vol * 100 - 15) * 1.8, 0, 100)
    f_pos = clamp(100 - pos * 0.8, 10, 100)
    return {
        "fTrend": f_trend, "fMom": f_mom, "fVol": f_vol, "fPos": f_pos,
        "d20": d20, "d60": d60, "slope": slope, "rsiComp": rsi_comp,
        "macdComp": macd_comp, "macdPct": macd_pct, "pos": pos,
    }


def find_macro(macro, symbol):
    for m in macro or []:
        if m.get("symbol") == symbol:
            return m
    return None


def macro_factors(stock, macro):
    tnx = find_macro(macro, "^TNX")
    krw = find_macro(macro, "KRW=X")
    vix = find_macro(macro, "^VIX")
    rate = vix_s = fx = 50.0
    if tnx and isnum(tnx.get("value")):
        rate = clamp(55 - (tnx["value"] - 4.0) * 20 - (tnx.get("change_pct") or 0) * 8, 0, 100)
    if vix and isnum(vix.get("value")):
        vix_s = clamp(100 - (vix["value"] - 12) * 3.0 - (vix.get("change_pct") or 0) * 0.8, 0, 100)
    if krw and isnum(krw.get("value")):
        fx = clamp(60 - abs(krw.get("change_pct") or 0) * 10 - max(0, krw["value"] - 1400) * 0.05, 0, 100)
    f_macro = clamp(js_round(rate * 0.4 + vix_s * 0.4 + fx * 0.2), 0, 100)
    sent = stock.get("news_sentiment") if isnum(stock.get("news_sentiment")) else 0
    f_news = clamp(50 + sent / 2, 0, 100)
    return {
        "fMacro": f_macro, "fNews": f_news,
        "rateScore": rate, "vixScore": vix_s, "fxScore": fx, "sentiment": sent,
    }


def score_from_factors(f, w):
    w_t = w.get("trend", 0) or 0
    w_m = w.get("mom", 0) or 0
    w_v = w.get("vol", 0) or 0
    w_p = w.get("pos", 0) or 0
    w_mac = w.get("macro", 0) or 0
    w_n = w.get("news", 0) or 0
    wsum = max(1, w_t + w_m + w_v + w_p + w_mac + w_n)
    f_mac = f["fMacro"] if isnum(f.get("fMacro")) else 50
    f_n = f["fNews"] if isnum(f.get("fNews")) else 50
    return (w_t * f["fTrend"] + w_m * f["fMom"] + w_v * f["fVol"] + w_p * f["fPos"] + w_mac * f_mac + w_n * f_n) / wsum


def opinion_for(score):
    for label, mn in (("적극 매수 고려", 75), ("분할 매수 우위", 60), ("중립·관망", 42)):
        if score >= mn:
            return label
    return "리스크 주의"


def classify_regime(stock, series, i):
    p = stock["close"][i]
    ma20, ma60, rsi, vol = series["ma20"][i], series["ma60"][i], series["rsi"][i], series["vol"][i]
    if not all(isnum(v) for v in (p, ma20, ma60, rsi, vol)):
        return "횡보·박스권"
    if vol >= 0.50 or rsi <= 30 or (p < ma20 and ma20 < ma60 and rsi < 45):
        return "변동성 주의장"
    if p > ma20 and ma20 > ma60 and 45 <= rsi <= 78:
        return "상승 추세장"
    return "횡보·박스권"


def max_drawdown(curve):
    peak = curve[0] if curve else 1
    mdd = 0.0
    for v in curve:
        if v > peak:
            peak = v
        dd = (v / peak - 1) * 100
        if dd < mdd:
            mdd = dd
    return mdd


def run_backtest(stock, series, fvals, w):
    c = stock["close"]
    n = len(c)
    start = 0
    while start < n and fvals[start] is None:
        start += 1
    if n - start < 10:
        return None
    start_close = c[start]
    equity = 1.0
    holding = False
    entry_idx = -1
    entry_price = 0.0
    holding_days = 0
    eq_curve, bh_curve, trades = [], [], []
    signal_days = dir_total = dir_hits = 0

    for i in range(start, n):
        if holding and i > entry_idx:
            equity *= c[i] / c[i - 1]
            holding_days += 1
        fv = fvals[i]
        score = score_from_factors(fv, w) if fv is not None else float("nan")
        is_signal = fv is not None and score >= ENTRY_SCORE and c[i] > series["ma20"][i] and series["rsi"][i] < ENTRY_RSI_MAX
        if is_signal:
            signal_days += 1
            if i + 1 < n:
                dir_total += 1
                if c[i + 1] > c[i]:
                    dir_hits += 1
        if not holding:
            if is_signal:
                holding = True
                entry_idx = i
                entry_price = c[i]
        elif i > entry_idx:
            if fv is not None and (score < EXIT_SCORE or series["ma20"][i] < series["ma60"][i] or series["rsi"][i] >= EXIT_RSI_MIN):
                trades.append({"entryIdx": entry_idx, "exitIdx": i, "entry": entry_price, "exit": c[i],
                               "ret": (c[i] / entry_price - 1) * 100, "open": False})
                holding = False
        eq_curve.append(equity)
        bh_curve.append(c[i] / start_close)
    if holding:
        trades.append({"entryIdx": entry_idx, "exitIdx": n - 1, "entry": entry_price, "exit": c[n - 1],
                       "ret": (c[n - 1] / entry_price - 1) * 100, "open": True})

    closed = [t for t in trades if not t["open"]]
    wins = sum(1 for t in closed if t["ret"] > 0)
    total_days = n - start
    return {
        "startIdx": start, "endIdx": n - 1, "trades": len(trades),
        "closedCount": len(closed), "wins": wins, "openPosition": holding,
        "signalDays": signal_days, "dirTotal": dir_total, "dirHits": dir_hits,
        "strategyReturn": (equity - 1) * 100,
        "bhReturn": (c[n - 1] / start_close - 1) * 100,
        "strategyMdd": max_drawdown(eq_curve),
        "bhMdd": max_drawdown(bh_curve),
        "winRate": (wins / len(closed) * 100) if closed else None,
        "dirAccuracy": (dir_hits / dir_total * 100) if dir_total else None,
        "exposure": (holding_days / total_days * 100) if total_days else 0.0,
        "eqCurve": eq_curve, "bhCurve": bh_curve,
    }


def python_reference(data):
    out = {"stocks": {}}
    for stock in data["stocks"]:
        series = compute_series(stock)
        extra = macro_factors(stock, data.get("macro") or [])
        i = len(stock["close"]) - 1
        rec = {
            "series": {
                "ma20": series["ma20"], "ma60": series["ma60"], "rsi": series["rsi"],
                "macd": series["macd"], "signal": series["signal"], "hist": series["hist"],
                "vol": series["vol"], "pos": series["pos"],
            },
            "extra": {k: extra[k] for k in ("fMacro", "fNews", "rateScore", "vixScore", "fxScore", "sentiment")},
            "regime": classify_regime(stock, series, i),
            "fs": {}, "bt": {},
        }
        for name, w in WEIGHT_SETS.items():
            fv = factor_values_at(stock, series, i)
            f = dict(fv)
            f["fMacro"] = extra["fMacro"]
            f["fNews"] = extra["fNews"]
            score = score_from_factors(f, w)
            rec["fs"][name] = {
                "score": score, "fTrend": f["fTrend"], "fMom": f["fMom"], "fVol": f["fVol"], "fPos": f["fPos"],
                "fMacro": f["fMacro"], "fNews": f["fNews"], "d20": f["d20"], "d60": f["d60"], "slope": f["slope"],
                "rsiComp": f["rsiComp"], "macdComp": f["macdComp"], "macdPct": f["macdPct"], "pos": f["pos"],
                "opinion": opinion_for(score),
            }
            n = len(stock["close"])
            fvals = []
            for k in range(n):
                v = factor_values_at(stock, series, k)
                fvals.append(dict(v, fMacro=extra["fMacro"], fNews=extra["fNews"]) if v is not None else None)
            rec["bt"][name] = run_backtest(stock, series, fvals, w)
        out["stocks"][stock["ticker"]] = rec
    return out


# ====================== 비교 ======================
def flatten(obj, prefix, acc):
    if obj is None:
        acc[prefix] = None
    elif isinstance(obj, bool):
        acc[prefix] = obj
    elif isinstance(obj, (int, float)):
        acc[prefix] = None if (isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj))) else float(obj)
    elif isinstance(obj, str):
        acc[prefix] = obj
    elif isinstance(obj, list):
        acc[prefix + ".__len__"] = len(obj)
        for idx, v in enumerate(obj):
            flatten(v, f"{prefix}[{idx}]", acc)
    elif isinstance(obj, dict):
        for k in sorted(obj.keys()):
            flatten(obj[k], f"{prefix}.{k}" if prefix else k, acc)
    else:
        acc[prefix] = obj


def compare_stock(js_rec, py_rec, tol):
    a, b = {}, {}
    flatten(js_rec, "", a)
    flatten(py_rec, "", b)
    diffs = []
    max_abs = 0.0
    keys = sorted(set(a) | set(b))
    for k in keys:
        va, vb = a.get(k, "<MISSING>"), b.get(k, "<MISSING>")
        if isinstance(va, float) and isinstance(vb, float):
            d = abs(va - vb)
            max_abs = max(max_abs, d)
            if d > tol * max(1.0, abs(va), abs(vb)):
                diffs.append((k, va, vb, d))
        elif va != vb:
            diffs.append((k, va, vb, None))
    return len(keys), max_abs, diffs


def compare_nested(js_val, py_val, path, tol, out):
    """중첩 구조(굽은 dict)를 제자리에서 비교: 문자열/불리언 일치는 여기서 확인, 수치는 flatten 비교로."""
    if isinstance(js_val, dict) and isinstance(py_val, dict):
        for k in sorted(set(js_val) | set(py_val)):
            compare_nested(js_val.get(k), py_val.get(k), f"{path}.{k}" if path else k, tol, out)
    elif isinstance(js_val, (list,)) and isinstance(py_val, list):
        if len(js_val) != len(py_val):
            out.append((path, f"len {len(js_val)}", f"len {len(py_val)}", None))
        else:
            for idx, (x, y) in enumerate(zip(js_val, py_val)):
                compare_nested(x, y, f"{path}[{idx}]", tol, out)
    elif isinstance(js_val, (int, float)) and not isinstance(js_val, bool) and isinstance(py_val, (int, float)) and not isinstance(py_val, bool):
        va, vb = float(js_val), float(py_val)
        if math.isnan(va) or math.isnan(vb):
            if not (math.isnan(va) and math.isnan(vb)):
                out.append((path, va, vb, None))
        else:
            d = abs(va - vb)
            if d > tol * max(1.0, abs(va), abs(vb)):
                out.append((path, va, vb, d))
    else:
        if js_val != py_val:
            out.append((path, js_val, py_val, None))


def main(argv=None):
    ap = argparse.ArgumentParser(description="JS(assets/math.js) ↔ Python 독립 구현 수학 교차 검증")
    ap.add_argument("--data", default=str(DEFAULT_DATA))
    ap.add_argument("--math", default=str(DEFAULT_MATH))
    ap.add_argument("--node", default=os.environ.get("NODE_BIN") or shutil.which("node") or "node")
    ap.add_argument("--tol", type=float, default=1e-9, help="상대 허용 오차 (기본 1e-9)")
    ap.add_argument("--report", default=str(DEFAULT_REPORT), help="검증 리포트 JSON 경로")
    args = ap.parse_args(argv)

    data = json.loads(Path(args.data).read_text(encoding="utf-8"))
    if not Path(args.math).exists():
        print(f"[ERROR] math module not found: {args.math}", file=sys.stderr)
        return 1

    payload = json.dumps({"data": data, "weightSets": WEIGHT_SETS}).encode("utf-8")
    try:
        proc = subprocess.run(
            [args.node, str(RUNNER), str(args.math)],
            input=payload, capture_output=True, timeout=120,
        )
    except FileNotFoundError:
        print(f"[ERROR] Node.js 를 찾을 수 없습니다: {args.node}\n        --node 옵션으로 node 실행 파일 경로를 지정하세요.", file=sys.stderr)
        return 1
    if proc.returncode != 0:
        print("[ERROR] JS runner 실패:", proc.stderr.decode("utf-8", "replace")[:1500], file=sys.stderr)
        return 1
    js_out = json.loads(proc.stdout.decode("utf-8"))
    try:
        node_ver = subprocess.run([args.node, "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:  # noqa: BLE001
        node_ver = "unknown"

    py_ref = python_reference(data)

    print("=" * 86)
    print(f"AI 스톡 인사이트 수학 교차 검증  ·  JS(assets/math.js, Node {node_ver})  ↔  Python 독립 구현")
    print(f"데이터: {args.data}  ·  종목 {len(data['stocks'])}개  ·  가중치 세트 {len(WEIGHT_SETS)}개  ·  허용 오차 {args.tol:g}")
    print("=" * 86)
    print(f"{'티커':<11}{'비교 항목':>8}{'최대 절대오차':>18}{'결과':>8}   (가중치별 누적수익률 · MDD · 승률 · 방향적중률)")
    print("-" * 86)

    per_stock, all_diffs, overall_max, total_fields = [], [], 0.0, 0
    for stock in data["stocks"]:
        tk = stock["ticker"]
        js_rec, py_rec = js_out["stocks"][tk], py_ref["stocks"][tk]
        n_fields, max_abs, diffs = compare_stock(js_rec, py_rec, args.tol)
        extra_diffs = []
        compare_nested(js_rec, py_rec, "", args.tol, extra_diffs)
        # 문자열/불리언 불일치만 extra_diffs 로 확인
        diffs = [d for d in diffs if d[0].startswith("__str__")] if False else diffs
        diffs += [d for d in extra_diffs if not (isinstance(d[1], (int, float)) and isinstance(d[2], (int, float)))]
        total_fields += n_fields
        overall_max = max(overall_max, max_abs)
        ok = len(diffs) == 0
        bt_b = py_rec["bt"]["balanced"]
        bt_summary = (f"bal {bt_b['strategyReturn']:+.2f}%/{bt_b['strategyMdd']:+.2f}%/"
                      f"{(bt_b['winRate'] or 0):.0f}%/{(bt_b['dirAccuracy'] or 0):.1f}%")
        print(f"{tk:<11}{n_fields:>8}{max_abs:>18.3e}{('PASS' if ok else 'FAIL'):>8}   {bt_summary}")
        per_stock.append({
            "ticker": tk, "fields_compared": n_fields, "max_abs_diff": max_abs,
            "status": "PASS" if ok else "FAIL", "mismatches": [list(d) for d in diffs[:10]],
        })
        if diffs:
            all_diffs.extend((tk, *d) for d in diffs[:10])

    passed = sum(1 for p in per_stock if p["status"] == "PASS")
    all_pass = passed == len(per_stock)
    print("-" * 86)
    print(f"결과: {passed}/{len(per_stock)} 종목 PASS · 비교 필드 {total_fields:,}개 · 전체 최대 절대오차 {overall_max:.3e} (허용 {args.tol:g})")
    if all_diffs:
        print("불일치 상세(최대 20건):")
        for tk, path, va, vb, d in all_diffs[:20]:
            print(f"  - [{tk}] {path}: JS={va} PY={vb} diff={d}")
    print("판정:", "✅ 전 항목 일치 — JS와 Python 계산값이 허용 오차 내 동일합니다." if all_pass else "❌ 불일치 발견")

    # 대표 값 미리보기 (첫 종목 balanced)
    sample_tk = data["stocks"][0]["ticker"]
    sb = py_ref["stocks"][sample_tk]
    print(f"\n[대표값 {sample_tk} · 균형형 가중치]")
    ser = sb["series"]
    last = len(ser["ma20"]) - 1
    print(f"  MA20={ser['ma20'][last]:,.4f}  MA60={ser['ma60'][last]:,.4f}  RSI14={ser['rsi'][last]:.4f}  "
          f"MACD={ser['macd'][last]:.4f}  Signal={ser['signal'][last]:.4f}  Hist={ser['hist'][last]:.4f}")
    print(f"  연환산변동성={ser['vol'][last] * 100:.4f}%  52주위치={ser['pos'][last]:.4f}%  "
          f"거시점수={sb['extra']['fMacro']}  뉴스감성={sb['extra']['sentiment']:+d}  종합점수={sb['fs']['balanced']['score']:.4f}  국면={sb['regime']}")
    bt = sb["bt"]["balanced"]
    print(f"  백테스트: AI전략 {bt['strategyReturn']:+.4f}%  단순보유 {bt['bhReturn']:+.4f}%  MDD {bt['strategyMdd']:+.4f}% / {bt['bhMdd']:+.4f}%  "
          f"승률 {bt['winRate']:.4f}% ({bt['wins']}/{bt['closedCount']})  방향적중률 {bt['dirAccuracy']:.4f}% ({bt['dirHits']}/{bt['dirTotal']})")

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "node_version": node_ver, "math_module": str(Path(args.math).name),
        "tolerance": args.tol, "weight_sets": WEIGHT_SETS,
        "stocks_checked": len(per_stock), "fields_compared": total_fields,
        "max_abs_diff_overall": overall_max,
        "pass": all_pass, "passed_stocks": passed, "per_stock": per_stock,
        "data_updated_at": data.get("updated_at"),
    }
    Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n리포트 저장: {args.report}")
    return 0 if all_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
