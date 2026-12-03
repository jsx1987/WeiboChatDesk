// 微博卡片发布时间格式回归（不需要浏览器）：从 app.js 抽出 pubTimeText 真身跑各种来源格式。
// 运行：node tests/pubtime.test.js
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

function makeCtx() {
  const base = { pad: (n) => (n < 10 ? "0" + n : "" + n), console: console };
  const ctx = vm.createContext(base);
  for (const fn of ["bjDate", "pubTimeText", "fmtTime", "fmtTimeSec", "dayKey", "fullTime", "dayStartMs"]) {
    vm.runInContext(extract(fn), ctx);
  }
  vm.runInContext('const WEEK = ["日", "一", "二", "三", "四", "五", "六"];', ctx);
  vm.runInContext(extract("fmtDay"), ctx);
  CTX = ctx;
  return (s) => vm.runInContext("pubTimeText(" + JSON.stringify(s) + ")", ctx);
}

let CTX;
const pub = makeCtx();
let n = 0;
function t(input, want, label) {
  const got = pub(input);
  assert.strictEqual(got, want, `${label || "case"}：入参 ${JSON.stringify(input)} 期望 ${JSON.stringify(want)} 实得 ${JSON.stringify(got)}`);
  n++;
}

// 库内 url_objects.status.created_at：微博开放接口原样（星期 月 日 时:分:秒 +0800 年）
t("Fri Jun 26 13:06:05 +0800 2026", "6月26日 13:06", "微博原始格式·当年");
t("Thu Jun 27 01:42:48 +0800 2026", "6月27日 01:42", "凌晨时间不串日期");
t("Tue Jun 02 21:13:18 +0800 2019", "2019年6月2日 21:13", "往年博文带年份");
// 联网补全（m.weibo.cn）："YYYY-MM-DD HH:MM:SS"
t("2026-11-30 14:26:00", "11月30日 14:26", "m.weibo.cn 格式");
t("2026-11-30T14:26:00", "11月30日 14:26", "ISO 格式");
// 公众号文章：秒级时间戳
t("1790669923", "9月29日 16:18", "秒级时间戳");
// 同一年不显示年份；跨年补年份（按“今年”动态断言，测试不会过一年就红）
const thisYear = new Date().getFullYear();
assert.strictEqual(pub(`${thisYear}-03-05 08:09:00`), "3月5日 08:09", "当年博文省略年份");
n++;
assert.strictEqual(pub(`2019-03-05 08:09:00`), "2019年3月5日 08:09", "往年博文带年份");
n++;
// 未知/空：不显示，绝不能编时间
t("", "", "空串");
t(null, "", "null");
t("bogus", "", "无法解析");
t("Fri Jun 26 13:06:05 +0800", "", "缺年份的残串");

console.log(`pubTimeText: ${n} 项全部通过`);

// —— 消息时间 / 按天分组：一律按北京时间，与浏览器时区无关（用 TZ=America/New_York 跑也必须过）
const call = (expr) => vm.runInContext(expr, CTX);
// 2026-12-03 01:05:09 北京时间 = 2026-12-02 17:05:09 UTC = 纽约 12-02 12:05
const ts = Date.UTC(2026, 11, 2, 17, 5, 9);
let k = 0;
assert.strictEqual(call(`fmtTime(${ts})`), "01:05", "消息右侧时间为北京时间"); k++;
assert.strictEqual(call(`fmtTimeSec(${ts})`), "01:05:09", "精确到秒"); k++;
assert.strictEqual(call(`dayKey(${ts})`), "2026-12-03", "凌晨消息归到北京当天，不串到前一天"); k++;
assert.strictEqual(call(`fullTime(${ts})`), "2026-12-03 01:05", "完整时间"); k++;
assert.ok(call(`fmtDay(${ts})`).endsWith("2026年12月3日 星期四"), "日期分隔线的日期与星期"); k++;
assert.strictEqual(call(`dayStartMs(${ts})`), Date.UTC(2026, 11, 2, 16, 0, 0), "北京当天 00:00"); k++;
// 跨天边界：北京 23:59 与次日 00:00 必须分属两天
assert.notStrictEqual(call(`dayKey(${Date.UTC(2026, 11, 2, 15, 59)})`),
                      call(`dayKey(${Date.UTC(2026, 11, 2, 16, 0)})`), "北京午夜切日"); k++;
// m.weibo.cn 的字面时间是北京时间，不能按本机时区解析
assert.strictEqual(pub("2026-12-03 01:05:00"), "12月3日 01:05", "m.weibo.cn 凌晨时间"); k++;
console.log(`北京时间显示: ${k} 项全部通过（当前 TZ=${process.env.TZ || "系统默认"}）`);
