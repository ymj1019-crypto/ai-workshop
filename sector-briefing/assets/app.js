/*!
 * 주도섹터 모닝 브리핑 — 독립 웹 버전 (GitHub Pages)
 * - 피클 미니앱 브리지 없이 일반 브라우저에서 완전 동작
 * - 가상잔고는 브라우저 localStorage(계좌별 분리) + 내역 파일 백업
 * - 실시간 시세는 사용자가 설정에서 연결한 시세 주소 사용, 미연결 시 기준가 fallback
 */
(function () {
  "use strict";

  var C = window.SBCore;
  var STORE_KEY = "sbw.store.v2";
  var SETTINGS_KEY = "sbw.settings.v2";
  var QUOTES_KEY = "sbw.quotes.v1";
  var QUOTE_TTL_MS = 20000;        // 이 시간 안에 받은 시세는 재요청하지 않는다
  var QUOTE_KEEP_MS = 7 * 24 * 3600 * 1000; // 저장 시세 보관 기간
  var REQUEST_TIMEOUT_MS = 8000;

  var state = {
    briefings: [],
    activeDate: "",
    activeTab: "top5",
    store: null,
    profile: null,
    settings: { proxyUrl: "", lastDate: "", lastTab: "" },
    quotes: {},
    quotesSavedAt: "",
    quoteStatus: "idle", // idle | live | failed | offline
    quoteError: "",
    lastFetchAt: 0,
    loading: true,
    dataNote: "",
    modalItem: null,
    searchItems: [],
    storageWarning: ""
  };

  /* ---------------- 유틸 ---------------- */

  function $(id) { return document.getElementById(id); }

  function esc(v) {
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function safeStorage() {
    try {
      var k = "__sbw_probe__";
      window.localStorage.setItem(k, "1");
      window.localStorage.removeItem(k);
      return window.localStorage;
    } catch (e) {
      return null;
    }
  }

  var LS = safeStorage();

  function readJSON(key) {
    if (!LS) return null;
    try {
      var raw = LS.getItem(key);
      if (!raw) return null;
      return JSON.parse(raw);
    } catch (e) {
      try { LS.setItem(key + ".broken." + Date.now(), LS.getItem(key) || ""); } catch (e2) {}
      try { LS.removeItem(key); } catch (e3) {}
      state.storageWarning = "저장된 데이터를 읽지 못해 새로 시작했습니다. (이전 값은 브라우저에 따로 보관)";
      return null;
    }
  }

  function writeJSON(key, value) {
    if (!LS) {
      state.storageWarning = "이 브라우저에서는 저장 공간을 쓸 수 없어 새로고침하면 잔고가 사라집니다. (시크릿 모드일 수 있어요)";
      renderBanner();
      return false;
    }
    try {
      LS.setItem(key, JSON.stringify(value));
      return true;
    } catch (e) {
      state.storageWarning = "저장 공간이 가득 찼습니다. 설정에서 내역을 파일로 저장한 뒤 정리해 주세요.";
      renderBanner();
      return false;
    }
  }

  function toast(msg) {
    var el = $("toast");
    if (!el) return;
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { el.classList.add("hidden"); }, 2600);
  }

  function nowISO() { return new Date().toISOString(); }

  /* ---------------- 부팅 ---------------- */

  function boot() {
    loadSettings();
    loadStore();
    loadQuotes();
    bindStaticEvents();
    loadBriefingData();
  }

  function loadSettings() {
    var raw = readJSON(SETTINGS_KEY) || {};
    var proxy = C.normalizeProxyUrl(raw.proxyUrl || "");
    state.settings = {
      proxyUrl: proxy.ok ? proxy.url : "",
      lastDate: String(raw.lastDate || ""),
      lastTab: String(raw.lastTab || "")
    };
    // 주소 파라미터(proxy)로 시세 연결 주소를 넘길 수도 있다
    var params = new URLSearchParams(window.location.search);
    var fromParam = params.get("proxy") || params.get("worker") || "";
    if (fromParam) {
      var p = C.normalizeProxyUrl(fromParam);
      if (p.ok) {
        state.settings.proxyUrl = p.url;
        writeJSON(SETTINGS_KEY, state.settings);
      }
    }
    if (state.settings.proxyUrl) state.quoteStatus = "idle";
    else state.quoteStatus = "offline";
  }

  function saveSettings() {
    writeJSON(SETTINGS_KEY, state.settings);
  }

  function loadStore() {
    var raw = readJSON(STORE_KEY);
    var migrated = C.migrateStore(raw, Date.now());
    if (raw != null && migrated.warnings.indexOf("legacy_converted") >= 0) {
      state.storageWarning = "이전 형식의 가상잔고를 새 형식으로 옮겼습니다.";
    }
    if (raw != null && migrated.warnings.indexOf("empty_store_recovered") >= 0) {
      state.storageWarning = "가상잔고 데이터가 비어 있어 새 계좌를 만들었습니다.";
    }
    state.store = migrated.store;
    state.profile = C.activeProfile(state.store);
    persistStore();
  }

  function persistStore() {
    if (!state.store) return;
    writeJSON(STORE_KEY, state.store);
  }

  function loadQuotes() {
    var raw = readJSON(QUOTES_KEY) || {};
    state.quotes = C.pruneQuotes(C.normalizeQuoteMap(raw.quotes || {}, ""), QUOTE_KEEP_MS, Date.now());
    state.quotesSavedAt = String(raw.savedAt || "");
  }

  function saveQuotes() {
    writeJSON(QUOTES_KEY, { savedAt: state.quotesSavedAt, quotes: state.quotes });
  }

  /* ---------------- 브리핑 데이터 ---------------- */

  function validBriefing(b) {
    return !!(b && typeof b === "object" && /^\d{4}-\d{2}-\d{2}$/.test(String(b.date || "")) && Array.isArray(b.sectors) && b.sectors.length);
  }

  function sanitizeBriefing(b) {
    var out = {
      date: String(b.date),
      label: String(b.label || C.formatKoreanDate(b.date)),
      cutoff: String(b.cutoff || ""),
      mood: String(b.mood || ""),
      moodClass: /^badge-(pos|neg|neu|warn)$/.test(b.moodClass) ? b.moodClass : "badge-warn",
      overview: String(b.overview || ""),
      indices: Array.isArray(b.indices) ? b.indices : [],
      sectors: [],
      news: Array.isArray(b.news) ? b.news : []
    };
    (b.sectors || []).forEach(function (s) {
      if (!s || !s.lead || !C.isValidCode(s.lead.code)) return;
      out.sectors.push({
        rank: Number(s.rank) || out.sectors.length + 1,
        name: String(s.name || ""),
        sentiment: String(s.sentiment || ""),
        sentimentCls: /^badge-(pos|neg|neu|warn)$/.test(s.sentimentCls) ? s.sentimentCls : "badge-neu",
        thesis: String(s.thesis || ""),
        lead: s.lead,
        peers: Array.isArray(s.peers) ? s.peers.filter(function (p) { return p && C.isValidCode(p.code); }) : [],
        links: Array.isArray(s.links) ? s.links.filter(function (l) { return l && /^https?:\/\//.test(String(l.url || "")); }) : []
      });
    });
    return out;
  }

  function applyPayload(payload, source) {
    var list = payload && Array.isArray(payload.briefings) ? payload.briefings : null;
    if (!list) throw new Error("briefings 배열이 없습니다");
    var items = list.filter(validBriefing).map(sanitizeBriefing).filter(function (b) { return b.sectors.length; });
    if (!items.length) throw new Error("유효한 브리핑이 없습니다");
    items.sort(function (a, b) { return a.date < b.date ? 1 : a.date > b.date ? -1 : 0; });
    state.briefings = items;
    var wanted = state.settings.lastDate || (payload && payload.defaultDate) || "";
    state.activeDate = items.some(function (b) { return b.date === wanted; }) ? wanted : items[0].date;
    state.activeTab = ["top5", "summary", "news", "picks"].indexOf(state.settings.lastTab) >= 0 ? state.settings.lastTab : "top5";
    state.loading = false;
    state.dataNote = source === "fallback" ? "내장 데이터로 표시 중 (data/briefing.json을 불러오지 못했습니다)" : "";
    renderAll();
    if (state.settings.proxyUrl) refreshQuotes({ silent: true });
  }

  function loadBriefingData() {
    var fetchOnce = function (url) {
      return fetch(url, { cache: "no-store" }).then(function (res) {
        if (!res.ok) throw new Error("HTTP " + res.status);
        return res.json();
      });
    };
    var sources = ["data/briefing.json?ts=" + Date.now()];
    var params = new URLSearchParams(window.location.search);
    if (params.get("data")) sources.unshift(String(params.get("data")));

    var idx = 0;
    function next(err) {
      if (idx >= sources.length) {
        if (window.BRIEFING_DATA) {
          try {
            applyPayload(window.BRIEFING_DATA, "fallback");
            return;
          } catch (e2) { err = e2; }
        }
        state.loading = false;
        renderAll();
        toast("브리핑 데이터를 불러오지 못했습니다. " + (err && err.message ? err.message : ""));
        return;
      }
      var url = sources[idx];
      idx += 1;
      fetchOnce(url).then(function (json) { applyPayload(json, "network"); }).catch(next);
    }
    next(null);
  }

  /* ---------------- 실시간 시세 연결 ---------------- */

  function quoteMode() {
    if (!state.settings.proxyUrl) return "offline";
    if (state.quoteStatus === "live") return "live";
    if (
      state.quoteStatus === "loading" ||
      state.quoteStatus === "idle" ||
      state.quoteStatus === "stale"
    ) {
      return hasStoredQuotes() ? "stale" : "idle";
    }
    if (hasStoredQuotes()) return "stale";
    return "failed";
  }

  function hasStoredQuotes() {
    return Object.keys(state.quotes).length > 0;
  }

  function fetchWithTimeout(url) {
    var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = setTimeout(function () { if (ctrl) ctrl.abort(); }, REQUEST_TIMEOUT_MS);
    return fetch(url, { cache: "no-store", signal: ctrl ? ctrl.signal : undefined })
      .then(function (res) {
        clearTimeout(timer);
        if (!res.ok) throw new Error("HTTP " + res.status);
        return res.json();
      })
      .catch(function (e) {
        clearTimeout(timer);
        throw e;
      });
  }

  function refreshQuotes(opts) {
    var options = opts || {};
    var codes = C.uniqueCodes(state.briefings, state.profile ? state.profile.positions : []);
    if (options.extraCodes && options.extraCodes.length) codes = C.uniqueCodes([], codes.concat(options.extraCodes));
    if (!state.settings.proxyUrl) {
      state.quoteStatus = "offline";
      renderQuoteStatus();
      if (!options.silent) toast("실시간 시세가 연결되어 있지 않아요. 설정의 고급 연결 설정에서 주소를 넣어 주세요.");
      return Promise.resolve(false);
    }
    if (!codes.length) return Promise.resolve(false);
    if (!options.force && Date.now() - state.lastFetchAt < QUOTE_TTL_MS && state.quoteStatus === "live") {
      return Promise.resolve(true);
    }
    var url = C.buildQuoteUrl(state.settings.proxyUrl, codes);
    state.quoteStatus = "loading";
    renderQuoteStatus();
    return fetchWithTimeout(url)
      .then(function (json) {
        if (!json || json.ok === false) throw new Error((json && json.error) || "시세 응답 오류");
        var savedAt = nowISO();
        var incoming = C.normalizeQuoteMap(json.quotes || {}, savedAt);
        var count = 0;
        Object.keys(incoming).forEach(function (code) {
          state.quotes[code] = incoming[code];
          count += 1;
        });
        state.lastFetchAt = Date.now();
        if (count > 0) {
          state.quotesSavedAt = savedAt;
          state.quoteStatus = "live";
          state.quoteError = "";
          saveQuotes();
        } else {
          state.quoteStatus = "failed";
          state.quoteError = "시세를 받지 못했습니다.";
        }
        renderAll();
        return count > 0;
      })
      .catch(function (e) {
        state.quoteStatus = "failed";
        state.quoteError = describeFetchError(e);
        renderQuoteStatus();
        renderAll();
        return false;
      });
  }

  function describeFetchError(e) {
    var msg = String((e && e.message) || e || "");
    if (/abort/i.test(msg)) return "응답 시간 초과 (" + Math.round(REQUEST_TIMEOUT_MS / 1000) + "초)";
    if (/Failed to fetch|NetworkError|Load failed/i.test(msg)) return "실시간 시세에 연결할 수 없습니다 (주소와 연결 상태 확인)";
    return msg || "알 수 없는 오류";
  }

  function searchStocks(q) {
    if (!state.settings.proxyUrl) return Promise.resolve({ ok: false, reason: "offline", items: [] });
    var url = C.buildSearchUrl(state.settings.proxyUrl, q);
    if (!url) return Promise.resolve({ ok: false, reason: "empty", items: [] });
    return fetchWithTimeout(url)
      .then(function (json) {
        var items = (json && Array.isArray(json.items) ? json.items : []).filter(function (it) {
          return it && C.isValidCode(it.code);
        }).slice(0, 10);
        return { ok: true, items: items };
      })
      .catch(function (e) {
        return { ok: false, reason: "error", error: describeFetchError(e), items: [] };
      });
  }

  function testProxy(url) {
    var norm = C.normalizeProxyUrl(url);
    if (!norm.ok) {
      return Promise.resolve({ ok: false, message: norm.error === "insecure" ? "https로 시작하는 주소만 쓸 수 있어요." : "주소 형식이 올바르지 않습니다." });
    }
    var health = C.buildHealthUrl(norm.url);
    var started = Date.now();
    return fetchWithTimeout(health)
      .then(function (json) {
        if (!json || json.ok !== true) throw new Error("연결 확인 응답이 올바르지 않습니다");
        var ms = Date.now() - started;
        return fetchWithTimeout(C.buildQuoteUrl(norm.url, ["005930"]))
          .then(function (q) {
            var quote = q && q.quotes && q.quotes["005930"];
            if (!quote || !(quote.price > 0)) throw new Error("시세가 비어 있습니다 (장 마감일 수 있어요)");
            return { ok: true, url: norm.url, ms: ms, sample: quote };
          })
          .catch(function (e) {
            return { ok: false, message: "연결은 됐지만 시세를 받지 못했습니다: " + describeFetchError(e) };
          });
      })
      .catch(function (e) {
        return { ok: false, message: "연결하지 못했습니다: " + describeFetchError(e) };
      });
  }

  /* ---------------- 가격 표시 로직 ---------------- */

  function priceFor(code, baseItem) {
    var q = state.quotes[code];
    if (q && q.price > 0) {
      return {
        price: q.price,
        priceText: C.won(q.price),
        chg: C.pct(q.ratio),
        chgCls: q.ratio > 0 ? "pos" : q.ratio < 0 ? "neg" : "neu",
        note: (q.open ? "시가 " + C.fmtNum(q.open) + " · 고 " + C.fmtNum(q.high) + " · 저 " + C.fmtNum(q.low) + " | " : "") + String((baseItem && baseItem.note) || ""),
        source: state.quoteStatus === "live" ? "live" : "saved",
        at: q.savedAt,
        manual: false
      };
    }
    var mp = state.profile && state.profile.manualPrices ? state.profile.manualPrices[code] : 0;
    if (mp > 0) {
      return {
        price: mp,
        priceText: C.won(mp),
        chg: "수동 입력가",
        chgCls: "neu",
        note: "직접 입력한 시세 | " + String((baseItem && baseItem.note) || ""),
        source: "manual",
        at: "",
        manual: true
      };
    }
    return {
      price: (baseItem && baseItem.numPrice) || 0,
      priceText: String((baseItem && baseItem.price) || "-"),
      chg: String((baseItem && baseItem.chg) || ""),
      chgCls: String((baseItem && baseItem.chgCls) || "neu"),
      note: String((baseItem && baseItem.note) || ""),
      source: "base",
      at: "",
      manual: true
    };
  }

  function sourceTag(info) {
    if (info.source === "live") return '<span class="src-tag src-live">실시간</span>';
    if (info.source === "saved") return '<span class="src-tag src-saved">저장 시세 ' + esc(C.formatDateTime(info.at)) + "</span>";
    if (info.source === "manual") return '<span class="src-tag src-manual">수동</span>';
    return '<span class="src-tag src-base">기준가</span>';
  }

  /* ---------------- 렌더 ---------------- */

  function currentBriefing() {
    var d = state.activeDate;
    for (var i = 0; i < state.briefings.length; i += 1) {
      if (state.briefings[i].date === d) return state.briefings[i];
    }
    return state.briefings[0] || null;
  }

  function renderAll() {
    if (state.loading) return;
    var focused = captureFocus();
    var b = currentBriefing();
    renderProfileBar();
    renderBanner();
    renderQuoteStatus();
    renderDateStrip();
    if (!b) {
      $("marketCard").innerHTML = '<div class="empty-box">브리핑 데이터가 없습니다.</div>';
      return;
    }
    renderMarketCard(b);
    renderTop7(b);
    renderSummary(b);
    renderNews(b);
    renderPicks();
    syncTabs();
    restoreFocus(focused);
  }

  /* 시세 갱신으로 다시 그릴 때 입력 중인 현재가 입력값을 잃지 않게 한다 */
  function captureFocus() {
    var el = document.activeElement;
    if (!el || !el.getAttribute) return null;
    var key = el.getAttribute("data-price-input");
    if (!key) return null;
    return { key: key, value: el.value };
  }

  function restoreFocus(focused) {
    if (!focused) return;
    var el = document.querySelector('[data-price-input="' + focused.key + '"]');
    if (!el) return;
    el.value = focused.value;
    try {
      el.focus();
      el.setSelectionRange(el.value.length, el.value.length);
    } catch (e) {
      /* 무시 */
    }
  }

  function renderBanner() {
    var el = $("storageBanner");
    if (!el) return;
    if (!state.storageWarning) {
      el.classList.add("hidden");
      el.innerHTML = "";
      return;
    }
    el.classList.remove("hidden");
    el.innerHTML = '<span>' + esc(state.storageWarning) + '</span><button type="button" class="banner-close" data-dismiss-banner>닫기</button>';
  }

  function renderQuoteStatus() {
    var badge = $("quoteModeBadge");
    var label = $("quoteSyncLabel");
    var detail = $("quoteDetail");
    if (!badge || !label) return;
    var mode = quoteMode();

    if (mode === "offline") {
      badge.className = "badge badge-warn";
      badge.textContent = "실시간 시세 연결 안 됨 · 기준가 표시";
      label.textContent = "브리핑 기준가로 표시하고 있어요. 실시간 시세는 설정의 고급 연결 설정에서 연결할 수 있어요.";
    } else if (mode === "live") {
      badge.className = "badge badge-pos";
      badge.textContent = "실시간 시세";
      label.textContent = "마지막 갱신 " + C.formatClock(state.quotesSavedAt) + " · " + Object.keys(state.quotes).length + "종목";
    } else if (mode === "stale") {
      badge.className = "badge badge-neu";
      badge.textContent = "마지막 저장 시세";
      label.textContent = "저장된 시세 " + C.formatDateTime(state.quotesSavedAt) + " (" + C.ageText(state.quotesSavedAt) + ") · 새로고침을 눌러 갱신하세요.";
    } else if (mode === "idle") {
      badge.className = "badge badge-neu";
      badge.textContent = "시세 연결 확인 중";
      label.textContent = "실시간 시세를 불러오는 중입니다...";
    } else {
      badge.className = "badge badge-warn";
      badge.textContent = "시세 연결 실패 · 기준가 표시";
      label.textContent = (state.quoteError || "시세를 받지 못했습니다.") + " 설정의 고급 연결 설정에서 주소를 확인해 주세요.";
    }
    if (detail) {
      detail.textContent = state.settings.proxyUrl ? "실시간 시세 연결됨" : "실시간 시세 연결 안 됨";
    }
  }

  function accountColor(profile) {
    if (profile && C.isHexColor(profile.color)) return profile.color;
    return C.profileColor(state.store, profile && profile.id);
  }

  function renderProfileBar() {
    var el = $("profileBar");
    if (!el || !state.store) return;
    var opts = state.store.profiles.map(function (p) {
      return '<option value="' + esc(p.id) + '"' + (p.id === state.profile.id ? " selected" : "") + ">" + esc(p.name) + "</option>";
    }).join("");
    el.innerHTML =
      '<span class="profile-label">가상계좌</span>' +
      '<span class="account-dot" style="background:' + esc(accountColor(state.profile)) + '" aria-hidden="true"></span>' +
      '<select id="profileSelect" class="profile-select" aria-label="가상계좌 선택">' + opts + "</select>" +
      '<button type="button" class="mini-btn" data-open-settings="profile">계좌 관리</button>';
  }

  /* 현재 계좌를 한눈에: 이름·배지 색·시드·보유 종목 수·평가손익 */
  function accountNowHTML(acc) {
    var pnlCls = acc.totalPnl > 0 ? "pos" : acc.totalPnl < 0 ? "neg" : "neu";
    return (
      '<div class="account-now">' +
      '<span class="account-dot big" style="background:' + esc(accountColor(state.profile)) + '" aria-hidden="true"></span>' +
      '<div class="account-now-info">' +
      '<div class="account-now-top">' +
      '<span class="account-now-name">' + esc(state.profile.name) + "</span>" +
      '<span class="account-seed-pill">시드 ' + C.won(acc.cfg.initialCash) + "</span>" +
      "</div>" +
      '<div class="account-now-metrics">보유 <strong class="mono">' + acc.openList.length + "종목</strong>" +
      ' · 평가손익 <strong class="mono ' + pnlCls + '">' + (acc.totalPnl >= 0 ? "+" : "") + C.won(acc.totalPnl) + "</strong>" +
      (acc.closedList.length ? ' · 청산 <strong class="mono">' + acc.closedList.length + "건</strong>" : "") +
      "</div></div>" +
      '<button type="button" class="mini-btn" data-open-settings="profile">계좌 관리</button>' +
      "</div>"
    );
  }

  function accountChipHTML(p) {
    var active = state.profile && p.id === state.profile.id;
    return (
      '<button type="button" class="account-chip' + (active ? " active" : "") + '"' +
      ' data-account-chip="' + esc(p.id) + '" style="--acc:' + esc(accountColor(p)) + '"' +
      ' aria-pressed="' + (active ? "true" : "false") + '">' +
      '<span class="account-chip-dot" aria-hidden="true"></span>' +
      '<span class="account-chip-name">' + esc(p.name) + "</span>" +
      "</button>"
    );
  }

  function accountSwitcherHTML(acc) {
    return (
      '<div class="card account-switch" style="--acc:' + esc(accountColor(state.profile)) + '">' +
      '<div class="account-switch-head"><span class="account-switch-label">계좌 전환</span>' +
      '<span class="account-switch-hint">계좌마다 잔고가 따로 기록됩니다</span></div>' +
      accountNowHTML(acc) +
      '<div class="account-chips" role="group" aria-label="계좌 전환">' +
      state.store.profiles.map(accountChipHTML).join("") +
      '<button type="button" class="account-chip add" data-account-add>＋ 새 계좌</button>' +
      "</div></div>"
    );
  }

  function seedConfigHTML(acc) {
    var isPreset = C.SEED_OPTIONS.indexOf(acc.cfg.initialCash) >= 0;
    var opts = C.SEED_OPTIONS.map(function (v) {
      return '<option value="' + v + '"' + (isPreset && acc.cfg.initialCash === v ? " selected" : "") + ">" + C.won(v) + "</option>";
    }).join("") + '<option value="custom"' + (isPreset ? "" : " selected") + ">직접 입력</option>";
    return (
      "<span>기초 시드</span>" +
      '<select id="seedSelect" aria-label="기초 시드">' + opts + "</select>" +
      '<input id="seedCustomInput" data-seed-custom class="seed-input mono' + (isPreset ? " hidden" : "") + '" type="text" inputmode="numeric"' +
      ' value="' + esc(C.fmtNum(acc.cfg.initialCash)) + '" placeholder="예: 20,000,000" aria-label="기초 시드 직접 입력" />'
    );
  }

  function renderDateStrip() {
    var el = $("dateStrip");
    if (!el) return;
    el.innerHTML = state.briefings.map(function (b) {
      return '<button class="date-btn ' + (b.date === state.activeDate ? "active" : "") + '" data-date="' + esc(b.date) + '">' + esc(b.date) + "</button>";
    }).join("");
  }

  function renderMarketCard(b) {
    $("briefMeta").textContent = b.cutoff || b.label;
    var moodEl = $("marketMood");
    moodEl.textContent = b.mood || "시황";
    moodEl.className = "badge " + b.moodClass;
    var indices = (b.indices || []).map(function (idx) {
      return (
        '<div class="index-box">' +
        '<div class="index-name">' + esc(idx.name) + "</div>" +
        '<div class="index-val mono">' + esc(idx.val) + "</div>" +
        '<div class="index-chg mono ' + esc(idx.cls || "neu") + '">' + esc(idx.chg) + "</div>" +
        "</div>"
      );
    }).join("");
    $("marketCard").innerHTML =
      '<div class="card-head"><h2 class="card-title">' + esc(C.formatKoreanDate(b.date)) + " 장 대비</h2>" +
      '<span class="card-sub">밤사이 미장·장전 수급</span></div>' +
      '<p class="summary-text">' + esc(b.overview) + "</p>" +
      '<div class="index-grid">' + indices + "</div>" +
      (state.dataNote ? '<div class="data-note">' + esc(state.dataNote) + "</div>" : "");
  }

  function stockRowHTML(b, sector, st) {
    var info = priceFor(st.code, st);
    var pos = C.openPosition(state.profile, b.date, st.code);
    var isOpen = !!pos;
    var name = esc(st.name);
    var note = esc(info.note);
    return (
      '<div class="stock-row">' +
      '<div class="stock-info">' +
      '<div class="stock-name-line"><span class="stock-name">' + name + '</span>' +
      '<span class="stock-code mono">' + esc(st.code) + "</span>" + sourceTag(info) + "</div>" +
      '<div class="stock-note">' + note + "</div>" +
      "</div>" +
      '<div class="stock-right">' +
      '<div class="price-col">' +
      '<div class="stock-price mono">' + esc(info.priceText) + "</div>" +
      '<div class="stock-chg mono ' + esc(info.chgCls) + '">' + esc(info.chg) + "</div>" +
      "</div>" +
      '<a class="toss-link" href="https://www.tossinvest.com/stocks/A' + esc(st.code) + '" target="_blank" rel="noopener noreferrer">토스↗</a>' +
      '<button class="buy-btn ' + (isOpen ? "picked" : "") + '" data-action="buy"' +
      ' data-code="' + esc(st.code) + '" data-name="' + name + '" data-price="' + esc(info.priceText) + '"' +
      ' data-numprice="' + esc(info.price) + '" data-chg="' + esc(info.chg) + '" data-chgcls="' + esc(info.chgCls) + '"' +
      ' data-note="' + note + '" data-sector="' + esc(sector.name) + '">' +
      (isOpen ? "추가매수" : "가상매수") +
      "</button>" +
      "</div></div>"
    );
  }

  function renderTop7(b) {
    var container = $("tab-top5");
    container.innerHTML = b.sectors.map(function (s) {
      return (
        '<article class="sector-card">' +
        '<div class="sector-top"><span class="rank-pill">' + esc(s.rank) + "순위</span>" +
        '<span class="badge ' + esc(s.sentimentCls) + '">' + esc(s.sentiment) + "</span></div>" +
        '<h3 class="sector-name">' + esc(s.name) + "</h3>" +
        '<p class="sector-thesis">' + esc(s.thesis) + "</p>" +
        '<div class="lead-box"><div class="lead-label">★ 대장주</div>' + stockRowHTML(b, s, s.lead) + "</div>" +
        "<div>" + (s.peers || []).map(function (p) { return stockRowHTML(b, s, p); }).join("") + "</div>" +
        (s.links.length
          ? '<div class="tags-row">' + s.links.map(function (l) {
              return '<a class="tag-link" href="' + esc(l.url) + '" target="_blank" rel="noopener noreferrer">' + esc(l.label) + " ↗</a>";
            }).join("") + "</div>"
          : "") +
        "</article>"
      );
    }).join("");
  }

  function renderSummary(b) {
    var el = $("tab-summary");
    el.innerHTML =
      '<div class="card"><div class="card-head"><h3 class="card-title">TOP ' + b.sectors.length + " 한눈에 보기</h3>" +
      '<span class="card-sub">' + esc(b.date) + "</span></div><div>" +
      b.sectors.map(function (s) {
        var info = priceFor(s.lead.code, s.lead);
        return (
          '<div class="quick-item"><div class="quick-left">' +
          '<div class="quick-title">' + esc(s.rank) + "위 · " + esc(s.name) + "</div>" +
          '<div class="quick-lead">대장주 ' + esc(s.lead.name) + " (" + esc(s.lead.code) + ") · " + esc(info.priceText) +
          ' <span class="' + esc(info.chgCls) + '">' + esc(info.chg) + "</span></div></div>" +
          '<span class="badge ' + esc(s.sentimentCls) + '">' + esc(s.sentiment) + "</span></div>"
        );
      }).join("") +
      "</div></div>";
  }

  function renderNews(b) {
    var el = $("tab-news");
    if (!b.news.length) {
      el.innerHTML = '<div class="card"><div class="empty-box">등록된 뉴스·일정이 없습니다.</div></div>';
      return;
    }
    el.innerHTML =
      '<div class="card"><div class="card-head"><h3 class="card-title">장전 핵심 뉴스 · 일정</h3>' +
      '<span class="card-sub">' + b.news.length + "건</span></div><div>" +
      b.news.map(function (n) {
        var inner = '<div class="news-title">' + esc(n.title) + (n.url ? " ↗" : "") + "</div>" +
          '<div class="news-meta">' + esc(n.meta) + "</div>";
        return n.url && /^https?:\/\//.test(n.url)
          ? '<a class="news-item" href="' + esc(n.url) + '" target="_blank" rel="noopener noreferrer">' + inner + "</a>"
          : '<div class="news-item">' + inner + "</div>";
      }).join("") +
      "</div></div>";
  }

  function renderPicks() {
    var acc = C.summary(state.profile, state.quotes);
    var el = $("tab-picks");
    var pnlCls = acc.totalPnl > 0 ? "pos" : acc.totalPnl < 0 ? "neg" : "neu";
    var modeNote = quoteMode() === "live"
      ? "실시간 시세 " + C.formatClock(state.quotesSavedAt) + " 기준"
      : hasStoredQuotes()
        ? "마지막 저장 시세 " + C.formatDateTime(state.quotesSavedAt) + " 기준"
        : "브리핑 기준가 · 수동 입력가 기준 (실시간 시세 연결 안 됨)";

    var sizeOpts = C.ORDER_SIZE_OPTIONS.concat([acc.cfg.orderSize]).filter(function (v, i, arr) { return arr.indexOf(v) === i; });

    el.innerHTML =
      accountSwitcherHTML(acc) +
      '<div class="card account-detail" style="--acc:' + esc(accountColor(state.profile)) + '">' +
      '<div class="card-head"><h3 class="card-title">가상잔고 · 투자실적</h3>' +
      '<span class="card-sub">보유 ' + acc.openList.length + " · 청산 " + acc.closedList.length + "</span></div>" +

      '<div class="account-tag-row"><span class="account-tag" style="--acc:' + esc(accountColor(state.profile)) + '">' +
      '<span class="account-chip-dot" aria-hidden="true"></span>' + esc(state.profile.name) + "</span>" +
      '<span class="account-seed-inline mono">기초 시드 ' + C.won(acc.cfg.initialCash) + "</span></div>" +

      '<div class="stat-grid">' +
      '<div class="stat-box"><div class="stat-label">총 평가자산</div><div class="stat-num mono">' + C.won(acc.totalAsset) + "</div></div>" +
      '<div class="stat-box"><div class="stat-label">가용 현금 잔고</div><div class="stat-num mono">' + C.won(acc.cash) + "</div></div>" +
      '<div class="stat-box"><div class="stat-label">누적 손익</div><div class="stat-num mono ' + pnlCls + '">' +
      (acc.totalPnl >= 0 ? "+" : "") + C.won(acc.totalPnl) + " (" + C.pct(acc.totalRetPct) + ")</div></div>" +
      '<div class="stat-box"><div class="stat-label">청산 적중률</div><div class="stat-num mono">' +
      (acc.hitRate == null ? "-" : acc.hitRate + "%") + "</div></div>" +
      "</div>" +

      '<div class="mode-note">' + esc(modeNote) + "</div>" +

      '<div class="config-bar">' +
      seedConfigHTML(acc) +
      "<span>기본 매수금</span>" +
      '<select id="orderSizeSelect" aria-label="기본 매수금">' +
      sizeOpts.map(function (v) { return '<option value="' + v + '"' + (acc.cfg.orderSize === v ? " selected" : "") + ">" + C.won(v) + "</option>"; }).join("") +
      "</select>" +
      "</div>" +

      (acc.openList.length
        ? '<h4 class="sub-h">보유 종목 (' + acc.openList.length + ")</h4>" +
          acc.openList.map(function (p) { return openCardHTML(p, acc); }).join("")
        : '<div class="empty-box">상세 TOP 7에서 종목의 <strong>가상매수</strong>를 누르면<br />시세를 보고 매수가를 직접 정해서 가상계좌에 담을 수 있어요.</div>') +

      (acc.closedList.length
        ? '<h4 class="sub-h">청산 내역 (' + acc.closedList.length + ")</h4>" +
          acc.closedList.slice().reverse().map(function (p) {
            var diff = (p.exitAmount || 0) - p.amount;
            var pct = p.amount > 0 ? (diff / p.amount) * 100 : 0;
            var dCls = diff > 0 ? "pos" : diff < 0 ? "neg" : "neu";
            return (
              '<div class="stock-row"><div class="stock-info">' +
              '<div class="stock-name-line"><span class="stock-name">' + esc(p.name) + "</span>" +
              '<span class="stock-code mono">' + esc(p.code) + "</span></div>" +
              '<div class="stock-note">' + esc(p.date) + " · " + esc(p.qty) + "주 · 매수 " + C.won(p.entryPrice) + " → 청산 " + C.won(p.exitPrice) + "</div></div>" +
              '<div class="price-col"><div class="stock-price mono ' + dCls + '">' + (diff >= 0 ? "+" : "") + C.won(diff) + "</div>" +
              '<div class="stock-chg mono ' + dCls + '">' + C.pct(pct) + "</div></div></div>"
            );
          }).join("")
        : "") +

      '<div class="action-bar">' +
      '<button type="button" class="btn-secondary" data-export>내역 파일로 저장</button>' +
      '<button type="button" class="btn-secondary" data-import>내역 파일 불러오기</button>' +
      '<button type="button" class="btn-secondary danger" data-reset-account>이 계좌 초기화</button>' +
      "</div>" +
      "</div>";
  }

  function openCardHTML(p, acc) {
    var pr = C.positionPrice(state.profile, state.quotes, p);
    var cur = pr.price;
    var curAmt = p.qty > 0 && cur > 0 ? p.qty * cur : p.amount;
    var diff = curAmt - p.amount;
    var pct = p.amount > 0 ? (diff / p.amount) * 100 : 0;
    var dCls = diff > 0 ? "pos" : diff < 0 ? "neg" : "neu";
    var srcText = pr.source === "quote" || pr.source === "saved" ? "시세" : pr.source === "manual" ? "수동" : "매입가";
    return (
      '<div class="pos-card">' +
      '<div class="pos-head"><div><span class="stock-name">' + esc(p.name) + "</span>" +
      '<span class="stock-code mono">' + esc(p.code) + "</span></div>" +
      '<span class="mono ' + dCls + ' pos-pnl">' + (diff >= 0 ? "+" : "") + C.won(diff) + " (" + C.pct(pct) + ")</span></div>" +
      '<div class="pos-metrics"><span>' + esc(p.date) + " · " + esc(p.qty) + "주 · 지정가 <strong class=\"mono\">" + C.won(p.entryPrice) + "</strong></span>" +
      '<span class="mono">매입 ' + C.won(p.amount) + " → 평가 " + C.won(curAmt) + " <em class=\"src-inline\">(" + srcText + ")</em></span></div>" +
      '<div class="pos-actions">' +
      '<input class="price-input mono" type="text" inputmode="numeric" placeholder="현재가 입력"' +
      ' value="' + (cur > 0 ? C.fmtNum(cur) : "") + '" data-price-input="' + esc(p.id) + '" aria-label="현재가 입력" />' +
      '<button class="buy-btn" data-set-price="' + esc(p.id) + '" data-pcode="' + esc(p.code) + '">현재가 저장</button>' +
      '<button class="buy-btn picked" data-sell-id="' + esc(p.id) + '" data-sell-code="' + esc(p.code) + '">가상매도(청산)</button>' +
      "</div></div>"
    );
  }

  function syncTabs() {
    var tabs = document.querySelectorAll(".nav-tab");
    for (var i = 0; i < tabs.length; i += 1) {
      tabs[i].classList.toggle("active", tabs[i].getAttribute("data-tab") === state.activeTab);
    }
    ["top5", "summary", "news", "picks"].forEach(function (id) {
      var el = $("tab-" + id);
      if (el) el.classList.toggle("hidden", id !== state.activeTab);
    });
  }

  /* ---------------- 매수 모달 ---------------- */

  function openBuyModal(item) {
    state.modalItem = item;
    var acc = C.summary(state.profile, state.quotes);
    var info = priceFor(item.code, { numPrice: item.numPrice, price: item.price, chg: item.chg, chgCls: item.chgCls, note: item.note });
    var hasPrice = info.price > 0;

    $("mName").textContent = item.name;
    $("mCode").textContent = item.code;
    $("mSector").textContent = item.sector || "";
    $("mTossLink").href = "https://www.tossinvest.com/stocks/A" + item.code;
    $("mQuotePrice").textContent = hasPrice ? C.won(info.price) : item.price || "-";
    var chgEl = $("mQuoteChg");
    chgEl.textContent = info.chg || "";
    chgEl.className = "mono " + info.chgCls;
    $("mQuoteSrc").innerHTML = sourceTag(info);
    $("mQuoteNote").textContent = info.note || "";

    var priceInput = $("mPriceInput");
    priceInput.value = hasPrice ? C.fmtNum(info.price) : "";

    var initBudget = Math.min(acc.cfg.orderSize, Math.max(0, acc.cash));
    $("mBudgetInput").value = C.fmtNum(initBudget);
    var presets = document.querySelectorAll("#mPresets .preset-btn");
    for (var i = 0; i < presets.length; i += 1) presets[i].classList.remove("active");

    $("mHint").textContent = !hasPrice
      ? "시세가 없어 지정가를 직접 입력해야 합니다. (실시간 시세 연결 전이거나 기준가가 없는 종목)"
      : quoteMode() === "live"
        ? "실시간 시세를 기준으로 지정가를 채웠습니다. 호가단위 ± 버튼으로 조정하세요."
        : "실시간 시세가 아니라 " + (info.source === "manual" ? "직접 입력한" : "브리핑 기준") + " 가격입니다. 지정가를 확인하세요.";

    syncQtyFromBudget();
    updateOrderPreview();
    $("buyModal").classList.remove("hidden");
  }

  function closeBuyModal() {
    state.modalItem = null;
    $("buyModal").classList.add("hidden");
  }

  function syncQtyFromBudget() {
    var p = C.num($("mPriceInput").value);
    var b = C.num($("mBudgetInput").value);
    $("mQtyInput").value = p > 0 && b > 0 ? C.fmtNum(Math.floor(b / p)) : "";
  }

  function syncBudgetFromQty() {
    var p = C.num($("mPriceInput").value);
    var q = C.num($("mQtyInput").value);
    $("mBudgetInput").value = p > 0 && q > 0 ? C.fmtNum(p * q) : "";
  }

  function updateOrderPreview() {
    var acc = C.summary(state.profile, state.quotes);
    var p = C.num($("mPriceInput").value);
    var qtyInputVal = C.num($("mQtyInput").value);
    var b = C.num($("mBudgetInput").value);
    $("mTickInfo").textContent = p > 0 ? "1호가 " + C.won(C.getKrxTick(p, 1)) : "1호가 -";
    var previewEl = $("mOrderPreview");
    var confirmBtn = $("mConfirmBtn");

    if (acc.cash <= 0) {
      previewEl.innerHTML = '<span class="neg">가용 가상잔고가 부족합니다. (잔고: ' + C.won(acc.cash) + ")</span>";
      confirmBtn.disabled = true;
      return;
    }
    if (p <= 0) {
      previewEl.innerHTML = "<span>매수 지정가를 입력하면 매수 수량과 금액이 계산됩니다. 가용 잔고 <strong>" + C.won(acc.cash) + "</strong></span>";
      confirmBtn.disabled = true;
      return;
    }
    var qty = qtyInputVal > 0 ? qtyInputVal : Math.floor(Math.min(b, acc.cash) / p);
    var total = qty * p;
    if (qty <= 0) {
      previewEl.innerHTML = '<span class="neg">1주 가격(' + C.won(p) + ")보다 매수 금액 또는 잔고가 작습니다.</span>";
      confirmBtn.disabled = true;
      return;
    }
    if (total > acc.cash) {
      previewEl.innerHTML = '<span class="neg">주문 금액(' + C.won(total) + ")이 가용 잔고(" + C.won(acc.cash) + ")를 초과했습니다. (최대 " + Math.floor(acc.cash / p) + "주)</span>";
      confirmBtn.disabled = true;
      return;
    }
    var tick = C.getKrxTick(p, 1);
    var tickWarn = p % tick === 0 ? "" : '<div class="warn-line">지정가가 호가단위(' + C.won(tick) + ")에 맞지 않습니다. 체결은 입력한 가격으로 기록됩니다.</div>";
    previewEl.innerHTML =
      "<div>체결 예정: <strong>" + C.fmtNum(qty) + "주 × " + C.won(p) + " = " + C.won(total) + "</strong></div>" +
      '<div style="color:var(--text-2);margin-top:2px;">체결 후 남은 잔고: <span class="mono">' + C.won(acc.cash - total) + "</span></div>" + tickWarn;
    confirmBtn.disabled = false;
  }

  function executeModalBuy() {
    if (!state.modalItem) return;
    var acc = C.summary(state.profile, state.quotes);
    var p = C.num($("mPriceInput").value);
    var qtyInputVal = C.num($("mQtyInput").value);
    var b = C.num($("mBudgetInput").value);
    var qty = qtyInputVal > 0 ? qtyInputVal : Math.floor(Math.min(b, acc.cash) / p);
    var info = priceFor(state.modalItem.code, { numPrice: state.modalItem.numPrice });
    var res = C.addBuy(state.profile, {
      date: state.modalItem.date,
      code: state.modalItem.code,
      name: state.modalItem.name,
      sector: state.modalItem.sector,
      entryPrice: p,
      currentPrice: info.price > 0 ? info.price : p,
      qty: qty,
      quotes: state.quotes
    });
    if (!res.ok) {
      toast(res.message || "주문을 처리하지 못했습니다.");
      return;
    }
    var item = state.modalItem;
    persistStore();
    closeBuyModal();
    state.activeTab = "picks";
    state.settings.lastTab = "picks";
    saveSettings();
    renderAll();
    toast(item.name + " " + C.fmtNum(res.qty) + "주 가상매수 체결 (" + C.won(res.amount) + ")");
    if (!info.price) refreshQuotes({ extraCodes: [item.code], silent: true });
  }

  function sellPosition(posId) {
    var pos = C.positionById(state.profile, posId);
    if (!pos) return;
    var pr = C.positionPrice(state.profile, state.quotes, pos);
    var price = pr.price > 0 ? pr.price : pos.entryPrice;
    var label = pr.source === "quote" || pr.source === "saved" ? "현재 시세" : pr.source === "manual" ? "수동 입력가" : "매입가";
    if (!window.confirm(pos.name + " " + C.fmtNum(pos.qty) + "주를 " + C.won(price) + "(" + label + ")에 가상 청산할까요?")) return;
    var res = C.closePosition(state.profile, posId, price);
    if (!res.ok) {
      toast("청산하지 못했습니다. (" + res.error + ")");
      return;
    }
    persistStore();
    renderAll();
    toast(pos.name + " 청산 완료 · 손익 " + (res.pnl >= 0 ? "+" : "") + C.won(res.pnl));
  }

  /* ---------------- 계좌 관리 ---------------- */

  function setSeed(value) {
    var cfg = C.sanitizeConfig(state.profile.config);
    cfg.initialCash = C.clamp(C.int(value), 100000, 10000000000);
    state.profile.config = cfg;
    persistStore();
    renderAll();
  }

  function setOrderSize(value) {
    var cfg = C.sanitizeConfig(state.profile.config);
    cfg.orderSize = C.clamp(C.int(value), 10000, 1000000000);
    state.profile.config = cfg;
    persistStore();
    renderAll();
  }

  function switchAccount(id) {
    if (!state.store || !state.profile) return;
    if (String(id) === String(state.profile.id)) return;
    if (!C.selectProfile(state.store, id)) return;
    state.profile = C.activeProfile(state.store);
    persistStore();
    renderAll();
    var acc = C.summary(state.profile, state.quotes);
    toast("'" + state.profile.name + "' 계좌로 전환 · 시드 " + C.won(acc.cfg.initialCash) + " · 보유 " + acc.openList.length + "종목");
  }

  function applyCustomSeed() {
    var el = document.querySelector("[data-seed-custom]");
    if (!el) return;
    var v = C.parseMoneyInput(el.value);
    if (v < 100000) {
      toast("기초 시드는 10만 원 이상으로 입력해 주세요.");
      el.value = C.fmtNum(C.summary(state.profile, state.quotes).cfg.initialCash);
      return;
    }
    if (v > 10000000000) {
      toast("기초 시드는 최대 100억 원까지 입력할 수 있어요.");
      v = 10000000000;
    }
    setSeed(v);
    toast("기초 시드를 " + C.won(v) + "으로 바꿨습니다.");
  }

  function resetAccount() {
    var acc = C.summary(state.profile, state.quotes);
    if (!acc.openList.length && !acc.closedList.length) {
      toast("초기화할 보유·청산 내역이 없습니다.");
      return;
    }
    if (!window.confirm("'" + state.profile.name + "' 계좌의 보유·청산 내역을 모두 지웁니다. 시드는 유지됩니다. 계속할까요?")) return;
    C.resetPositions(state.profile);
    persistStore();
    renderAll();
    toast("가상잔고를 초기화했습니다.");
  }

  function exportAccount() {
    var payload = C.exportStore(state.store, state.profile.id);
    var text = JSON.stringify(payload, null, 2);
    var blob = new Blob([text], { type: "application/json" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = C.exportFileName(state.profile.name);
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1500);
    toast("내역을 파일로 저장했습니다.");
  }

  function importAccountFile(file) {
    if (!file) return;
    var reader = new FileReader();
    reader.onload = function () {
      var res = C.importStore(String(reader.result || ""));
      if (!res.ok) {
        toast("불러오지 못했습니다: " + (res.message || res.error));
        return;
      }
      var stats = res.stats;
      var msg = "가져온 계좌 " + stats.profiles + "개 · 보유·청산 " + stats.positions + "건으로 현재 데이터를 바꿉니다. 계속할까요?";
      if (!window.confirm(msg)) return;
      state.store = res.store;
      state.profile = C.activeProfile(state.store);
      persistStore();
      renderAll();
      toast("가상계좌를 불러왔습니다.");
    };
    reader.onerror = function () { toast("파일을 읽지 못했습니다."); };
    reader.readAsText(file, "utf-8");
  }

  function addProfileFlow() {
    var name = window.prompt("새 가상계좌 이름", "가상계좌 " + (state.store.profiles.length + 1));
    if (name === null) return;
    var p = C.addProfile(state.store, name.trim() || undefined, Date.now());
    state.profile = p;
    persistStore();
    renderAll();
    toast("'" + p.name + "' 계좌를 추가했습니다.");
  }

  function renameProfileFlow() {
    var name = window.prompt("가상계좌 이름 변경", state.profile.name);
    if (name === null) return;
    C.renameProfile(state.store, state.profile.id, name);
    persistStore();
    renderAll();
  }

  function deleteProfileFlow() {
    if (state.store.profiles.length <= 1) {
      toast("계좌는 최소 1개가 필요합니다.");
      return;
    }
    if (!window.confirm("'" + state.profile.name + "' 계좌와 기록을 삭제합니다. 되돌릴 수 없습니다. 계속할까요?")) return;
    var id = state.profile.id;
    if (!C.deleteProfile(state.store, id, Date.now())) {
      toast("삭제하지 못했습니다.");
      return;
    }
    state.profile = C.activeProfile(state.store);
    persistStore();
    renderAll();
    toast("계좌를 삭제했습니다.");
  }

  /* ---------------- 설정 모달 ---------------- */

  function openSettings(section) {
    $("settingsProxyInput").value = state.settings.proxyUrl || "";
    $("settingsProxyResult").textContent = "";
    $("settingsProxyResult").className = "test-result";
    $("settingsProfileName").value = state.profile.name;
    var colorDot = $("settingsColorDot");
    if (colorDot) colorDot.style.background = accountColor(state.profile);
    $("proxyStateNote").textContent = state.settings.proxyUrl
      ? "실시간 시세가 연결되어 있습니다. 입력한 주소로 시세를 받아옵니다."
      : "실시간 시세가 연결되어 있지 않습니다. 기준가·수동 입력 모드로 동작합니다.";
    var advanced = $("advancedSettings");
    if (advanced) advanced.open = section === "proxy";
    $("settingsModal").classList.remove("hidden");
    var target = section === "proxy" ? $("settingsProxyInput") : $("settingsProfileName");
    setTimeout(function () { try { target.focus(); } catch (e) {} }, 30);
  }

  function closeSettings() {
    $("settingsModal").classList.add("hidden");
  }

  function saveProxyFromInput() {
    var raw = $("settingsProxyInput").value;
    var out = $("settingsProxyResult");
    if (!String(raw).trim()) {
      state.settings.proxyUrl = "";
      state.quoteStatus = "offline";
      saveSettings();
      $("proxyStateNote").textContent = "실시간 시세 연결을 해제했습니다. 기준가·수동 입력 모드로 동작합니다.";
      out.textContent = "실시간 시세 연결을 해제했습니다.";
      out.className = "test-result ok";
      renderAll();
      return;
    }
    var norm = C.normalizeProxyUrl(raw);
    if (!norm.ok) {
      out.textContent = norm.error === "insecure" ? "https로 시작하는 주소만 쓸 수 있어요." : "주소 형식이 올바르지 않습니다.";
      out.className = "test-result bad";
      return;
    }
    state.settings.proxyUrl = norm.url;
    saveSettings();
    $("settingsProxyInput").value = norm.url;
    $("proxyStateNote").textContent = "실시간 시세가 연결되어 있습니다. 입력한 주소로 시세를 받아옵니다.";
    out.textContent = "저장했습니다. 연결을 확인합니다...";
    out.className = "test-result";
    testProxy(norm.url).then(function (r) {
      out.textContent = r.ok ? "연결 성공 · 응답 " + r.ms + "ms · 삼성전자 " + C.won(r.sample.price) : r.message;
      out.className = "test-result " + (r.ok ? "ok" : "bad");
      if (r.ok) {
        refreshQuotes({ force: true });
      } else {
        state.quoteStatus = "failed";
        state.quoteError = r.message;
        renderAll();
      }
    });
  }

  function runProxyTest() {
    var raw = $("settingsProxyInput").value;
    var out = $("settingsProxyResult");
    out.textContent = "확인 중...";
    out.className = "test-result";
    testProxy(raw).then(function (r) {
      out.textContent = r.ok ? "연결 성공 · 응답 " + r.ms + "ms · 삼성전자 " + C.won(r.sample.price) : r.message;
      out.className = "test-result " + (r.ok ? "ok" : "bad");
    });
  }

  /* ---------------- 이벤트 ---------------- */

  function bindStaticEvents() {
    document.addEventListener("click", function (e) {
      var t = e.target.closest ? e.target.closest("[data-action],[data-date],[data-tab],[data-open-settings],[data-export],[data-import],[data-reset-account],[data-set-price],[data-sell-id],[data-dismiss-banner],[data-preset],[data-open-proxy],[data-account-chip],[data-account-add]") : null;

      if (!t) return;

      if (t.hasAttribute("data-dismiss-banner")) {
        state.storageWarning = "";
        renderBanner();
        return;
      }
      if (t.hasAttribute("data-tab")) {
        state.activeTab = t.getAttribute("data-tab");
        state.settings.lastTab = state.activeTab;
        saveSettings();
        syncTabs();
        return;
      }
      if (t.hasAttribute("data-date")) {
        state.activeDate = t.getAttribute("data-date");
        state.settings.lastDate = state.activeDate;
        saveSettings();
        renderAll();
        return;
      }
      if (t.hasAttribute("data-open-settings")) {
        openSettings(t.getAttribute("data-open-settings"));
        return;
      }
      if (t.hasAttribute("data-open-proxy")) {
        openSettings("proxy");
        return;
      }
      if (t.hasAttribute("data-account-chip")) {
        switchAccount(t.getAttribute("data-account-chip"));
        return;
      }
      if (t.hasAttribute("data-account-add")) {
        addProfileFlow();
        return;
      }
      if (t.hasAttribute("data-action") && t.getAttribute("data-action") === "buy") {
        openBuyModal({
          date: state.activeDate,
          code: t.getAttribute("data-code"),
          name: t.getAttribute("data-name"),
          price: t.getAttribute("data-price"),
          numPrice: Number(t.getAttribute("data-numprice")) || 0,
          chg: t.getAttribute("data-chg"),
          chgCls: t.getAttribute("data-chgcls"),
          note: t.getAttribute("data-note"),
          sector: t.getAttribute("data-sector")
        });
        return;
      }
      if (t.hasAttribute("data-set-price")) {
        var id = t.getAttribute("data-set-price");
        var input = document.querySelector('[data-price-input="' + id + '"]');
        var val = input ? C.num(input.value) : 0;
        if (val <= 0) { toast("현재가를 입력해 주세요."); return; }
        var r = C.setManualPrice(state.profile, t.getAttribute("data-pcode"), val);
        if (!r.ok) { toast("가격을 저장하지 못했습니다."); return; }
        persistStore();
        renderAll();
        toast("현재가 " + C.won(val) + "을(를) 저장했습니다.");
        return;
      }
      if (t.hasAttribute("data-sell-id")) {
        sellPosition(t.getAttribute("data-sell-id"));
        return;
      }
      if (t.hasAttribute("data-export")) { exportAccount(); return; }
      if (t.hasAttribute("data-import")) {
        var inp = $("importFile");
        if (inp) { inp.value = ""; inp.click(); }
        return;
      }
      if (t.hasAttribute("data-reset-account")) { resetAccount(); return; }
      if (t.hasAttribute("data-preset")) {
        var presets = document.querySelectorAll("#mPresets .preset-btn");
        for (var i = 0; i < presets.length; i += 1) presets[i].classList.remove("active");
        t.classList.add("active");
        var acc = C.summary(state.profile, state.quotes);
        var amt = t.getAttribute("data-preset") === "max" ? Math.max(0, acc.cash) : C.int(t.getAttribute("data-preset"));
        $("mBudgetInput").value = C.fmtNum(Math.min(amt, Math.max(0, acc.cash)));
        syncQtyFromBudget();
        updateOrderPreview();
        return;
      }
    });

    document.addEventListener("change", function (e) {
      var t = e.target;
      if (!t) return;
      if (t.hasAttribute && t.hasAttribute("data-seed-custom")) { applyCustomSeed(); return; }
      if (t.id === "profileSelect") {
        switchAccount(t.value);
        return;
      }
      if (t.id === "seedSelect") {
        if (t.value === "custom") {
          var seedInput = document.querySelector("[data-seed-custom]");
          if (seedInput) {
            seedInput.classList.remove("hidden");
            try { seedInput.focus(); seedInput.select(); } catch (e) { /* 무시 */ }
          }
          return;
        }
        setSeed(t.value);
        return;
      }
      if (t.id === "orderSizeSelect") { setOrderSize(t.value); return; }
      if (t.id === "importFile") { importAccountFile(t.files && t.files[0]); return; }
      if (t.id === "stockSearchInput") return;
    });

    // 직접 입력한 시드는 입력 중 천자리 쉼표로 보여 준다
    document.addEventListener("input", function (e) {
      var t = e.target;
      if (!t || !t.hasAttribute || !t.hasAttribute("data-seed-custom")) return;
      t.value = C.fmtNum(t.value);
    });
    document.addEventListener("keydown", function (e) {
      var t = e.target;
      if (!t || !t.hasAttribute || !t.hasAttribute("data-seed-custom")) return;
      if (e.key === "Enter") { e.preventDefault(); applyCustomSeed(); }
    });

    $("refreshQuotesBtn").addEventListener("click", function () { refreshQuotes({ force: true }); });
    $("settingsBtn").addEventListener("click", function () { openSettings("account"); });

    $("stockSearchBtn").addEventListener("click", runStockSearch);
    $("stockSearchInput").addEventListener("keydown", function (e) {
      if (e.key === "Enter") { e.preventDefault(); runStockSearch(); }
    });

    // 매수 모달
    $("mPriceInput").addEventListener("input", function (e) {
      e.target.value = C.fmtNum(e.target.value);
      syncQtyFromBudget();
      updateOrderPreview();
    });
    $("mQtyInput").addEventListener("input", function (e) {
      e.target.value = C.fmtNum(e.target.value);
      syncBudgetFromQty();
      updateOrderPreview();
    });
    $("mBudgetInput").addEventListener("input", function (e) {
      e.target.value = C.fmtNum(e.target.value);
      syncQtyFromBudget();
      updateOrderPreview();
    });
    $("mPriceMinus").addEventListener("click", function () {
      var inp = $("mPriceInput");
      var cur = C.num(inp.value);
      var tick = C.getKrxTick(cur, -1);
      inp.value = C.fmtNum(Math.max(tick, cur - tick));
      syncQtyFromBudget();
      updateOrderPreview();
    });
    $("mPricePlus").addEventListener("click", function () {
      var inp = $("mPriceInput");
      var cur = C.num(inp.value);
      inp.value = C.fmtNum(cur + C.getKrxTick(cur, 1));
      syncQtyFromBudget();
      updateOrderPreview();
    });
    $("mQtyMinus").addEventListener("click", function () {
      var inp = $("mQtyInput");
      inp.value = C.fmtNum(Math.max(1, C.num(inp.value) - 1));
      syncBudgetFromQty();
      updateOrderPreview();
    });
    $("mQtyPlus").addEventListener("click", function () {
      var inp = $("mQtyInput");
      inp.value = C.fmtNum(C.num(inp.value) + 1);
      syncBudgetFromQty();
      updateOrderPreview();
    });
    $("mCancelBtn").addEventListener("click", closeBuyModal);
    $("mConfirmBtn").addEventListener("click", executeModalBuy);
    $("buyModal").addEventListener("click", function (e) { if (e.target.id === "buyModal") closeBuyModal(); });

    // 설정 모달
    $("settingsCloseBtn").addEventListener("click", closeSettings);
    $("settingsModal").addEventListener("click", function (e) { if (e.target.id === "settingsModal") closeSettings(); });
    $("settingsSaveBtn").addEventListener("click", saveProxyFromInput);
    $("settingsTestBtn").addEventListener("click", runProxyTest);
    $("settingsClearBtn").addEventListener("click", function () {
      $("settingsProxyInput").value = "";
      saveProxyFromInput();
    });
    $("profileRenameBtn").addEventListener("click", function () {
      var name = $("settingsProfileName").value;
      if (!name.trim()) { toast("계좌 이름을 입력해 주세요."); return; }
      C.renameProfile(state.store, state.profile.id, name.trim());
      persistStore();
      renderAll();
      toast("계좌 이름을 바꿨습니다.");
    });
    $("profileAddBtn").addEventListener("click", addProfileFlow);
    $("profileDeleteBtn").addEventListener("click", deleteProfileFlow);
    $("settingsExportBtn").addEventListener("click", exportAccount);
    $("settingsImportBtn").addEventListener("click", function () {
      var inp = $("importFile");
      if (inp) { inp.value = ""; inp.click(); }
    });

    document.addEventListener("keydown", function (e) {
      if (e.key !== "Escape") return;
      if (!$("buyModal").classList.contains("hidden")) closeBuyModal();
      else if (!$("settingsModal").classList.contains("hidden")) closeSettings();
    });

    document.addEventListener("visibilitychange", function () {
      if (!document.hidden && state.settings.proxyUrl) refreshQuotes({ silent: true });
    });

    var searchInput = $("stockSearchInput");
    if (searchInput) searchInput.addEventListener("input", function () { $("stockSearchResults").classList.add("hidden"); });
  }

  function runStockSearch() {
    var inp = $("stockSearchInput");
    var resBox = $("stockSearchResults");
    var q = (inp.value || "").trim();
    if (!q) { resBox.classList.add("hidden"); return; }
    resBox.classList.remove("hidden");

    if (!state.settings.proxyUrl) {
      var direct = C.isValidCode(q)
        ? '<div class="search-item" data-direct-code="' + esc(q) + '"><div><span class="stock-name" style="font-size:13.5px;">코드 ' + esc(q) +
          '</span><span class="stock-code">직접 입력</span></div><span class="buy-btn picked" style="font-size:11.5px;padding:4px 8px;">가상매수</span></div>'
        : "";
      resBox.innerHTML =
        '<div class="search-hint">실시간 시세를 연결하면 종목명으로 검색할 수 있어요. ' +
        '종목 코드 6자리를 입력하면 바로 가상매수할 수 있습니다. <button type="button" class="link-btn" data-open-proxy>실시간 시세 연결</button></div>' + direct;
      return;
    }

    resBox.innerHTML = '<div class="search-hint">검색 중...</div>';
    searchStocks(q).then(function (r) {
      if (!r.ok) {
        resBox.innerHTML = '<div class="search-hint">검색에 실패했습니다. (' + esc(r.error || r.reason) + ")</div>";
        if (r.reason === "error") {
          state.quoteStatus = "failed";
          state.quoteError = r.error || "";
          renderQuoteStatus();
        }
        return;
      }
      if (!r.items.length) {
        resBox.innerHTML = '<div class="search-hint">검색 결과가 없어요.</div>';
        return;
      }
      state.searchItems = r.items;
      resBox.innerHTML = r.items.map(function (it) {
        return (
          '<div class="search-item" data-scode="' + esc(it.code) + '" data-sname="' + esc(it.name) + '" data-smarket="' + esc(it.market || "") + '">' +
          "<div><span class=\"stock-name\" style=\"font-size:13.5px;\">" + esc(it.name) + "</span>" +
          '<span class="stock-code mono">' + esc(it.code) + "</span>" +
          '<span class="stock-code">' + esc(it.market || "") + "</span></div>" +
          '<span class="buy-btn picked" style="font-size:11.5px;padding:4px 8px;">시세·매수</span></div>'
        );
      }).join("");
    });
  }

  // 검색 결과 클릭 (동적 요소)
  document.addEventListener("click", function (e) {
    var row = e.target.closest ? e.target.closest("[data-scode],[data-direct-code]") : null;
    if (!row) return;
    var resBox = $("stockSearchResults");
    var code = row.getAttribute("data-scode") || row.getAttribute("data-direct-code");
    var name = row.getAttribute("data-sname") || "코드 " + code;
    var market = row.getAttribute("data-smarket") || "직접 입력";
    if (resBox) resBox.classList.add("hidden");
    $("stockSearchInput").value = "";

    var open = function () {
      var q = state.quotes[code];
      openBuyModal({
        date: state.activeDate,
        code: code,
        name: name,
        price: q ? C.won(q.price) : "시세 없음",
        numPrice: q ? q.price : 0,
        chg: q ? C.pct(q.ratio) : "-",
        chgCls: q ? (q.ratio > 0 ? "pos" : q.ratio < 0 ? "neg" : "neu") : "neu",
        note: q ? "검색 종목 · 시가 " + C.fmtNum(q.open) + " · 고 " + C.fmtNum(q.high) + " · 저 " + C.fmtNum(q.low) : market + " 검색 종목",
        sector: market + " 개별 검색"
      });
    };

    if (state.settings.proxyUrl) refreshQuotes({ extraCodes: [code], silent: true }).then(open);
    else open();
  });

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
