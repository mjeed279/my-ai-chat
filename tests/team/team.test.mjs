// Tests for team/worker.js (v2). D1 is a real SQLite database (node:sqlite); providers, Telegram and GitHub are mocked.
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { readFileSync } from "node:fs";
import * as W from "../../team/worker.js";

const SCHEMA = readFileSync(new URL("../../team/schema.sql", import.meta.url), "utf8");

function d1() {
  const db = new DatabaseSync(":memory:"); db.exec(SCHEMA);
  const wrap = (sql, args = []) => {
    const a = args.map(x => (x === undefined ? null : x));
    const st = () => db.prepare(sql);
    return {
      bind: (...b) => wrap(sql, b),
      first: async () => st().get(...a) ?? null,
      all: async () => ({ results: st().all(...a) }),
      run: async () => { const r = st().run(...a); return { meta: { changes: Number(r.changes) } }; },
      _run: () => st().run(...a),
    };
  };
  return { prepare: sql => wrap(sql), batch: async stmts => { for (const s of stmts) s._run(); return []; }, raw: db };
}

let env, calls, providerReply, gh;
beforeEach(async () => {
  calls = [];
  providerReply = () => ({ status: 200, body: { choices: [{ message: { content: "رد تجريبي رقم " + Math.random() } }], usage: { prompt_tokens: 10, completion_tokens: 5 } } });
  gh = { checks: [{ name: "test", status: "completed", conclusion: "success" }], files: [{ filename: "trading/a.py" }], comments: [], reviews: [], room: [], head: "claude/tg-x", nextIssue: 500 };
  globalThis.fetch = async (url, init = {}) => {
    url = String(url); const method = init.method || "GET"; calls.push({ url, method, init });
    const J = (o, s = 200) => new Response(JSON.stringify(o), { status: s });
    if (url.includes("api.telegram.org")) return J({ ok: true, result: { message_id: calls.length, username: "test_bot", url: "https://x/tg", can_read_all_group_messages: true } });
    if (url.includes("raw.githubusercontent.com/") && url.includes("/hub/room/")) { const n = url.split("/").pop(); const f = gh.room.find(r => r.name === n); return J(f.msg); }
    if (url.includes("raw.githubusercontent.com")) return new Response("print('hello')");
    if (/openai|x\.ai|anthropic|googleapis/.test(url)) { const r = providerReply(url); return J(r.body, r.status); }
    if (url.includes("api.github.com")) {
      const p = url.replace("https://api.github.com", "").split("?")[0];
      if (p.endsWith("/git/ref/heads/main")) return J({ object: { sha: "abc123" } });
      if (/\/pulls\/\d+\/files$/.test(p)) return J(gh.files);
      if (/\/pulls\/\d+\/reviews$/.test(p)) return J(gh.reviews);
      if (/\/pulls\/\d+\/merge$/.test(p)) return J({ merged: true, sha: "deadbeef1234" });
      if (/\/pulls\/\d+$/.test(p)) return J({ state: "open", mergeable: true, head: { sha: "h1", ref: gh.head } });
      if (p.endsWith("/pulls") && method === "POST") return J({ number: 77, html_url: "https://github.com/x/pull/77" });
      if (/\/check-runs$/.test(p)) return J({ check_runs: gh.checks });
      if (/\/issues\/\d+\/comments$/.test(p) && method === "GET") return J(gh.comments);
      if (/\/issues\/\d+\/comments$/.test(p)) return J({ id: 1000 });
      if (p.endsWith("/issues") && method === "POST") return J({ number: gh.nextIssue });
      if (/\/contents\/hub\/room\//.test(p)) return J(gh.room.map(r => ({ name: r.name })));
      if (/\/contents\//.test(p) && method === "GET") return J({ message: "Not Found" }, 404);
      if (p === "/user") return J({ login: "mjeed279" });
      return J({});
    }
    return new Response("not mocked", { status: 500 });
  };
  env = {
    DB: d1(), OWNER_TELEGRAM_ID: "111", TG_WEBHOOK_SECRET: "s3cret",
    TG_TOKEN_CHATGPT: "t1", TG_TOKEN_CLAUDE: "t2", TG_TOKEN_GEMINI: "t3", TG_TOKEN_GROK: "t4",
    OPENAI_API_KEY: "k", XAI_API_KEY: "k", GEMINI_API_KEY: "k", ANTHROPIC_API_KEY: "k",
    AI: { run: async () => ({ response: "تحليل احتياطي " + Math.random(), usage: { prompt_tokens: 100, completion_tokens: 50 } }) },
  };
  await W.seed(env);
});

const upd = (id, text, fromId = 111, extra = {}) => ({ message: { message_id: id, chat: { id: -100, type: "supergroup" }, from: { id: fromId, is_bot: false }, text, ...extra } });
const rows = (sql, ...a) => env.DB.raw.prepare(sql).all(...a);
const setCfg = (k, v) => env.DB.raw.prepare("INSERT INTO config(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v").run(k, v);
const sent = () => calls.filter(c => c.url.endsWith("/sendMessage")).map(c => JSON.parse(c.init.body).text).concat(rows("SELECT text FROM outbox").map(r => r.text)).join("\n");
const providerCalls = () => calls.filter(c => /openai|x\.ai|anthropic|googleapis/.test(c.url));
const proj = slug => env.DB.raw.prepare("SELECT * FROM projects WHERE slug=?").get(slug);
const drain = async (n = 30) => { for (let i = 0; i < n; i++) if (!(await W.runOneJob(env))) break; };
const bind = () => W.handleUpdate(env, upd(1, "مرحبا"), "claude");

test("only the owner is heard; bots and strangers are ignored", async () => {
  assert.equal(await W.handleUpdate(env, upd(1, "مرحبا", 222), "claude"), "ignored:not-owner");
  assert.equal(await W.handleUpdate(env, { message: { ...upd(2, "x").message, from: { id: 111, is_bot: true } } }, "claude"), "ignored:not-owner");
  assert.equal(rows("SELECT * FROM jobs").length, 0);
});

test("the same group message delivered by several bots is processed once", async () => {
  const r = []; for (const a of W.ORDER) r.push(await W.handleUpdate(env, upd(10, "ما رأيكم؟"), a));
  assert.equal(r.filter(x => x.startsWith("queued")).length, 1);
  assert.equal(r.filter(x => x === "duplicate").length, 3);
});

test("addressing: by name, all, or the helper alone", async () => {
  await bind();
  assert.match(await W.handleUpdate(env, upd(2, "كلود راجع هذا"), "claude"), /^queued:claude(,helper)?@general$/);
  assert.match(await W.handleUpdate(env, upd(3, "Gemini و Grok ما رأيكما؟"), "claude"), /^queued:gemini,grok/);
  assert.equal(await W.handleUpdate(env, upd(4, "احتياطي لخص النقاش"), "claude"), "queued:helper@general");
});

test("zero cost by default: no provider is called, and nobody answers in an agent's name", async () => {
  await W.handleUpdate(env, upd(1, "مرحبا يا فريق"), "claude");
  await drain();
  assert.equal(providerCalls().length, 0);
  const out = sent();
  assert.match(out, /ChatGPT غير متاح الآن/); assert.match(out, /لا يرد أي نموذج آخر باسمه/);
  assert.match(out, /المساعد الاحتياطي \(Llama 3.3 70B \(Workers AI\)\) — ليس أحد النماذج الأربعة/);
  assert.equal(rows("SELECT * FROM messages WHERE author IN ('chatgpt','claude','gemini','grok')").length, 0, "no agent message may come from the helper");
  assert.equal(rows("SELECT * FROM jobs WHERE agent IN ('chatgpt','claude','gemini','grok') AND status='blocked'").length, 4);
});

test("helper stays silent when a real model is available (helper=auto)", async () => {
  setCfg("enabled:openai", "1");
  assert.match(await W.handleUpdate(env, upd(1, "chatgpt سؤال"), "claude"), /^queued:chatgpt@/);
});

test("advisors and the helper cannot write, open, review or merge PRs", async () => {
  const job = { round: 1, depth: 0 }; const P = proj("trading");
  for (const type of ["propose_pr", "review_pr", "merge_pr", "task_update", "task_add", "rec_decide", "save_file"])
    assert.match(await W.runAction(env, "gemini", "advisor", { type, number: 1, files: [{ path: "trading/x.py", content: "x" }] }, job, P), /غير مسموح/);
  for (const type of ["ask", "task_add", "propose_pr"]) assert.match(await W.runAction(env, "helper", "helper", { type }, job, P), /غير مسموح/);
  assert.equal(calls.filter(c => c.url.includes("api.github.com")).length, 0);
  assert.ok(rows("SELECT * FROM audit WHERE allowed=0").length >= 10);
  assert.match(await W.runAction(env, "grok", "advisor", { type: "recommend", title: "t", body: "b" }, job, P), /توصية R1/);
});

test("permission invariants: advisor and helper sets hold no write action; core paths are protected", () => {
  const writes = ["task_add", "task_update", "rec_decide", "save_file", "propose_pr", "review_pr", "merge_pr"];
  for (const r of ["advisor", "helper"]) for (const w of writes) assert.ok(!W.ROLE_ACTIONS[r].has(w), `${r} has ${w}`);
  for (const p of ["team/worker.js", "tests/team/team.test.mjs", ".github/workflows/team.yml", "cloudflare/worker.js", "AGENTS.md"]) assert.ok(W.isProtected(W.ROOM_REPO, p), p);
  assert.ok(!W.isProtected(W.ROOM_REPO, "trading/risk.py"));
});

test("PRs: protected paths allowed but marked protected; secrets refused; never main; peer review requested", async () => {
  env.GITHUB_TOKEN = "gh"; const job = { round: 1, depth: 0 }; const P = proj("trading");
  assert.match(await W.runAction(env, "claude", "dev", { type: "propose_pr", files: [{ path: "trading/../x", content: "x" }] }, job, P), /مسار غير صالح/);
  assert.match(await W.runAction(env, "claude", "dev", { type: "propose_pr", files: [{ path: "trading/a.py", content: "K='sk-abcdefghijklmnopqrstuvwxyz'" }] }, job, P), /يشبه سراً/);
  const r = await W.runAction(env, "claude", "dev", { type: "propose_pr", topic: "Worker Fix", title: "t", files: [{ path: "team/worker.js", content: "x=1" }] }, job, P);
  assert.match(r, /PR #77 🔒 محمي/);
  assert.match(JSON.parse(calls.find(c => c.url.endsWith("/git/refs")).init.body).ref, /^refs\/heads\/claude\/tg-worker-fix-/);
  assert.ok(!calls.some(c => c.init?.body && /"branch":"main"/.test(c.init.body)));
  assert.ok(calls.some(c => c.url.endsWith("/issues/77/labels") && c.init.body.includes("team:protected")));
  assert.equal(rows("SELECT * FROM prs WHERE number=77")[0].protected, 1);
  assert.equal(rows("SELECT * FROM jobs WHERE agent='chatgpt' AND kind='ask'").length, 1, "the other dev agent is asked to review");
});

test("mutual review and merge rules", async () => {
  env.GITHUB_TOKEN = "gh"; const job = { round: 1, depth: 0 }; const P = proj("trading");
  await W.runAction(env, "claude", "dev", { type: "propose_pr", topic: "x", title: "t", files: [{ path: "trading/a.py", content: "x" }] }, job, P);
  assert.match(await W.runAction(env, "claude", "dev", { type: "review_pr", number: 77, verdict: "approve", notes: "جيد" }, job, P), /لا يراجع أحد عمله/);
  assert.match(await W.runAction(env, "claude", "dev", { type: "merge_pr", number: 77 }, job, P), /لا موافقة/);
  gh.checks = [{ name: "test", status: "completed", conclusion: "failure" }];
  assert.match(await W.runAction(env, "chatgpt", "dev", { type: "review_pr", number: 77, verdict: "approve", notes: "الاختبارات تغطي الحالة" }, job, P), /موافقة/);
  assert.match(await W.runAction(env, "claude", "dev", { type: "merge_pr", number: 77 }, job, P), /فاشلة: test/);
  gh.checks = [{ name: "test", status: "completed", conclusion: "success" }];
  assert.match(await W.runAction(env, "claude", "dev", { type: "merge_pr", number: 77 }, job, P), /دُمج PR #77/);
  gh.files = [{ filename: ".github/workflows/x.yml" }];
  assert.match(await W.runAction(env, "claude", "dev", { type: "merge_pr", number: 77 }, job, P), /محمي/);
  assert.match(await W.mergePR(env, "owner", 77, P, { byOwner: true }), /دُمج/);
  gh.files = [{ filename: "team/x.js" }];
  assert.match(await W.mergePR(env, "owner", 88, P, { byOwner: true }), /force/);
  assert.match(await W.mergePR(env, "owner", 88, P, { byOwner: true, force: true }), /دُمج/);
  gh.head = "team/bridge-trading";
  assert.match(await W.mergePR(env, "owner", 89, P, { byOwner: true, force: true }), /قناة الجسر/);
});

test("quota: saved, announced, no substitute, resumed when the provider returns", async () => {
  setCfg("enabled:xai", "1");
  providerReply = () => ({ status: 429, body: { error: "rate limit exceeded" } });
  await W.handleUpdate(env, upd(1, "غروك حلل الاستراتيجية"), "claude");
  const r = await W.runOneJob(env);
  assert.equal(r.status, "blocked");
  const st = rows("SELECT * FROM agent_state WHERE agent='grok'")[0];
  assert.equal(st.provider_status, "quota"); assert.equal(st.resume_pending, 1); assert.match(st.resume_note, /حلل الاستراتيجية/);
  assert.match(sent(), /Grok غير متاح الآن: انتهت الحصة/);
  env.DB.raw.prepare("UPDATE agent_state SET retry_at='2000-01-01T00:00:00Z' WHERE agent='grok'").run();
  providerReply = () => ({ status: 200, body: { choices: [{ message: { content: "أكملت التحليل من نقطة التوقف" } }], usage: {} } });
  assert.ok((await W.housekeeping(env)).includes("resume:grok"));
  let r2; for (let i = 0; i < 5; i++) { r2 = await W.runOneJob(env); if (r2?.job.agent === "grok") break; }
  assert.equal(r2.job.kind, "resume"); assert.match(r2.servedBy, /^Grok \(grok-4.3، API\)/);
  assert.equal(rows("SELECT * FROM agent_state WHERE agent='grok'")[0].resume_pending, 0);
  assert.match(sent(), /عاد Grok/);
});

test("daily cap stops calls to a provider", async () => {
  setCfg("enabled:openai", "1"); setCfg("cap:openai", "1");
  await W.handleUpdate(env, upd(1, "chatgpt سؤال"), "claude");
  await W.handleUpdate(env, upd(2, "chatgpt سؤال آخر مختلف تماما"), "claude");
  await drain();
  assert.equal(providerCalls().length, 1);
});

test("ask chains stop at the round limits", async () => {
  setCfg("enabled:openai", "1"); setCfg("enabled:anthropic", "1");
  let n = 0;
  providerReply = url => ({ status: 200, body: url.includes("anthropic")
    ? { content: [{ type: "text", text: `نقطة ${n++} ` + "x".repeat(n) + "\n```actions\n[{\"type\":\"ask\",\"agent\":\"chatgpt\",\"question\":\"q" + n + "\"}]\n```" }], usage: {} }
    : { choices: [{ message: { content: `رأي ${n++}\n\`\`\`actions\n[{"type":"ask","agent":"claude","question":"q${n}"}]\n\`\`\`` } }], usage: {} } });
  await W.handleUpdate(env, upd(1, "claude ابدأ"), "claude");
  await drain();
  const jobs = rows("SELECT * FROM jobs WHERE agent!='helper'");
  assert.ok(jobs.length <= W.LIMITS.maxJobsPerRound);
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

test("secrets are scrubbed and the owner is warned", async () => {
  await W.handleUpdate(env, upd(1, "مفتاحي sk-ant-api03-abcdefghijklmnopqrstuvwxyz"), "claude");
  assert.ok(!JSON.stringify(rows("SELECT * FROM messages")).includes("abcdefghijklmnop"));
  assert.match(sent(), /يشبه مفتاحاً سرياً/);
  assert.equal(W.scrub("token 123456789:AAHxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx ok"), "token [محذوف: سر] ok");
});

test("a task cannot be closed without https evidence; tasks are scoped to their project", async () => {
  const job = { round: 1, depth: 0 }; const P = proj("trading");
  assert.match(await W.runAction(env, "claude", "dev", { type: "task_update", id: 1, status: "done" }, job, P), /دليل/);
  assert.match(await W.runAction(env, "claude", "dev", { type: "task_update", id: 1, status: "done", evidence: "https://github.com/x/actions/runs/1" }, job, P), /done/);
  assert.match(await W.runAction(env, "claude", "dev", { type: "task_update", id: 1, status: "doing" }, job, proj("general")), /لا توجد مهمة/);
});

test("pause stops processing; commands are owner-only", async () => {
  await W.handleUpdate(env, upd(1, "/pause"), "claude");
  await W.handleUpdate(env, upd(2, "مرحبا"), "claude");
  const storage = { alarm: null, getAlarm: async () => storage.alarm, setAlarm: async t => { storage.alarm = t; } };
  const d = new W.TeamDO({ storage }, env);
  const before = rows("SELECT * FROM jobs WHERE status='queued'").length;
  await d.alarm();
  assert.equal(rows("SELECT * FROM jobs WHERE status='queued'").length, before);
  await W.handleUpdate(env, upd(3, "/resume"), "claude");
  await d.alarm();
  assert.equal(rows("SELECT * FROM jobs WHERE status='queued'").length, before - 1);
  assert.equal(await W.handleUpdate(env, upd(4, "/resume", 999), "claude"), "ignored:not-owner");
});

test("webhook and admin routes require their secrets", async () => {
  env.TEAM = { idFromName: () => 1, get: () => ({ fetch: async () => new Response("{}") }) };
  assert.equal((await W.default.fetch(new Request("https://x/tg/claude", { method: "POST", body: "{}" }), env)).status, 403);
  assert.equal((await W.default.fetch(new Request("https://x/tg/helper", { method: "POST", body: "{}", headers: { "x-telegram-bot-api-secret-token": "s3cret" } }), env)).status, 200);
  assert.equal((await W.default.fetch(new Request("https://x/admin/step", { method: "POST" }), env)).status, 403);
});

test("projects: create, switch, per-project memory, tasks and files; general discussion", async () => {
  await bind();
  await W.handleUpdate(env, upd(2, "/project new shop متجر العطور | متجر إلكتروني لبيع العطور"), "claude");
  assert.equal(rows("SELECT v FROM config WHERE k='active_project'")[0].v, "shop");
  assert.match(await W.handleUpdate(env, upd(3, "ما أفضل منصة للمتجر؟"), "claude"), /@shop$/);
  assert.match(await W.handleUpdate(env, upd(4, "#trading كيف حال البوت؟"), "claude"), /@trading$/);
  assert.match(await W.handleUpdate(env, upd(5, "عام: ما رأيكم في القهوة المختصة؟"), "claude"), /@general$/);
  assert.equal(rows("SELECT project FROM messages WHERE text LIKE '%منصة للمتجر%'")[0].project, "shop");
  const job = { round: 1, depth: 0 };
  await W.runAction(env, "claude", "dev", { type: "save_file", name: "خطة.md", content: "خطة المتجر" }, job, proj("shop"));
  await W.runAction(env, "claude", "dev", { type: "task_add", title: "اختيار المنصة" }, job, proj("shop"));
  assert.match(await W.runAction(env, "gemini", "advisor", { type: "read_file", path: "file:خطة.md" }, job, proj("shop")), /قرأ/);
  assert.match(await W.runAction(env, "gemini", "advisor", { type: "read_file", path: "file:خطة.md" }, job, proj("trading")), /لا يوجد ملف/);
  assert.equal(rows("SELECT * FROM tasks WHERE project='shop'").length, 1);
  assert.equal(rows("SELECT * FROM tasks WHERE project='trading'").length, 4);
  env.DB.raw.prepare("UPDATE jobs SET status='cancelled'").run();
  setCfg("enabled:openai", "1");
  await W.handleUpdate(env, upd(6, "chatgpt ما رأيك في المنصة؟"), "claude");
  await drain();
  const bodies = providerCalls().map(c => c.init.body);
  assert.ok(bodies.length === 1 && bodies[0].includes("متجر العطور"));
  assert.ok(!bodies[0].includes("كيف حال البوت"), "trading talk must not leak into the shop context");
  await W.handleUpdate(env, upd(7, "/project archive shop"), "claude");
  assert.equal(rows("SELECT v FROM config WHERE k='active_project'")[0].v, "general");
});

test("v1 → v2 migration keeps existing data and is idempotent", async () => {
  const db = d1(); const e = { ...env, DB: db };
  db.raw.exec("INSERT INTO config(k,v) VALUES('seeded','1'); INSERT INTO tasks(ts,title,assignee,created_by) VALUES('t','قديمة','claude','owner'); INSERT INTO notes(ts,author,kind,text) VALUES('t','owner','owner_instruction','قديمة');");
  assert.equal(await W.migrate(e), true);
  assert.equal(db.raw.prepare("SELECT project FROM tasks").get().project, "trading");
  assert.equal(db.raw.prepare("SELECT project FROM notes WHERE text='قديمة'").get().project, "trading");
  assert.equal(db.raw.prepare("SELECT COUNT(*) n FROM projects").get().n, 3);
  assert.equal(await W.migrate(e), false);
});

test("bridge: room (hourly Claude session) relays the real reply with its true channel", async () => {
  env.GITHUB_TOKEN = "gh"; setCfg("bridge:claude", "room"); setCfg("active_project", "trading");
  await W.handleUpdate(env, upd(1, "كلود ما حالة الاستراتيجيات؟"), "claude");
  const r = await W.runOneJob(env);
  assert.equal(r.status, "waiting"); assert.equal(r.bridge, "room");
  const body = JSON.parse(calls.find(c => c.url.endsWith("/issues") && c.method === "POST").init.body);
  assert.equal(body.title, "[Hub] رسالة للغرفة"); assert.ok(body.body.length <= 240);
  gh.room = [{ name: "20261221T200000Z-claude-owner-500.json", msg: { author: "claude", body: "الاستراتيجيات لم تتجاوز التكاليف بعد." } }];
  assert.deepEqual(await W.pollBridges(env), ["room:claude"]);
  const out = sent();
  assert.match(out, /📨 Claude — غرفة GitHub/); assert.match(out, /لم تتجاوز التكاليف/);
  assert.equal(rows("SELECT status FROM jobs WHERE agent='claude'")[0].status, "done");
});

test("bridge: Claude Code action relays only a finished reply; timeout is announced", async () => {
  env.GITHUB_TOKEN = "gh"; setCfg("bridge:claude", "action"); setCfg("active_project", "trading");
  await W.handleUpdate(env, upd(1, "كلود راجع المخاطر"), "claude");
  await W.runOneJob(env);
  assert.ok(calls.some(c => /\/issues\/500\/comments$/.test(c.url) && c.method === "POST" && JSON.parse(c.init.body).body.startsWith("@claude")));
  gh.comments = [{ id: 1001, user: { type: "Bot", login: "claude[bot]" }, body: "Claude Code is working…" }];
  env.DB.raw.prepare("UPDATE bridges SET last_check=NULL").run();
  assert.deepEqual(await W.pollBridges(env), []);
  gh.comments = [{ id: 1001, user: { type: "Bot", login: "claude[bot]" }, body: "**Claude finished @mjeed279's task in 40s**\n\nالمخاطر مضبوطة لكن ينقص اختبار للانقطاع." }];
  env.DB.raw.prepare("UPDATE bridges SET last_check=NULL").run();
  assert.deepEqual(await W.pollBridges(env), ["action:claude"]);
  assert.match(sent(), /ينقص اختبار للانقطاع/);
  await W.handleUpdate(env, upd(3, "كلود سؤال ثالث"), "claude"); await W.runOneJob(env);
  gh.comments = [{ id: 1002, user: { type: "Bot", login: "github-actions[bot]" }, body: "Claude encountered an error: CLAUDE_CODE_OAUTH_TOKEN غير مضاف" }];
  env.DB.raw.prepare("UPDATE bridges SET last_check=NULL").run();
  assert.deepEqual(await W.pollBridges(env), ["action:claude"], "a missing subscription token is reported, not silently timed out");
  await W.handleUpdate(env, upd(2, "كلود سؤال ثان"), "claude"); await W.runOneJob(env);
  env.DB.raw.prepare("UPDATE bridges SET ts='2000-01-01T00:00:00Z', last_check=NULL WHERE status='waiting'").run();
  gh.comments = [];
  assert.deepEqual(await W.pollBridges(env), ["timeout:action"]);
  assert.match(sent(), /لم يصل رد Claude/);
});

test("bridge: Codex reviews a team PR when the ChatGPT bridge is on", async () => {
  env.GITHUB_TOKEN = "gh"; setCfg("bridge:chatgpt", "codex");
  await W.runAction(env, "claude", "dev", { type: "propose_pr", topic: "x", title: "t", files: [{ path: "trading/a.py", content: "x" }] }, { round: 1, depth: 0 }, proj("trading"));
  assert.ok(calls.some(c => /\/issues\/77\/comments$/.test(c.url) && JSON.parse(c.init.body).body === "@codex review"));
  gh.reviews = [{ user: { login: "chatgpt-codex-connector[bot]" }, submitted_at: "2999-01-01T00:00:00Z", body: "لا مشكلات حرجة." }];
  assert.deepEqual(await W.pollBridges(env), ["review:chatgpt"]);
  assert.match(sent(), /ChatGPT — مراجعة Codex على PR/);
});

test("/verify reports real connection results without spending on disabled providers", async () => {
  await bind(); setCfg("enabled:gemini", "1");
  providerReply = () => ({ status: 200, body: { candidates: [{ content: { parts: [{ text: "OK" }] } }], usageMetadata: {} } });
  await W.ownerCommand(env, "/verify", "claude");
  const out = sent();
  assert.match(out, /Gemini — API \(gemini-flash-lite-latest\): ✅ رد حقيقي: «OK»/);
  assert.match(out, /ChatGPT — API: المزود غير مفعّل/);
  assert.equal(providerCalls().length, 1);
});
