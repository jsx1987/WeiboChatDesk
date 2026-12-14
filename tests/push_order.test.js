// 实时推送顺序回归（不需要浏览器）：补抓「从新往旧」分页推送时，前端不能直接追加到末尾。
// 运行：node tests/push_order.test.js
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const SRC = fs.readFileSync(path.join(__dirname, "..", "frontend", "app.js"), "utf8");

// —— 与 frontend_scope.test.js 相同的抽函数工具（只取形如 function name(...) {...} 的顶层函数）
function skipString(src, i) {
  const q = src[i];
  i++;
  while (i < src.length) {
    if (src[i] === "\\") { i += 2; continue; }
    if (src[i] === q) return i;
    i++;
  }
  throw new Error("unterminated string");
}
function blockEnd(src, openIdx) {
  let depth = 0;
  let i = openIdx;
  while (i < src.length) {
    const ch = src[i];
    if (ch === "'" || ch === '"' || ch === "`") { i = skipString(src, i) + 1; continue; }
    if (ch === "/" && src[i + 1] === "/") { i = src.indexOf("\n", i); if (i < 0) break; continue; }
    if (ch === "/" && src[i + 1] === "*") { i = src.indexOf("*/", i) + 2; continue; }
    if (ch === "{") depth++;
    else if (ch === "}") { depth--; if (depth === 0) return i + 1; }
    i++;
  }
  throw new Error("unbalanced braces");
}
function paramsEnd(src, i) {
  let depth = 0;
  while (i < src.length) {
    const ch = src[i];
    if (ch === "'" || ch === '"' || ch === "`") { i = skipString(src, i) + 1; continue; }
    if (ch === "(") depth++;
    else if (ch === ")") { depth--; if (depth === 0) return i; }
    i++;
  }
  throw new Error("unbalanced params");
}
function extract(name) {
  const re = new RegExp("(?:async\\s+)?function\\s+" + name + "\\s*\\(");
  const m = re.exec(SRC);
  assert(m, "app.js 里找不到函数 " + name + "（结构变了？）");
  const head = m.index;
  const openParen = SRC.indexOf("(", m.index);
  const closeParen = paramsEnd(SRC, openParen);
  const bodyOpen = SRC.indexOf("{", closeParen);
  return SRC.slice(head, blockEnd(SRC, bodyOpen));
}

const ctx = vm.createContext({});
for (const fn of ["cmpMsg", "canAppend"]) vm.runInContext(extract(fn), ctx);
const canAppend = (last, items) => vm.runInContext(
  "canAppend(" + JSON.stringify(last) + "," + JSON.stringify(items) + ")", ctx);
const m = (ts, id) => ({ ts, id, mid: String(id) });

// 正常实时推送：比末尾新 → 追加
assert.strictEqual(canAppend(m(100, 1), [m(200, 2)]), true, "更新的单条");
assert.strictEqual(canAppend(m(100, 1), [m(200, 2), m(300, 3)]), true, "升序多条");
assert.strictEqual(canAppend(m(100, 5), [m(100, 6)]), true, "同一毫秒按 id");
assert.strictEqual(canAppend(null, [m(1, 1)]), true, "空列表");
assert.strictEqual(canAppend(null, []), true, "空批次");

// 2026-12-08 实际场景：窗口末尾昨天 18:30，补抓先推今天 05:00~09:30 的页，再推昨天 19:00 的页
const last = m(Date.UTC(2026, 11, 7, 10, 30), 10204);
const page1 = [m(Date.UTC(2026, 11, 7, 21, 0), 10205), m(Date.UTC(2026, 11, 8, 1, 0), 10206)];
const page2 = [m(Date.UTC(2026, 11, 7, 11, 0), 10586)];
assert.strictEqual(canAppend(last, page1), true, "第一页比末尾新，可以追加");
assert.strictEqual(canAppend(page1[page1.length - 1], page2), false, "第二页更旧，必须插回");
assert.strictEqual(canAppend(m(100, 1), [m(300, 3), m(200, 2)]), false, "批内乱序");
assert.strictEqual(canAppend(m(100, 5), [m(100, 4)]), false, "同一毫秒 id 更小");

console.log("push_order: 9 项通过");
