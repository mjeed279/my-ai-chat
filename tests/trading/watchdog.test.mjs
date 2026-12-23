import test from "node:test";
import assert from "node:assert/strict";
import { decide, nyClock, tick, WORKFLOWS } from "../../trading/watchdog/worker.mjs";

// 2026-12-22 is a Tuesday; New York is UTC-5 in December.
const utc = (hhmm, day = "2026-12-22") => new Date(`${day}T${hhmm}:00Z`);
const run = (id, status, created, extra = {}) => ({ id, status, created_at: created, run_started_at: created,
  updated_at: extra.updated || created, display_title: extra.title || "scheduled", ...extra });

test("New York clock across the daylight-saving change", () => {
  assert.deepEqual(nyClock(utc("14:30")), { date: "2026-12-22", weekday: "Tue", minutes: 9 * 60 + 30 });
  assert.equal(nyClock(utc("13:30", "2026-07-07")).minutes, 9 * 60 + 30);   // summer, UTC-4
});

test("the morning that GitHub's scheduler missed (2026-12-22): dispatch at 09:30", () => {
  const d = decide(utc("14:30"), { paper: [run(1, "completed", "2026-12-22T00:18:08Z", { title: "broker-check" })] });
  assert.deepEqual(d.dispatch.map((x) => [x.workflow, x.inputs.action]), [[WORKFLOWS.paper, "run"]]);
});

test("no second start while a run is queued or running (the session is the lock)", () => {
  for (const s of ["queued", "in_progress", "waiting", "pending"]) {
    const d = decide(utc("16:00"), { paper: [run(2, s, "2026-12-22T14:47:04Z")] });
    assert.equal(d.dispatch.length, 0, s);
  }
});

test("a gap after a run hands off is filled, but not twice within 30 minutes", () => {
  const ended = run(3, "completed", "2026-12-22T14:47:04Z", { updated: "2026-12-22T20:28:07Z" });
  assert.equal(decide(utc("20:35"), { paper: [ended] }).dispatch.length, 1);
  const justSent = run(4, "completed", "2026-12-22T20:20:00Z", { updated: "2026-12-22T20:21:00Z" });
  assert.equal(decide(utc("20:35"), { paper: [justSent, ended] }).dispatch.length, 0);
});

test("outside 09:25-15:50 New York and at weekends nothing starts", () => {
  assert.equal(decide(utc("14:20"), { paper: [] }).dispatch.length, 0);          // 09:20
  assert.equal(decide(utc("20:55"), { paper: [] }).dispatch.length, 0);          // 15:55
  assert.equal(decide(utc("15:00", "2026-12-26"), { paper: [] }).dispatch.length, 0);  // Saturday
});

test("closed market, disabled config or a fault: stop after three short runs", () => {
  const short = [1, 2, 3].map((i) => run(10 + i, "completed", `2026-12-25T1${i}:00:00Z`, { updated: `2026-12-25T1${i}:01:00Z` }));
  const d = decide(utc("17:00", "2026-12-25"), { paper: short });
  assert.equal(d.dispatch.length, 0);
  assert.match(d.notes.join(), /3 short paper runs/);
});

test("flatten, resume and broker-check runs neither block nor count as sessions", () => {
  const ctl = run(20, "in_progress", "2026-12-22T15:00:00Z", { title: "flatten" });
  assert.equal(decide(utc("15:40"), { paper: [ctl] }).dispatch.length, 1);
});

test("after the close: fill audit from 16:50, shadow replay from 17:30, once a day", () => {
  assert.deepEqual(decide(utc("21:55"), { paper: [], fills: [], shadow: [] }).dispatch.map((x) => x.workflow), [WORKFLOWS.fills]);
  const d = decide(utc("22:40"), { paper: [], fills: [], shadow: [] });
  assert.deepEqual(d.dispatch.map((x) => x.workflow), [WORKFLOWS.fills, WORKFLOWS.shadow]);
  assert.equal(d.dispatch[0].inputs.date, "2026-12-22");
  const done = { paper: [], fills: [run(30, "completed", "2026-12-22T21:47:30Z")], shadow: [run(31, "completed", "2026-12-22T22:21:00Z")] };
  assert.equal(decide(utc("23:00"), done).dispatch.length, 0);
  const yesterday = { paper: [], fills: [run(32, "completed", "2026-12-21T21:47:30Z")], shadow: [] };
  assert.equal(decide(utc("21:55"), yesterday).dispatch.length, 1);
});

test("tick dispatches through GitHub only what decide asks; idle without a token; status is dry", async () => {
  const calls = [];
  const call = async (env, method, path, body) => {
    calls.push([method, path, body]);
    return method === "GET" ? { workflow_runs: [] } : null;
  };
  assert.match((await tick({ REPO: "o/r" }, utc("14:30"), call)).error, /not set/);
  await tick({ REPO: "o/r", GITHUB_TOKEN: "x" }, utc("14:30"), call);
  assert.deepEqual(calls.filter((c) => c[0] === "POST"),
    [["POST", `/actions/workflows/${WORKFLOWS.paper}/dispatches`, { ref: "main", inputs: { action: "run" } }]]);
  calls.length = 0;
  const r = await tick({ REPO: "o/r", GITHUB_TOKEN: "x" }, utc("14:30"), call, true);
  assert.equal(r.dry, true);
  assert.equal(calls.filter((c) => c[0] === "POST").length, 0);
  assert.ok(calls.every((c) => c[0] === "GET" || c[0] === "POST"));
});

test("the worker never names a broker, a broker key or an order endpoint, and never sends flatten or resume", async () => {
  const fs = await import("node:fs");
  const src = fs.readFileSync(new URL("../../trading/watchdog/worker.mjs", import.meta.url), "utf8");
  for (const bad of ["alpaca", "apca", "/v2/"]) assert.ok(!src.toLowerCase().includes(bad), bad);
  assert.ok(!/action:\s*"(flatten|resume)"/.test(src));
});
