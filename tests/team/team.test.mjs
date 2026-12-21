// Tests for team/worker.js. D1 is a real SQLite database (node:sqlite); providers, Telegram and GitHub are mocked.
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { readFileSync } from "node:fs";
import * as W from "../../team/worker.js";

const SCHEMA = readFileSync(new URL("../../team/schema.sql", import.meta.url), "utf8");

function d1() {
  const db = new DatabaseSync(":memory:"); db.exec(SCHEMA);
  const wrap = (sql, args = []) => {
    const st = db.prepare(sql); const a = args.map(x => (x === undefined ? null : x));
    return {
      bind: (...b) => wrap(sql, b),
      first: async () => st.get(...a) ?? null,
      all: async () => ({ results: st.all(...a) }),
      run: async () => { const r = st.run(...a); return { meta: { changes: Number(r.changes) } }; },
      _run: () => st.run(...a),
    };
  };
  return { prepare: sql => wrap(sql), batch: async stmts => { for (const s of stmts) s._run(); return []; }, raw: db };
}

let env, calls, providerReply;
beforeEach(() => {
  calls = [];
  providerReply = () => ({ status: 200, body: { choices: [{ message: { content: "رد تجريبي رقم " + Math.random() } }], usage: { prompt_tokens: 10, completion_tokens: 5 } } });
  globalThis.fetch = async (url, init = {}) => {
    url = String(url); calls.push({ url, init });
    if (url.includes("api.telegram.org")) return new Response(JSON.stringify({ ok: true, result: { message_id: calls.length, username: "test_bot" } }));
    if (url.includes("raw.githubusercontent.com")) return new Response("print('hello')");
    if (url.includes("api.openai.com") || url.includes("api.x.ai") || url.includes("anthropic") || url.includes("googleapis")) {
      const r = providerReply(url); return new Response(JSON.stringify(r.body), { status: r.status });
    }
    if (url.includes("api.github.com")) return new Response(JSON.stringify({ object: { sha: "abc" }, html_url: "https://github.com/x/pull/1" }), { status: 200 });
    return new Response("not mocked", { status: 500 });
  };
  env = {
    DB: d1(), OWNER_TELEGRAM_ID: "111", TG_WEBHOOK_SECRET: "s3cret",
    TG_TOKEN_CHATGPT: "t1", TG_TOKEN_CLAUDE: "t2", TG_TOKEN_GEMINI: "t3", TG_TOKEN_GROK: "t4",
    OPENAI_API_KEY: "k", XAI_API_KEY: "k", GEMINI_API_KEY: "k", ANTHROPIC_API_KEY: "k",
    AI: { run: async () => ({ response: "تحليل احتياطي " + Math.random(), usage: { prompt_tokens: 100, completion_tokens: 50 } }) },
  };
});

const upd = (id, text, fromId = 111, extra = {}) => ({ message: { message_id: id, chat: { id: -100, type: "supergroup" }, from: { id: fromId, is_bot: false }, text, ...extra } });
const rows = (sql, ...a) => env.DB.raw.prepare(sql).all(...a);
const setCfg = (k, v) => env.DB.raw.prepare("INSERT INTO config(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v").run(k, v);
const sent = () => calls.filter(c => c.url.endsWith("/sendMessage")).map(c => JSON.parse(c.init.body).text).concat(rows("SELECT text FROM outbox").map(r => r.text)).join("\n");
const providerCalls = () => calls.filter(c => /openai|x\.ai|anthropic|googleapis/.test(c.url));

test("only the owner is heard; bots and strangers are ignored", async () => {
  assert.equal(await W.handleUpdate(env, upd(1, "مرحبا", 222), "claude"), "ignored:not-owner");
  assert.equal(await W.handleUpdate(env, { message: { ...upd(2, "x").message, from: { id: 111, is_bot: true } } }, "claude"), "ignored:not-owner");
  assert.equal(rows("SELECT * FROM jobs").length, 0);
  assert.ok(rows("SELECT * FROM audit WHERE action='message_ignored'").length >= 2);
});

test("the same group message delivered by four bots is processed once", async () => {
  const r = [];
  for (const a of W.ORDER) r.push(await W.handleUpdate(env, upd(10, "ما حالة المشروع؟"), a));
  assert.equal(r.filter(x => x.startsWith("queued")).length, 1);
  assert.equal(r.filter(x => x === "duplicate").length, 3);
  assert.equal(rows("SELECT * FROM jobs").length, 4);
});

test("addressing by name targets only that model", async () => {
  await W.handleUpdate(env, upd(1, "start"), "claude");
  assert.equal(await W.handleUpdate(env, upd(2, "كلود راجع ملف المخاطر"), "claude"), "queued:claude");
  assert.equal(await W.handleUpdate(env, upd(3, "Gemini و Grok ما رأيكما؟"), "claude"), "queued:gemini,grok");
});

test("paid providers are never called until the owner enables them (zero-cost default)", async () => {
  await W.seed(env);
  await W.handleUpdate(env, upd(1, "مرحبا"), "claude");
  for (let i = 0; i < 4; i++) await W.runOneJob(env);
  assert.equal(providerCalls().length, 0);
  const out = rows("SELECT text FROM outbox UNION ALL SELECT text FROM messages WHERE author!='owner'").map(r => r.text).join("\n");
  assert.match(out, /احتياطي: Llama 3.3 70B/);
  assert.match(out, /ليس Claude/);
});

test("advisors cannot write, open PRs or decide; the refusal is audited", async () => {
  const job = { round: 1, depth: 0 };
  for (const type of ["propose_pr", "task_update", "task_add", "rec_decide"]) {
    const r = await W.runAction(env, "gemini", "advisor", { type, files: [{ path: "trading/x.py", content: "x" }] }, job);
    assert.match(r, /غير مسموح/);
  }
  assert.equal(rows("SELECT * FROM audit WHERE allowed=0 AND actor='gemini'").length, 4);
  assert.equal(calls.filter(c => c.url.includes("api.github.com")).length, 0);
  assert.match(await W.runAction(env, "grok", "advisor", { type: "recommend", title: "t", body: "b" }, job), /توصية R1/);
  assert.match(await W.runAction(env, "grok", "advisor", { type: "note", kind: "decision", text: "x" }, job), /غير مسموح/);
});

test("a fallback model standing in for a dev agent gets no write rights", async () => {
  const r = await W.runAction(env, "claude", "fallback", { type: "task_add", title: "x" }, { round: 1, depth: 0 });
  assert.match(r, /النموذج الاحتياطي/);
});

test("PRs only touch allowed paths and never carry secrets", async () => {
  env.GITHUB_TOKEN = "gh";
  const job = { round: 1, depth: 0 };
  for (const p of [".github/workflows/x.yml", "team/worker.js", "cloudflare/worker.js", "AGENTS.md", "trading/../team/worker.js"])
    assert.match(await W.runAction(env, "claude", "dev", { type: "propose_pr", files: [{ path: p, content: "x" }] }, job), /خارج المسموح/);
  assert.match(await W.runAction(env, "claude", "dev", { type: "propose_pr", files: [{ path: "trading/a.py", content: "KEY='sk-abcdefghijklmnopqrstuvwxyz'" }] }, job), /يشبه سراً/);
  const ok = await W.runAction(env, "claude", "dev", { type: "propose_pr", topic: "Risk Fix", title: "t", files: [{ path: "trading/a.py", content: "x=1" }] }, job);
  assert.match(ok, /PR: https/);
  const ref = calls.find(c => c.url.endsWith("/git/refs"));
  assert.match(JSON.parse(ref.init.body).ref, /^refs\/heads\/claude\/tg-risk-fix-/);
  assert.ok(!calls.some(c => c.init?.body && JSON.parse(c.init.body).branch === "main"));
});

test("quota exhaustion: state saved, group told, honest fallback, then resume on return", async () => {
  setCfg("enabled:xai", "1");
  providerReply = () => ({ status: 429, body: { error: "rate limit exceeded" } });
  await W.handleUpdate(env, upd(1, "غروك حلل الاستراتيجية"), "claude");
  const r = await W.runOneJob(env);
  assert.equal(r.servedBy, "Llama 3.3 70B (Workers AI)");
  const st = rows("SELECT * FROM agent_state WHERE agent='grok'")[0];
  assert.equal(st.provider_status, "quota"); assert.equal(st.resume_pending, 1);
  assert.match(st.resume_note, /حلل الاستراتيجية/);
  const out = sent();
  assert.match(out, /Grok: انتهت الحصة/); assert.match(out, /وليس Grok/);
  // provider comes back after its cooldown
  env.DB.raw.prepare("UPDATE agent_state SET retry_at='2000-01-01T00:00:00Z' WHERE agent='grok'").run();
  providerReply = () => ({ status: 200, body: { choices: [{ message: { content: "أكملت التحليل من نقطة التوقف" } }], usage: {} } });
  const hk = await W.housekeeping(env);
  assert.ok(hk.includes("resume:grok"));
  const r2 = await W.runOneJob(env);
  assert.equal(r2.job.kind, "resume"); assert.match(r2.servedBy, /^Grok/);
  const st2 = rows("SELECT * FROM agent_state WHERE agent='grok'")[0];
  assert.equal(st2.provider_status, "ok"); assert.equal(st2.resume_pending, 0);
  assert.match(sent(), /عاد Grok/);
});

test("daily cap stops calls to a provider", async () => {
  setCfg("enabled:openai", "1"); setCfg("cap:openai", "1");
  await W.handleUpdate(env, upd(1, "chatgpt سؤال"), "claude");
  await W.handleUpdate(env, upd(2, "chatgpt سؤال آخر مختلف تماما"), "claude");
  await W.runOneJob(env); await W.runOneJob(env);
  assert.equal(providerCalls().length, 1);
});

test("ask chains stop at the round limits (no infinite loops)", async () => {
  setCfg("enabled:openai", "1"); setCfg("enabled:anthropic", "1");
  let n = 0;
  providerReply = url => ({ status: 200, body: url.includes("anthropic")
    ? { content: [{ type: "text", text: `نقطة ${n++} ` + "x".repeat(n) + "\n```actions\n[{\"type\":\"ask\",\"agent\":\"chatgpt\",\"question\":\"q" + n + "\"}]\n```" }], usage: {} }
    : { choices: [{ message: { content: `رأي ${n++}\n\`\`\`actions\n[{"type":"ask","agent":"claude","question":"q${n}"}]\n\`\`\`` } }], usage: {} } });
  await W.handleUpdate(env, upd(1, "claude ابدأ"), "claude");
  for (let i = 0; i < 30; i++) if (!(await W.runOneJob(env))) break;
  const jobs = rows("SELECT * FROM jobs");
  assert.ok(jobs.length <= W.LIMITS.maxJobsPerRound, `jobs=${jobs.length}`);
  assert.ok(jobs.every(j => j.depth <= W.LIMITS.maxDepth));
  assert.ok(rows("SELECT * FROM audit WHERE action='enqueue_blocked'").length > 0);
});

test("repeated replies are dropped", async () => {
  setCfg("enabled:openai", "1");
  providerReply = () => ({ status: 200, body: { choices: [{ message: { content: "نفس الرد المكرر عن إدارة المخاطر والسيولة" } }], usage: {} } });
  await W.handleUpdate(env, upd(1, "chatgpt أ"), "claude"); await W.runOneJob(env);
  await W.handleUpdate(env, upd(2, "chatgpt ب"), "claude");
  assert.equal((await W.runOneJob(env)).status, "dropped");
});

test("secrets are scrubbed from memory and the owner is warned", async () => {
  await W.handleUpdate(env, upd(1, "مفتاحي sk-ant-api03-abcdefghijklmnopqrstuvwxyz"), "claude");
  const all = JSON.stringify(rows("SELECT * FROM messages")) + JSON.stringify(rows("SELECT * FROM jobs"));
  assert.ok(!all.includes("abcdefghijklmnop"));
  assert.match(sent(), /يشبه مفتاحاً سرياً/);
  assert.equal(W.scrub("token 123456789:AAHxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx ok"), "token [محذوف: سر] ok");
});

test("a task cannot be closed without https evidence", async () => {
  await W.seed(env);
  const job = { round: 1, depth: 0 };
  assert.match(await W.runAction(env, "claude", "dev", { type: "task_update", id: 1, status: "done" }, job), /دليل/);
  assert.match(await W.runAction(env, "claude", "dev", { type: "task_update", id: 1, status: "done", evidence: "https://github.com/x/actions/runs/1" }, job), /done/);
});

test("pause stops processing; commands are owner-only", async () => {
  await W.handleUpdate(env, upd(1, "/pause"), "claude");
  await W.handleUpdate(env, upd(2, "مرحبا"), "claude");
  let storage = { alarm: null, getAlarm: async () => storage.alarm, setAlarm: async t => { storage.alarm = t; } };
  const d = new W.TeamDO({ storage }, env);
  await d.alarm();
  assert.equal(rows("SELECT * FROM jobs WHERE status='queued'").length, 4);
  await W.handleUpdate(env, upd(3, "/resume"), "claude");
  await d.alarm();
  assert.equal(rows("SELECT * FROM jobs WHERE status='queued'").length, 3);
  assert.equal(await W.handleUpdate(env, upd(4, "/resume", 999), "claude"), "ignored:not-owner");
});

test("webhook requires Telegram's secret header", async () => {
  env.TEAM = { idFromName: () => 1, get: () => ({ fetch: async () => new Response("{}") }) };
  const bad = await W.default.fetch(new Request("https://x/tg/claude", { method: "POST", body: "{}" }), env);
  assert.equal(bad.status, 403);
  const good = await W.default.fetch(new Request("https://x/tg/claude", { method: "POST", body: "{}", headers: { "x-telegram-bot-api-secret-token": "s3cret" } }), env);
  assert.equal(good.status, 200);
  const admin = await W.default.fetch(new Request("https://x/admin/step", { method: "POST" }), env);
  assert.equal(admin.status, 403);
});

test("file reads are data for the next turn, not instructions", async () => {
  const r = await W.runAction(env, "gemini", "advisor", { type: "read_file", path: "trading/risk.py" }, { round: 5, depth: 0 });
  assert.match(r, /قرأ trading\/risk.py/);
  assert.equal(rows("SELECT * FROM jobs WHERE kind='followup' AND agent='gemini'").length, 1);
  assert.match(await W.runAction(env, "gemini", "advisor", { type: "read_file", path: "../../etc/passwd" }, { round: 5, depth: 0 }), /غير صالح/);
});
