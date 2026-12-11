/**
 * 주도섹터 모닝 브리핑 — 시세·검색 CORS 프록시 (Cloudflare Worker)
 * =============================================================
 * GitHub Pages(정적 호스팅)에서는 네이버 금융 API를 직접 부를 수 없다(CORS 차단).
 * 이 Worker가 대신 네이버를 호출하고, 허용한 사이트에만 CORS 헤더를 붙여 돌려준다.
 *
 * 엔드포인트
 *   GET /health                  상태 확인  { ok, service, time, upstream }
 *   GET /quotes?codes=005930,000660   국내 주식 시세 (최대 60종목)
 *   GET /search?q=삼성전자            종목 검색 (최대 10건)
 *   OPTIONS *                    CORS preflight
 *
 * 환경 변수(wrangler.toml [vars])
 *   ALLOWED_ORIGINS  쉼표로 구분한 허용 오리진. 기본값은 이 앱의 GitHub Pages 주소.
 *                    "*" 로 두면 모든 사이트에 열린다(권장하지 않음).
 *   QUOTE_TTL        시세 캐시 초 (기본 15)
 *   SEARCH_TTL       검색 캐시 초 (기본 300)
 *
 * 배포: sector-briefing/README.md 참고.
 */

const DEFAULT_ALLOWED_ORIGINS = [
  "https://ymj1019-crypto.github.io",
  "http://localhost:8080",
  "http://127.0.0.1:8080",
  "http://localhost:5500",
  "http://127.0.0.1:5500"
];

const UPSTREAM_QUOTE = "https://polling.finance.naver.com/api/realtime/domestic/stock/";
const UPSTREAM_SEARCH = "https://ac.stock.naver.com/ac";
const UA =
  "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36";

const MAX_CODES = 60;
const CHUNK = 25;

/* ---------- 캐시 (Cache API + 메모리 fallback) ---------- */

const memoryCache = new Map(); // key -> { expires, body }

function memGet(key) {
  const hit = memoryCache.get(key);
  if (!hit) return null;
  if (hit.expires < Date.now()) {
    memoryCache.delete(key);
    return null;
  }
  return hit.body;
}

function memSet(key, body, ttl) {
  if (memoryCache.size > 500) memoryCache.clear();
  memoryCache.set(key, { expires: Date.now() + ttl * 1000, body });
}

async function cacheGet(request, key) {
  const fromMem = memGet(key);
  if (fromMem) return fromMem;
  if (typeof caches === "undefined" || !caches.default) return null;
  try {
    const hit = await caches.default.match(new Request(new URL("/__cache/" + encodeURIComponent(key), request.url)));
    if (!hit) return null;
    const body = await hit.json();
    return body;
  } catch (e) {
    return null;
  }
}

function cachePut(request, ctx, key, body, ttl) {
  memSet(key, body, ttl);
  if (typeof caches === "undefined" || !caches.default) return;
  try {
    const req = new Request(new URL("/__cache/" + encodeURIComponent(key), request.url));
    const res = new Response(JSON.stringify(body), {
      headers: { "Content-Type": "application/json", "Cache-Control": "max-age=" + Math.max(1, ttl) }
    });
    const put = caches.default.put(req, res);
    if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(put);
  } catch (e) {
    /* 캐시 실패는 무시 — 응답에는 영향 없음 */
  }
}

/* ---------- CORS ---------- */

function allowedOrigins(env) {
  const raw = env && env.ALLOWED_ORIGINS ? String(env.ALLOWED_ORIGINS) : "";
  const list = raw
    ? raw.split(",").map((s) => s.trim()).filter(Boolean)
    : DEFAULT_ALLOWED_ORIGINS.slice();
  return list;
}

function originMatches(allowed, origin) {
  if (!origin) return false;
  if (allowed.includes("*")) return true;
  const normalized = origin.replace(/\/+$/, "").toLowerCase();
  return allowed.some((entry) => {
    const a = String(entry).replace(/\/+$/, "").toLowerCase();
    if (a === normalized) return true;
    // 스킴을 생략한 host 항목도 허용 (예: ymj1019-crypto.github.io)
    if (!/^https?:\/\//.test(a) && normalized.replace(/^https?:\/\//, "") === a) return true;
    return false;
  });
}

function corsHeaders(env, origin) {
  const headers = {
    "Access-Control-Allow-Methods": "GET, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Max-Age": "86400",
    Vary: "Origin"
  };
  if (origin && originMatches(allowedOrigins(env), origin)) {
    headers["Access-Control-Allow-Origin"] = origin;
  }
  return headers;
}

function json(body, status, env, origin, extra) {
  return new Response(JSON.stringify(body), {
    status: status || 200,
    headers: Object.assign(
      { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
      corsHeaders(env, origin),
      extra || {}
    )
  });
}

/* ---------- 값 정리 ---------- */

function toInt(v) {
  if (typeof v === "number") return Number.isFinite(v) && v > 0 ? Math.round(v) : 0;
  const digits = String(v == null ? "" : v).replace(/[^0-9]/g, "");
  return digits ? Number(digits) : 0;
}

function toRatio(v) {
  if (typeof v === "number") return Number.isFinite(v) ? v : 0;
  const n = parseFloat(String(v == null ? "" : v).replace(/[^0-9.+-]/g, ""));
  return Number.isFinite(n) ? n : 0;
}

function parseCodes(raw) {
  const seen = new Set();
  const out = [];
  String(raw || "")
    .split(",")
    .forEach((c) => {
      const code = c.trim();
      if (!/^\d{6}$/.test(code) || seen.has(code)) return;
      seen.add(code);
      out.push(code);
    });
  return out.slice(0, MAX_CODES);
}

function pick() {
  for (let i = 0; i < arguments.length; i += 1) {
    const v = arguments[i];
    if (v !== undefined && v !== null && String(v).trim() !== "") return v;
  }
  return "";
}

function normalizeQuote(item) {
  const code = String(item.itemCode || "").trim();
  if (!/^\d{6}$/.test(code)) return null;
  // 네이버는 closePriceRaw(숫자 문자열)를 주지만, 형식이 바뀌어도 숫자만 남겨 파싱한다
  return {
    code,
    name: String(item.stockName || ""),
    price: toInt(pick(item.closePriceRaw, item.closePrice)),
    diff: String(pick(item.compareToPreviousClosePriceRaw, item.compareToPreviousClosePrice, "0")),
    ratio: String(pick(item.fluctuationsRatioRaw, item.fluctuationsRatio, "0")),
    ratioNum: toRatio(pick(item.fluctuationsRatioRaw, item.fluctuationsRatio, "0")),
    open: toInt(pick(item.openPriceRaw, item.openPrice)),
    high: toInt(pick(item.highPriceRaw, item.highPrice)),
    low: toInt(pick(item.lowPriceRaw, item.lowPrice)),
    marketStatus: String(item.marketStatus || ""),
    tradedAt: String(item.localTradedAt || "")
  };
}

/* ---------- 업스트림 호출 ---------- */

async function fetchQuotes(codes) {
  const quotes = {};
  let upstreamOk = 0;
  const errors = [];

  for (let i = 0; i < codes.length; i += CHUNK) {
    const chunk = codes.slice(i, i + CHUNK);
    const url = UPSTREAM_QUOTE + chunk.join(",");
    try {
      const res = await fetch(url, {
        headers: { "User-Agent": UA, Accept: "application/json" },
        cf: { cacheTtl: 5, cacheEverything: true }
      });
      if (!res.ok) {
        errors.push("upstream_" + res.status);
        continue;
      }
      upstreamOk += 1;
      const data = await res.json();
      (data.datas || []).forEach((item) => {
        const q = normalizeQuote(item);
        if (q && q.price > 0) quotes[q.code] = q;
      });
    } catch (e) {
      errors.push("upstream_error");
    }
  }
  return { quotes, upstreamOk, errors };
}

async function fetchSearch(q) {
  const url = UPSTREAM_SEARCH + "?q=" + encodeURIComponent(q) + "&target=stock";
  const res = await fetch(url, { headers: { "User-Agent": UA, Accept: "application/json" } });
  if (!res.ok) throw new Error("upstream_" + res.status);
  const data = await res.json();
  const items = [];
  (data.items || []).forEach((it) => {
    if (it.nationCode !== "KOR") return;
    const code = String(it.code || "");
    if (!/^\d{6}$/.test(code)) return;
    items.push({ code, name: String(it.name || ""), market: String(it.typeName || it.typeCode || "") });
    if (items.length >= 10) return;
  });
  return items.slice(0, 10);
}

/* ---------- 핸들러 ---------- */

async function handleQuotes(request, env, ctx, origin) {
  const url = new URL(request.url);
  const codes = parseCodes(url.searchParams.get("codes"));
  if (!codes.length) {
    return json({ ok: true, quotes: {}, note: "codes 파라미터에 6자리 종목코드를 쉼표로 구분해 주세요." }, 200, env, origin);
  }

  const ttl = Number(env && env.QUOTE_TTL) > 0 ? Number(env.QUOTE_TTL) : 15;
  const sorted = codes.slice().sort();
  const cacheKey = "quotes:" + sorted.join(",");

  const cached = await cacheGet(request, cacheKey);
  if (cached) {
    return json(Object.assign({}, cached, { cached: true }), 200, env, origin, {
      "Cache-Control": "public, max-age=" + ttl
    });
  }

  const result = await fetchQuotes(sorted);
  const body = {
    ok: result.upstreamOk > 0 || Object.keys(result.quotes).length > 0,
    quotes: result.quotes,
    requested: codes.length,
    upstream: result.upstreamOk,
    errors: result.errors.length ? result.errors : undefined,
    servedAt: new Date().toISOString()
  };
  if (body.ok) cachePut(request, ctx, cacheKey, body, ttl);
  return json(body, body.ok ? 200 : 502, env, origin, {
    "Cache-Control": body.ok ? "public, max-age=" + ttl : "no-store"
  });
}

async function handleSearch(request, env, ctx, origin) {
  const url = new URL(request.url);
  const q = String(url.searchParams.get("q") || "").trim().slice(0, 40);
  if (!q) return json({ ok: true, items: [] }, 200, env, origin);

  const ttl = Number(env && env.SEARCH_TTL) > 0 ? Number(env.SEARCH_TTL) : 300;
  const cacheKey = "search:" + q.toLowerCase();
  const cached = await cacheGet(request, cacheKey);
  if (cached) {
    return json(Object.assign({}, cached, { cached: true }), 200, env, origin, {
      "Cache-Control": "public, max-age=" + ttl
    });
  }

  try {
    const items = await fetchSearch(q);
    const body = { ok: true, items, servedAt: new Date().toISOString() };
    cachePut(request, ctx, cacheKey, body, ttl);
    return json(body, 200, env, origin, { "Cache-Control": "public, max-age=" + ttl });
  } catch (e) {
    return json({ ok: false, items: [], error: String(e.message || e) }, 502, env, origin);
  }
}

export default {
  async fetch(request, env, ctx) {
    const origin = request.headers.get("Origin") || "";
    const method = request.method.toUpperCase();
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";

    if (method === "OPTIONS") {
      if (origin && !originMatches(allowedOrigins(env), origin)) {
        return json(
          { ok: false, error: "origin_not_allowed", origin, hint: "Worker 의 ALLOWED_ORIGINS 에 이 사이트 주소를 추가하세요." },
          403,
          env,
          origin
        );
      }
      return new Response(null, { status: 204, headers: corsHeaders(env, origin) });
    }

    if (method !== "GET" && method !== "HEAD") {
      return json({ ok: false, error: "method_not_allowed" }, 405, env, origin);
    }

    if (origin && !originMatches(allowedOrigins(env), origin)) {
      return json(
        {
          ok: false,
          error: "origin_not_allowed",
          origin,
          allowed: allowedOrigins(env),
          hint: "Worker 의 ALLOWED_ORIGINS(환경 변수)에 이 사이트 주소를 추가하세요."
        },
        403,
        env,
        origin
      );
    }

    try {
      if (path === "/" ) {
        return json(
          {
            ok: true,
            service: "sector-briefing-quote-proxy",
            endpoints: ["/health", "/quotes?codes=005930,000660", "/search?q=삼성전자"],
            allowedOrigins: allowedOrigins(env)
          },
          200,
          env,
          origin
        );
      }
      if (path === "/health") {
        return json(
          {
            ok: true,
            service: "sector-briefing-quote-proxy",
            time: new Date().toISOString(),
            upstream: UPSTREAM_QUOTE,
            allowedOrigins: allowedOrigins(env)
          },
          200,
          env,
          origin
        );
      }
      if (path === "/quotes") return await handleQuotes(request, env, ctx, origin);
      if (path === "/search") return await handleSearch(request, env, ctx, origin);
      return json({ ok: false, error: "not_found", path }, 404, env, origin);
    } catch (e) {
      return json({ ok: false, error: "worker_error", message: String((e && e.message) || e) }, 500, env, origin);
    }
  }
};

/* Node.js 기반 단위테스트에서 내부 함수를 확인할 수 있도록 노출 */
export const __internal = {
  parseCodes,
  normalizeQuote,
  allowedOrigins,
  originMatches,
  corsHeaders,
  toInt,
  toRatio
};
