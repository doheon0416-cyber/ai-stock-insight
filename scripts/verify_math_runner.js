#!/usr/bin/env node
'use strict';
/*
 * scripts/verify_math.py 가 호출하는 Node.js 러너.
 * 브라우저와 동일한 assets/math.js 를 로드해 지표·점수·백테스트 값을 계산하고 JSON 으로 출력합니다.
 *
 * 사용: node scripts/verify_math_runner.js <math.js 경로>  (stdin 으로 {"data": stocks.json, "weightSets": {...}})
 */
const fs = require('fs');
const path = require('path');

const modulePath = process.argv[2] || path.join(__dirname, '..', 'assets', 'math.js');
const M = require(path.resolve(modulePath));
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const data = input.data;
const weightSets = input.weightSets;

function clean(arr) {
  const out = new Array(arr.length);
  for (let i = 0; i < arr.length; i++) out[i] = Number.isFinite(arr[i]) ? arr[i] : null;
  return out;
}

const out = { stocks: {} };
for (const stock of data.stocks) {
  const series = M.computeSeries(stock);
  const extra = M.macroFactors(stock, data.macro);
  const i = stock.close.length - 1;
  const rec = {
    series: {
      ma20: clean(series.ma20), ma60: clean(series.ma60), rsi: clean(series.rsi),
      macd: clean(series.macd), signal: clean(series.signal), hist: clean(series.hist),
      vol: clean(series.vol), pos: clean(series.pos)
    },
    extra: {
      fMacro: extra.fMacro, fNews: extra.fNews, rateScore: extra.rateScore,
      vixScore: extra.vixScore, fxScore: extra.fxScore, sentiment: extra.sentiment
    },
    regime: M.classifyRegime(stock, series, i),
    fs: {},
    bt: {}
  };
  for (const [name, w] of Object.entries(weightSets)) {
    const f = M.factorScoreAt(stock, series, i, w, extra);
    rec.fs[name] = {
      score: f.score, fTrend: f.fTrend, fMom: f.fMom, fVol: f.fVol, fPos: f.fPos,
      fMacro: f.fMacro, fNews: f.fNews, d20: f.d20, d60: f.d60, slope: f.slope,
      rsiComp: f.rsiComp, macdComp: f.macdComp, macdPct: f.macdPct, pos: f.pos,
      opinion: M.opinionFor(f.score).label
    };
    const bt = M.runBacktest(stock, w, series, extra);
    rec.bt[name] = {
      startIdx: bt.startIdx, endIdx: bt.endIdx, trades: bt.trades.length,
      closedCount: bt.closedCount, wins: bt.wins, openPosition: bt.openPosition,
      signalDays: bt.signalDays, dirTotal: bt.dirTotal, dirHits: bt.dirHits,
      strategyReturn: bt.strategyReturn, bhReturn: bt.bhReturn,
      strategyMdd: bt.strategyMdd, bhMdd: bt.bhMdd,
      winRate: bt.winRate, dirAccuracy: bt.dirAccuracy, exposure: bt.exposure,
      eqCurve: bt.eqCurve, bhCurve: bt.bhCurve
    };
  }
  out.stocks[stock.ticker] = rec;
}
process.stdout.write(JSON.stringify(out));
