/* =====================================================================
 * محرك EGX33 — نسخة JavaScript مطابقة 1:1 لمحرك Python
 * (egx33bot/analysis/* + egx33bot/signals/*)
 * بتستخدمها لما التطبيق يشتغل لوحده على التليفون من غير كمبيوتر.
 * ===================================================================== */
var EGX33 = (function () {
  "use strict";

  /* ---------------------- helpers ---------------------- */
  function isNum(x) { return typeof x === "number" && isFinite(x); }
  function num(x, d) { return isNum(x) ? x : (d === undefined ? 0 : d); }
  function last(series, offset) {
    offset = offset || 0;
    var seen = 0;
    for (var i = series.length - 1; i >= 0; i--) {
      if (series[i] === null || series[i] === undefined) continue;
      if (seen === offset) return series[i];
      seen++;
    }
    return null;
  }
  /* Python round() = banker's rounding — نطابقها */
  function pyRound(x) {
    var f = Math.floor(x), diff = x - f;
    if (Math.abs(diff - 0.5) < 1e-9) {
      return (f % 2 === 0) ? f : f + 1;
    }
    return Math.round(x);
  }

  /* تقريب زي بايثون (banker's) */
  function round4(x) { return isNum(x) ? pyRound(x * 1e4) / 1e4 : x; }
  function round2(x) { return isNum(x) ? pyRound(x * 100) / 100 : x; }

  /* ---------------------- indicators ---------------------- */
  function sma(values, period) {
    var out = new Array(values.length).fill(null);
    if (!period || period <= 0) return out;
    var total = 0;
    for (var i = 0; i < values.length; i++) {
      var v = values[i];
      if (v === null || v === undefined) { total = 0; continue; }
      total += v;
      if (i >= period) {
        var old = values[i - period];
        if (old !== null && old !== undefined) total -= old;
      }
      if (i >= period - 1) out[i] = total / period;
    }
    return out;
  }

  function ema(values, period) {
    var out = new Array(values.length).fill(null);
    if (!values.length || !period || period <= 0) return out;
    var k = 2 / (period + 1), prev = null, seed = [];
    for (var i = 0; i < values.length; i++) {
      var v = values[i];
      if (v === null || v === undefined) continue;
      if (prev === null) {
        seed.push(v);
        if (seed.length === period) { prev = seed.reduce(function (a, b) { return a + b; }, 0) / period; out[i] = prev; }
        continue;
      }
      prev = v * k + prev * (1 - k);
      out[i] = prev;
    }
    return out;
  }

  function wilderRma(values, period) {
    var out = new Array(values.length).fill(null);
    if (!values.length) return out;
    var prev = null, seed = [];
    for (var i = 0; i < values.length; i++) {
      var v = values[i];
      if (v === null || v === undefined) continue;
      if (prev === null) {
        seed.push(v);
        if (seed.length === period) { prev = seed.reduce(function (a, b) { return a + b; }, 0) / period; out[i] = prev; }
        continue;
      }
      prev = (prev * (period - 1) + v) / period;
      out[i] = prev;
    }
    return out;
  }

  function rsi(closes, period) {
    period = period || 14;
    var out = new Array(closes.length).fill(null);
    if (closes.length <= period) return out;
    var gains = new Array(closes.length).fill(null), losses = new Array(closes.length).fill(null);
    for (var i = 1; i < closes.length; i++) {
      var c0 = closes[i - 1], c1 = closes[i];
      if (c0 === null || c1 === null) continue;
      var diff = c1 - c0;
      gains[i] = Math.max(diff, 0);
      losses[i] = Math.max(-diff, 0);
    }
    var ag = wilderRma(gains, period), al = wilderRma(losses, period);
    for (var j = 0; j < closes.length; j++) {
      if (ag[j] === null || al[j] === null) continue;
      out[j] = (al[j] === 0) ? 100 : 100 - (100 / (1 + (ag[j] / al[j])));
    }
    return out;
  }

  function macd(closes, fast, slow, signal) {
    fast = fast || 12; slow = slow || 26; signal = signal || 9;
    var ef = ema(closes, fast), es = ema(closes, slow);
    var line = closes.map(function (_, i) {
      return (ef[i] !== null && es[i] !== null) ? ef[i] - es[i] : null;
    });
    var sig = ema(line, signal);
    var hist = line.map(function (v, i) {
      return (v !== null && sig[i] !== null) ? v - sig[i] : null;
    });
    return { line: line, signal: sig, hist: hist };
  }

  function trueRange(highs, lows, closes) {
    var out = new Array(closes.length).fill(null);
    for (var i = 0; i < closes.length; i++) {
      if (i === 0 || closes[i] === null || highs[i] === null || lows[i] === null) continue;
      var pc = closes[i - 1];
      if (pc === null) continue;
      out[i] = Math.max(highs[i] - lows[i], Math.abs(highs[i] - pc), Math.abs(lows[i] - pc));
    }
    return out;
  }

  function atr(highs, lows, closes, period) {
    return wilderRma(trueRange(highs, lows, closes), period || 14);
  }

  function stdev(values, period) {
    var out = new Array(values.length).fill(null);
    for (var i = period - 1; i < values.length; i++) {
      var w = values.slice(i - period + 1, i + 1), mean = 0;
      for (var j = 0; j < w.length; j++) mean += w[j];
      mean /= period;
      var varr = 0;
      for (var k = 0; k < w.length; k++) varr += Math.pow(w[k] - mean, 2);
      out[i] = Math.sqrt(varr / period);
    }
    return out;
  }

  function bollinger(closes, period, mult) {
    period = period || 20; mult = mult || 2;
    var mid = sma(closes, period);
    var filled = closes.map(function (c) { return c === null ? 0 : c; });
    var sd = stdev(filled, period);
    var up = [], lo = [], width = [];
    for (var i = 0; i < closes.length; i++) {
      if (mid[i] === null || sd[i] === null || closes[i] === null) { up.push(null); lo.push(null); width.push(null); continue; }
      up.push(mid[i] + mult * sd[i]);
      lo.push(mid[i] - mult * sd[i]);
      width.push(mid[i] ? ((up[up.length - 1] - lo[lo.length - 1]) / mid[i] * 100) : null);
    }
    return { mid: mid, upper: up, lower: lo, width: width };
  }

  function obv(closes, volumes) {
    var out = [], total = 0;
    for (var i = 0; i < closes.length; i++) {
      if (i === 0 || closes[i] === null || closes[i - 1] === null || volumes[i] === null) { out.push(total); continue; }
      if (closes[i] > closes[i - 1]) total += volumes[i];
      else if (closes[i] < closes[i - 1]) total -= volumes[i];
      out.push(total);
    }
    return out;
  }

  function adx(highs, lows, closes, period) {
    period = period || 14;
    var n = closes.length;
    var tr = trueRange(highs, lows, closes);
    var pDm = new Array(n).fill(null), mDm = new Array(n).fill(null);
    for (var i = 1; i < n; i++) {
      if (highs[i] === null || lows[i] === null || highs[i - 1] === null || lows[i - 1] === null) continue;
      var up = highs[i] - highs[i - 1], down = lows[i - 1] - lows[i];
      pDm[i] = (up > down && up > 0) ? up : 0;
      mDm[i] = (down > up && down > 0) ? down : 0;
    }
    var atr_ = wilderRma(tr, period), pdm = wilderRma(pDm, period), mdm = wilderRma(mDm, period);
    var dx = new Array(n).fill(null);
    for (var j = 0; j < n; j++) {
      if (atr_[j] === null || atr_[j] === 0 || pdm[j] === null || mdm[j] === null) continue;
      var pdi = 100 * pdm[j] / atr_[j], mdi = 100 * mdm[j] / atr_[j], s = pdi + mdi;
      dx[j] = (s === 0) ? 0 : 100 * Math.abs(pdi - mdi) / s;
    }
    return wilderRma(dx, period);
  }

  function crossedAbove(a, b, lookback) {
    lookback = lookback || 3;
    var n = Math.min(a.length, b.length);
    for (var i = n - 1; i >= Math.max(n - 1 - lookback, 0); i--) {
      if (a[i] === null || b[i] === null || a[i - 1] === null || b[i - 1] === null) continue;
      if (a[i - 1] <= b[i - 1] && a[i] > b[i]) return true;
    }
    return false;
  }

  function crossedBelow(a, b, lookback) {
    lookback = lookback || 3;
    var n = Math.min(a.length, b.length);
    for (var i = n - 1; i >= Math.max(n - 1 - lookback, 0); i--) {
      if (a[i] === null || b[i] === null || a[i - 1] === null || b[i - 1] === null) continue;
      if (a[i - 1] >= b[i - 1] && a[i] < b[i]) return true;
    }
    return false;
  }

  function computeAll(candles, cfg) {
    var ind = (cfg && cfg.indicators) || {};
    var opens = candles.map(function (c) { return c.open; });
    var highs = candles.map(function (c) { return c.high; });
    var lows = candles.map(function (c) { return c.low; });
    var closes = candles.map(function (c) { return c.close; });
    var volumes = candles.map(function (c) { return c.volume; });
    var bb = bollinger(closes, num(ind.bb_period, 20), num(ind.bb_std, 2));
    var mc = macd(closes, num(ind.macd_fast, 12), num(ind.macd_slow, 26), num(ind.macd_signal, 9));
    return {
      ma5: sma(closes, 5), ma10: sma(closes, 10), ma20: sma(closes, 20),
      ma50: sma(closes, 50), ma200: sma(closes, 200),
      ema20: ema(closes, 20), ema50: ema(closes, 50),
      rsi14: rsi(closes, num(ind.rsi_period, 14)),
      macd: mc.line, macd_signal: mc.signal, macd_hist: mc.hist,
      atr: atr(highs, lows, closes, num(ind.atr_period, 14)),
      bb_mid: bb.mid, bb_upper: bb.upper, bb_lower: bb.lower, bb_width: bb.width,
      vol_ma: sma(volumes, num(ind.volume_ma, 20)),
      obv: obv(closes, volumes),
      adx: adx(highs, lows, closes, num(ind.atr_period, 14))
    };
  }

  /* ---------------------- patterns ---------------------- */
  function candleMetrics(c) {
    var rng = Math.max(c.high - c.low, 1e-9);
    var body = Math.abs(c.close - c.open);
    var upper = c.high - Math.max(c.open, c.close);
    var lower = Math.min(c.open, c.close) - c.low;
    return {
      body: body, range: rng, upper: upper, lower: lower,
      body_ratio: body / rng, upper_ratio: upper / rng, lower_ratio: lower / rng,
      bull: c.close > c.open ? 1 : 0, bear: c.close < c.open ? 1 : 0,
      close_pos: (c.close - c.low) / rng
    };
  }

  function detectPatterns(candles, atrValue, ma20Value, avgBody) {
    var out = { bullish: [], bearish: [] };
    if (candles.length < 3) return out;
    var c1 = candles[candles.length - 1], c2 = candles[candles.length - 2], c3 = candles[candles.length - 3];
    var m1 = candleMetrics(c1), m2 = candleMetrics(c2), m3 = candleMetrics(c3);
    var atrV = atrValue || Math.max(m1.range, 1e-6);
    var bodies = candles.slice(-20).map(function (c) { return candleMetrics(c).body; });
    var ab = avgBody || (bodies.reduce(function (a, b) { return a + b; }, 0) / (bodies.length || 1));
    if (!(ab > 0)) ab = 1e-6;
    var close = c1.close;
    var inDown = (ma20Value !== null && ma20Value !== undefined && close < ma20Value);
    var inUp = (ma20Value !== null && ma20Value !== undefined && close > ma20Value);

    function add(dir, key, name, strength, note, metrics) {
      out[dir === "bull" ? "bullish" : "bearish"].push({
        key: key, name_ar: name, direction: dir, strength: Math.min(1, Math.max(0, strength)),
        group: "candlestick", note: note || "", metrics: metrics || {}
      });
    }

    if (m1.lower >= 2 * m1.body && m1.upper <= 0.5 * m1.body && m1.body_ratio >= 0.05 && m1.close_pos >= 0.6 && inDown)
      add("bull", "hammer", "مطرقة", 0.45 + m1.lower_ratio * 0.9, "ظل سفلي ≥ 2× الجسم في اتجاه هابط", { lower_ratio: m1.lower_ratio });
    if (m1.upper >= 2 * m1.body && m1.lower <= 0.5 * m1.body && m1.body_ratio >= 0.05 && m1.close_pos <= 0.4 && inDown)
      add("bull", "inverted_hammer", "مطرقة مقلوبة", 0.40 + m1.upper_ratio * 0.9, "ظل علوي ≥ 2× الجسم في اتجاه هابط", { upper_ratio: m1.upper_ratio });
    if (m2.bear && m1.bull && m1.body > m2.body * 1.05 && c1.open <= c2.close && c1.close >= c2.open)
      add("bull", "bullish_engulfing", "ابتلاع صاعد", 0.5 + (m1.body / Math.max(m2.body, 1e-9) - 1) * 0.4, "شمعة صاعدة تبتلع جسم الشمعة الهابطة السابقة", { ratio: m1.body / Math.max(m2.body, 1e-9) });
    if (m2.bear && m2.body >= 1.2 * ab && m1.bull && c1.open < c2.close && c1.close > c2.open && c1.close >= (c2.open + c2.close) / 2)
      add("bull", "piercing_line", "خط الاختراق", 0.45 + m2.body / ab * 0.2, "اختراق نصف جسم الشمعة الهابطة السابقة");
    if (m3.bear && m3.body >= 1.2 * ab && m2.body_ratio <= 0.45 && m2.body <= 0.6 * m3.body && m1.bull && c1.close > (c3.open + c3.close) / 2)
      add("bull", "morning_star", "نجمة الصباح", 0.55 + m1.body / Math.max(m3.body, 1e-9) * 0.25, "قاع ثلاثي + إغلاق فوق منتصف الشمعة الأولى");
    if (m1.bull && m2.bull && m3.bull && c1.close > c2.close && c2.close > c3.close && c1.open >= c2.open && c2.open >= c3.open)
      add("bull", "three_white_soldiers", "ثلاثة جنود بيض", 0.7, "ثلاث شموع صاعدة متتالية");
    if (m2.bear && m2.body >= 1.2 * ab && m1.bull && m1.body <= 0.5 * m2.body && c1.open > c2.close && c1.close < c2.open)
      add("bull", "bullish_harami", "هارامي صاعد", 0.55, "شمعة صغيرة داخل جسم شمعة هابطة");
    if (Math.abs(c1.low - c2.low) <= 0.15 * atrV && m1.bull && m2.bear)
      add("bull", "tweezer_bottom", "قاع الملقط", 0.5, "قاعان متساويان (±0.15 ATR) مع شمعة صاعدة");
    if (m1.body_ratio <= 0.1 && m1.lower >= 2.5 * ab && m1.upper <= ab)
      add("bull", "dragonfly_doji", "دوجي العنكبوت", 0.5, "جسم شبه معدوم + ظل سفلي طويل");

    if (m1.upper >= 2 * m1.body && m1.lower <= 0.5 * m1.body && m1.body_ratio >= 0.05 && m1.close_pos <= 0.4 && inUp)
      add("bear", "shooting_star", "نجمة الهبوط", 0.45 + m1.upper_ratio * 0.9, "ظل علوي ≥ 2× الجسم في اتجاه صاعد", { upper_ratio: m1.upper_ratio });
    if (m1.lower >= 2 * m1.body && m1.upper <= 0.5 * m1.body && inUp)
      add("bear", "hanging_man", "الرجل المعلّق", 0.45, "شكل مطرقة داخل اتجاه صاعد");
    if (m2.bull && m1.bear && m1.body > m2.body * 1.05 && c1.open >= c2.close && c1.close <= c2.open)
      add("bear", "bearish_engulfing", "ابتلاع هابط", 0.5 + (m1.body / Math.max(m2.body, 1e-9) - 1) * 0.4, "شمعة هابطة تبتلع جسم الشمعة الصاعدة السابقة", { ratio: m1.body / Math.max(m2.body, 1e-9) });
    if (m2.bull && m2.body >= 1.2 * ab && m1.bear && c1.open > c2.close && c1.close < c2.open && c1.close <= (c2.open + c2.close) / 2)
      add("bear", "dark_cloud_cover", "الغطاء الداكن", 0.6, "اختراق نصف جسم الشمعة الصاعدة السابقة");
    if (m3.bull && m3.body >= 1.2 * ab && m2.body_ratio <= 0.45 && m2.body <= 0.6 * m3.body && m1.bear && c1.close < (c3.open + c3.close) / 2)
      add("bear", "evening_star", "نجمة المساء", 0.65, "قمّة ثلاثية + إغلاق تحت منتصف الشمعة الأولى");
    if (m1.bear && m2.bear && m3.bear && c1.close < c2.close && c2.close < c3.close)
      add("bear", "three_black_crows", "ثلاثة غربان سوداء", 0.7, "ثلاث شموع هابطة متتالية");
    if (m2.bull && m2.body >= 1.2 * ab && m1.bear && m1.body <= 0.5 * m2.body && c1.open < c2.close && c1.close > c2.open)
      add("bear", "bearish_harami", "هارامي هابط", 0.55, "شمعة صغيرة داخل جسم شمعة صاعدة");
    if (Math.abs(c1.high - c2.high) <= 0.15 * atrV && m1.bear && m2.bull)
      add("bear", "tweezer_top", "قمة الملقط", 0.5, "قمّتان متساويتان (±0.15 ATR) مع شمعة هابطة");
    if (m1.body_ratio <= 0.1 && m1.upper >= 2.5 * ab && m1.lower <= ab)
      add("bear", "gravestone_doji", "دوجي القبر", 0.5, "جسم شبه معدوم + ظل علوي طويل");

    if (m1.bull && m1.body_ratio >= 0.6 && m1.upper <= 0.2 * m1.range && inUp)
      add("bull", "bullish_marubozu", "ماروبوزو صاعد", 0.45, "جسم كبير بلا ظل علوي داخل اتجاه صاعد");
    if (m1.bear && m1.body_ratio >= 0.6 && m1.upper <= 0.2 * m1.range && inDown)
      add("bear", "bearish_marubozu", "ماروبوزو هابط", 0.45, "جسم كبير بلا ظل علوي داخل اتجاه هابط");

    out.bullish.sort(function (a, b) { return b.strength - a.strength; });
    out.bearish.sort(function (a, b) { return b.strength - a.strength; });
    return out;
  }

  /* ---------------------- levels ---------------------- */
  function findPivots(candles, lookback) {
    lookback = lookback || 2;
    var highs = [], lows = [], n = candles.length;
    for (var i = lookback; i < n - lookback; i++) {
      var h = candles[i].high, l = candles[i].low, ok = true;
      var winH = [], winL = [];
      for (var j = i - lookback; j <= i + lookback; j++) { winH.push(candles[j].high); winL.push(candles[j].low); }
      var maxH = Math.max.apply(null, winH), minL = Math.min.apply(null, winL);
      var cntH = winH.filter(function (x) { return x === h; }).length;
      var cntL = winL.filter(function (x) { return x === l; }).length;
      if (h === maxH && cntH === 1) highs.push({ i: i, date: candles[i].date, price: h });
      if (l === minL && cntL === 1) lows.push({ i: i, date: candles[i].date, price: l });
    }
    return { highs: highs, lows: lows };
  }

  function clusterLevels(pivots, atrValue, price) {
    if (!pivots.length) return [];
    var tol = Math.max(atrValue * 0.5, price * 0.002);
    var clusters = [];
    var sorted = pivots.slice().sort(function (a, b) { return a.price - b.price; });
    sorted.forEach(function (p) {
      var placed = false;
      for (var i = 0; i < clusters.length; i++) {
        if (Math.abs(clusters[i].price - p.price) <= tol) {
          clusters[i].touches += 1;
          clusters[i].price = (clusters[i].price * (clusters[i].touches - 1) + p.price) / clusters[i].touches;
          if (p.date > clusters[i].last_touch) clusters[i].last_touch = p.date;
          placed = true; break;
        }
      }
      if (!placed) clusters.push({ price: p.price, touches: 1, last_touch: p.date });
    });
    var out = [];
    clusters.forEach(function (cl) {
      var dist = Math.abs(cl.price - price);
      if (dist > atrValue * 1.5) return;
      var prox = Math.max(0, 1 - dist / (atrValue * 1.5));
      out.push({
        price: cl.price, touches: cl.touches, kind: "pivot",
        strength: Math.min(1, 0.35 * cl.touches + 0.35 * prox), last_touch: cl.last_touch
      });
    });
    out.sort(function (a, b) { return b.strength - a.strength; });
    return out.slice(0, 8);
  }

  function linearTrendline(pivots, candles, minTouches, window) {
    minTouches = minTouches || 3; window = window || 60;
    var pts = pivots.filter(function (p) { return p.i >= candles.length - window; });
    if (pts.length < minTouches) return null;
    var xs = pts.map(function (p) { return p.i; });
    var ys = pts.map(function (p) { return p.price; });
    var n = pts.length, mx = 0, my = 0;
    for (var i = 0; i < n; i++) { mx += xs[i]; my += ys[i]; }
    mx /= n; my /= n;
    var den = 0, numr = 0;
    for (var j = 0; j < n; j++) { den += Math.pow(xs[j] - mx, 2); numr += (xs[j] - mx) * (ys[j] - my); }
    if (den === 0) return null;
    var slope = numr / den, intercept = my - slope * mx;
    var lastI = candles.length - 1;
    var value = slope * lastI + intercept;
    var touches = 0;
    for (var k = 0; k < n; k++) {
      if (Math.abs(slope * xs[k] + intercept - ys[k]) <= Math.max(ys[k] * 0.01, 1e-6)) touches++;
    }
    if (touches < minTouches) return null;
    return {
      price: value, touches: touches, kind: "trendline",
      strength: Math.min(1, 0.3 + 0.12 * touches), last_touch: pts[pts.length - 1].date
    };
  }

  function roundNumbers(price) {
    var steps = [0.5, 1, 2, 5, 10, 25, 50, 100], step = 100;
    for (var i = 0; i < steps.length; i++) { if (price / steps[i] >= 4) { step = steps[i]; break; } }
    var base = pyRound(price / step) * step, out = [];
    for (var k = -2; k <= 2; k++) { var v = base + k * step; if (v > 0) out.push(Math.round(v * 1e6) / 1e6); }
    return out;
  }

  function computeLevels(candles, atrValue, price, cfg) {
    cfg = cfg || {};
    var structCfg = cfg.structure || {};
    var piv = findPivots(candles, num(structCfg.pivot_lookback, 2));
    var all = piv.highs.concat(piv.lows);
    var clusterAtr = atrValue * num(structCfg.sr_cluster_atr_mult, 0.5) / 0.5;
    var levels = clusterLevels(all, clusterAtr, price);
    var strong = levels.filter(function (lv) { return lv.touches >= num(structCfg.sr_min_touches, 2); });
    if (!strong.length) strong = levels.slice(0, 3);
    var tlS = linearTrendline(piv.lows, candles, num(structCfg.trendline_min_touches, 3), num(structCfg.trendline_window, 60));
    var tlR = linearTrendline(piv.highs, candles, num(structCfg.trendline_min_touches, 3), num(structCfg.trendline_window, 60));
    if (tlS) strong.push(tlS);
    if (tlR) strong.push(tlR);
    roundNumbers(price).forEach(function (r) {
      strong.push({ price: r, touches: 1, kind: "round", strength: 0.2, last_touch: "" });
    });
    var supports = strong.filter(function (lv) { return lv.price < price; }).sort(function (a, b) { return b.price - a.price; });
    var resistances = strong.filter(function (lv) { return lv.price > price; }).sort(function (a, b) { return a.price - b.price; });
    function best(items) {
      if (!items.length) return null;
      var b = items[0];
      items.forEach(function (x) {
        if ((x.strength - 0.02 * Math.abs(x.price - price) / Math.max(atrValue, 1e-9)) >
            (b.strength - 0.02 * Math.abs(b.price - price) / Math.max(atrValue, 1e-9))) b = x;
      });
      return b;
    }
    return {
      supports: supports.slice(0, 6), resistances: resistances.slice(0, 6),
      nearest_support: best(supports), nearest_resistance: best(resistances),
      trendline_support: tlS, trendline_resistance: tlR,
      pivot_highs: piv.highs.slice(-8), pivot_lows: piv.lows.slice(-8)
    };
  }

  /* ---------------------- elliott ---------------------- */
  function zigzag(candles, thresholdPct, atrValue, atrMult) {
    if (candles.length < 10) return [];
    var thrPct = thresholdPct / 100, pivots = [];
    var lastPrice = candles[0].close, direction = 0, extreme = lastPrice, extremeI = 0;
    for (var i = 0; i < candles.length; i++) {
      var h = candles[i].high, l = candles[i].low;
      if (direction >= 0 && h >= extreme) { extreme = h; extremeI = i; }
      if (direction <= 0 && l <= extreme) { extreme = l; extremeI = i; }
      var movePct = Math.abs(extreme - lastPrice) / Math.max(lastPrice, 1e-9);
      var thrAtr = (atrValue || 0) * atrMult;
      if (movePct >= thrPct || (thrAtr && Math.abs(extreme - lastPrice) >= thrAtr)) {
        pivots.push({ i: extremeI, date: candles[extremeI].date, price: extreme, type: extreme >= lastPrice ? "high" : "low" });
        lastPrice = extreme;
        direction = (pivots[pivots.length - 1].type === "high") ? -1 : 1;
        extreme = candles[i].close; extremeI = i;
      }
    }
    if (pivots.length >= 2) pivots = pivots.slice(-Math.max(5 + 2, 8));
    return pivots;
  }

  function classifyElliott(candles, atrValue, cfg) {
    cfg = cfg || {};
    var thrPct = num(cfg.min_pivot_pct, 5.0), atrMult = num(cfg.zigzag_atr_mult, 1.5);
    var fib3 = num(cfg.fib_wave3, 1.618), fib5a = num(cfg.fib_wave5_a, 0.618), fib5b = num(cfg.fib_wave5_b, 1.0);
    var pivots = zigzag(candles, thrPct, atrValue, atrMult);
    var state = { phase: "unclear", direction: "neutral", label: "غير محدد", confidence: 0, target: null, target_reason: "", legs: [], note: "" };
    if (pivots.length < 3) { state.note = "عدد القمم/القيعان غير كافٍ لتحديد الموجة"; return state; }
    state.legs = pivots.slice(-6).map(function (p) { return { type: p.type, price: p.price, date: p.date }; });
    var highs = pivots.filter(function (p) { return p.type === "high"; });
    var lows = pivots.filter(function (p) { return p.type === "low"; });
    if (highs.length < 2 || lows.length < 2) { state.note = "أقل من قمّتين/قاعين"; return state; }
    var uptrend = highs[highs.length - 1].price > highs[highs.length - 2].price && lows[lows.length - 1].price > lows[lows.length - 2].price;
    var downtrend = highs[highs.length - 1].price < highs[highs.length - 2].price && lows[lows.length - 1].price < lows[lows.length - 2].price;
    var last5 = pivots.slice(-5);
    var types = last5.map(function (p) { return p.type; }).join(",");
    var close = candles[candles.length - 1].close;
    var band = [close * 0.75, close * 1.35];
    function sane(t) { return (t === null || t === undefined) ? null : (band[0] <= t && t <= band[1] ? t : null); }

    if (types === "high,low,high,low,high") {
      state.phase = "wave5"; state.direction = "up"; state.label = "الموجة 5 الصاعدة (إextension محتمل)";
      var w1s = last5[0].price, w1e = last5[1].price, w3s = last5[2].price, w3e = last5[3].price;
      var wave3len = Math.abs(w3e - w3s), wave4low = last5[3].price;
      var target = (w3e > wave4low) ? (w3e + fib5a * (w3e - wave4low)) : (w3e + fib5a * wave3len);
      state.target = sane(target);
      state.target_reason = "موجة 5 = نهاية الموجة 3 (" + w3e.toFixed(2) + ") + " + fib5a + "×(الموجة 3→4)";
      state.confidence = uptrend ? 0.45 : 0.3;
      state.note = "بنية 5 أرجل صاعدة — خطر تكرار الموجة 5";
    } else if (types === "low,high,low,high,low") {
      state.phase = "wave5"; state.direction = "down"; state.label = "الموجة 5 الهابطة";
      state.confidence = 0.4; state.note = "بنية 5 أرجل هابطة";
    } else {
      if (last5.length >= 3) {
        var aLeg = Math.abs(last5[last5.length - 1].price - last5[last5.length - 2].price);
        var bLeg = Math.abs(last5[last5.length - 2].price - last5[last5.length - 3].price);
        var cLeg = Math.abs(last5[last5.length - 1].price - last5[last5.length - 3].price);
        if (bLeg && cLeg >= 0.6 * aLeg) {
          state.phase = "corrective";
          state.direction = last5[last5.length - 1].type === "low" ? "down" : "up";
          state.label = "موجة تصحيحية A-B-C";
          state.confidence = 0.35;
          state.note = "الموجة C تحتاج ≥0.6 من طول الموجة A";
        }
      }
      if (state.phase === "unclear") { state.label = "بنية غير واضحة"; state.note = "لم يتحقق نمط موجي موثوق"; }
    }
    if (state.phase === "unclear") state.confidence = (uptrend || downtrend) ? 0.2 : 0.1;
    if (state.target !== null && !(band[0] <= state.target && state.target <= band[1])) { state.target = null; state.target_reason = ""; }
    return state;
  }

  /* ---------------------- liquidity ---------------------- */
  function computeLiquidity(candles, marketCap, cfg) {
    var liq = (cfg && cfg.liquidity) || {};
    var minAdtv = num(liq.min_adtv_egp, 5e6), minVol = num(liq.min_avg_volume_shares, 5e4), minTurn = num(liq.min_turnover_egp, 2e6);
    var recent = candles.slice(-num((cfg && cfg.liquidity_window) || 20));
    var values = recent.map(function (c) { return (c.close || 0) * (c.volume || 0); }).filter(function (v) { return v > 0; });
    var vols = recent.map(function (c) { return c.volume || 0; });
    var adtv = values.length ? values.reduce(function (a, b) { return a + b; }, 0) / values.length : 0;
    var sorted = values.slice().sort(function (a, b) { return a - b; });
    var median = sorted.length ? sorted[Math.floor(sorted.length / 2)] : 0;
    var avgVol = vols.length ? vols.reduce(function (a, b) { return a + b; }, 0) / vols.length : 0;
    var reasons = [];
    if (adtv < minAdtv) reasons.push("متوسط قيمة التداول اليومي " + (adtv / 1e6).toFixed(2) + " مليون < الحد " + (minAdtv / 1e6).toFixed(2) + " مليون");
    if (avgVol < minVol) reasons.push("متوسط حجم التداول " + Math.round(avgVol).toLocaleString() + " سهم < الحد " + minVol.toLocaleString());
    if (adtv && adtv < minTurn) reasons.push("قيمة التداول " + (adtv / 1e6).toFixed(2) + " مليون < الحد " + (minTurn / 1e6).toFixed(2) + " مليون");
    return {
      adtv: adtv, median_adtv: median, avg_volume: avgVol,
      turnover_pct: marketCap ? adtv / marketCap * 100 : null,
      passes: reasons.length === 0, reasons: reasons, window: recent.length
    };
  }

  /* ---------------------- forecast ---------------------- */
  function featureVector(candles, idx, atrValue, ma20, rsiSeries, volMa, window) {
    window = window || 10;
    if (idx - window < 1) return null;
    var closes = candles.map(function (c) { return c.close; });
    var base = closes[idx - window];
    if (!base) return null;
    var atrV = (atrValue && atrValue > 0) ? atrValue : Math.max(base * 0.02, 0.01);
    var vec = [];
    [3, 5, 10].forEach(function (k) { vec.push((closes[idx] - closes[idx - k]) / atrV); });
    [1, 2, 3].forEach(function (k) { var c = candles[idx - k + 1]; vec.push((c.close - c.open) / atrV); });
    var m = ma20[idx];
    vec.push(m ? ((closes[idx] - m) / atrV) : 0);
    var r = rsiSeries[idx];
    vec.push(r !== null && r !== undefined ? ((r - 50) / 50) : 0);
    var vm = volMa[idx];
    var v = candles[idx].volume || 0;
    vec.push(vm ? (v / vm - 1.0) : 0);
    var c = candles[idx];
    vec.push(((c.high - c.low) / atrV) - 1.0);
    return vec;
  }

  function dist(a, b) {
    var s = 0;
    for (var i = 0; i < a.length; i++) s += Math.pow(a[i] - b[i], 2);
    return Math.sqrt(s);
  }

  function analogForecast(candles, atrValue, ma20, rsiSeries, volMa, cfg) {
    var fc = (cfg && cfg.forecast) || {};
    var window = num(fc.analog_window, 10), k = num(fc.analog_k, 40), minSamples = num(fc.analog_min_samples, 30);
    var n = candles.length;
    var baseVec = featureVector(candles, n - 1, atrValue, ma20, rsiSeries, volMa, window);
    if (!baseVec) return { ok: false, reason: "بيانات غير كافية", p_up: null };
    var scored = [];
    for (var j = window + 1; j < n - 1; j++) {
      var vec = featureVector(candles, j, atrValue, ma20, rsiSeries, volMa, window);
      if (!vec) continue;
      scored.push({ d: dist(baseVec, vec), j: j });
    }
    scored.sort(function (a, b) { return a.d - b.d; });
    if (scored.length < minSamples) return { ok: false, reason: "حالات مشابهة قليلة (" + scored.length + ")", p_up: null };
    var top = scored.slice(0, k), ups = 0, rets = [];
    top.forEach(function (t) {
      var nxt = candles[t.j + 1];
      if (nxt.close > nxt.open) ups++;
      var b = candles[t.j].close || 1e-9;
      rets.push((nxt.close - b) / b * 100);
    });
    var sum = rets.reduce(function (a, b) { return a + b; }, 0);
    var avg = sum / rets.length;
    var sortedR = rets.slice().sort(function (a, b) { return a - b; });
    var hit = rets.filter(function (r) { return r > 0; }).length / rets.length;
    return {
      ok: true, samples: scored.length, used: top.length, p_up: ups / top.length,
      avg_next_ret_pct: avg, median_next_ret_pct: sortedR[Math.floor(sortedR.length / 2)],
      hit_rate: hit,
      best_matches: top.slice(0, 5).map(function (t) { return { date: candles[t.j].date, distance: t.d }; })
    };
  }

  function indicatorScore(candles, inds, patterns, close, atrValue) {
    var i = candles.length - 1;
    var ma20 = inds.ma20[i], ma50 = inds.ma50[i], ma200 = inds.ma200[i];
    var rsi14 = inds.rsi14[i], rsiPrev = i >= 1 ? inds.rsi14[i - 1] : null;
    var mh = inds.macd_hist[i], mhPrev = i >= 1 ? inds.macd_hist[i - 1] : null;
    var vol = candles[i].volume || 0, volMa = inds.vol_ma[i] || 0;
    var score = 0, reasons = [];
    if (ma20 !== null && close > ma20) { score += 0.2; reasons.push("السعر فوق MA20"); }
    if (ma50 !== null && ma20 !== null && ma20 > ma50) { score += 0.15; reasons.push("MA20 فوق MA50"); }
    if (ma200 !== null && close > ma200) { score += 0.1; reasons.push("السعر فوق MA200"); }
    if (rsi14 !== null && rsi14 !== undefined) {
      if (rsi14 < 35 && rsiPrev !== null && rsi14 > rsiPrev) { score += 0.25; reasons.push("RSI " + rsi14.toFixed(1) + " (<35) ويتحسّن"); }
      else if (rsi14 >= 45 && rsi14 <= 60) { score += 0.12; reasons.push("RSI " + rsi14.toFixed(1) + " في النطاق المحايد الصاعد"); }
      else if (rsi14 > 70) { score -= 0.2; reasons.push("RSI " + rsi14.toFixed(1) + " (>70) تشبع شرائي"); }
      else if (rsi14 < 25) { score += 0.1; reasons.push("RSI " + rsi14.toFixed(1) + " (<25) تشبع بيعي عميق"); }
    }
    if (mh !== null && mhPrev !== null) {
      if (mh > 0 && mh > mhPrev) { score += 0.2; reasons.push("MACD hist موجب ومتصاعد"); }
      else if (mh < 0 && mh < mhPrev) { score -= 0.2; reasons.push("MACD hist سالب ومتناقص"); }
    }
    if (volMa && vol > 1.5 * volMa) { score += 0.15; reasons.push("حجم " + (vol / volMa).toFixed(1) + "× متوسط"); }
    else if (volMa && vol < 0.7 * volMa) { score -= 0.05; reasons.push("حجم ضعيف"); }
    var bull = patterns.bullish || [], bear = patterns.bearish || [];
    if (bull.length) {
      var maxB = bull.reduce(function (a, p) { return Math.max(a, p.strength); }, 0);
      score += 0.2 * Math.min(1, maxB); reasons.push("نمط صاعد: " + bull[0].name_ar);
    }
    if (bear.length) {
      var maxBe = bear.reduce(function (a, p) { return Math.max(a, p.strength); }, 0);
      score -= 0.2 * Math.min(1, maxBe); reasons.push("نمط هابط: " + bear[0].name_ar);
    }
    return { score: Math.max(-1, Math.min(1, score)), reasons: reasons };
  }

  function forecast(candles, inds, patterns, atrValue, cfg) {
    var fc = (cfg && cfg.forecast) || {};
    var wA = num(fc.blend_analog_weight, 0.6), wI = num(fc.blend_indicator_weight, 0.4);
    var close = candles[candles.length - 1].close;
    var ana = analogForecast(candles, atrValue, inds.ma20, inds.rsi14, inds.vol_ma, cfg);
    var isc = indicatorScore(candles, inds, patterns, close, atrValue);
    var indProb = 0.5 + 0.5 * isc.score;
    var pUp, expRet, basis;
    if (ana.ok) {
      pUp = wA * ana.p_up + wI * indProb;
      expRet = ana.avg_next_ret_pct; basis = "hybrid";
    } else {
      pUp = indProb;
      expRet = isc.score * (atrValue / Math.max(close, 1e-9)) * 100 * 0.8;
      basis = "indicators_only";
    }
    return {
      p_up: Math.max(0, Math.min(1, pUp)), expected_move_pct: expRet,
      expected_range_1atr: atrValue, expected_range_2atr: atrValue * 2,
      basis: basis, analog: ana, indicator: isc
    };
  }

  /* ---------------------- engine ---------------------- */
  function analyze(candles, ticker, nameAr, cfg) {
    cfg = cfg || {};
    var warnings = [];
    if (candles.length < 60) warnings.push("أقل من 60 شمعة — بعض المؤشرات غير مكتملة");
    var inds = computeAll(candles, cfg);
    var i = candles.length - 1;
    var close = candles[i].close;
    var atrV = last(inds.atr) || close * 0.02;
    var ma20 = last(inds.ma20), ma50 = last(inds.ma50), ma200 = last(inds.ma200);
    var rsi14 = last(inds.rsi14), macdH = last(inds.macd_hist);
    var volMa = last(inds.vol_ma), adxV = last(inds.adx);
    var bbUp = last(inds.bb_upper), bbLo = last(inds.bb_lower);
    var pats = detectPatterns(candles, atrV, ma20);
    var lv = computeLevels(candles, atrV, close, cfg);
    var elli = classifyElliott(candles, atrV, cfg.elliott || {});
    var liq = computeLiquidity(candles, null, cfg);
    var fc = forecast(candles, inds, pats, atrV, cfg);

    var f = {};
    f.close = close; f.atr = atrV;
    f.atr_pct = close ? atrV / close * 100 : 0;
    f.above_ma20 = (ma20 !== null && close > ma20);
    f.above_ma50 = (ma50 !== null && close > ma50);
    f.above_ma200 = (ma200 !== null && close > ma200);
    f.ma20_rising = (inds.ma20.length > 4 && inds.ma20[inds.ma20.length - 1] !== null && inds.ma20[inds.ma20.length - 4] !== null && inds.ma20[inds.ma20.length - 1] > inds.ma20[inds.ma20.length - 4]);
    f.ma50_rising = (inds.ma50.length > 4 && inds.ma50[inds.ma50.length - 1] !== null && inds.ma50[inds.ma50.length - 4] !== null && inds.ma50[inds.ma50.length - 1] > inds.ma50[inds.ma50.length - 4]);
    f.ma20_below_ma50 = (ma20 !== null && ma50 !== null && ma20 < ma50);
    f.ma50_below_ma200 = (ma50 !== null && ma200 !== null && ma50 < ma200);
    f.rsi = rsi14;
    f.rsi_oversold = (rsi14 !== null && rsi14 < 30);
    f.rsi_oversold_deep = (rsi14 !== null && rsi14 < 25);
    f.rsi_overbought = (rsi14 !== null && rsi14 > 70);
    var rsiPrev = last(inds.rsi14, 1);
    f.rsi_recovering = (rsi14 !== null && rsiPrev !== null && rsi14 > rsiPrev);
    f.rsi_buy_zone = (rsi14 !== null && rsi14 >= 40 && rsi14 <= 58);
    f.rsi_exit_buy = (rsi14 !== null && rsi14 > 68);
    f.macd_positive = (macdH !== null && macdH > 0);
    f.macd_negative = (macdH !== null && macdH < 0);
    f.macd_cross_up = crossedAbove(inds.macd, inds.macd_signal, 3);
    f.macd_cross_down = crossedBelow(inds.macd, inds.macd_signal, 3);
    var vol = candles[i].volume || 0;
    f.volume = vol; f.vol_ma = volMa;
    f.vol_spike = !!(volMa && vol >= 1.5 * volMa);
    f.vol_weak = !!(volMa && vol <= 0.7 * volMa);
    var obvS = inds.obv;
    f.obv_rising = (obvS.length > 5 && obvS[obvS.length - 1] > obvS[obvS.length - 6]);
    f.obv_falling = (obvS.length > 5 && obvS[obvS.length - 1] < obvS[obvS.length - 6]);
    f.adx = adxV;
    f.adx_strong = (adxV !== null && adxV >= 25);
    f.bull_pattern = pats.bullish.length > 0;
    f.bear_pattern = pats.bearish.length > 0;
    f.bull_pattern_strength = pats.bullish.length ? Math.max.apply(null, pats.bullish.map(function (p) { return p.strength; })) : 0;
    f.bear_pattern_strength = pats.bearish.length ? Math.max.apply(null, pats.bearish.map(function (p) { return p.strength; })) : 0;
    f.bull_pattern_name = pats.bullish.length ? pats.bullish[0].name_ar : "";
    f.bear_pattern_name = pats.bearish.length ? pats.bearish[0].name_ar : "";
    var ns = lv.nearest_support, nr = lv.nearest_resistance;
    f.nearest_support = ns ? ns.price : null;
    f.nearest_resistance = nr ? nr.price : null;
    f.dist_to_support_pct = (ns && close) ? ((close - ns.price) / close * 100) : null;
    f.dist_to_resistance_pct = (nr && close) ? ((nr.price - close) / close * 100) : null;
    f.at_support = !!(ns && atrV && Math.abs(close - ns.price) <= 0.6 * atrV);
    f.at_resistance = !!(nr && atrV && Math.abs(nr.price - close) <= 0.6 * atrV);
    var window20 = candles.slice(-21, -1);
    var high20 = window20.length ? Math.max.apply(null, window20.map(function (c) { return c.high; })) : null;
    var low20 = window20.length ? Math.min.apply(null, window20.map(function (c) { return c.low; })) : null;
    f.breakout_20 = !!(high20 && close > high20);
    f.breakdown_20 = !!(low20 && close < low20);
    var h52 = candles.length ? Math.max.apply(null, candles.slice(-252).map(function (c) { return c.high; })) : null;
    f.drawdown_from_52w_pct = h52 ? (close / h52 - 1.0) * 100 : null;
    f.elliott_phase = elli.phase; f.elliott_direction = elli.direction; f.elliott_target = elli.target;
    f.elliott_up = elli.direction === "up"; f.elliott_down = elli.direction === "down";
    f.bb_upper = bbUp; f.bb_lower = bbLo;
    f.below_bb_lower = !!(bbLo && close < bbLo);
    f.above_bb_upper = !!(bbUp && close > bbUp);
    f.p_up = fc.p_up; f.expected_move_pct = fc.expected_move_pct;

    return {
      ticker: ticker, name_ar: nameAr, date: candles[candles.length - 1].date, close: close,
      bars: candles.length,
      ind: { ma20: ma20, ma50: ma50, ma200: ma200, rsi14: rsi14, macd_hist: macdH, atr: atrV, vol_ma: volMa, adx: adxV, bb_upper: bbUp, bb_lower: bbLo, close: close },
      patterns: pats, levels: lv, elliott: elli, liquidity: liq, forecast: fc, features: f, warnings: warnings
    };
  }

  /* ---------------------- rules ---------------------- */
  function R(key, group, direction, label, test, weight) {
    return { key: key, group: group, direction: direction, label: label, test: test, weight: weight === undefined ? 1.0 : weight };
  }
  function fx(f, k) { return (f && f[k] !== undefined && f[k] !== null) ? f[k] : false; }
  function fn(f, k, d) { var v = f ? f[k] : null; return (typeof v === "number" && isFinite(v)) ? v : (d === undefined ? 0 : d); }

  var ENTRY_RULES = [
    R("trend_above_ma20", "trend", "bull", "الإغلاق > MA20", function (f) { return !!fx(f, "above_ma20"); }, 1.0),
    R("trend_ma20_rising", "trend", "bull", "MA20 صاعد", function (f) { return !!fx(f, "ma20_rising"); }, 0.8),
    R("trend_above_ma50", "trend", "bull", "الإغلاق > MA50", function (f) { return !!fx(f, "above_ma50"); }, 0.8),
    R("trend_ma20_over_ma50", "trend", "bull", "MA20 > MA50", function (f) { return !fx(f, "ma20_below_ma50"); }, 0.7),
    R("trend_above_ma200", "trend", "bull", "الإغلاق > MA200", function (f) { return !!fx(f, "above_ma200"); }, 0.6),
    R("structure_at_support", "structure", "bull", "السعر ملاصق لدعم (≤0.6×ATR)", function (f) { return !!fx(f, "at_support"); }, 1.2),
    R("structure_breakout20", "structure", "bull", "اختراق أعلى قمة من 20 جلسة", function (f) { return !!fx(f, "breakout_20"); }, 1.1),
    R("structure_not_broken", "structure", "bull", "لا كسر لأسفل لأدنى قاع من 20 جلسة", function (f) { return !fx(f, "breakdown_20"); }, 0.6),
    R("pattern_bull", "pattern", "bull", "نمط شموع صاعد (قوة ≥ 0.45)", function (f) { return fn(f, "bull_pattern_strength") >= 0.45; }, 1.2),
    R("rsi_oversold_zone", "oscillator", "bull", "RSI14 ≤ 40", function (f) { return fn(f, "rsi", 100) <= 40; }, 1.0),
    R("rsi_recovering", "oscillator", "bull", "RSI14 يتحسّن مع RSI سابق ≤ 35", function (f) { return !!fx(f, "rsi_recovering") && fn(f, "rsi", 100) <= 60; }, 1.0),
    R("rsi_buy_zone", "oscillator", "bull", "RSI14 بين 40 و 58", function (f) { return !!fx(f, "rsi_buy_zone"); }, 0.6),
    R("macd_positive", "momentum", "bull", "MACD histogram > 0", function (f) { return !!fx(f, "macd_positive"); }, 1.0),
    R("macd_cross_up", "momentum", "bull", "تقاطع MACD صاعد خلال 3 جلسات", function (f) { return !!fx(f, "macd_cross_up"); }, 1.0),
    R("volume_spike", "volume", "bull", "حجم التداول ≥ 1.5× متوسط 20 جلسة", function (f) { return !!fx(f, "vol_spike"); }, 1.0),
    R("obv_rising", "volume", "bull", "OBV صاعد", function (f) { return !!fx(f, "obv_rising"); }, 0.7),
    R("wave_up", "wave", "bull", "بنية موجية صاعدة", function (f) { return !!fx(f, "elliott_up"); }, 0.8),
    R("forecast_p_up", "forecast", "bull", "احتمال صعود الشمعة القادمة ≥ 0.55", function (f) { return fn(f, "p_up", 0.5) >= 0.55; }, 0.9)
  ];
  var ENTRY_RULES_BEAR = [
    R("trend_below_ma20", "trend", "bear", "الإغلاق < MA20", function (f) { return !fx(f, "above_ma20"); }, 1.0),
    R("trend_ma20_falling", "trend", "bear", "MA20 هابط", function (f) { return !fx(f, "ma20_rising"); }, 0.8),
    R("trend_below_ma50", "trend", "bear", "الإغلاق < MA50", function (f) { return !fx(f, "above_ma50"); }, 0.8),
    R("structure_at_resistance", "structure", "bear", "السعر ملاصق لمقاومة (≤0.6×ATR)", function (f) { return !!fx(f, "at_resistance"); }, 1.2),
    R("structure_breakdown20", "structure", "bear", "كسر أدنى قاع من 20 جلسة", function (f) { return !!fx(f, "breakdown_20"); }, 1.1),
    R("pattern_bear", "pattern", "bear", "نمط شموع هابط (قوة ≥ 0.45)", function (f) { return fn(f, "bear_pattern_strength") >= 0.45; }, 1.2),
    R("rsi_overbought", "oscillator", "bear", "RSI14 ≥ 70", function (f) { return fn(f, "rsi", 0) >= 70; }, 1.0),
    R("rsi_falling_from_high", "oscillator", "bear", "RSI14 ينخفض من منطقة مرتفعة", function (f) { return fn(f, "rsi", 50) < 55 && !fx(f, "rsi_recovering"); }, 0.8),
    R("macd_negative", "momentum", "bear", "MACD histogram < 0", function (f) { return !!fx(f, "macd_negative"); }, 1.0),
    R("macd_cross_down", "momentum", "bear", "تقاطع MACD هابط خلال 3 جلسات", function (f) { return !!fx(f, "macd_cross_down"); }, 1.0),
    R("volume_spike_down", "volume", "bear", "حجم ≥ 1.5× متوسط مع شمعة هابطة", function (f) { return !!fx(f, "vol_spike") && !!fx(f, "bear_pattern"); }, 0.8),
    R("obv_falling", "volume", "bear", "OBV هابط", function (f) { return !!fx(f, "obv_falling"); }, 0.7),
    R("wave_down", "wave", "bear", "بنية موجية هابطة", function (f) { return !!fx(f, "elliott_down"); }, 0.8),
    R("forecast_p_down", "forecast", "bear", "احتمال هبوط الشمعة القادمة ≤ 0.45", function (f) { return fn(f, "p_up", 0.5) <= 0.45; }, 0.9)
  ];

  function evaluate(feats, ruleList, learner) {
    learner = learner || {};
    var satisfied = [], groups = {}, score = 0, total = 0;
    ruleList.forEach(function (rule) {
      var ok = false;
      try { ok = !!rule.test(feats); } catch (e) { ok = false; }
      var w = rule.weight * (learner[rule.key] !== undefined ? learner[rule.key] : 1.0);
      total += rule.weight;
      if (ok) {
        score += w; groups[rule.group] = 1;
        satisfied.push({ key: rule.key, group: rule.group, label: rule.label, weight: w, base_weight: rule.weight });
      }
    });
    var gk = Object.keys(groups);
    return { satisfied: satisfied, groups: gk, n_tools: gk.length, score: total ? score / total : 0, raw_score: score };
  }

  function confluenceOk(groups, cfg) {
    var sc = (cfg && cfg.signals) || {};
    var minTools = num(sc.min_confluence_tools, 3);
    var needStruct = sc.require_structure_rule !== false;
    var structGroups = { structure: 1, pattern: 1, wave: 1 };
    var momGroups = { momentum: 1, oscillator: 1, forecast: 1 };
    var hasStruct = groups.some(function (g) { return structGroups[g]; });
    var hasMom = groups.some(function (g) { return momGroups[g]; });
    if (groups.length < minTools) return { ok: false, why: "أدوات متوافقة " + groups.length + " < " + minTools };
    if (needStruct && !hasStruct) return { ok: false, why: "لا توجد أداة بنية/نمط/موجة" };
    if (!hasMom) return { ok: false, why: "لا توجد أداة زخم/مذبذب/توقع" };
    return { ok: true, why: "" };
  }

  /* ---------------------- risk ---------------------- */
  function buildPlan(analysis, direction, cfg, accountSize) {
    cfg = cfg || {};
    var sc = cfg.signals || {}, rk = cfg.risk || {};
    var maxStopPct = num(sc.max_stop_pct, 8.0), minRr = num(sc.min_rr, 2.0);
    var stopBuffer = num(sc.stop_buffer_atr, 0.25);
    var riskPct = num(rk.risk_pct_per_trade, 1.0), maxPosPct = num(rk.max_position_pct, 15.0);
    var maxOrderValue = num(rk.max_order_value, 0);
    var minShares = num(rk.min_shares, 100);
    var close = analysis.close, atr = analysis.ind.atr || close * 0.02;
    var supports = analysis.levels.supports || [], resistances = analysis.levels.resistances || [];
    var ns = analysis.features.nearest_support, nr = analysis.features.nearest_resistance;
    var entryLow, entryHigh, entryRef, stop, tp1, tp2, risk, reward;

    if (direction === "bull") {
      if (ns && Math.abs(close - ns) <= 1.0 * atr) { entryLow = ns - 0.15 * atr; entryHigh = ns + 0.55 * atr; }
      else { entryLow = close - 0.35 * atr; entryHigh = close + 0.10 * atr; }
      entryRef = (entryLow + entryHigh) / 2;
      var cands = [];
      if (ns) cands.push(ns - stopBuffer * atr);
      cands.push(entryRef * (1 - maxStopPct / 100.0));
      cands.push(close - 1.6 * atr);
      stop = Math.max.apply(null, cands);
      stop = Math.min(stop, entryRef * (1 - 0.005));
      if (stop <= 0) stop = entryRef * (1 - maxStopPct / 100.0);
      var above = resistances.filter(function (r) { return r.price > entryHigh; });
      tp1 = above.length ? above[0].price : entryHigh + 1.2 * atr;
      var t2opts = [tp1 + 1.0 * atr];
      if (above.length > 1) t2opts.push(above[1].price);
      var wt = analysis.features.elliott_target;
      if (typeof wt === "number" && wt > tp1 && wt <= close * 1.25) t2opts.push(wt);
      tp2 = Math.max.apply(null, t2opts);
      risk = entryRef - stop; reward = tp2 - entryRef;
    } else {
      if (nr && Math.abs(close - nr) <= 1.0 * atr) { entryLow = nr - 0.55 * atr; entryHigh = nr + 0.15 * atr; }
      else { entryLow = close - 0.10 * atr; entryHigh = close + 0.35 * atr; }
      entryRef = (entryLow + entryHigh) / 2;
      var cands2 = [];
      if (nr) cands2.push(nr + stopBuffer * atr);
      cands2.push(entryRef * (1 + maxStopPct / 100.0));
      cands2.push(close + 1.6 * atr);
      stop = Math.min.apply(null, cands2);
      stop = Math.max(stop, entryRef * (1 + 0.005));
      var below = supports.filter(function (s) { return s.price < entryLow; });
      tp1 = below.length ? below[0].price : entryLow - 1.2 * atr;
      var t2opts2 = [tp1 - 1.0 * atr];
      if (below.length > 1) t2opts2.push(below[1].price);
      var wt2 = analysis.features.elliott_target;
      if (typeof wt2 === "number" && wt2 < tp1 && wt2 >= close * 0.75) t2opts2.push(wt2);
      tp2 = Math.min.apply(null, t2opts2);
      risk = stop - entryRef; reward = entryRef - tp2;
    }
    var rr = risk > 0 ? reward / risk : 0;
    var stopPct = entryRef ? Math.abs(entryRef - stop) / entryRef * 100 : 0;
    /* تقريب مطابق لـ _fmt() في بايثون عشان البصمة (fingerprint) تتطابق */
    entryLow = round4(entryLow); entryHigh = round4(entryHigh); entryRef = round4(entryRef);
    stop = round4(stop); tp1 = round4(tp1); tp2 = round4(tp2);
    rr = round2(rr); stopPct = round2(stopPct);
    var sizeInfo = { shares: 0, value: 0, risk_amount: 0 };
    if (accountSize) {
      var riskAmount = accountSize * riskPct / 100.0;
      var shares = risk > 0 ? Math.floor(riskAmount / risk) : 0;
      var maxValue = accountSize * maxPosPct / 100.0;
      var capShares = entryRef > 0 ? Math.floor(maxValue / entryRef) : 0;
      shares = Math.max(0, Math.min(shares, capShares));
      if (maxOrderValue > 0 && entryRef > 0) shares = Math.max(0, Math.min(shares, Math.floor(maxOrderValue / entryRef)));
      if (shares < minShares) shares = 0;
      sizeInfo = { shares: shares, value: shares * entryRef, risk_amount: shares * risk, account_size: accountSize, risk_pct: riskPct };
    }
    var rejects = [];
    if (rr < minRr) rejects.push("نسبة العائد/المخاطرة " + rr.toFixed(2) + " < " + minRr);
    if (stopPct > maxStopPct) rejects.push("وقف الخسارة " + stopPct.toFixed(1) + "% يتجاوز الحد " + maxStopPct + "%");
    return {
      direction: direction === "bull" ? "BUY" : "SELL",
      entry_low: entryLow, entry_high: entryHigh, entry_ref: entryRef,
      stop: stop, stop_pct: stopPct, target1: tp1, target2: tp2, rr: rr,
      risk_per_share: risk, position: sizeInfo, rejects: rejects,
      supports: supports.slice(0, 3).map(function (s) { return s.price; }),
      resistances: resistances.slice(0, 3).map(function (r) { return r.price; })
    };
  }

  /* ---------------------- sha1 (مطابق لـ hashlib بايثون) ---------------------- */
  function sha1Hex(str) {
    var utf8 = unescape(encodeURIComponent(str));
    var len = utf8.length;
    var bytes = [];
    for (var b = 0; b < len; b++) bytes.push(utf8.charCodeAt(b) & 0xff);
    var bitLenHi = Math.floor(len / 536870912);
    var bitLenLo = (len * 8) >>> 0;
    bytes.push(0x80);
    while (bytes.length % 64 !== 56) bytes.push(0);
    bytes.push((bitLenHi >>> 24) & 0xff, (bitLenHi >>> 16) & 0xff, (bitLenHi >>> 8) & 0xff, bitLenHi & 0xff);
    bytes.push((bitLenLo >>> 24) & 0xff, (bitLenLo >>> 16) & 0xff, (bitLenLo >>> 8) & 0xff, bitLenLo & 0xff);

    var H = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0];
    function rotl(v, s) { return ((v << s) | (v >>> (32 - s))) >>> 0; }
    var w = new Array(80);
    for (var off = 0; off < bytes.length; off += 64) {
      for (var i = 0; i < 16; i++) {
        w[i] = ((bytes[off + i * 4] << 24) | (bytes[off + i * 4 + 1] << 16) |
                (bytes[off + i * 4 + 2] << 8) | bytes[off + i * 4 + 3]) >>> 0;
      }
      for (i = 16; i < 80; i++) {
        w[i] = rotl((w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]) >>> 0, 1);
      }
      var a = H[0], bb = H[1], c = H[2], d = H[3], e = H[4];
      for (i = 0; i < 80; i++) {
        var f, k;
        if (i < 20) { f = ((bb & c) | (~bb & d)) >>> 0; k = 0x5A827999; }
        else if (i < 40) { f = (bb ^ c ^ d) >>> 0; k = 0x6ED9EBA1; }
        else if (i < 60) { f = ((bb & c) | (bb & d) | (c & d)) >>> 0; k = 0x8F1BBCDC; }
        else { f = (bb ^ c ^ d) >>> 0; k = 0xCA62C1D6; }
        var tmp = (rotl(a, 5) + f + e + k + w[i]) >>> 0;
        e = d; d = c; c = rotl(bb, 30); bb = a; a = tmp;
      }
      H[0] = (H[0] + a) >>> 0; H[1] = (H[1] + bb) >>> 0; H[2] = (H[2] + c) >>> 0;
      H[3] = (H[3] + d) >>> 0; H[4] = (H[4] + e) >>> 0;
    }
    var hex = "";
    for (var h = 0; h < 5; h++) hex += ("00000000" + H[h].toString(16)).slice(-8);
    return hex;
  }

  /* ---------------------- generator ---------------------- */
  function fingerprint(ticker, session, direction, entryLow, entryHigh, tp1, stop) {
    function f(x) { return (typeof x === "number") ? x.toFixed(2) : "x"; }
    var raw = [ticker, session, direction, f(entryLow), f(entryHigh), f(tp1), f(stop)].join("|");
    return sha1Hex(raw).slice(0, 16);
  }

  function generate(analysis, ticker, nameAr, cfg, learner, session, accountSize, direction) {
    cfg = cfg || {};
    var sc = cfg.signals || {};
    var minScore = num(sc.min_score, 0.55);
    var liq = analysis.liquidity || {};
    if (!liq.passes) return { ok: false, reason: "سيولة غير كافية: " + (liq.reasons || []).join("; "), ticker: ticker };
    var dirKey = direction === "bull" ? "bull" : "bear";
    var ev = evaluate(analysis.features, dirKey === "bull" ? ENTRY_RULES : ENTRY_RULES_BEAR, learner);
    if (!ev.satisfied.length) return { ok: false, reason: "لا توجد قاعدة دخول متحققة", ticker: ticker };
    var conf = confluenceOk(ev.groups, cfg);
    if (!conf.ok) return { ok: false, reason: "توافق الأدوات غير كافٍ (" + conf.why + ")", ticker: ticker, groups: ev.groups };
    if (ev.score < minScore) return { ok: false, reason: "الدرجة " + ev.score.toFixed(2) + " < الحد " + minScore, ticker: ticker };

    var plan = buildPlan(analysis, dirKey, cfg, accountSize);
    if (plan.rejects.length) return { ok: false, reason: plan.rejects.join("; "), ticker: ticker, plan: plan };

    var supports = plan.supports, resistances = plan.resistances;
    var noteSup = supports.slice(0, 3).map(function (s) { return s.toFixed(2); }).join(" و") || "—";
    return {
      ok: true, ticker: ticker, name_ar: nameAr, direction: plan.direction,
      entry_low: plan.entry_low, entry_high: plan.entry_high, entry_ref: plan.entry_ref,
      target1: plan.target1, target2: plan.target2, stop: plan.stop, rr: plan.rr,
      stop_pct: plan.stop_pct, score: ev.score, tools: ev.groups, satisfied: ev.satisfied,
      supports: supports, resistances: resistances,
      note: "السهم مرجح الوصول إلى " + plan.target1.toFixed(2) + " ثم يتم إعادة التصحيح عند الدعوم " + noteSup,
      position: plan.position,
      forecast: { p_up: analysis.forecast.p_up, expected_move_pct: analysis.forecast.expected_move_pct },
      elliott: analysis.elliott.label,
      liquidity: { adtv: liq.adtv },
      analysis: { close: analysis.close, atr: analysis.ind.atr, rsi14: analysis.ind.rsi14, ma20: analysis.ind.ma20, ma50: analysis.ind.ma50, ma200: analysis.ind.ma200 },
      fingerprint: fingerprint(ticker, session || analysis.date, plan.direction, plan.entry_low, plan.entry_high, plan.target1, plan.stop)
    };
  }

  return {
    sma: sma, ema: ema, rsi: rsi, macd: macd, atr: atr, bollinger: bollinger, obv: obv, adx: adx,
    computeAll: computeAll, detectPatterns: detectPatterns, findPivots: findPivots,
    computeLevels: computeLevels, classifyElliott: classifyElliott, computeLiquidity: computeLiquidity,
    forecast: forecast, analyze: analyze, evaluate: evaluate, confluenceOk: confluenceOk,
    buildPlan: buildPlan, generate: generate, fingerprint: fingerprint, sha1Hex: sha1Hex,
    ENTRY_RULES: ENTRY_RULES, ENTRY_RULES_BEAR: ENTRY_RULES_BEAR
  };
})();

if (typeof module !== "undefined" && module.exports) module.exports = EGX33;
