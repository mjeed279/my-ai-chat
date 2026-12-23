// The watchdog against a mocked GitHub that behaves like the real workflow. No network.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import worker, { decide, newYork, session, tick } from '../../cloudflare/paper-watchdog/worker.js';

const MIN = 6e4, T = s => Date.parse(s);
const iso = ms => new Date(ms).toISOString();
const run = (o = {}) => ({ head_branch: 'main', display_title: 'run', status: 'in_progress', conclusion: null, created_at: '2026-12-23T14:00:00Z',
  run_started_at: o.created_at || '2026-12-23T14:00:00Z', updated_at: '2026-12-23T14:00:30Z', ...o });

test('New York time and the calendar', () => {
  assert.deepEqual(newYork(T('2026-12-23T14:00:00Z')), { day: '2026-12-23', minute: 540, weekday: 'Wed' });
  assert.equal(newYork(T('2027-07-01T13:00:00Z')).minute, 540);
  assert.equal(newYork(T('2026-12-24T05:00:00Z')).minute, 0);
  for (const d of ['2026-12-25', '2027-01-01', '2026-12-26']) assert.equal(session(newYork(T(`${d}T15:00:00Z`))), null);
  assert.equal(session(newYork(T('2026-12-24T15:00:00Z'))).close, 780);
  const src = readFileSync(new URL('../../cloudflare/paper-watchdog/worker.js', import.meta.url), 'utf8');
  for (const [d] of src.matchAll(/20\d\d-\d\d-\d\d(?=')/g)) if (d !== '2028-12-31') assert.ok(!['Sat', 'Sun'].includes(newYork(T(`${d}T17:00:00Z`)).weekday), d);
});

test('decisions', () => {
  const at = T('2026-12-23T14:00:00Z'), noon = T('2026-12-23T17:00:00Z');
  assert.equal(decide(at, [], [], true).act, 'start');
  assert.equal(decide(at - MIN, [], [], true).act, 'none');
  assert.equal(decide(T('2026-12-23T20:50:00Z'), [], [], true).act, 'none');
  assert.equal(decide(noon, [run()], [], true).why, 'running');
  assert.equal(decide(noon, [run({ status: 'queued' })], [], true).alert, true);
  assert.equal(decide(noon, [], [], false).act, 'none');
  assert.equal(decide(noon, [], [], null).act, 'start');                     // unreadable: the runner decides
  assert.equal(decide(noon, [run({ head_branch: 'claude/x' })], [], true).act, 'start');
  assert.equal(decide(noon, [run({ display_title: 'flatten' })], [], true).act, 'start');   // a control run is not a session
});

test('an emergency stop is never undone', () => {
  const noon = T('2026-12-23T17:00:00Z');
  const f = run({ display_title: 'flatten', status: 'completed', created_at: '2026-12-21T16:00:00Z' });
  assert.equal(decide(noon, [], [f], true).act, 'none');
  assert.equal(decide(noon, [], [run({ display_title: 'resume', created_at: '2026-12-22T16:00:00Z' }), f], true).act, 'start');
  assert.equal(decide(noon, [], [f, run({ display_title: 'resume', created_at: '2026-12-20T16:00:00Z' })], true).act, 'none');
});

test('gives up after three runs that die at once, and counts again after a good one', () => {
  const noon = T('2026-12-23T17:00:00Z');
  const dead = m => run({ status: 'completed', conclusion: 'failure', created_at: iso(noon - m * MIN), run_started_at: iso(noon - m * MIN), updated_at: iso(noon - m * MIN + 30000) });
  assert.equal(decide(noon, [dead(5), dead(10)], [], true).act, 'start');
  const d = decide(noon, [dead(5), dead(10), dead(15)], [], true);
  assert.deepEqual([d.act, d.alert], ['none', true]);
  const good = { ...dead(60), updated_at: iso(noon - 20 * MIN) };
  assert.equal(decide(noon, [dead(5), dead(10), good, dead(90)], [], true).act, 'start');
  assert.equal(decide(T('2026-12-23T14:00:00Z'), [1, 2, 3].map(i => dead(230 + i)), [], true).act, 'start');   // early "closed" runs do not count
});

// A GitHub with the workflow's rules: one running, one pending (a newer one replaces it), 340 minutes, ends at close - 5.
function hub({ start = 0, crash = [], flaky = () => false } = {}) {
  const h = { runs: [], now: 0, calls: 0, overlap: false, trading: new Set(), told: [] };
  h.add = title => {
    for (const r of h.runs) if (r.status === 'pending') Object.assign(r, { status: 'completed', conclusion: 'cancelled', updated_at: iso(h.now) });
    h.runs.unshift(run({ display_title: title, status: 'pending', created_at: iso(h.now), run_started_at: iso(h.now), ready: h.now + start * MIN }));
  };
  h.step = () => {
    const ny = newYork(h.now), s = session(ny), end = (s?.close ?? 0) - 5;
    for (const r of h.runs) if (r.status === 'in_progress' && (h.now - r.real >= 340 * MIN || ny.minute >= end || crash.includes(ny.minute)))
      Object.assign(r, { status: 'completed', conclusion: 'success', updated_at: iso(h.now) });
    const live = h.runs.filter(r => r.status === 'in_progress');
    if (live.length > 1) h.overlap = true;
    const next = h.runs.find(r => r.status === 'pending');
    if (!live.length && next && h.now >= next.ready) {
      const open = s && ny.minute >= 500 && ny.minute < s.close;
      Object.assign(next, open ? { status: 'in_progress', real: h.now } : { status: 'completed', conclusion: 'success', updated_at: iso(h.now) });
    }
    if (h.runs.some(r => r.status === 'in_progress')) h.trading.add(ny.minute);
  };
  h.fetch = async (url, init = {}) => {
    url = String(url);
    if (url.includes('api.telegram.org')) { h.told.push(JSON.parse(init.body).text); return Response.json({ ok: true }); }
    if (url.includes('raw.githubusercontent.com')) return Response.json({ enabled: true });
    assert.ok(url.startsWith('https://api.github.com/repos/mjeed279/my-ai-chat/actions/workflows/paper-trading.yml/'));
    if (flaky(h.now)) return new Response('no', { status: 502 });
    if (init.method === 'POST') {
      assert.deepEqual(JSON.parse(init.body), { ref: 'main', inputs: { action: 'run' } });
      h.calls++; h.add('run'); return new Response(null, { status: 204 });
    }
    return Response.json({ workflow_runs: structuredClone(h.runs) });
  };
  return h;
}

async function day(h, date, { env = {}, scheduled = [] } = {}) {
  const real = globalThis.fetch, log = console.log;
  globalThis.fetch = h.fetch; console.log = () => {};
  try {
    for (let m = 12 * 60; m < 22 * 60; m++) {
      h.now = T(`${date}T00:00:00Z`) + m * MIN;
      if (scheduled.includes(m)) h.add('scheduled');
      h.step();
      if (m % 5 === 0) await tick({ GITHUB_TOKEN: 't', ACTIVE: 'true', TELEGRAM_BOT_TOKEN: 'b', TELEGRAM_CHAT_ID: '1', ...env }, h.now);
    }
  } finally { globalThis.fetch = real; console.log = log; }
  return h;
}
const gaps = (h, close = 960) => Array.from({ length: close - 5 - 570 }, (_, i) => 570 + i).filter(m => !h.trading.has(m));

test('whole days: always one runner from the open to the end', async () => {
  for (const [date, close] of [['2026-12-23', 960], ['2027-07-01', 960], ['2027-03-15', 960], ['2026-12-24', 780]]) {
    const h = await day(hub({ start: 2 }), date);
    assert.deepEqual(gaps(h, close).filter(m => m > 570), [], date);
    assert.equal(h.overlap, false);
    assert.equal(h.calls, close === 960 ? 2 : 1, date);
    assert.equal(h.told.length, 0);
  }
});

test('a holiday starts nothing', async () => {
  const h = await day(hub(), '2026-12-25');
  assert.equal(h.calls, 0);
});

test('late scheduled runs, as on 2026-12-22, neither break nor double the session', async () => {
  for (const scheduled of [[847, 907, 1193], [850], [1080, 1081, 1200]]) {
    const h = await day(hub({ start: 1 }), '2026-12-23', { scheduled });
    assert.deepEqual(gaps(h).filter(m => m > 571), []);
    assert.equal(h.overlap, false);
  }
});

test('a crash is repaired within six minutes and the owner is told', async () => {
  const h = await day(hub({ crash: [700] }), '2026-12-23');
  assert.ok(gaps(h).length <= 6, String(gaps(h)));
  assert.equal(h.told.length, 1);
  assert.match(h.told[0], /nothing is running during the session/);
  assert.equal(h.overlap, false);
});

test('GitHub failing for an hour: alerts, no blind start, recovers', async () => {
  const a = T('2026-12-23T13:55:00Z'), h = await day(hub({ flaky: t => t >= a && t < a + 65 * MIN }), '2026-12-23');
  assert.ok(h.told.length >= 2 && h.told.length <= 3, String(h.told.length));
  assert.ok(gaps(h).every(m => m <= 606), String(gaps(h)));
});

test('without ACTIVE it only says what it would do; without a token it says so', async () => {
  const h = await day(hub(), '2026-12-23', { env: { ACTIVE: 'false' } });
  assert.equal(h.calls, 0);
  const n = await day(hub(), '2026-12-23', { env: { GITHUB_TOKEN: '' } });
  assert.equal(n.calls, 0);
  assert.match(n.told[0], /GITHUB_TOKEN is missing/);
});

test('nothing is reachable from outside, and the limits match the workflow', async () => {
  assert.equal((await worker.fetch()).status, 404);
  const y = readFileSync(new URL('../../.github/workflows/paper-trading.yml', import.meta.url), 'utf8');
  assert.match(y, /--max-minutes 340/);
  assert.match(y, /cancel-in-progress: false/);
  assert.match(y, /run-name: \$\{\{ inputs\.action \|\| 'scheduled' \}\}/);
});
