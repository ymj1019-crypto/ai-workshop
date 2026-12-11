/*!
 * 주도섹터 모닝 브리핑 — 독립 웹 버전 공용 로직 (SBCore)
 * 의존성 없는 순수 함수 모음. 브라우저에서는 window.SBCore,
 * Node.js에서는 require('../assets/core.js') 로 사용한다.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.SBCore = factory();
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  var SCHEMA_VERSION = 2;
  var APP_ID = "sector-briefing-web";
  var DEFAULT_CONFIG = { initialCash: 10000000, orderSize: 1000000 };
  var SEED_OPTIONS = [10000000, 30000000, 50000000, 100000000];
  var ORDER_SIZE_OPTIONS = [1000000, 3000000, 5000000, 10000000];

  /* 계좌별 포인트 색상 — 새 계좌는 아직 쓰지 않은 색을 먼저 받는다 */
  var PROFILE_COLORS = [
    "#2563eb", // 파랑
    "#0d9488", // 청록
    "#7c3aed", // 보라
    "#ea580c", // 주황
    "#db2777", // 자주
    "#0891b2", // 하늘
    "#65a30d", // 연두
    "#b45309"  // 갈색
  ];

  /* ---------- 숫자·표시 ---------- */

  function num(v) {
    if (typeof v === "number") return isFinite(v) ? v : 0;
    var s = String(v == null ? "" : v).replace(/[^0-9]/g, "");
    return s ? Number(s) : 0;
  }

  function int(v) {
    return Math.round(num(v));
  }

  function won(n) {
    var v = Number(n);
    if (!isFinite(v)) v = 0;
    return Math.round(v).toLocaleString("ko-KR") + "원";
  }

  function fmtNum(v) {
    var n = num(v);
    return n > 0 ? n.toLocaleString("ko-KR") : "";
  }

  /* 사용자가 직접 입력한 금액("20,000,000" 등) → 숫자 */
  function parseMoneyInput(v) {
    return int(v);
  }

  /* 숫자 → 입력칸에 다시 넣을 천자리 쉼표 문자열 */
  function formatMoneyInput(v) {
    return fmtNum(v);
  }

  function pct(v, digits) {
    var n = Number(v);
    if (!isFinite(n)) n = 0;
    return (n >= 0 ? "+" : "") + n.toFixed(digits == null ? 2 : digits) + "%";
  }

  /* KRX 통합 호가단위 (2023.1 개정 기준) */
  var TICKS = [
    [2000, 1],
    [5000, 5],
    [20000, 10],
    [50000, 50],
    [200000, 100],
    [500000, 500],
    [Infinity, 1000]
  ];

  function getKrxTick(price, dir) {
    var p = Number(price) || 0;
    if (p <= 0) return 1;
    for (var i = 0; i < TICKS.length; i += 1) {
      var limit = TICKS[i][0];
      var tick = TICKS[i][1];
      if (dir < 0 ? p <= limit : p < limit) return tick;
    }
    return 1000;
  }

  /* 지정가를 호가단위에 맞춰 정렬 (dir: 1 올림, -1 내림) */
  function alignToTick(price, dir) {
    var p = int(price);
    if (p <= 0) return 0;
    var tick = getKrxTick(p, dir);
    if (p % tick === 0) return p;
    return dir < 0 ? Math.max(tick, Math.floor(p / tick) * tick) : Math.ceil(p / tick) * tick;
  }

  function isValidCode(code) {
    return /^[0-9]{6}$/.test(String(code || "").trim());
  }

  function clamp(v, lo, hi) {
    var n = Number(v);
    if (!isFinite(n)) n = lo;
    return Math.min(hi, Math.max(lo, n));
  }

  /* ---------- 시세 정규화 ---------- */

  function quoteNumber(v) {
    if (typeof v === "number") return isFinite(v) && v > 0 ? Math.round(v) : 0;
    return num(v);
  }

  function quoteRatio(v) {
    if (typeof v === "number") return isFinite(v) ? v : 0;
    var n = parseFloat(String(v == null ? "" : v).replace(/[^0-9.+-]/g, ""));
    return isFinite(n) ? n : 0;
  }

  /* 네이버 폴링 프록시(app.py / cloudflare-worker) 응답 1건 → 표준 시세 */
  function normalizeQuote(raw, code, savedAt) {
    if (!raw) return null;
    var c = String(raw.code || code || "").trim();
    if (!isValidCode(c)) return null;
    var price = quoteNumber(raw.price);
    if (price <= 0) return null;
    return {
      code: c,
      name: String(raw.name || ""),
      price: price,
      diff: String(raw.diff == null ? "" : raw.diff),
      ratio: quoteRatio(raw.ratio),
      open: quoteNumber(raw.open),
      high: quoteNumber(raw.high),
      low: quoteNumber(raw.low),
      marketStatus: String(raw.marketStatus || ""),
      tradedAt: String(raw.tradedAt || ""),
      savedAt: savedAt || ""
    };
  }

  function normalizeQuoteMap(rawMap, savedAt) {
    var out = {};
    if (!rawMap || typeof rawMap !== "object") return out;
    Object.keys(rawMap).forEach(function (code) {
      var q = normalizeQuote(rawMap[code], code, savedAt);
      if (q) out[q.code] = q;
    });
    return out;
  }

  function pruneQuotes(quoteMap, maxAgeMs, nowMs) {
    var out = {};
    var now = Number(nowMs) || Date.now();
    var limit = Number(maxAgeMs) || 7 * 24 * 3600 * 1000;
    Object.keys(quoteMap || {}).forEach(function (code) {
      var q = quoteMap[code];
      if (!q || !(q.price > 0)) return;
      var at = Date.parse(q.savedAt || "");
      if (isFinite(at) && now - at > limit) return;
      out[code] = q;
    });
    return out;
  }

  /* ---------- 설정 ---------- */

  function sanitizeConfig(cfg) {
    var base = cfg && typeof cfg === "object" ? cfg : {};
    return {
      initialCash: clamp(int(base.initialCash) || DEFAULT_CONFIG.initialCash, 100000, 10000000000),
      orderSize: clamp(int(base.orderSize) || DEFAULT_CONFIG.orderSize, 10000, 1000000000)
    };
  }

  /* ---------- 계좌(가상잔고) 모델 ---------- */

  function makeId(prefix, nowMs, rand) {
    var t = Number(nowMs) || Date.now();
    var r = String(rand == null ? Math.random() : rand).replace(/[^0-9]/g, "").slice(0, 6);
    return prefix + "_" + t.toString(36) + r + Math.random().toString(36).slice(2, 5);
  }

  function isHexColor(v) {
    return /^#[0-9a-fA-F]{6}$/.test(String(v || ""));
  }

  function emptyProfile(name, nowMs, rand) {
    var now = new Date(Number(nowMs) || Date.now()).toISOString();
    return {
      id: makeId("p", nowMs, rand),
      name: String(name || "내 가상계좌").slice(0, 40),
      color: "",
      createdAt: now,
      updatedAt: now,
      config: sanitizeConfig(DEFAULT_CONFIG),
      positions: [],
      manualPrices: {}
    };
  }

  function emptyStore(name, nowMs, rand) {
    var p = emptyProfile(name, nowMs, rand);
    var store = {
      app: APP_ID,
      schemaVersion: SCHEMA_VERSION,
      activeProfileId: p.id,
      profiles: [p]
    };
    ensureProfileColors(store);
    return store;
  }

  function nextProfileColor(store) {
    var used = {};
    ((store && store.profiles) || []).forEach(function (p) {
      if (isHexColor(p.color)) used[String(p.color).toLowerCase()] = 1;
    });
    for (var i = 0; i < PROFILE_COLORS.length; i += 1) {
      if (!used[PROFILE_COLORS[i].toLowerCase()]) return PROFILE_COLORS[i];
    }
    var count = ((store && store.profiles) || []).length;
    return PROFILE_COLORS[count % PROFILE_COLORS.length];
  }

  /* 색이 없는 계좌(구 데이터 포함)에 겹치지 않는 포인트 색을 채운다 */
  function ensureProfileColors(store) {
    if (!store || !Array.isArray(store.profiles)) return store;
    var used = {};
    store.profiles.forEach(function (p) {
      if (isHexColor(p.color)) used[String(p.color).toLowerCase()] = 1;
    });
    store.profiles.forEach(function (p, i) {
      if (isHexColor(p.color)) {
        p.color = String(p.color).toLowerCase();
        return;
      }
      var pick = "";
      for (var k = 0; k < PROFILE_COLORS.length; k += 1) {
        var c = PROFILE_COLORS[(i + k) % PROFILE_COLORS.length];
        if (!used[c.toLowerCase()]) { pick = c; break; }
      }
      if (!pick) pick = PROFILE_COLORS[i % PROFILE_COLORS.length];
      p.color = pick;
      used[pick.toLowerCase()] = 1;
    });
    return store;
  }

  function profileColor(store, id) {
    var list = (store && store.profiles) || [];
    for (var i = 0; i < list.length; i += 1) {
      if (String(list[i].id) === String(id)) {
        return isHexColor(list[i].color) ? String(list[i].color).toLowerCase() : PROFILE_COLORS[i % PROFILE_COLORS.length];
      }
    }
    return PROFILE_COLORS[0];
  }

  function normalizePosition(raw, fallbackId) {
    if (!raw || typeof raw !== "object") return null;
    var code = String(raw.code || "").trim();
    if (!isValidCode(code)) return null;
    var qty = clamp(int(raw.qty), 0, 100000000);
    var entryPrice = clamp(int(raw.entryPrice), 0, 1000000000);
    if (entryPrice <= 0 || qty <= 0) return null;
    var amount = int(raw.amount) > 0 ? int(raw.amount) : entryPrice * qty;
    var status = raw.status === "closed" ? "closed" : "open";
    return {
      id: String(raw.id || fallbackId || makeId("t", Date.now())).replace(/[^A-Za-z0-9_-]/g, "").slice(0, 60) || makeId("t", Date.now()),
      date: String(raw.date || "").slice(0, 10),
      code: code,
      name: String(raw.name || code).slice(0, 60),
      sector: String(raw.sector || "").slice(0, 120),
      entryPrice: entryPrice,
      currentPrice: clamp(int(raw.currentPrice) || entryPrice, 0, 1000000000),
      qty: qty,
      amount: amount,
      status: status,
      exitPrice: status === "closed" ? clamp(int(raw.exitPrice), 0, 1000000000) : 0,
      exitAmount: status === "closed" ? clamp(int(raw.exitAmount), 0, 100000000000) : 0,
      boughtAt: String(raw.boughtAt || ""),
      closedAt: String(raw.closedAt || "")
    };
  }

  function normalizeProfile(raw, nowMs, rand) {
    if (!raw || typeof raw !== "object") return null;
    var base = emptyProfile(raw.name, nowMs, rand);
    var positions = [];
    (Array.isArray(raw.positions) ? raw.positions : []).forEach(function (p, i) {
      var n = normalizePosition(p, base.id + "_t" + i);
      if (n) positions.push(n);
    });
    var manual = {};
    if (raw.manualPrices && typeof raw.manualPrices === "object") {
      Object.keys(raw.manualPrices).forEach(function (code) {
        if (isValidCode(code) && int(raw.manualPrices[code]) > 0) {
          manual[code] = int(raw.manualPrices[code]);
        }
      });
    }
    return {
      id: String(raw.id || base.id).replace(/[^A-Za-z0-9_-]/g, "").slice(0, 60) || base.id,
      name: String(raw.name || base.name).slice(0, 40),
      color: isHexColor(raw.color) ? String(raw.color).toLowerCase() : "",
      createdAt: String(raw.createdAt || base.createdAt),
      updatedAt: String(raw.updatedAt || base.updatedAt),
      config: sanitizeConfig(raw.config),
      positions: positions,
      manualPrices: manual
    };
  }

  /*
   * 어떤 형태로 저장돼 있든 안전하게 현재 스키마로 변환한다.
   * - v2: {app, schemaVersion, activeProfileId, profiles[]}
   * - v1(미니앱 서버 응답 형태): {config, positions[]}
   * - 프로필 하나만 저장된 형태: {config, positions}
   */
  function migrateStore(raw, nowMs, rand) {
    var warnings = [];
    var store = null;
    if (raw && typeof raw === "object") {
      if (Array.isArray(raw.profiles)) {
        var profiles = [];
        raw.profiles.forEach(function (p) {
          var n = normalizeProfile(p, nowMs, rand);
          if (n) profiles.push(n);
        });
        if (profiles.length) {
          var activeId = String(raw.activeProfileId || "");
          if (!profiles.some(function (p) { return p.id === activeId; })) {
            activeId = profiles[0].id;
            warnings.push("active_profile_reset");
          }
          store = {
            app: APP_ID,
            schemaVersion: SCHEMA_VERSION,
            activeProfileId: activeId,
            profiles: profiles
          };
          if (raw.schemaVersion !== SCHEMA_VERSION) warnings.push("schema_upgraded");
        }
      }
      if (!store && (raw.config || raw.positions)) {
        var legacy = normalizeProfile(
          { id: makeId("p", nowMs, rand), name: "내 가상계좌", config: raw.config, positions: raw.positions },
          nowMs,
          rand
        );
        store = {
          app: APP_ID,
          schemaVersion: SCHEMA_VERSION,
          activeProfileId: legacy.id,
          profiles: [legacy]
        };
        warnings.push("legacy_converted");
      }
    }
    if (!store) {
      store = emptyStore("내 가상계좌", nowMs, rand);
      if (raw != null) warnings.push("empty_store_recovered");
    }
    ensureProfileColors(store);
    return { store: store, warnings: warnings };
  }

  function activeProfile(store) {
    if (!store || !Array.isArray(store.profiles) || !store.profiles.length) return null;
    var id = store.activeProfileId;
    for (var i = 0; i < store.profiles.length; i += 1) {
      if (store.profiles[i].id === id) return store.profiles[i];
    }
    return store.profiles[0];
  }

  function touch(profile, nowMs) {
    if (profile) profile.updatedAt = new Date(Number(nowMs) || Date.now()).toISOString();
    return profile;
  }

  function addProfile(store, name, nowMs, rand) {
    var p = emptyProfile(name || "새 가상계좌", nowMs, rand);
    p.color = nextProfileColor(store);
    store.profiles.push(p);
    store.activeProfileId = p.id;
    return p;
  }

  function renameProfile(store, id, name) {
    var p = null;
    (store.profiles || []).forEach(function (x) { if (x.id === id) p = x; });
    if (!p) return false;
    p.name = String(name || "").trim().slice(0, 40) || p.name;
    return true;
  }

  function selectProfile(store, id) {
    if (!store || !(store.profiles || []).some(function (p) { return p.id === id; })) return false;
    store.activeProfileId = id;
    return true;
  }

  function deleteProfile(store, id, nowMs) {
    var list = (store.profiles || []).filter(function (p) { return p.id !== id; });
    if (!list.length) return false; // 최소 1개 프로필 유지
    if (list.length === store.profiles.length) return false;
    store.profiles = list;
    if (!list.some(function (p) { return p.id === store.activeProfileId; })) {
      store.activeProfileId = list[0].id;
    }
    return true;
  }

  function positionById(profile, id) {
    if (!profile) return null;
    var list = profile.positions || [];
    for (var i = 0; i < list.length; i += 1) {
      if (String(list[i].id) === String(id)) return list[i];
    }
    return null;
  }

  function openPosition(profile, date, code) {
    if (!profile) return null;
    var list = profile.positions || [];
    for (var i = 0; i < list.length; i += 1) {
      var p = list[i];
      if (p.status === "open" && p.code === code && (!date || p.date === date)) return p;
    }
    return null;
  }

  /* 현재가 우선순위: 연결 시세 → 저장된 마지막 시세 → 수동 입력가 → 매입 단가 */
  function resolvePrice(profile, quotes, code) {
    var q = quotes && quotes[code];
    if (q && q.price > 0) return { price: q.price, source: "quote", at: q.savedAt || "" };
    var mp = profile && profile.manualPrices ? profile.manualPrices[code] : 0;
    if (mp > 0) return { price: mp, source: "manual", at: "" };
    return { price: 0, source: "none", at: "" };
  }

  function positionPrice(profile, quotes, pos) {
    var r = resolvePrice(profile, quotes, pos.code);
    if (r.price > 0) return r;
    return { price: pos.currentPrice || pos.entryPrice, source: "entry", at: "" };
  }

  /* ---------- 잔고 계산 ---------- */

  function summary(profile, quotes) {
    var cfg = sanitizeConfig(profile && profile.config);
    var all = (profile && profile.positions) || [];
    var usedCash = 0;
    var openEval = 0;
    var realizedPnl = 0;
    var closedWins = 0;
    var closedCount = 0;
    var openList = [];
    var closedList = [];
    var liveCount = 0;

    all.forEach(function (p) {
      if (p.status === "closed") {
        closedList.push(p);
        var pnl = (p.exitAmount || 0) - p.amount;
        realizedPnl += pnl;
        closedCount += 1;
        if (pnl > 0) closedWins += 1;
        return;
      }
      openList.push(p);
      usedCash += p.amount;
      var pr = positionPrice(profile, quotes, p);
      if (pr.source === "quote" || pr.source === "manual") liveCount += 1;
      var cur = pr.price > 0 ? pr.price : p.entryPrice;
      openEval += p.qty > 0 ? p.qty * cur : p.amount;
    });

    var cash = cfg.initialCash - usedCash + realizedPnl;
    var totalAsset = cash + openEval;
    var totalPnl = totalAsset - cfg.initialCash;
    var totalRetPct = cfg.initialCash > 0 ? (totalPnl / cfg.initialCash) * 100 : 0;

    return {
      cfg: cfg,
      cash: cash,
      usedCash: usedCash,
      openEval: openEval,
      totalAsset: totalAsset,
      totalPnl: totalPnl,
      totalRetPct: totalRetPct,
      realizedPnl: realizedPnl,
      closedWins: closedWins,
      closedCount: closedCount,
      hitRate: closedCount > 0 ? Math.round((closedWins / closedCount) * 100) : null,
      openList: openList,
      closedList: closedList,
      liveCount: liveCount
    };
  }

  /* ---------- 주문 ---------- */

  function addBuy(profile, order, nowMs) {
    if (!profile) return { ok: false, error: "no_profile", message: "가상계좌를 찾을 수 없습니다." };
    var code = String((order && order.code) || "").trim();
    if (!isValidCode(code)) return { ok: false, error: "invalid_code", message: "종목 코드가 올바르지 않습니다." };
    var price = int(order.entryPrice);
    var qty = int(order.qty);
    if (price <= 0) return { ok: false, error: "invalid_price", message: "매수 지정가를 입력해 주세요." };
    if (qty <= 0) return { ok: false, error: "invalid_qty", message: "매수 수량은 1주 이상이어야 합니다." };
    var amount = price * qty;
    var acc = summary(profile, order.quotes || {});
    if (amount > acc.cash) {
      return {
        ok: false,
        error: "insufficient_cash",
        message: "주문 금액 " + won(amount) + "이(가) 가용 잔고 " + won(acc.cash) + "를 넘습니다."
      };
    }
    var now = new Date(Number(nowMs) || Date.now()).toISOString();
    var date = String(order.date || "").slice(0, 10) || now.slice(0, 10);
    var existing = openPosition(profile, date, code);
    if (existing) {
      var newQty = existing.qty + qty;
      var newAmount = existing.amount + amount;
      existing.qty = newQty;
      existing.amount = newAmount;
      existing.entryPrice = Math.round(newAmount / newQty);
      existing.currentPrice = int(order.currentPrice) > 0 ? int(order.currentPrice) : existing.entryPrice;
    } else {
      profile.positions.push({
        id: makeId("t", nowMs),
        date: date,
        code: code,
        name: String(order.name || code).slice(0, 60),
        sector: String(order.sector || "").slice(0, 120),
        entryPrice: price,
        currentPrice: int(order.currentPrice) > 0 ? int(order.currentPrice) : price,
        qty: qty,
        amount: amount,
        status: "open",
        exitPrice: 0,
        exitAmount: 0,
        boughtAt: now,
        closedAt: ""
      });
    }
    if (int(order.currentPrice) > 0 && profile.manualPrices) {
      profile.manualPrices[code] = int(order.currentPrice);
    }
    touch(profile, nowMs);
    return { ok: true, amount: amount, qty: qty, price: price, merged: !!existing };
  }

  function setManualPrice(profile, code, price, nowMs) {
    if (!profile) return { ok: false, error: "no_profile" };
    if (!isValidCode(code)) return { ok: false, error: "invalid_code" };
    var p = int(price);
    if (p <= 0) return { ok: false, error: "invalid_price" };
    profile.manualPrices[code] = p;
    (profile.positions || []).forEach(function (pos) {
      if (pos.code === code && pos.status === "open") pos.currentPrice = p;
    });
    touch(profile, nowMs);
    return { ok: true, price: p };
  }

  function closePosition(profile, posId, exitPrice, nowMs) {
    if (!profile) return { ok: false, error: "no_profile" };
    var pos = positionById(profile, posId);
    if (!pos || pos.status !== "open") return { ok: false, error: "not_found" };
    var px = int(exitPrice);
    if (px <= 0) px = pos.currentPrice > 0 ? pos.currentPrice : pos.entryPrice;
    if (px <= 0) return { ok: false, error: "invalid_price" };
    var now = new Date(Number(nowMs) || Date.now()).toISOString();
    pos.status = "closed";
    pos.exitPrice = px;
    pos.exitAmount = pos.qty * px;
    pos.closedAt = now;
    pos.currentPrice = px;
    touch(profile, nowMs);
    return { ok: true, pnl: pos.exitAmount - pos.amount, exitPrice: px };
  }

  function resetPositions(profile, nowMs) {
    if (!profile) return { ok: false, error: "no_profile" };
    profile.positions = [];
    profile.manualPrices = {};
    touch(profile, nowMs);
    return { ok: true };
  }

  /* ---------- 백업 · 복원 ---------- */

  function exportStore(store, profileId, nowMs) {
    var payload = {
      app: APP_ID,
      schemaVersion: SCHEMA_VERSION,
      exportedAt: new Date(Number(nowMs) || Date.now()).toISOString(),
      store: store
    };
    if (profileId) payload.profileId = profileId;
    return payload;
  }

  function exportFileName(profileName, nowMs) {
    var d = new Date(Number(nowMs) || Date.now());
    var stamp = d.getFullYear() + String(d.getMonth() + 1).padStart(2, "0") + String(d.getDate()).padStart(2, "0");
    var safe = String(profileName || "account").replace(/[^0-9A-Za-z가-힣_-]/g, "").slice(0, 20) || "account";
    return "sector-briefing-" + safe + "-" + stamp + ".json";
  }

  /*
   * 내보낸 파일 또는 붙여넣은 JSON 문자열 → {ok, store} / {ok:false, error}
   * 다른 사람의 백업을 가져올 수도 있으므로 store 전체를 새로 만든다.
   */
  function importStore(input, nowMs, rand) {
    var raw = input;
    if (typeof input === "string") {
      try {
        raw = JSON.parse(input);
      } catch (e) {
        return { ok: false, error: "invalid_json", message: "내역 파일을 읽을 수 없습니다." };
      }
    }
    if (!raw || typeof raw !== "object") {
      return { ok: false, error: "invalid_payload", message: "가상계좌 데이터가 아닙니다." };
    }
    if (raw.app && raw.app !== APP_ID) {
      return { ok: false, error: "wrong_app", message: "다른 앱의 백업 파일입니다. (" + String(raw.app).slice(0, 40) + ")" };
    }
    var candidate = raw.store && typeof raw.store === "object" ? raw.store : raw;
    var migrated = migrateStore(candidate, nowMs, rand);
    var profileCount = migrated.store.profiles.length;
    var positionCount = 0;
    migrated.store.profiles.forEach(function (p) { positionCount += p.positions.length; });
    if (!profileCount) {
      return { ok: false, error: "empty", message: "가져올 가상계좌가 없습니다." };
    }
    return {
      ok: true,
      store: migrated.store,
      profileId: raw.profileId || "",
      warnings: migrated.warnings,
      stats: { profiles: profileCount, positions: positionCount }
    };
  }

  /* ---------- 프록시(Cloudflare Worker) ---------- */

  function normalizeProxyUrl(input) {
    var raw = String(input == null ? "" : input).trim();
    if (!raw) return { ok: false, url: "", error: "empty" };
    if (!/^https?:\/\//i.test(raw)) raw = "https://" + raw;
    var u;
    try {
      u = new URL(raw);
    } catch (e) {
      return { ok: false, url: "", error: "invalid" };
    }
    var host = u.hostname.toLowerCase();
    var isLocal = host === "localhost" || host === "127.0.0.1" || host === "[::1]";
    if (u.protocol !== "https:" && !(u.protocol === "http:" && isLocal)) {
      return { ok: false, url: "", error: "insecure" };
    }
    var path = u.pathname.replace(/\/+$/, "");
    path = path.replace(/\/(quotes|search|health)$/i, "");
    return { ok: true, url: u.origin + (path === "/" ? "" : path), error: "" };
  }

  function buildQuoteUrl(base, codes) {
    var clean = [];
    var seen = {};
    (Array.isArray(codes) ? codes : []).forEach(function (c) {
      var code = String(c || "").trim();
      if (!isValidCode(code) || seen[code]) return;
      seen[code] = 1;
      clean.push(code);
    });
    if (!clean.length) return "";
    if (clean.length > 60) clean = clean.slice(0, 60);
    return String(base).replace(/\/+$/, "") + "/quotes?codes=" + clean.join(",");
  }

  function buildSearchUrl(base, q) {
    var query = String(q == null ? "" : q).trim().slice(0, 40);
    if (!query) return "";
    return String(base).replace(/\/+$/, "") + "/search?q=" + encodeURIComponent(query);
  }

  function buildHealthUrl(base) {
    return String(base).replace(/\/+$/, "") + "/health";
  }

  /* ---------- 날짜 표시 ---------- */

  var WEEKDAYS = ["일", "월", "화", "수", "목", "금", "토"];

  function kstParts(iso) {
    if (!iso) return null;
    var d = new Date(iso);
    if (!isFinite(d.getTime())) return null;
    return d;
  }

  function formatDateTime(iso) {
    var d = kstParts(iso);
    if (!d) return "";
    return (
      d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0") +
      " " + String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0")
    );
  }

  function formatClock(iso) {
    var d = kstParts(iso);
    if (!d) return "";
    return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0") + ":" + String(d.getSeconds()).padStart(2, "0");
  }

  function formatKoreanDate(dateStr) {
    var d = kstParts(dateStr + "T00:00:00");
    if (!d) return String(dateStr || "");
    return dateStr + "(" + WEEKDAYS[d.getDay()] + ")";
  }

  function ageText(iso, nowMs) {
    var d = kstParts(iso);
    if (!d) return "";
    var diff = Math.max(0, (Number(nowMs) || Date.now()) - d.getTime());
    var min = Math.floor(diff / 60000);
    if (min < 1) return "방금";
    if (min < 60) return min + "분 전";
    var hour = Math.floor(min / 60);
    if (hour < 24) return hour + "시간 전";
    return Math.floor(hour / 24) + "일 전";
  }

  /* ---------- 기타 ---------- */

  function uniqueCodes(briefings, positions) {
    var seen = {};
    var out = [];
    function add(code) {
      if (!isValidCode(code) || seen[code]) return;
      seen[code] = 1;
      out.push(code);
    }
    (briefings || []).forEach(function (b) {
      (b.sectors || []).forEach(function (s) {
        if (s.lead) add(s.lead.code);
        (s.peers || []).forEach(function (p) { add(p.code); });
      });
    });
    (positions || []).forEach(function (p) { add(p.code); });
    return out;
  }

  return {
    SCHEMA_VERSION: SCHEMA_VERSION,
    APP_ID: APP_ID,
    DEFAULT_CONFIG: DEFAULT_CONFIG,
    SEED_OPTIONS: SEED_OPTIONS,
    ORDER_SIZE_OPTIONS: ORDER_SIZE_OPTIONS,
    PROFILE_COLORS: PROFILE_COLORS,
    num: num,
    int: int,
    parseMoneyInput: parseMoneyInput,
    formatMoneyInput: formatMoneyInput,
    won: won,
    fmtNum: fmtNum,
    pct: pct,
    getKrxTick: getKrxTick,
    alignToTick: alignToTick,
    isValidCode: isValidCode,
    clamp: clamp,
    normalizeQuote: normalizeQuote,
    normalizeQuoteMap: normalizeQuoteMap,
    pruneQuotes: pruneQuotes,
    sanitizeConfig: sanitizeConfig,
    emptyProfile: emptyProfile,
    emptyStore: emptyStore,
    isHexColor: isHexColor,
    ensureProfileColors: ensureProfileColors,
    nextProfileColor: nextProfileColor,
    profileColor: profileColor,
    normalizePosition: normalizePosition,
    migrateStore: migrateStore,
    activeProfile: activeProfile,
    addProfile: addProfile,
    renameProfile: renameProfile,
    selectProfile: selectProfile,
    deleteProfile: deleteProfile,
    positionById: positionById,
    openPosition: openPosition,
    resolvePrice: resolvePrice,
    positionPrice: positionPrice,
    summary: summary,
    addBuy: addBuy,
    setManualPrice: setManualPrice,
    closePosition: closePosition,
    resetPositions: resetPositions,
    exportStore: exportStore,
    exportFileName: exportFileName,
    importStore: importStore,
    normalizeProxyUrl: normalizeProxyUrl,
    buildQuoteUrl: buildQuoteUrl,
    buildSearchUrl: buildSearchUrl,
    buildHealthUrl: buildHealthUrl,
    formatDateTime: formatDateTime,
    formatClock: formatClock,
    formatKoreanDate: formatKoreanDate,
    ageText: ageText,
    uniqueCodes: uniqueCodes
  };
});
