/*!
 * AI 스톡 인사이트 — 기술적 지표 · AI 점수 모델 · 몬테카를로 · 백테스트 수학 모듈
 * ------------------------------------------------------------------------------
 * 브라우저(window.ASIMath)와 Node.js(require)에서 동일한 코드로 실행됩니다.
 * scripts/verify_math.py 가 이 모듈(Node)의 결과와 독립 구현(Python)을 교차 검증합니다.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.ASIMath = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  const SIM_DAYS = 30;
  const SIM_PATHS = 30;
  const TRADING_DAYS_PER_YEAR = 252;

  const OPINIONS = [
    { min: 75, label: '적극 매수 고려', cls: 'op-strong' },
    { min: 60, label: '분할 매수 우위', cls: 'op-buy' },
    { min: 42, label: '중립·관망', cls: 'op-hold' },
    { min: -1, label: '리스크 주의', cls: 'op-risk' }
  ];

  /* ================= Small utils ================= */
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
  function isNum(v) { return typeof v === 'number' && isFinite(v); }

  function hashStr(s) {
    let h = 2166136261 >>> 0;
    for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); }
    return h >>> 0;
  }
  function mulberry32(a) {
    return function () {
      a |= 0; a = a + 0x6D2B79F5 | 0;
      let t = Math.imul(a ^ a >>> 15, 1 | a);
      t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t;
      return ((t ^ t >>> 14) >>> 0) / 4294967296;
    };
  }
  function randn(rng) {
    let u = 0, v = 0;
    while (u === 0) u = rng();
    v = rng();
    return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
  }
  function quantileSorted(sorted, q) {
    if (!sorted.length) return NaN;
    const pos = (sorted.length - 1) * q;
    const base = Math.floor(pos), rest = pos - base;
    if (sorted[base + 1] !== undefined) return sorted[base] + rest * (sorted[base + 1] - sorted[base]);
    return sorted[base];
  }

  /* ================= Technical indicators ================= */
  function smaSeries(arr, period) {
    const out = new Array(arr.length).fill(NaN);
    let sum = 0;
    for (let i = 0; i < arr.length; i++) {
      sum += arr[i];
      if (i >= period) sum -= arr[i - period];
      if (i >= period - 1) out[i] = sum / period;
    }
    return out;
  }
  function emaSeries(arr, period) {
    const out = new Array(arr.length).fill(NaN);
    let first = -1;
    for (let i = 0; i < arr.length; i++) { if (isNum(arr[i])) { first = i; break; } }
    if (first < 0) return out;
    const k = 2 / (period + 1);
    let prev = arr[first];
    out[first] = prev;
    for (let i = first + 1; i < arr.length; i++) {
      const v = isNum(arr[i]) ? arr[i] : prev;
      prev = v * k + prev * (1 - k);
      out[i] = prev;
    }
    return out;
  }
  function rsiSeries(closes, period) {
    const n = closes.length;
    const out = new Array(n).fill(NaN);
    if (n <= period) return out;
    let gain = 0, loss = 0;
    for (let i = 1; i <= period; i++) {
      const d = closes[i] - closes[i - 1];
      if (d > 0) gain += d; else loss -= d;
    }
    let avgG = gain / period, avgL = loss / period;
    out[period] = avgL === 0 ? 100 : 100 - 100 / (1 + avgG / avgL);
    for (let i = period + 1; i < n; i++) {
      const d = closes[i] - closes[i - 1];
      const g = d > 0 ? d : 0, l = d < 0 ? -d : 0;
      avgG = (avgG * (period - 1) + g) / period;
      avgL = (avgL * (period - 1) + l) / period;
      out[i] = avgL === 0 ? 100 : 100 - 100 / (1 + avgG / avgL);
    }
    return out;
  }

  function computeSeries(stock) {
    const c = stock.close;
    const n = c.length;
    const ma20 = smaSeries(c, 20);
    const ma60 = smaSeries(c, 60);
    const rsi = rsiSeries(c, 14);
    const ema12 = emaSeries(c, 12);
    const ema26 = emaSeries(c, 26);
    const macd = c.map((_, i) => ema12[i] - ema26[i]);
    const signal = emaSeries(macd, 9);
    const hist = macd.map((v, i) => v - signal[i]);

    const logRet = new Array(n).fill(NaN);
    for (let i = 1; i < n; i++) {
      if (c[i] > 0 && c[i - 1] > 0) logRet[i] = Math.log(c[i] / c[i - 1]);
    }
    // rolling 60-day annualized volatility
    const vol = new Array(n).fill(NaN);
    for (let i = 61; i < n; i++) {
      let s = 0, s2 = 0, cnt = 0;
      for (let j = i - 59; j <= i; j++) { const r = logRet[j]; if (isNum(r)) { s += r; s2 += r * r; cnt++; } }
      if (cnt > 2) {
        const m = s / cnt;
        const varr = (s2 - cnt * m * m) / (cnt - 1);
        vol[i] = Math.sqrt(Math.max(varr, 0)) * Math.sqrt(TRADING_DAYS_PER_YEAR);
      }
    }
    // rolling 52-week position (0~100) from high/low
    const highs = stock.high || c, lows = stock.low || c;
    const pos = new Array(n).fill(NaN);
    for (let i = 0; i < n; i++) {
      const start = Math.max(0, i - 251);
      let hi = -Infinity, lo = Infinity;
      for (let j = start; j <= i; j++) {
        if (highs[j] > hi) hi = highs[j];
        if (lows[j] < lo) lo = lows[j];
      }
      pos[i] = hi > lo ? (c[i] - lo) / (hi - lo) * 100 : 50;
    }
    return { ma20, ma60, rsi, ema12, ema26, macd, signal, hist, vol, logRet, pos };
  }

  /* ================= Scoring model ================= */
  // 4개 의사결정 요인의 원점수(0~100). 가중치와 무관하게 계산됩니다.
  function factorValuesAt(stock, series, i) {
    const c = stock.close;
    const p = c[i];
    const ma20 = series.ma20[i], ma60 = series.ma60[i], rsi = series.rsi[i];
    const vol = series.vol[i], pos = series.pos[i], macd = series.macd[i], sig = series.signal[i];
    if (![p, ma20, ma60, rsi, vol, pos, macd, sig].every(isNum)) return null;

    const d20 = (p / ma20 - 1) * 100;
    const d60 = (p / ma60 - 1) * 100;
    let prevMa = i >= 10 ? series.ma20[i - 10] : NaN;
    if (!isNum(prevMa)) prevMa = ma20;
    const slope = (ma20 / prevMa - 1) * 100;
    const fTrend = clamp(50 + d20 * 5 + d60 * 3 + slope * 8, 0, 100);

    let rsiComp = clamp((rsi - 30) / 40 * 100, 0, 100);
    if (rsi > 75) rsiComp = clamp(rsiComp - (rsi - 75) * 2.5, 0, 100);
    if (rsi < 30) rsiComp = clamp(rsiComp - (30 - rsi) * 1.0, 0, 100);
    const macdPct = (macd - sig) / p * 100;
    const macdComp = clamp(50 + macdPct * 120, 0, 100);
    const fMom = 0.6 * rsiComp + 0.4 * macdComp;

    const fVol = clamp(100 - (vol * 100 - 15) * 1.8, 0, 100);
    const fPos = clamp(100 - pos * 0.8, 10, 100);

    return {
      fTrend, fMom, fVol, fPos,
      d20, d60, slope, rsiComp, macdComp, macdPct,
      pos, rsi, vol, macd, signal: sig, hist: macd - sig, price: p
    };
  }
  function scoreFromFactors(f, w) {
    const wT = w.trend || 0, wM = w.mom || 0, wV = w.vol || 0, wP = w.pos || 0;
    const wMac = w.macro || 0, wN = w.news || 0;
    const wsum = Math.max(1, wT + wM + wV + wP + wMac + wN);
    const fMac = isNum(f.fMacro) ? f.fMacro : 50;
    const fN = isNum(f.fNews) ? f.fNews : 50;
    return (wT * f.fTrend + wM * f.fMom + wV * f.fVol + wP * f.fPos + wMac * fMac + wN * fN) / wsum;
  }
  function factorScoreAt(stock, series, i, w, extra) {
    const f = factorValuesAt(stock, series, i);
    if (!f) return null;
    if (extra) {
      if (isNum(extra.fMacro)) f.fMacro = extra.fMacro;
      if (isNum(extra.fNews)) f.fNews = extra.fNews;
    }
    return Object.assign({ score: scoreFromFactors(f, w) }, f);
  }

  /* ================= Macro & news factors ================= */
  function findMacro(macroList, symbol) {
    if (!Array.isArray(macroList)) return null;
    for (const m of macroList) { if (m && m.symbol === symbol) return m; }
    return null;
  }
  // 거시 지표(금리·환율·VIX)와 뉴스 감성(-100~+100)을 0~100 점수로 변환.
  // 모두 규칙 기반 휴리스틱이며 투자 권유가 아닙니다.
  function macroFactors(stock, macroList) {
    const tnx = findMacro(macroList, '^TNX');   // 미국채 10년 금리(%)
    const krw = findMacro(macroList, 'KRW=X');  // 원/달러 환율(원)
    const vix = findMacro(macroList, '^VIX');   // VIX 공포지수(pt)
    let rateScore = 50, vixScore = 50, fxScore = 50;
    if (tnx && isNum(tnx.value)) {
      // 4.0% 기준: 금리 수준이 높을수록, 오늘 상승할수록 주식에 부담
      rateScore = clamp(55 - (tnx.value - 4.0) * 20 - (isNum(tnx.change_pct) ? tnx.change_pct : 0) * 8, 0, 100);
    }
    if (vix && isNum(vix.value)) {
      // 12 기준: VIX가 낮을수록 안정, 급등할수록 위험 회피
      vixScore = clamp(100 - (vix.value - 12) * 3.0 - (isNum(vix.change_pct) ? vix.change_pct : 0) * 0.8, 0, 100);
    }
    if (krw && isNum(krw.value)) {
      // 환율 급변동·고환율(원화 약세 과도)은 부담
      fxScore = clamp(60 - Math.abs(isNum(krw.change_pct) ? krw.change_pct : 0) * 10 - Math.max(0, krw.value - 1400) * 0.05, 0, 100);
    }
    const fMacro = clamp(Math.round(rateScore * 0.4 + vixScore * 0.4 + fxScore * 0.2), 0, 100);
    const sentiment = isNum(stock.news_sentiment) ? stock.news_sentiment : 0;
    const fNews = clamp(50 + sentiment / 2, 0, 100); // -100 → 0, 0 → 50, +100 → 100
    return {
      fMacro, fNews, rateScore, vixScore, fxScore, sentiment,
      hasMacro: !!(tnx && krw && vix),
      newsCount: Array.isArray(stock.news) ? stock.news.length : 0
    };
  }
  function opinionFor(score) {
    for (const o of OPINIONS) { if (score >= o.min) return o; }
    return OPINIONS[OPINIONS.length - 1];
  }
  function classifyRegime(stock, series, i) {
    const p = stock.close[i];
    const ma20 = series.ma20[i], ma60 = series.ma60[i], rsi = series.rsi[i], vol = series.vol[i];
    if (![p, ma20, ma60, rsi, vol].every(isNum)) return '횡보·박스권';
    if (vol >= 0.50 || rsi <= 30 || (p < ma20 && ma20 < ma60 && rsi < 45)) return '변동성 주의장';
    if (p > ma20 && ma20 > ma60 && rsi >= 45 && rsi <= 78) return '상승 추세장';
    return '횡보·박스권';
  }

  /* ================= Monte Carlo (GBM) ================= */
  function monteCarlo(stock, seed, days, paths) {
    days = days || SIM_DAYS;
    paths = paths || SIM_PATHS;
    const c = stock.close;
    const rets = [];
    for (let i = 1; i < c.length; i++) {
      if (c[i] > 0 && c[i - 1] > 0) rets.push(Math.log(c[i] / c[i - 1]));
    }
    const mu = rets.reduce((a, b) => a + b, 0) / rets.length;
    const variance = rets.reduce((a, b) => a + (b - mu) * (b - mu), 0) / Math.max(1, rets.length - 1);
    const sigma = Math.sqrt(variance);
    const rng = mulberry32(seed >>> 0);
    const drift = mu - 0.5 * sigma * sigma;
    const S0 = isNum(stock.price) ? stock.price : c[c.length - 1];
    const out = [];
    for (let p = 0; p < paths; p++) {
      const path = new Array(days + 1);
      path[0] = S0;
      for (let t = 1; t <= days; t++) {
        path[t] = path[t - 1] * Math.exp(drift + sigma * randn(rng));
      }
      out.push(path);
    }
    const band = [];
    for (let t = 0; t <= days; t++) {
      const vals = out.map(p => p[t]).sort((a, b) => a - b);
      band.push({ p20: quantileSorted(vals, 0.2), median: quantileSorted(vals, 0.5), p80: quantileSorted(vals, 0.8) });
    }
    return {
      mu, sigma, annVol: sigma * Math.sqrt(TRADING_DAYS_PER_YEAR),
      paths: out, band, S0, seed, days, pathCount: paths,
      day5: band[Math.min(5, days)], day30: band[days]
    };
  }

  /* ================= Backtest ================= */
  // 진입: AI 종합점수 >= 60 & 종가 > 20일선 & RSI < 70
  // 청산: AI 종합점수 < 45 또는 20일선 < 60일선(데드크로스) 또는 RSI >= 75
  const ENTRY_SCORE = 60, EXIT_SCORE = 45, ENTRY_RSI_MAX = 70, EXIT_RSI_MIN = 75;

  function maxDrawdown(curve) {
    let peak = curve[0] ?? 1, mdd = 0;
    for (const v of curve) { if (v > peak) peak = v; const dd = (v / peak - 1) * 100; if (dd < mdd) mdd = dd; }
    return mdd;
  }
  function prepareFactorTable(stock, series, extra) {
    const n = stock.close.length;
    const fvals = new Array(n);
    const fMacro = extra && isNum(extra.fMacro) ? extra.fMacro : 50;
    const fNews = extra && isNum(extra.fNews) ? extra.fNews : 50;
    for (let i = 0; i < n; i++) {
      const fv = factorValuesAt(stock, series, i);
      fvals[i] = fv ? Object.assign({ fMacro, fNews }, fv) : null;
    }
    return fvals;
  }
  function backtestCore(stock, series, fvals, w) {
    const c = stock.close, n = c.length;
    let start = 0;
    while (start < n && !fvals[start]) start++;
    if (n - start < 10) return null;

    const startClose = c[start];
    let equity = 1, holding = false, entryIdx = -1, entryPrice = 0, holdingDays = 0;
    const eqCurve = [], bhCurve = [], trades = [];
    let signalDays = 0, dirTotal = 0, dirHits = 0;

    for (let i = start; i < n; i++) {
      if (holding && i > entryIdx) {
        equity *= c[i] / c[i - 1];
        holdingDays++;
      }
      const fv = fvals[i];
      const score = fv ? scoreFromFactors(fv, w) : NaN;
      const isSignal = !!fv && score >= ENTRY_SCORE && c[i] > series.ma20[i] && series.rsi[i] < ENTRY_RSI_MAX;
      if (isSignal) {
        signalDays++;
        if (i + 1 < n) { dirTotal++; if (c[i + 1] > c[i]) dirHits++; }
      }
      if (!holding) {
        if (isSignal) { holding = true; entryIdx = i; entryPrice = c[i]; }
      } else if (i > entryIdx) {
        if (fv && (score < EXIT_SCORE || series.ma20[i] < series.ma60[i] || series.rsi[i] >= EXIT_RSI_MIN)) {
          trades.push({ entryIdx, exitIdx: i, entry: entryPrice, exit: c[i], ret: (c[i] / entryPrice - 1) * 100, open: false });
          holding = false;
        }
      }
      eqCurve.push(equity);
      bhCurve.push(c[i] / startClose);
    }
    if (holding) {
      trades.push({ entryIdx, exitIdx: n - 1, entry: entryPrice, exit: c[n - 1], ret: (c[n - 1] / entryPrice - 1) * 100, open: true });
    }

    const closed = trades.filter(t => !t.open);
    const wins = closed.filter(t => t.ret > 0).length;
    const totalDays = n - start;
    return {
      startIdx: start, endIdx: n - 1,
      eqCurve, bhCurve, trades,
      closedCount: closed.length, wins,
      openPosition: holding,
      signalDays, dirTotal, dirHits,
      strategyReturn: (equity - 1) * 100,
      bhReturn: (c[n - 1] / startClose - 1) * 100,
      strategyMdd: maxDrawdown(eqCurve),
      bhMdd: maxDrawdown(bhCurve),
      winRate: closed.length ? (wins / closed.length * 100) : null,
      // 방향 적중률: 매수 신호(진입 조건 충족)가 발생한 날의 '다음 거래일 종가 상승' 비율
      dirAccuracy: dirTotal ? (dirHits / dirTotal * 100) : null,
      exposure: totalDays ? holdingDays / totalDays * 100 : 0
    };
  }
  function runBacktest(stock, w, series, extra) {
    const s = series || computeSeries(stock);
    const fvals = prepareFactorTable(stock, s, extra);
    return backtestCore(stock, s, fvals, w);
  }

  // 과거 1년 최고 성과 가중치 탐색 (Auto-Tune): 가중치 6요소를 10 단위(합계 100, 각 0~50)로 전수 탐색
  function autoTuneWeights(stock, series, opts, extra) {
    const s = series || computeSeries(stock);
    const fvals = prepareFactorTable(stock, s, extra);
    const step = (opts && opts.step) || 10;
    const maxW = (opts && opts.maxWeight) || 50;
    // 거시·뉴스 점수는 과거 시계열이 없어 전 기간 상수로 들어가므로, 가중치 상한을 낮게 제한해
    // 사실상의 진입 문턱 조정용으로 쓰이지 않도록 한다.
    const maxCtx = (opts && isNum(opts.maxContextWeight)) ? opts.maxContextWeight : 20;
    const maxCtxW = Math.min(maxW, maxCtx);
    const combos = [];
    for (let trend = 0; trend <= maxW; trend += step) {
      for (let mom = 0; mom <= maxW; mom += step) {
        for (let vol = 0; vol <= maxW; vol += step) {
          for (let pos = 0; pos <= maxW; pos += step) {
            for (let mac = 0; mac <= maxCtxW; mac += step) {
              const news = 100 - trend - mom - vol - pos - mac;
              if (news < 0 || news > maxCtxW) continue;
              combos.push({ trend, mom, vol, pos, macro: mac, news });
            }
          }
        }
      }
    }
    let best = null;
    for (const w of combos) {
      const bt = backtestCore(stock, s, fvals, w);
      if (!bt) continue;
      if (!best ||
          bt.strategyReturn > best.bt.strategyReturn + 1e-12 ||
          (Math.abs(bt.strategyReturn - best.bt.strategyReturn) <= 1e-12 && bt.strategyMdd > best.bt.strategyMdd)) {
        best = { weights: w, bt };
      }
    }
    if (!best) return null;
    const bt = best.bt;
    return {
      weights: best.weights,
      combosTested: combos.length,
      strategyReturn: bt.strategyReturn,
      bhReturn: bt.bhReturn,
      strategyMdd: bt.strategyMdd,
      bhMdd: bt.bhMdd,
      winRate: bt.winRate, wins: bt.wins, closedCount: bt.closedCount,
      dirAccuracy: bt.dirAccuracy, dirHits: bt.dirHits, dirTotal: bt.dirTotal, signalDays: bt.signalDays,
      tradeCount: bt.trades.length,
      exposure: bt.exposure,
      openPosition: bt.openPosition
    };
  }

  return {
    SIM_DAYS, SIM_PATHS, TRADING_DAYS_PER_YEAR, OPINIONS,
    ENTRY_SCORE, EXIT_SCORE, ENTRY_RSI_MAX, EXIT_RSI_MIN,
    clamp, isNum, hashStr, mulberry32, randn, quantileSorted,
    smaSeries, emaSeries, rsiSeries, computeSeries,
    factorValuesAt, scoreFromFactors, factorScoreAt, opinionFor, classifyRegime,
    findMacro, macroFactors,
    maxDrawdown, prepareFactorTable, backtestCore, runBacktest, autoTuneWeights,
    monteCarlo
  };
});
