/* =====================================================================
 * الوضع المستقل — التطبيق يشتغل لوحده على التليفون من غير كمبيوتر.
 * 1) يسحب شموع EGX33 عبر جسر التطبيق الأصلي (Yahoo) ويحفظها محليًا.
 * 2) يشغّل محرك EGX33 (نفس محرك بايثون) ويولّد الإشارات.
 * 3) تليجرام من التليفون مباشرة (التوكن على جهازك، مش على السيرفر).
 * 4) يزامن الموافقات مع السيرفر لما يكون متاح.
 * ===================================================================== */
(function () {
  "use strict";

  var UNIVERSE = [
    ["ADIB", "مصرف أبو ظبي الإسلامي - مصر"], ["SAUD", "بنك البركة مصر"], ["AMOC", "الإسكندرية للزيوت المعدنية"],
    ["ACGC", "العربية لحليج الأقطان"], ["ARCC", "العربية للاسمنت"], ["CLHO", "مستشفي كليوباترا"],
    ["EFID", "ايديتا للصناعات الغذائية"], ["EFIH", "اي فاينانس للاستثمارات المالية"],
    ["EGAL", "مصر للالومنيوم"], ["ETRS", "المصرية لخدمات النقل والتجارة"],
    ["FAIT", "بنك فيصل الاسلامي المصرية بالجنيه"], ["FAITA", "بنك فيصل الاسلامي بالدولار"],
    ["GOUR", "جورميه ايجيبت"], ["ISPH", "ابن سينا فارما"], ["IFAP", "الدولية للمحاصيل الزراعية"],
    ["ICFC", "الدولية للأسمدة والكيماويات"], ["JUFO", "جهينة للصناعات الغذائية"], ["LCSW", "ليسيكو مصر"],
    ["MASR", "مدينة مصر للاسكان"], ["MPCO", "المنصورة للدواجن"], ["MCQE", "مصر للاسمنت - قنا"],
    ["ATQA", "مصر الوطنية للصلب - عتاقة"], ["MTIE", "ام.ام جروب"], ["EGAS", "غاز مصر"],
    ["ORAS", "اوراسكوم كونستراكشون"], ["ORHD", "اوراسكوم للتنمية مصر"], ["ORWE", "النساجون الشرقيون"],
    ["PHDC", "بالم هيلز للتعمير"], ["RACC", "راية لخدمات مراكز الاتصالات"], ["SKPC", "سيدى كرير"],
    ["OCDI", "السادس من أكتوبر - سوديك"], ["TMGH", "مجموعة طلعت مصطفى"], ["ETEL", "المصرية للاتصالات"],
    ["RMDA", "العاشر من رمضان للدواء"]
  ];

  var CFG = (typeof window !== "undefined" && window.EGX33_EMBEDDED_CFG) || null; // إعدادات المحرك (من settings.json المدمج)
  /* بيانات مدمجة (نسخة الكمبيوتر أوفلاين): window.EGX33_EMBEDDED_DATA */
  var EMBEDDED = (typeof window !== "undefined" && window.EGX33_EMBEDDED_DATA) || null;
  var state = {
    scanning: false, done: 0, total: 0, errors: [],
    signals: [], queue: [], lastScan: null
  };

  /* ---------------------- إعداد مدمج (نسخة من settings.json) ---------------------- */
  function defaultCfg() {
    return {
      indicators: { rsi_period: 14, macd_fast: 12, macd_slow: 26, macd_signal: 9, atr_period: 14, bb_period: 20, bb_std: 2.0, volume_ma: 20 },
      structure: { pivot_lookback: 2, sr_cluster_atr_mult: 0.5, sr_min_touches: 2, trendline_min_touches: 3, trendline_window: 60 },
      elliott: { zigzag_atr_mult: 1.5, min_pivot_pct: 5.0, fib_wave3: 1.618, fib_wave5_a: 0.618, fib_wave5_b: 1.0 },
      forecast: { analog_window: 10, analog_k: 40, analog_min_samples: 30, blend_analog_weight: 0.6, blend_indicator_weight: 0.4 },
      liquidity: { min_adtv_egp: 5000000, min_avg_volume_shares: 50000, min_turnover_egp: 2000000 },
      signals: { min_confluence_tools: 3, require_structure_rule: true, min_score: 0.55, entry_buffer_atr: 0.25, stop_buffer_atr: 0.25, max_stop_pct: 8.0, min_rr: 2.0, max_signals_per_session: 5, max_open_positions: 8 },
      risk: { account_size: 653280, risk_pct_per_trade: 1.0, max_position_pct: 15.0, max_order_value: 25000, min_shares: 100 }
    };
  }

  /* ---------------------- جلب البيانات ---------------------- */
  function bridgeGet(url) {
    return new Promise(function (resolve, reject) {
      if (typeof AndroidBridge === "undefined") { reject(new Error("no-bridge")); return; }
      var id = "L" + Math.random().toString(36).slice(2);
      window.__pending = window.__pending || {};
      window.__pending[id] = { resolve: resolve, reject: reject };
      try { AndroidBridge.get(id, url); } catch (e) { reject(e); return; }
      setTimeout(function () {
        if (window.__pending[id]) { delete window.__pending[id]; reject(new Error("timeout")); }
      }, 30000);
    });
  }

  function fetchJson(url) {
    if (typeof AndroidBridge !== "undefined") {
      return bridgeGet(url).catch(function () {
        return fetch(url).then(function (r) { return r.json(); });
      });
    }
    return fetch(url).then(function (r) { return r.json(); });
  }

  function cacheKey(t) { return "egx33_hist_" + t; }

  function loadCache(ticker) {
    try {
      var raw = localStorage.getItem(cacheKey(ticker));
      if (!raw) return null;
      var obj = JSON.parse(raw);
      return obj;
    } catch (e) { return null; }
  }

  function saveCache(ticker, rows) {
    try {
      localStorage.setItem(cacheKey(ticker), JSON.stringify({ ts: Date.now(), rows: rows }));
      return true;
    } catch (e) { return false; }
  }

  function fetchCandles(ticker, force) {
    /* وضع أوفلاين: البيانات مدمجة في الملف نفسه (نسخة الكمبيوتر) */
    if (EMBEDDED) {
      var rows0 = EMBEDDED[ticker];
      if (!rows0 || rows0.length < 120) {
        return Promise.reject(new Error("لا توجد بيانات مدمجة لسهم " + ticker));
      }
      return Promise.resolve(rows0);
    }
    var cached = loadCache(ticker);
    var ageH = cached ? (Date.now() - cached.ts) / 3600000 : 999;
    if (!force && cached && ageH < 12 && cached.rows && cached.rows.length > 120) {
      return Promise.resolve(cached.rows);
    }
    var url = "https://query1.finance.yahoo.com/v8/finance/chart/" + ticker +
      ".CA?range=5y&interval=1d&includePrePost=false";
    return fetchJson(url).then(function (j) {
      var res = (j && j.chart && j.chart.result) ? j.chart.result[0] : null;
      if (!res || !res.timestamp) throw new Error("no data");
      var ts = res.timestamp, q = res.indicators.quote[0], rows = [];
      for (var i = 0; i < ts.length; i++) {
        var c = q.close ? q.close[i] : null;
        if (c === null || c === undefined) continue;
        var d = new Date(ts[i] * 1000);
        rows.push({
          date: d.toISOString().slice(0, 10),
          open: q.open[i], high: q.high[i], low: q.low[i], close: c,
          volume: q.volume ? (q.volume[i] || 0) : 0
        });
      }
      if (rows.length < 120) throw new Error("history short (" + rows.length + ")");
      saveCache(ticker, rows);
      return rows;
    }).catch(function (err) {
      /* Yahoo أحيانًا بي reply 429 (طلبات كتير بسرعة) — نعيد مرة واحدة بعد تهدئة */
      var msg = String(err && err.message || err);
      if (msg.indexOf("429") >= 0 || msg.indexOf("Too Many") >= 0) {
        return new Promise(function (res2) { setTimeout(res2, 2500); }).then(function () {
          return fetchJson(url).then(function (j) {
            var res = (j && j.chart && j.chart.result) ? j.chart.result[0] : null;
            if (!res || !res.timestamp) throw new Error("no data (after retry)");
            var ts = res.timestamp, q = res.indicators.quote[0], rows = [];
            for (var i = 0; i < ts.length; i++) {
              var c = q.close ? q.close[i] : null;
              if (c === null || c === undefined) continue;
              var d = new Date(ts[i] * 1000);
              rows.push({ date: d.toISOString().slice(0, 10), open: q.open[i], high: q.high[i],
                          low: q.low[i], close: c, volume: q.volume ? (q.volume[i] || 0) : 0 });
            }
            if (rows.length < 120) throw new Error("history short (" + rows.length + ")");
            saveCache(ticker, rows);
            return rows;
          });
        });
      }
      throw err;
    });
  }

  /* ---------------------- المسح ---------------------- */
  function scanAll(force, onProgress) {
    if (state.scanning) return Promise.resolve(state.signals);
    state.scanning = true; state.done = 0; state.total = UNIVERSE.length;
    state.errors = []; state.signals = [];
    if (!CFG) CFG = defaultCfg();
    var account = CFG.risk.account_size;
    var today = new Date().toISOString().slice(0, 10);

    var chain = Promise.resolve();
    UNIVERSE.forEach(function (item) {
      chain = chain.then(function () {
        return fetchCandles(item[0], force).then(function (rows) {
          var a = EGX33.analyze(rows, item[0], item[1], CFG);
          var dir = (a.features.p_up !== null && a.features.p_up < 0.45) ? "bear" : "bull";
          var g = EGX33.generate(a, item[0], item[1], CFG, {}, today, account, dir);
          if (g.ok) {
            g.date = rows[rows.length - 1].date;
            g.bars = rows.length;
            state.signals.push(g);
          }
          state.done++;
          if (onProgress) onProgress(state.done, state.total, item[0], g);
        }).catch(function (e) {
          state.errors.push(item[0] + ": " + e.message);
          state.done++;
          if (onProgress) onProgress(state.done, state.total, item[0], null);
        }).then(function () {
          /* تهدئة بين السهم والتاني عشان Yahoo متعطّلش (429) */
          return new Promise(function (r) { setTimeout(r, 250); });
        });
      });
    });
    return chain.then(function () {
      state.scanning = false;
      state.lastScan = new Date().toISOString();
      state.signals.sort(function (a, b) { return b.score - a.score; });
      state.signals = state.signals.slice(0, CFG.signals.max_signals_per_session);
      try { localStorage.setItem("egx33_local_signals", JSON.stringify(state.signals)); } catch (e) {}
      try { localStorage.setItem("egx33_local_scan_at", state.lastScan); } catch (e) {}
      return state.signals;
    });
  }

  /* ---------------------- تليجرام من التليفون ---------------------- */
  function tgConfig() {
    return {
      token: localStorage.getItem("egx33_tg_token") || "",
      chat: localStorage.getItem("egx33_tg_chat") || ""
    };
  }

  function sendTelegram(text) {
    var c = tgConfig();
    if (!c.token || !c.chat) return Promise.resolve({ ok: false, error: "التوكن أو الشات مش مضبوط" });
    var url = "https://api.telegram.org/bot" + c.token + "/sendMessage";
    var payload = JSON.stringify({ chat_id: c.chat, text: text, disable_web_page_preview: true });
    if (typeof AndroidBridge !== "undefined") {
      return new Promise(function (resolve, reject) {
        var id = "T" + Math.random().toString(36).slice(2);
        window.__pending = window.__pending || {};
        window.__pending[id] = { resolve: resolve, reject: reject };
        try { AndroidBridge.post(id, url, payload); } catch (e) { reject(e); return; }
        setTimeout(function () {
          if (window.__pending[id]) { delete window.__pending[id]; reject(new Error("timeout")); }
        }, 20000);
      }).then(function (r) { return { ok: true, response: r }; })
        .catch(function (e) { return { ok: false, error: e.message }; });
    }
    return fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: payload })
      .then(function (r) { return r.json(); })
      .then(function (r) { return { ok: !!r.ok, response: r }; })
      .catch(function (e) { return { ok: false, error: e.message }; });
  }

  /* ---------------------- صياغة الرسالة (نفس بايثون) ---------------------- */
  var DISCLAIMER = "هذه الإشارة ناتجة عن تحليل آلي وليست توصية استثمارية، والقرار والمسؤولية على المستخدم.";

  function fmt(x, d) {
    if (typeof x !== "number" || !isFinite(x)) return "—";
    return x.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  function levels3(vals, filler) {
    var out = [];
    (vals || []).forEach(function (v) {
      var p = (v && typeof v === "object") ? v.price : v;
      if (typeof p === "number") out.push(fmt(p, 2));
    });
    while (out.length < 3 && filler !== undefined && filler !== null) out.push(fmt(filler, 2));
    while (out.length < 3) out.push("—");
    return out.slice(0, 3);
  }

  function formatSignal(sig) {
    var isBuy = sig.direction === "BUY";
    var res = levels3(sig.resistances, sig.target1);
    var sup = levels3(sig.supports, sig.stop);
    var lines = [
      isBuy ? "فرصة شراء" : "فرصة بيع",
      "اسم السهم: " + (sig.name_ar || sig.ticker),
      (isBuy ? "منطقة الشراء" : "منطقة البيع") + ": من " + fmt(sig.entry_low, 2) + " إلى " + fmt(sig.entry_high, 2),
      "هدف ١: " + fmt(sig.target1, 2),
      "هدف ٢: " + fmt(sig.target2, 2),
      "وقف الخسارة: " + fmt(sig.stop, 2),
      "المقاومات: " + res[0] + " / " + res[1] + " / " + res[2],
      "الدعوم: " + sup[0] + " / " + sup[1] + " / " + sup[2],
      "ملحوظة: " + (sig.note || ""),
      DISCLAIMER
    ];
    return lines.join("\n");
  }

  /* ---------------------- قائمة الموافقات ---------------------- */
  function loadQueue() {
    try { state.queue = JSON.parse(localStorage.getItem("egx33_local_queue") || "[]"); }
    catch (e) { state.queue = []; }
    return state.queue;
  }
  function saveQueue() {
    try { localStorage.setItem("egx33_local_queue", JSON.stringify(state.queue)); } catch (e) {}
  }

  function decide(sig, action, note) {
    var item = {
      fingerprint: sig.fingerprint, ticker: sig.ticker, name_ar: sig.name_ar,
      direction: sig.direction, action: action, note: note || "",
      entry_low: sig.entry_low, entry_high: sig.entry_high, target1: sig.target1,
      target2: sig.target2, stop: sig.stop, rr: sig.rr, score: sig.score,
      shares: sig.position ? sig.position.shares : 0,
      ts: new Date().toISOString(), synced: false
    };
    loadQueue();
    state.queue = state.queue.filter(function (q) { return q.fingerprint !== item.fingerprint; });
    state.queue.push(item);
    saveQueue();
    return item;
  }

  /* مزامنة الموافقات مع السيرفر (لو متاح) */
  function syncQueue() {
    loadQueue();
    var pending = state.queue.filter(function (q) { return !q.synced; });
    if (!pending.length) return Promise.resolve({ ok: true, synced: 0 });
    var done = 0;
    return pending.reduce(function (chain, q) {
      return chain.then(function () {
        var path = q.action === "approve" ? "/api/approve" : "/api/reject";
        return api(path, { method: "POST", body: { id: 0, fingerprint: q.fingerprint, ticker: q.ticker, action: q.action } })
          .then(function (r) { q.synced = true; done++; })
          .catch(function () {});
      });
    }, Promise.resolve()).then(function () { saveQueue(); return { ok: true, synced: done }; });
  }

  function api(path, opts) {
    opts = opts || {};
    var base = (typeof BASE !== "undefined" ? BASE : "").replace(/\/$/, "");
    var url = base + path;
    var init = { method: opts.method || "GET", headers: { "Content-Type": "application/json" } };
    if (opts.body) init.body = JSON.stringify(opts.body);
    /* داخل التطبيق: نمرّ عبر الجسر الأصلي عشان مفيش مشاكل CORS */
    if (typeof AndroidBridge !== "undefined") {
      return bridgeGet(url).catch(function (e) {
        throw new Error("الروبوت على الكمبيوتر مش متاح: " + (e.message || ""));
      });
    }
    return fetch(url, init).then(function (r) { return r.json(); });
  }

  /* ---------------------- الواجهة ---------------------- */
  function renderSignals(target, signals) {
    if (!signals.length) { target.innerHTML = '<div class="empty">لا توجد إشارات — جرّب «مسح محلي»</div>'; return; }
    target.innerHTML = signals.map(function (s, idx) {
      var dir = s.direction === "BUY" ? "شراء" : "بيع";
      var cls = s.direction === "BUY" ? "g" : "r";
      var tools = (s.tools || []).map(function (t) { return '<span class="tag">' + t + "</span>"; }).join("");
      return '<div class="card" style="margin-bottom:11px">' +
        '<div style="display:flex;justify-content:space-between;align-items:center">' +
        "<b>" + (s.name_ar || s.ticker) + ' <span class="mini">' + s.ticker + "</span></b>" +
        '<span class="tag ' + cls + '">' + dir + "</span></div>" +
        '<div class="mini" style="margin-top:4px">' + (s.date || "") + " · درجة " + (s.score || 0).toFixed(2) +
        " · عائد/مخاطرة " + (s.rr || "—") + "</div>" +
        '<div class="msg">' + esc(formatSignal(s)) + "</div>" +
        '<div style="margin-top:7px">' + tools + "</div>" +
        '<div class="btnrow"><button class="act yes" onclick="LOCAL.approve(' + idx + ')">أوافق</button>' +
        '<button class="act no" onclick="LOCAL.reject(' + idx + ')">لا أوافق</button></div>' +
        "</div>";
    }).join("");
  }

  function esc(t) {
    return String(t === undefined || t === null ? "" : t)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  var LOCAL = {
    scanAll: scanAll,
    formatSignal: formatSignal,
    loadQueue: loadQueue,
    saveQueue: saveQueue,
    decide: decide,
    syncQueue: syncQueue,
    sendTelegram: sendTelegram,
    tgConfig: tgConfig,
    universe: UNIVERSE,
    state: state,
    approve: function (idx) {
      var s = state.signals[idx];
      if (!s) return;
      decide(s, "approve");
      var msg = formatSignal(s);
      sendTelegram(msg).then(function (r) {
        toast(r.ok ? "تمت الموافقة + الإرسال للتليجرام" : ("تمت الموافقة (تليجرام: " + (r.error || "فشل") + ")"));
        renderSignals(document.getElementById("local-signals"), state.signals);
      });
    },
    reject: function (idx) {
      var s = state.signals[idx];
      if (!s) return;
      decide(s, "reject");
      toast("تم الرفض — اتسجّل محليًا وبيروح للسيرفر لما يتاح");
      renderSignals(document.getElementById("local-signals"), state.signals);
    },
    runScan: function () {
      var box = document.getElementById("local-signals");
      var prog = document.getElementById("local-progress");
      box.innerHTML = '<div class="mini">جارٍ السحب والتحليل…</div>';
      state.signals = [];
      scanAll(false, function (done, total, ticker) {
        prog.textContent = "تم " + done + " / " + total + " سهم — " + ticker;
      }).then(function (signals) {
        prog.textContent = "آخر مسح: " + (state.lastScan || "") + " · " + signals.length + " إشارة · " +
          state.errors.length + " فشل";
        renderSignals(box, signals);
        if (signals.length) {
          var all = signals.map(function (s) { return formatSignal(s); }).join("\n\n———\n\n");
          sendTelegram(all).then(function (r) {
            if (r.ok) toast("تم إرسال الملخص للتليجرام");
          });
        }
      });
    },
    saveTg: function () {
      var t = (document.getElementById("tg-token") || {}).value || "";
      var c = (document.getElementById("tg-chat") || {}).value || "";
      localStorage.setItem("egx33_tg_token", t.trim());
      localStorage.setItem("egx33_tg_chat", c.trim());
      toast("تم حفظ بيانات التليجرام على الجهاز");
    },
    sync: function () {
      syncQueue().then(function (r) { toast("تمت مزامنة " + r.synced + " قرار مع السيرفر"); });
    }
  };

  window.LOCAL = LOCAL;
  window.__EGX33_LOCAL__ = LOCAL;
})();
