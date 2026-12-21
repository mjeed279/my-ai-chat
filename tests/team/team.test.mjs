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
  gh = { sha: "h1", checks: [{ name: "guard", status: "completed", conclusion: "success" }, { name: "test", status: "completed", conclusion: "success" }], files: [{ filename: "trading/a.py" }], comments: [], reviews: [], room: [], head: "claude/tg-x", nextIssue: 500 };
  globalThis.fetch = async (url, init = {}) => {
    url = String(url); const method = init.method || "GET"; calls.push({ url, method, init });
    const J = (o, s = 200) => new Response(JSON.stringify(o), { status: s });
    if (url.startsWith("https://api.anthropic.com/v1/claude_code/routines/")) { if (gh.fire instanceof Error) throw gh.fire; return J(gh.fire?.body || { type: "routine_fire", claude_code_session_id: "session_x" }, gh.fire?.status || 200); }
    if (url.includes("api.telegram.org")) return J({ ok: true, result: { message_id: calls.length, username: "test_bot", url: "https://x/tg", can_read_all_group_messages: true } });
    if (url.includes("raw.githubusercontent.com/") && url.includes("/hub/room/")) { const n = url.split("/").pop(); const f = gh.room.find(r => r.name === n); return J(f.msg); }
    if (url.includes("raw.githubusercontent.com")) return new Response("print('hello')");
    if (/openai|x\.ai|anthropic|googleapis/.test(url)) { const r = providerReply(url); return J(r.body, r.status); }
    if (url.includes("api.github.com")) {
      const p = url.replace("https://api.github.com", "").split("?")[0];
      if (p.endsWith("/git/ref/heads/main")) return J({ object: { sha: "abc123" } });
      if (/\/pulls\/\d+\/files$/.test(p)) { const pg = Number(new URL(url).searchParams.get("page") || 1); return J(gh.files.slice((pg - 1) * 100, pg * 100)); }
      if (/\/pulls\/\d+\/reviews$/.test(p)) return J(gh.reviews);
      if (/\/pulls\/\d+\/merge$/.test(p)) return J({ merged: true, sha: "deadbeef1234" });
      if (/\/pulls\/\d+$/.test(p)) return J({ state: "open", mergeable: true, changed_files: gh.changed, head: { sha: gh.sha, ref: gh.head } });
      if (p.endsWith("/pulls") && method === "POST") return J({ number: 77, html_url: "https://github.com/x/pull/77" });
      if (/\/check-runs$/.test(p)) return J({ total_count: gh.checks.length, check_runs: gh.checks });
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
  gh.checks = [{ name: "guard", status: "completed", conclusion: "success" }, { name: "test", status: "completed", conclusion: "failure" }];
  assert.match(await W.runAction(env, "chatgpt", "dev", { type: "review_pr", number: 77, verdict: "approve", notes: "الاختبارات تغطي الحالة" }, job, P), /موافقة/);
  assert.match(await W.runAction(env, "claude", "dev", { type: "merge_pr", number: 77 }, job, P), /فاشلة: test/);
  gh.checks = [{ name: "guard", status: "completed", conclusion: "success" }, { name: "test", status: "completed", conclusion: "success" }];
  assert.match(await W.runAction(env, "claude", "dev", { type: "merge_pr", number: 77 }, job, P), /دُمج PR #77/);
  gh.files = [{ filename: ".github/workflows/x.yml" }];
  assert.match(await W.runAction(env, "claude", "dev", { type: "merge_pr", number: 77 }, job, P), /محمي/);
  assert.match(await W.mergePR(env, "owner", 77, P, { byOwner: true }), /دُمج/);
  gh.files = [{ filename: "team/x.js" }];
  assert.match(await W.mergePR(env, "owner", 88, P, { byOwner: true, force: true }), /لا يتجاوزها force/);
  gh.files = [{ filename: "trading/x.py" }];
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

// ---------- Claude Code routine bridge ----------
const FIRE = "https://api.anthropic.com/v1/claude_code/routines/trig_abc123/fire";
const fires = () => calls.filter(c => c.url.includes("/claude_code/routines/"));
const fireText = i => JSON.parse(fires()[i].init.body).text;
const tokenIn = i => fireText(i).match(/reply_token: ([0-9a-f]{64})/)[1];
const routineOn = () => { env.PUBLIC_BASE = "https://relay.test"; env.CLAUDE_ROUTINE_URL = FIRE; env.CLAUDE_ROUTINE_TOKEN = "sk-ant-oat01-secretsecretsecret"; setCfg("bridge:claude", "routine"); };
const askClaude = async (id = 1, text = "كلود راجع إدارة المخاطر") => { await W.handleUpdate(env, upd(id, text), "claude"); return W.runOneJob(env); };

test("routine: fires once with a private one-time token and relays the session's reply", async () => {
  routineOn();
  const r = await askClaude();
  assert.equal(r.status, "waiting"); assert.equal(r.bridge, "routine"); assert.equal(fires().length, 1);
  assert.equal(fires()[0].init.headers.authorization, "Bearer sk-ant-oat01-secretsecretsecret");
  assert.match(fireText(0), /requested_by: owner/); assert.match(fireText(0), /راجع إدارة المخاطر/);
  assert.doesNotMatch(fireText(0), /sk-ant-oat01/);
  assert.equal(calls.filter(c => c.url.includes("api.github.com")).length, 0, "nothing goes through the public repository");
  const t = tokenIn(0);
  assert.ok(!JSON.stringify(rows("SELECT * FROM bridges")).includes(t), "only the hash is stored");
  assert.equal((await W.bridgeReply(env, t, { kind: "progress", text: "أشغّل الاختبارات" })).status, 200);
  assert.equal((await W.bridgeReply(env, t, { kind: "final", text: "المخاطر سليمة، وينقص اختبار الانقطاع." })).status, 200);
  assert.match(sent(), /⏳ أشغّل الاختبارات/); assert.match(sent(), /📨 Claude — Claude Code \(جلسة سحابية باشتراكك\)\nالمخاطر سليمة/);
  assert.equal(rows("SELECT status FROM jobs WHERE agent='claude'")[0].status, "done");
  assert.equal((await W.bridgeReply(env, t, { kind: "final", text: "مرة ثانية" })).status, 410);
});

test("routine: bad tokens and malformed replies are refused", async () => {
  routineOn(); await askClaude(); const t = tokenIn(0);
  assert.equal((await W.bridgeReply(env, "0".repeat(64), { kind: "final", text: "x" })).status, 401);
  assert.equal((await W.bridgeReply(env, "", { kind: "final", text: "x" })).status, 401);
  assert.equal((await W.bridgeReply(env, t, null)).status, 400);
  assert.equal((await W.bridgeReply(env, t, { kind: "final", text: "x".repeat(12001) })).status, 413);
  for (let i = 0; i < W.LIMITS.bridgeProgress; i++) assert.equal((await W.bridgeReply(env, t, { kind: "progress", text: "p" + i })).status, 200);
  assert.equal((await W.bridgeReply(env, t, { kind: "progress", text: "كثير" })).status, 429);
  assert.equal((await W.bridgeReply(env, t, { kind: "final", text: "مفتاح sk-ant-abcdefghijklmnopqrstuv" })).status, 200);
  assert.doesNotMatch(sent(), /sk-ant-abc/);
});

test("routine: Claude can ask Gemini and be asked back, but a colleague's request is marked as such; no merge or review", async () => {
  routineOn(); await askClaude();
  const acts = [{ type: "ask", agent: "gemini", question: "انقد حد الخسارة" }, { type: "merge_pr", number: 5 }, { type: "review_pr", number: 5, verdict: "approve", notes: "x" }];
  const r = await W.bridgeReply(env, tokenIn(0), { kind: "final", text: "رأيي كذا\n```actions\n" + JSON.stringify(acts) + "\n```" });
  assert.match(r.results.join("\n"), /سأل Gemini/); assert.match(r.results.join("\n"), /merge_pr: غير مسموح عبر الجسر/); assert.match(r.results.join("\n"), /review_pr: غير مسموح عبر الجسر/);
  assert.equal(calls.filter(c => c.url.includes("api.github.com")).length, 0);
  setCfg("enabled:gemini", "1");
  providerReply = () => ({ status: 200, body: { candidates: [{ content: { parts: [{ text: "الحد واسع\n```actions\n[{\"type\":\"ask\",\"agent\":\"claude\",\"question\":\"لماذا 2%؟\"}]\n```" }] } }], usageMetadata: {} } });
  await drain();
  assert.equal(fires().length, 2); assert.match(fireText(1), /requested_by: colleague/); assert.match(fireText(1), /لماذا 2%/);
});

test("routine: no API key is used, the daily cap holds, and the token only goes to Anthropic", async () => {
  routineOn(); setCfg("cap:claude-routine", "1");
  await askClaude(1, "كلود سؤال أول"); await askClaude(2, "كلود سؤال ثان مختلف"); await drain();
  assert.equal(fires().length, 1); assert.equal(providerCalls().filter(c => !c.url.includes("/routines/")).length, 0);
  for (const bad of ["https://evil.test/v1/claude_code/routines/trig_a/fire", "https://api.anthropic.com.evil.test/v1/claude_code/routines/trig_a/fire", FIRE + "?x=1"]) { env.CLAUDE_ROUTINE_URL = bad; assert.equal(W.routineOf(env, "general"), null); }
});

test("routine: per-project secrets, with the default as fallback; works without GitHub or a repo", async () => {
  routineOn(); env.CLAUDE_ROUTINE_URL_MY_SHOP = FIRE.replace("abc123", "shop"); env.CLAUDE_ROUTINE_TOKEN_MY_SHOP = "shop-token";
  assert.match(W.routineOf(env, "my-shop").url, /trig_shop/); assert.match(W.routineOf(env, "trading").url, /trig_abc123/);
  assert.equal(env.GITHUB_TOKEN, undefined); assert.equal(await W.bridgeFor(env, "claude", proj("general")), "routine");
});

test("routine: failures are announced and never retried; an unconfirmed start keeps waiting", async () => {
  routineOn(); gh.fire = { status: 429, body: { error: { message: "limit" } } };
  assert.equal((await askClaude()).status, "failed"); await drain(); await W.housekeeping(env); await drain();
  assert.equal(fires().length, 1); assert.match(sent(), /بلغت حد التشغيل أو حصة الاشتراك \(429\)/);
  gh.fire = new Error("timeout");
  assert.equal((await askClaude(2, "كلود سؤال مختلف")).status, "waiting"); assert.equal(fires().length, 2);
  gh.fire = null;
  assert.equal((await W.bridgeReply(env, tokenIn(1), { kind: "final", text: "وصلت" })).status, 200);
});

test("routine: /stop and the timeout close the request", async () => {
  routineOn(); await askClaude(); await W.ownerCommand(env, "/stop", "claude");
  assert.equal((await W.bridgeReply(env, tokenIn(0), { kind: "final", text: "متأخر" })).status, 410);
  await askClaude(2, "كلود سؤال آخر");
  env.DB.raw.prepare("UPDATE bridges SET ts='2000-01-01T00:00:00Z' WHERE status='waiting'").run();
  assert.deepEqual(await W.pollBridges(env), ["timeout:routine"]);
  assert.equal((await W.bridgeReply(env, tokenIn(1), { kind: "final", text: "متأخر" })).status, 410);
});

test("Claude cannot approve its own PR, recorded or not; pr_opened registers it for peer review", async () => {
  env.GITHUB_TOKEN = "gh"; const P = proj("trading"); gh.head = "claude/tg-9"; gh.files = [{ filename: "team/worker.js" }];
  assert.match(await W.runAction(env, "claude", "dev", { type: "review_pr", number: 9, verdict: "approve", notes: "x" }, { round: 1, depth: 0 }, P), /لا يراجع أحد عمله/);
  routineOn(); await W.handleUpdate(env, upd(1, "#trading كلود أصلح الخطأ"), "claude"); await W.runOneJob(env);
  await W.bridgeReply(env, tokenIn(0), { kind: "final", text: "تم\n```actions\n[{\"type\":\"pr_opened\",\"number\":9}]\n```" });
  const row = rows("SELECT * FROM prs WHERE number=9")[0]; assert.equal(row.author, "claude"); assert.equal(row.protected, 1);
  assert.match(await W.runAction(env, "chatgpt", "dev", { type: "review_pr", number: 9, verdict: "approve", notes: "سليم" }, { round: 1, depth: 0 }, P), /موافقة/);
});

test("basic group: each bot has its own message_id, yet the owner's message is processed once", async () => {
  const g = (id, date, text = "كلود مرحبا") => ({ message: { message_id: id, date, chat: { id: -5, type: "group" }, from: { id: 111, is_bot: false }, text } });
  const r = []; for (const [i, a] of W.ORDER.entries()) r.push(await W.handleUpdate(env, g(10 + i * 7, 1000), a));
  assert.equal(r.filter(x => x === "duplicate").length, 3);
  assert.equal(rows("SELECT * FROM messages WHERE author='owner'").length, 1);
  assert.equal(rows("SELECT reply_to_tg FROM jobs WHERE agent='claude'")[0].reply_to_tg, null, "chatgpt's message_id means nothing to claude's bot");
  assert.notEqual(await W.handleUpdate(env, g(11, 1005), "claude"), "duplicate", "the same text later is a new message");
});

// ---------- ChatGPT's review of PR #43 ----------
const approve = n => W.runAction(env, "chatgpt", "dev", { type: "review_pr", number: n, verdict: "approve", notes: "سليم" }, { round: 1, depth: 0 }, proj("trading"));
const ownerMerge = (n, force = false) => W.mergePR(env, "owner", n, proj("trading"), { byOwner: true, force });

test("review #43 (a): a commit pushed after the approval voids it", async () => {
  env.GITHUB_TOKEN = "gh"; gh.files = [{ filename: "team/x.js" }]; await approve(90);
  assert.ok(calls.some(c => c.url.endsWith("/issues/90/labels") && c.init.body.includes("team:peer-approved-h1")));
  gh.sha = "h2"; assert.match(await ownerMerge(90), /على آخر commit/);
  await approve(90); assert.match(await ownerMerge(90), /دُمج/);
});

test("review #43 (b): protected files are found past the first 100, by old name, and when the list is incomplete", async () => {
  env.GITHUB_TOKEN = "gh"; const many = Array.from({ length: 100 }, (_, i) => ({ filename: `docs/${i}.md` }));
  gh.files = [...many, { filename: ".github/workflows/x.yml" }]; assert.match(await ownerMerge(91, true), /محمي/);
  gh.files = [{ filename: "docs/a.js", previous_filename: "team/worker.js" }]; assert.match(await ownerMerge(91, true), /محمي/);
  gh.files = many; gh.changed = 5000; assert.match(await ownerMerge(91, true), /محمي/);
});

test("review #43 (d): a merge needs Team guard to have run and succeeded", async () => {
  env.GITHUB_TOKEN = "gh"; const ok = { status: "completed", conclusion: "success" };
  gh.checks = [{ name: "test", ...ok }]; assert.match(await ownerMerge(92, true), /فحص مطلوب غائب.*guard/);
  gh.checks = [{ name: "guard", status: "completed", conclusion: "skipped" }]; assert.match(await ownerMerge(92, true), /فحص مطلوب غائب/);
  gh.checks = [{ name: "guard", ...ok }]; assert.match(await ownerMerge(92, true), /دُمج/);
});
