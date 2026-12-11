#!/usr/bin/env node
/**
 * 주도섹터 브리핑 독립 웹 버전 — 문법·로직 검증 스크립트
 *
 *   node tests/run-tests.js
 *
 * 외부 의존성 없음. Node 18+ (전역 fetch/Request/Response 사용).
 */
"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");
const { execFileSync } = require("child_process");
const { pathToFileURL } = require("url");

const ROOT = path.resolve(__dirname, "..");
const C = require(path.join(ROOT, "assets", "core.js"));

let pass = 0;
const failures = [];

function ok(name, cond, detail) {
  if (cond) {
    pass += 1;
  } else {
    failures.push(name + (detail ? " — " + detail : ""));
    console.error("  ✗ " + name + (detail ? " — " + detail : ""));
  }
}

function eq(name, actual, expected) {
  ok(name, JSON.stringify(actual) === JSON.stringify(expected), "기대 " + JSON.stringify(expected) + " / 실제 " + JSON.stringify(actual));
}

function group(title) {
  console.log("\n■ " + title);
}

function throwsNot(name, fn) {
  try {
    fn();
    pass += 1;
  } catch (e) {
    failures.push(name + " — " + e.message);
    console.error("  ✗ " + name + " — " + e.message);
  }
}

/* =========================================================
 * 1. 숫자·호가단위
 * ======================================================= */
group("숫자·호가단위");
eq("parseNum 숫자", C.num(180300), 180300);
eq("parseNum 쉼표 문자열", C.num("180,300원"), 180300);
eq("parseNum 빈 값", C.num(""), 0);
eq("fmtNum 0은 빈 문자열", C.fmtNum(0), "");
eq("fmtNum 1000000", C.fmtNum(1000000), "1,000,000");
eq("won 반올림", C.won(1234.6), "1,235원");
eq("pct 부호", C.pct(2.345), "+2.35%");
eq("pct 음수", C.pct(-1.2), "-1.20%");

eq("호가 1,990 → 1", C.getKrxTick(1990, 1), 1);
eq("호가 2,000 → 5", C.getKrxTick(2000, 1), 5);
eq("호가 4,999 → 5", C.getKrxTick(4999, 1), 5);
eq("호가 5,000 → 10", C.getKrxTick(5000, 1), 10);
eq("호가 19,900 → 10", C.getKrxTick(19900, 1), 10);
eq("호가 20,000 → 50", C.getKrxTick(20000, 1), 50);
eq("호가 49,000 → 50", C.getKrxTick(49000, 1), 50);
eq("호가 50,000 → 100", C.getKrxTick(50000, 1), 100);
eq("호가 180,300 → 100", C.getKrxTick(180300, 1), 100);
eq("호가 200,000 → 500", C.getKrxTick(200000, 1), 500);
eq("호가 500,000 → 1,000", C.getKrxTick(500000, 1), 1000);
eq("호가 내림 경계 2,000", C.getKrxTick(2000, -1), 1);
eq("호가 내림 경계 2,005", C.getKrxTick(2005, -1), 5);
eq("호가 정렬 올림", C.alignToTick(180350, 1), 180400);
eq("호가 정렬 내림", C.alignToTick(180350, -1), 180300);
eq("코드 검증 성공", C.isValidCode("005930"), true);
eq("코드 검증 실패(5자리)", C.isValidCode("05930"), false);
eq("코드 검증 실패(문자)", C.isValidCode("00593A"), false);

/* =========================================================
 * 2. 계좌 모델 · 마이그레이션
 * ======================================================= */
group("계좌 모델·마이그레이션");
const NOW = Date.parse("2026-12-11T09:00:00+09:00");
const base = C.emptyStore("테스트", NOW, 0.42);
eq("빈 스토어 스키마", base.schemaVersion, 2);
eq("빈 스토어 프로필 1개", base.profiles.length, 1);
eq("활성 프로필 지정", base.activeProfileId, base.profiles[0].id);
eq("기본 시드", base.profiles[0].config.initialCash, 10000000);

const legacy = C.migrateStore({ config: { initialCash: 5000000, orderSize: 400000 }, positions: [{ id: 1, code: "005930", name: "삼성전자", date: "2026-12-10", entryPrice: 180000, qty: 3, amount: 540000, status: "open" }] }, NOW, 0.5);
ok("구형 데이터 마이그레이션 경고", legacy.warnings.includes("legacy_converted"));
eq("구형 데이터 보존", legacy.store.profiles[0].positions.length, 1);
eq("구형 시드 보존", legacy.store.profiles[0].config.initialCash, 5000000);

const recovered = C.migrateStore("broken-string", NOW, 0.6);
eq("손상 데이터 복구", recovered.store.profiles.length, 1);

const badPositions = C.migrateStore({ profiles: [{ id: "p1", name: "A", config: {}, positions: [
  { code: "ABC", entryPrice: 1000, qty: 1 },
  { code: "005930", entryPrice: 0, qty: 1 },
  { code: "000660", entryPrice: 100000, qty: 2, amount: 200000 }
] }] }, NOW, 0.7);
eq("잘못된 포지션 제거", badPositions.store.profiles[0].positions.length, 1);
eq("남은 포지션 코드", badPositions.store.profiles[0].positions[0].code, "000660");

/* =========================================================
 * 3. 매수 · 평가 · 청산
 * ======================================================= */
group("매수·평가·청산");
let store = C.emptyStore("거래", NOW, 0.11);
let prof = C.activeProfile(store);

let r = C.addBuy(prof, { date: "2026-12-11", code: "005930", name: "삼성전자", sector: "AI 반도체", entryPrice: 100000, qty: 10 }, NOW);
ok("매수 성공", r.ok, JSON.stringify(r));
let acc = C.summary(prof, {});
eq("매수 후 현금", acc.cash, 9000000);
eq("매수 후 평가액", acc.openEval, 1000000);
eq("매수 후 손익", acc.totalPnl, 0);
eq("보유 종목 수", acc.openList.length, 1);

acc = C.summary(prof, { "005930": { code: "005930", price: 120000, ratio: 2.0, savedAt: "2026-12-11T09:10:00+09:00" } });
eq("시세 반영 평가액", acc.openEval, 1200000);
eq("시세 반영 손익", acc.totalPnl, 200000);
eq("수익률", Math.round(acc.totalRetPct * 100) / 100, 2);
eq("시세 반영 종목수", acc.liveCount, 1);

r = C.addBuy(prof, { date: "2026-12-11", code: "005930", name: "삼성전자", entryPrice: 140000, qty: 5 }, NOW);
ok("추가매수 병합", r.ok && r.merged === true);
eq("병합 후 수량", prof.positions.length, 1);
eq("병합 후 수량 값", prof.positions[0].qty, 15);
eq("병합 평균단가", prof.positions[0].entryPrice, Math.round((1000000 + 700000) / 15));

r = C.addBuy(prof, { date: "2026-12-11", code: "000660", name: "SK하이닉스", entryPrice: 1000000, qty: 100 }, NOW);
ok("잔고 초과 주문 거부", !r.ok && r.error === "insufficient_cash", JSON.stringify(r));
r = C.addBuy(prof, { code: "000660", entryPrice: 0, qty: 1 }, NOW);
ok("가격 0 거부", !r.ok && r.error === "invalid_price");
r = C.addBuy(prof, { code: "000660", entryPrice: 1000, qty: 0 }, NOW);
ok("수량 0 거부", !r.ok && r.error === "invalid_qty");
r = C.addBuy(prof, { code: "12345", entryPrice: 1000, qty: 1 }, NOW);
ok("잘못된 코드 거부", !r.ok && r.error === "invalid_code");

// 수동 시세
r = C.setManualPrice(prof, "005930", 130000);
ok("수동 현재가 저장", r.ok && prof.manualPrices["005930"] === 130000);
acc = C.summary(prof, {});
eq("수동가 반영 평가액", acc.openEval, 15 * 130000);

// 청산
const posId = prof.positions[0].id;
const pnlBefore = C.summary(prof, {}).totalPnl;
r = C.closePosition(prof, posId, 150000);
ok("청산 성공", r.ok, JSON.stringify(r));
acc = C.summary(prof, {});
eq("청산 후 보유 0", acc.openList.length, 0);
eq("청산 후 청산 1", acc.closedList.length, 1);
eq("청산 손익", acc.realizedPnl, 15 * 150000 - prof.positions[0].amount);
eq("청산 적중률", acc.hitRate, 100);
eq("청산 후 현금", acc.cash, 10000000 + acc.realizedPnl);
ok("총손익 유지", Math.abs(acc.totalPnl - (pnlBefore + (150000 - 130000) * 15)) < 1, "청산 전 " + pnlBefore + " → 후 " + acc.totalPnl);

r = C.closePosition(prof, posId, 150000);
ok("이미 청산된 포지션 재청산 거부", !r.ok && r.error === "not_found");

// 초기화
C.resetPositions(prof);
eq("잔고 초기화 후 포지션 0", prof.positions.length, 0);
eq("잔고 초기화 후 수동가 초기화", Object.keys(prof.manualPrices).length, 0);

/* =========================================================
 * 4. 프로필(다중 사용자) 관리
 * ======================================================= */
group("프로필 관리");
store = C.emptyStore("A", NOW, 0.21);
const pA = C.activeProfile(store);
const pB = C.addProfile(store, "B", NOW, 0.22);
eq("프로필 2개", store.profiles.length, 2);
eq("새 프로필이 활성", C.activeProfile(store).id, pB.id);
eq("프로필별 잔고 분리", C.summary(pA, {}).cash, 10000000);
C.addBuy(pB, { date: "2026-12-11", code: "005930", name: "삼성전자", entryPrice: 100000, qty: 1 }, NOW);
eq("B만 잔고 사용", C.summary(pB, {}).cash, 9900000);
eq("A는 그대로", C.summary(pA, {}).cash, 10000000);
C.renameProfile(store, pB.id, "엄마 계좌");
eq("이름 변경", C.activeProfile(store).name, "엄마 계좌");
C.selectProfile(store, pA.id);
eq("프로필 전환", C.activeProfile(store).id, pA.id);
ok("마지막 프로필 삭제 방지", C.deleteProfile(C.migrateStore({ profiles: [{ id: "only", name: "only", positions: [] }] }, NOW).store, "only") === false);
C.deleteProfile(store, pB.id);
eq("프로필 삭제 후 1개", store.profiles.length, 1);
eq("삭제 후 활성 유지", C.activeProfile(store).id, pA.id);

/* =========================================================
 * 5. 백업 · 복원
 * ======================================================= */
group("백업·복원");
store = C.emptyStore("백업", NOW, 0.31);
prof = C.activeProfile(store);
C.addBuy(prof, { date: "2026-12-11", code: "468530", name: "프로티나", entryPrice: 71900, qty: 10 }, NOW);
const exported = C.exportStore(store, prof.id, NOW);
const roundTrip = C.importStore(JSON.stringify(exported), NOW, 0.32);
ok("내보내기→불러오기 성공", roundTrip.ok, JSON.stringify(roundTrip));
eq("복원된 포지션 수", roundTrip.store.profiles[0].positions.length, 1);
eq("복원된 종목", roundTrip.store.profiles[0].positions[0].code, "468530");
eq("복원된 잔고", C.summary(roundTrip.store.profiles[0], {}).cash, 10000000 - 719000);

ok("깨진 JSON 거부", !C.importStore("{not json").ok);
ok("다른 앱 백업 거부", !C.importStore({ app: "other-app", store: { profiles: [] } }).ok);
const emptyImport = C.importStore({}, NOW, 0.34);
ok("빈 페이로드는 새 계좌로 복구", emptyImport.ok && emptyImport.store.profiles.length === 1 && emptyImport.store.profiles[0].positions.length === 0, JSON.stringify(emptyImport.stats || emptyImport.error));

const legacyImport = C.importStore({ config: { initialCash: 5000000 }, positions: [] }, NOW, 0.33);
ok("구형 백업 허용", legacyImport.ok);
ok("파일명 형식", /^sector-briefing-.+-\d{8}\.json$/.test(C.exportFileName("내 계좌", NOW)), C.exportFileName("내 계좌", NOW));

/* =========================================================
 * 6. 프록시 URL · 요청 생성
 * ========================================================= */
group("프록시 URL");
eq("https 정규화", C.normalizeProxyUrl("https://abc.workers.dev/").url, "https://abc.workers.dev");
eq("스킴 자동 보완", C.normalizeProxyUrl("abc.workers.dev").url, "https://abc.workers.dev");
eq("엔드포인트 경로 제거", C.normalizeProxyUrl("https://abc.workers.dev/quotes?codes=1").url, "https://abc.workers.dev");
eq("하위 경로 유지", C.normalizeProxyUrl("https://example.com/proxy/").url, "https://example.com/proxy");
ok("http 원격 거부", !C.normalizeProxyUrl("http://abc.workers.dev").ok);
ok("localhost http 허용", C.normalizeProxyUrl("http://localhost:8787").ok);
ok("빈 값 거부", !C.normalizeProxyUrl("").ok);
ok("쓰레기 값 거부", !C.normalizeProxyUrl("javascript:alert(1)").ok);

eq("시세 URL 생성", C.buildQuoteUrl("https://abc.workers.dev", ["005930", "000660"]), "https://abc.workers.dev/quotes?codes=005930,000660");
eq("중복·잘못된 코드 제거", C.buildQuoteUrl("https://abc.workers.dev/", ["005930", "005930", "12", "abcdef"]), "https://abc.workers.dev/quotes?codes=005930");
eq("코드 없으면 빈 문자열", C.buildQuoteUrl("https://abc.workers.dev", []), "");
eq("검색 URL 인코딩", C.buildSearchUrl("https://abc.workers.dev", "삼성 전자"), "https://abc.workers.dev/search?q=%EC%82%BC%EC%84%B1%20%EC%A0%84%EC%9E%90");
eq("health URL", C.buildHealthUrl("https://abc.workers.dev"), "https://abc.workers.dev/health");

/* =========================================================
 * 6-1. 계좌 색상 · 시드 프리셋 (이번 UX 개선)
 * ======================================================= */
group("계좌 색상·시드 프리셋");
eq("기초 시드 프리셋 상향", C.SEED_OPTIONS, [10000000, 30000000, 50000000, 100000000]);
eq("매수 금액 프리셋 상향", C.ORDER_SIZE_OPTIONS, [1000000, 3000000, 5000000, 10000000]);
eq("천자리 쉼표 직접 입력", C.parseMoneyInput("20,000,000"), 20000000);
eq("직접 입력 금액 재표시", C.formatMoneyInput(20000000), "20,000,000");
eq("2억 원 시드 허용", C.sanitizeConfig({ initialCash: 200000000 }).initialCash, 200000000);
eq("프리셋 시드 유지", C.sanitizeConfig({ initialCash: 50000000 }).initialCash, 50000000);

const colorStore = C.emptyStore("색상 A", NOW, 0.81);
ok("첫 계좌 포인트 색", C.isHexColor(colorStore.profiles[0].color), colorStore.profiles[0].color);
const colorB = C.addProfile(colorStore, "색상 B", NOW, 0.82);
C.addProfile(colorStore, "색상 C", NOW, 0.83);
ok("계좌마다 다른 포인트 색", new Set(colorStore.profiles.map((p) => p.color)).size === 3, JSON.stringify(colorStore.profiles.map((p) => p.color)));
eq("활성 계좌 색 조회", C.profileColor(colorStore, colorB.id), colorB.color);
ok("계좌 색 팔레트 4색 이상", C.PROFILE_COLORS.length >= 4);

const legacyColors = C.migrateStore({ profiles: [{ id: "old1", name: "구 계좌1" }, { id: "old2", name: "구 계좌2" }] }, NOW, 0.84).store;
ok("구 계좌에 색 자동 부여", legacyColors.profiles.every((p) => C.isHexColor(p.color)));
ok("구 계좌 색 서로 다름", legacyColors.profiles[0].color !== legacyColors.profiles[1].color);

const switchStore = C.emptyStore("전환 A", NOW, 0.85);
const profA = C.activeProfile(switchStore);
C.addBuy(profA, { date: "2026-12-11", code: "005930", name: "삼성전자", entryPrice: 100000, qty: 2 }, NOW);
const profB = C.addProfile(switchStore, "전환 B", NOW, 0.86);
C.selectProfile(switchStore, profA.id);
eq("전환 후 A 시드", C.summary(C.activeProfile(switchStore), {}).cfg.initialCash, 10000000);
eq("전환 후 A 보유 종목", C.summary(C.activeProfile(switchStore), {}).openList.length, 1);
C.selectProfile(switchStore, profB.id);
eq("전환 후 B 보유 종목", C.summary(C.activeProfile(switchStore), {}).openList.length, 0);
eq("전환 후 B 평가손익", C.summary(C.activeProfile(switchStore), {}).totalPnl, 0);

/* =========================================================
 * 7. 브리핑 데이터 검증
 * ======================================================= */
group("브리핑 데이터");
const dataPath = path.join(ROOT, "data", "briefing.json");
ok("briefing.json 존재", fs.existsSync(dataPath));
const payload = JSON.parse(fs.readFileSync(dataPath, "utf8"));
ok("briefings 배열", Array.isArray(payload.briefings) && payload.briefings.length >= 1);
const b0 = payload.briefings[0];
eq("TOP 7 섹터", b0.sectors.length, 7);
b0.sectors.forEach((s, i) => {
  ok("섹터 " + (i + 1) + " 대장주 코드", C.isValidCode(s.lead && s.lead.code), String(s.lead && s.lead.code));
});
ok("뉴스 4건 이상", b0.news.length >= 4);
ok("지수 4개", b0.indices.length === 4);
const allCodes = C.uniqueCodes(payload.briefings, []);
ok("수집 코드 20개 이상", allCodes.length >= 20, String(allCodes.length));
allCodes.forEach((code) => ok("수집 코드 " + code + " 형식", C.isValidCode(code)));

// briefing.js 동기화
const genOut = execFileSync(process.execPath, [path.join(ROOT, "tools", "build-data.js"), "--check"], { encoding: "utf8", cwd: ROOT });
ok("briefing.js 동기화", /OK/.test(genOut), genOut.trim());

/* =========================================================
 * 8. 문법 검사 · 정적 검사
 * ======================================================= */
group("문법·정적 검사");
const jsFiles = ["assets/core.js", "assets/app.js", "tools/build-data.js", "tests/run-tests.js"];
jsFiles.forEach((rel) => {
  const abs = path.join(ROOT, rel);
  try {
    execFileSync(process.execPath, ["--check", abs], { stdio: "pipe" });
    pass += 1;
  } catch (e) {
    failures.push("문법 오류 " + rel);
    console.error("  ✗ 문법 오류 " + rel + "\n" + String(e.stderr || e.message));
  }
});

// 워커는 ESM — .mjs 사본으로 문법 검사
const workerSrc = fs.readFileSync(path.join(ROOT, "worker", "cloudflare-worker.js"), "utf8");
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "sbw-"));
const tmpWorker = path.join(tmpDir, "worker-check.mjs");
fs.writeFileSync(tmpWorker, workerSrc);
try {
  execFileSync(process.execPath, ["--check", tmpWorker], { stdio: "pipe" });
  pass += 1;
} catch (e) {
  failures.push("워커 문법 오류");
  console.error("  ✗ 워커 문법 오류\n" + String(e.stderr || e.message));
}

const html = fs.readFileSync(path.join(ROOT, "index.html"), "utf8");
ok("브리지 의존 없음(prompt:)", !/prompt:/.test(html));
ok("api 엔드포인트 호출 없음", !/\bapi\/(account|quotes|search|load)/.test(html + fs.readFileSync(path.join(ROOT, "assets", "app.js"), "utf8")));
ok("피클 전역 참조 없음", !/window\.pickle|pickle\b/i.test(html.replace(/피클/g, "")));
ok("X-User 헤더 없음", !/X-User/.test(html + fs.readFileSync(path.join(ROOT, "assets", "app.js"), "utf8")));

const assets = ["assets/styles.css", "assets/core.js", "assets/app.js", "data/briefing.js"];
assets.forEach((rel) => {
  ok("index.html 참조 " + rel, html.indexOf(rel) >= 0);
  ok("파일 존재 " + rel, fs.existsSync(path.join(ROOT, rel)));
});

// app.js 가 쓰는 DOM id 가 모두 index.html 에 있는지
const appJs = fs.readFileSync(path.join(ROOT, "assets", "app.js"), "utf8");
const idRefs = new Set();
const idRe = /\$\("([A-Za-z0-9_-]+)"\)/g;
let m;
while ((m = idRe.exec(appJs))) idRefs.add(m[1]);
const missing = [...idRefs].filter((id) => html.indexOf('id="' + id + '"') < 0);
ok("app.js 참조 id 모두 존재", missing.length === 0, "누락: " + missing.join(", "));

// HTML 안의 script 태그는 모두 src 를 가져야 한다(인라인 로직 없음)
const scriptTags = html.match(/<script[^>]*>/g) || [];
ok("모든 script 에 src", scriptTags.every((t) => /\ssrc=/.test(t)), scriptTags.join(" | "));

// 인라인 이벤트 핸들러 금지(정적 검사)
ok("인라인 onclick 없음", !/\son(click|change|input)=/i.test(html));

/* =========================================================
 * 8-1. 기본 설정 화면 단순화 · 계좌 전환 UI (이번 UX 개선)
 * ======================================================= */
group("웹 화면 단순화");
const htmlNoAdvanced = html.replace(/<details[\s\S]*?<\/details>/gi, "");
ok("기본 화면에 개발자 용어 없음", !/Cloudflare|ALLOWED_ORIGINS|workers\.dev|\?proxy|sector-briefing\/worker|프록시/i.test(htmlNoAdvanced));
ok("개발자 용어는 문서 전체에서 제거", !/Cloudflare|ALLOWED_ORIGINS|workers\.dev|sector-briefing\/worker|프록시/i.test(html));
ok("고급 연결 설정 details", /<details[^>]*advanced-settings[^>]*>[\s\S]*?<summary[^>]*>고급 연결 설정<\/summary>/.test(html));
ok("시세 주소 입력은 고급 안에", /<details[^>]*advanced-settings[\s\S]*id="settingsProxyInput"[\s\S]*<\/details>/.test(html));
ok("내역 파일 저장·불러오기 문구", html.includes("내역 파일로 저장") && html.includes("내역 파일 불러오기"));
ok("JSON 내보내기 문구 제거", !/JSON 내보내기|JSON 불러오기/.test(html) && !/JSON 내보내기|JSON 불러오기/.test(appJs));
ok("매수 프리셋 상향 노출", ["1000000", "3000000", "5000000", "10000000"].every((v) => html.includes('data-preset="' + v + '"')));
ok("옛 매수 프리셋 제거", !/data-preset="400000"|data-preset="2000000"/.test(html));
ok("계좌 전환 칩 UI", appJs.includes("data-account-chip") && appJs.includes("data-account-add") && appJs.includes("계좌 전환"));
ok("계좌 배지 색 렌더", appJs.includes("accountColor(") && appJs.includes("--acc:") && html.includes("settingsColorDot"));
ok("직접 시드 입력 UI", appJs.includes("data-seed-custom") && appJs.includes("parseMoneyInput"));
ok("계좌 전환 시 즉시 재렌더", /function switchAccount\([\s\S]*?renderAll\(\)/.test(appJs));
ok("계좌 전환 체감 안내", appJs.includes("계좌로 전환 · 시드"));
ok("app.js에 개발자 용어 없음", !/프록시|Cloudflare|ALLOWED_ORIGINS/i.test(appJs));

// 원본 미니앱 파일은 건드리지 않는다
const miniappHtml = fs.readFileSync(path.join(ROOT, "..", "miniapp", "sector-briefing", "index.html"), "utf8");
ok("원본 미니앱 유지(1,722행)", miniappHtml.split("\n").length === 1722, String(miniappHtml.split("\n").length));
ok("원본은 여전히 api/account 사용", /api\/account/.test(miniappHtml));

/* =========================================================
 * 9. Cloudflare Worker 동작 (fetch 스텁)
 * ======================================================= */
group("Cloudflare Worker");

const QUOTE_FIXTURE = {
  datas: [
    {
      itemCode: "005930",
      stockName: "삼성전자",
      closePriceRaw: "180,300",
      compareToPreviousClosePrice: "-6,600",
      fluctuationsRatioRaw: "-3.53",
      openPriceRaw: "184,000",
      highPriceRaw: "185,000",
      lowPriceRaw: "179,000",
      marketStatus: "OPEN",
      localTradedAt: "2026-12-11T09:30:00+09:00"
    },
    { itemCode: "000660", stockName: "SK하이닉스", closePriceRaw: "1,206,000", fluctuationsRatioRaw: "-4.89" }
  ]
};
const SEARCH_FIXTURE = {
  items: [
    { code: "005930", name: "삼성전자", nationCode: "KOR", typeName: "KOSPI" },
    { code: "005935", name: "삼성전자우", nationCode: "KOR", typeName: "KOSPI" },
    { code: "AAPL", name: "Apple", nationCode: "USA", typeName: "NASDAQ" }
  ]
};

(async () => {
  const calls = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    calls.push(String(url));
    if (String(url).startsWith("https://polling.finance.naver.com")) {
      return new Response(JSON.stringify(QUOTE_FIXTURE), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    if (String(url).startsWith("https://ac.stock.naver.com")) {
      return new Response(JSON.stringify(SEARCH_FIXTURE), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    throw new Error("unexpected fetch " + url);
  };

  try {
    const mod = await import(pathToFileURL(tmpWorker).href);
    const worker = mod.default;
    const env = { ALLOWED_ORIGINS: "https://ymj1019-crypto.github.io" };
    const ctx = { waitUntil() {} };
    const call = (p, headers) => worker.fetch(new Request("https://proxy.example.workers.dev" + p, { headers: headers || {} }), env, ctx);

    let res = await call("/health", { Origin: "https://ymj1019-crypto.github.io" });
    let body = await res.json();
    eq("health 200", res.status, 200);
    eq("health ok", body.ok, true);
    eq("health CORS 허용", res.headers.get("access-control-allow-origin"), "https://ymj1019-crypto.github.io");

    res = await call("/health", { Origin: "https://evil.example.com" });
    body = await res.json();
    eq("다른 오리진 403", res.status, 403);
    eq("다른 오리진 CORS 헤더 없음", res.headers.get("access-control-allow-origin"), null);
    eq("거부 사유", body.error, "origin_not_allowed");

    res = await call("/quotes?codes=005930,000660", { Origin: "https://ymj1019-crypto.github.io" });
    body = await res.json();
    eq("시세 200", res.status, 200);
    eq("시세 2종목", Object.keys(body.quotes).length, 2);
    eq("시세 가격 숫자화", body.quotes["005930"].price, 180300);
    eq("시세 등락률", body.quotes["005930"].ratioNum, -3.53);
    eq("시세 이름", body.quotes["005930"].name, "삼성전자");

    const before = calls.length;
    res = await call("/quotes?codes=000660,005930", { Origin: "https://ymj1019-crypto.github.io" });
    body = await res.json();
    eq("캐시 적중 표시", body.cached, true);
    eq("캐시 적중 시 업스트림 재호출 없음", calls.length, before);

    res = await call("/quotes?codes=abc,12", { Origin: "https://ymj1019-crypto.github.io" });
    body = await res.json();
    eq("잘못된 코드는 빈 응답", Object.keys(body.quotes).length, 0);
    eq("잘못된 코드 200", res.status, 200);

    res = await call("/search?q=" + encodeURIComponent("삼성"), { Origin: "https://ymj1019-crypto.github.io" });
    body = await res.json();
    eq("검색 2건(해외 제외)", body.items.length, 2);
    eq("검색 첫 결과", body.items[0].code, "005930");

    res = await call("/search?q=", { Origin: "https://ymj1019-crypto.github.io" });
    body = await res.json();
    eq("빈 검색어", body.items.length, 0);

    res = await call("/nope", { Origin: "https://ymj1019-crypto.github.io" });
    eq("없는 경로 404", res.status, 404);

    const pre = await worker.fetch(
      new Request("https://proxy.example.workers.dev/quotes", { method: "OPTIONS", headers: { Origin: "https://ymj1019-crypto.github.io" } }),
      env,
      ctx
    );
    eq("preflight 204", pre.status, 204);
    eq("preflight 허용 메서드", pre.headers.get("access-control-allow-methods"), "GET, OPTIONS");

    const post = await worker.fetch(
      new Request("https://proxy.example.workers.dev/quotes", { method: "POST", headers: { Origin: "https://ymj1019-crypto.github.io" } }),
      env,
      ctx
    );
    eq("POST 거부", post.status, 405);

    eq("코드 파서 중복 제거", mod.__internal.parseCodes("005930,005930,000660,12345"), ["005930", "000660"]);
    const noRaw = mod.__internal.normalizeQuote({ itemCode: "068270", stockName: "셀트리온", closePrice: "180,000", fluctuationsRatio: "+1.20", openPrice: "179,000", highPrice: "181,000", lowPrice: "178,500" });
    eq("Raw 필드 없어도 가격 파싱", noRaw && noRaw.price, 180000);
    eq("Raw 필드 없어도 등락률 파싱", noRaw && noRaw.ratioNum, 1.2);
    eq("Raw 필드 없어도 고가 파싱", noRaw && noRaw.high, 181000);
    ok("오리진 매칭 host 표기", mod.__internal.originMatches(["ymj1019-crypto.github.io"], "https://ymj1019-crypto.github.io"));
    ok("오리진 매칭 실패", !mod.__internal.originMatches(["https://a.com"], "https://b.com"));
    ok("와일드카드 오리진", mod.__internal.originMatches(["*"], "https://anything.example"));
  } catch (e) {
    failures.push("워커 테스트 예외 — " + e.message);
    console.error("  ✗ 워커 테스트 예외 — " + (e.stack || e.message));
  } finally {
    globalThis.fetch = realFetch;
    try {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    } catch (e2) {
      /* 무시 */
    }
  }

  /* ---------- 결과 ---------- */
  console.log("\n" + "─".repeat(48));
  if (failures.length) {
    console.log("실패 " + failures.length + "건 / 통과 " + pass + "건");
    failures.forEach((f) => console.log("  - " + f));
    process.exit(1);
  }
  console.log("전체 " + pass + "개 검사 통과 ✓");
})();
