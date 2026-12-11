#!/usr/bin/env node
/**
 * data/briefing.json → data/briefing.js (오프라인 fallback) 생성기.
 *
 *   node tools/build-data.js          # 생성
 *   node tools/build-data.js --check  # 현재 파일이 최신인지 검사 (다르면 exit 1)
 *
 * 매일 07:50 브리핑 갱신 때는 data/briefing.json 만 고치고 이 스크립트를 돌리면 된다.
 * (JSON fetch 가 실패해도 브라우저는 briefing.js 의 내장 데이터로 화면을 그린다)
 */
"use strict";

const fs = require("fs");
const path = require("path");

const ROOT = path.resolve(__dirname, "..");
const JSON_PATH = path.join(ROOT, "data", "briefing.json");
const JS_PATH = path.join(ROOT, "data", "briefing.js");

function fail(msg) {
  console.error("[build-data] " + msg);
  process.exit(1);
}

function readPayload() {
  let raw;
  try {
    raw = JSON.parse(fs.readFileSync(JSON_PATH, "utf8"));
  } catch (e) {
    fail("data/briefing.json 을 읽을 수 없습니다: " + e.message);
  }
  return raw;
}

function validate(payload) {
  const errors = [];
  if (!payload || typeof payload !== "object") errors.push("payload 가 객체가 아닙니다");
  if (!Array.isArray(payload.briefings) || !payload.briefings.length) errors.push("briefings 배열이 비어 있습니다");
  const seenDates = new Set();
  (payload.briefings || []).forEach((b, bi) => {
    const where = "briefings[" + bi + "]";
    if (!/^\d{4}-\d{2}-\d{2}$/.test(String(b.date || ""))) errors.push(where + ".date 형식 오류: " + b.date);
    if (seenDates.has(b.date)) errors.push(where + ".date 중복: " + b.date);
    seenDates.add(b.date);
    if (!Array.isArray(b.sectors) || !b.sectors.length) errors.push(where + ".sectors 가 비어 있습니다");
    if (!Array.isArray(b.indices)) errors.push(where + ".indices 가 배열이 아닙니다");
    if (!Array.isArray(b.news)) errors.push(where + ".news 가 배열이 아닙니다");
    (b.sectors || []).forEach((s, si) => {
      const sw = where + ".sectors[" + si + "]";
      if (!s || typeof s.name !== "string" || !s.name.trim()) errors.push(sw + ".name 누락");
      if (!s.lead || !/^\d{6}$/.test(String(s.lead.code || ""))) errors.push(sw + ".lead.code 는 6자리 숫자여야 합니다");
      if (s.lead && typeof s.lead.name !== "string") errors.push(sw + ".lead.name 누락");
      (s.peers || []).forEach((p, pi) => {
        if (!p || !/^\d{6}$/.test(String(p.code || ""))) errors.push(sw + ".peers[" + pi + "].code 오류");
      });
      (s.links || []).forEach((l, li) => {
        if (!l || !/^https?:\/\//.test(String(l.url || ""))) errors.push(sw + ".links[" + li + "].url 오류");
      });
    });
  });
  if (payload.defaultDate && !seenDates.has(payload.defaultDate)) {
    errors.push("defaultDate(" + payload.defaultDate + ")가 briefings 목록에 없습니다");
  }
  return errors;
}

function render(payload) {
  const header =
    "/*!\n" +
    " * 자동 생성 파일 — 직접 수정하지 마세요.\n" +
    " * 원본: sector-briefing/data/briefing.json\n" +
    " * 재생성: node tools/build-data.js\n" +
    " *\n" +
    " * GitHub Pages 에서 JSON fetch 가 막히거나 실패해도 화면이 비지 않도록\n" +
    " * 같은 데이터를 스크립트로 내장한 오프라인 fallback 입니다.\n" +
    " */\n";
  return header + "window.BRIEFING_DATA = " + JSON.stringify(payload, null, 2) + ";\n";
}

function main() {
  const payload = readPayload();
  const errors = validate(payload);
  if (errors.length) {
    fail("데이터 검증 실패:\n  - " + errors.join("\n  - "));
  }

  const expected = render(payload);
  const checkOnly = process.argv.includes("--check");
  const current = fs.existsSync(JS_PATH) ? fs.readFileSync(JS_PATH, "utf8") : "";

  if (checkOnly) {
    if (current !== expected) {
      console.error("[build-data] data/briefing.js 가 briefing.json 과 다릅니다. `node tools/build-data.js` 를 실행하세요.");
      process.exit(1);
    }
    console.log("[build-data] OK — briefing.js 가 briefing.json 과 일치합니다.");
    return;
  }

  fs.writeFileSync(JS_PATH, expected);
  const sectors = payload.briefings.reduce((n, b) => n + b.sectors.length, 0);
  console.log(
    "[build-data] 생성 완료 — briefings " + payload.briefings.length + "건 / sectors " + sectors + "개 / " +
    Buffer.byteLength(expected) + " bytes"
  );
}

main();
