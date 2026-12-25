// The watchdog against a mocked GitHub that behaves like the real workflows. No network.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { snapshot } from '../../cloudflare/paper-watchdog/prices.mjs';
import worker, { AFTER, CALENDAR_END, CLOSER, RUNNER, calendarNote, decide, decideAfter, gate, heartbeat, newYork, session, tick } from '../../cloudflare/paper-watchdog/worker.mjs';

const MIN = 6e4, T = s => Date.parse(s);
const iso = ms => new Date(ms).toISOString().replace(/\.\d+Z/, 'Z');
const file = p => readFileSync(new URL(`../../${p}`, import.meta.url), 'utf8');
let ids = 1;
const run = (o = {}) => ({ id: ids++, head_branch: 'main', head_sha: 'a'.repeat(40), display_title: 'run', status: 'in_progress', conclusion: null, created_at: '2026-12-23T14:00:00Z',
  run_started_at: o.created_at || '2026-12-23T14:00:00Z', updated_at: '2026-12-23T14:00:30Z', ...o });
const at9 = T('2026-12-23T14:00:00Z'), noon = T('2026-12-23T17:00:00Z');
const alive = { word: 'alive', age: 1 };
const dead = (m, end = noon) => run({ status: 'completed', conclusion: 'failure', created_at: iso(end - m * MIN), updated_at: iso(end - m * MIN + 30000) });

test('New York time, holidays and half days', () => {
  assert.deepEqual(newYork(at9), { day: '2026-12-23', minute: 540, weekday: 'Wed' });
  assert.equal(newYork(T('2027-07-01T13:00:00Z')).minute, 540);
  assert.equal(newYork(T('2026-12-24T05:00:00Z')).minute, 0);
  for (const d of ['2026-12-25', '2027-01-01', '2026-12-26']) assert.equal(session(newYork(T(`${d}T15:00:00Z`))), null);
  assert.equal(session(newYork(T('2026-12-24T15:00:00Z'))).close, 780);
});

test('the half days are those of trading/hours.py, on every session until the calendar ends', () => {
  const py = `from datetime import date, timedelta
from trading.hours import EARLY, close_time
d = date(2026, 12, 24)
while d <= date.fromisoformat("${CALENDAR_END}"):
    if d.weekday() < 5: print(d, 780 if close_time(d) == EARLY else 960)
    d += timedelta(days=1)`;
  const rows = execFileSync('python3', ['-c', py], { cwd: new URL('../..', import.meta.url), encoding: 'utf8' }).trim().split('\n').map(x => x.split(' '));
  let closed = 0;
  for (const [day, close] of rows) {
    const s = session(newYork(T(`${day}T17:00:00Z`)));
    if (s) assert.equal(s.close, +close, day); else closed++;
  }
  assert.equal(closed, 20);                    // Christmas 2026, ten in 2027, nine in 2028 (New Year's Day is a Saturday)
});

test('the calendar warns 30 days before its end and nothing is guessed after it', () => {
  const ny = d => newYork(T(`${d}T14:00:00Z`));
  assert.equal(calendarNote(ny('2028-11-30')), null);
  assert.match(calendarNote(ny('2028-12-01')), /ends in 30 days/);
  assert.equal(calendarNote(newYork(T('2028-12-01T14:05:00Z'))), null);        // once a day
  assert.match(calendarNote(ny('2029-01-02')), /has ended/);
  assert.equal(session(ny('2029-01-02')), null);
  assert.equal(decide(T('2029-01-02T17:00:00Z'), RUNNER, []).act, 'none');
});

test('decisions for the runner and the closer', () => {
  for (const w of [RUNNER, CLOSER]) {
    const one = o => run({ display_title: w === CLOSER ? 'Paper closer (independent)' : 'run', ...o });
    assert.equal(decide(at9, w, []).act, 'start');
    assert.equal(decide(at9 - MIN, w, []).act, 'none');
    assert.equal(decide(noon, w, [one()], alive).why, 'running');
    assert.equal(decide(noon, w, [one({ status: 'queued' })]).alert, true);
    assert.equal(decide(noon, w, [one({ status: 'queued', created_at: iso(noon - 2 * MIN) })]).alert, false);
    assert.equal(decide(noon, w, [one({ head_branch: 'claude/x' })]).act, 'start');
  }
  assert.equal(decide(T('2026-12-23T20:50:00Z'), RUNNER, []).act, 'none');
  assert.equal(decide(T('2026-12-23T20:50:00Z'), CLOSER, []).act, 'start');      // it acts three minutes before the close
  assert.equal(decide(T('2026-12-23T20:55:00Z'), CLOSER, []).act, 'none');
  for (const t of ['flatten', 'resume', 'broker-check']) assert.equal(decide(noon, RUNNER, [run({ display_title: t })]).act, 'start', t);
});

test('"in progress" alone is not a sign of life', () => {
  const r = run({ created_at: iso(noon - 60 * MIN) });
  const no = decide(noon, RUNNER, [r], {});
  assert.deepEqual([no.act, no.alert], ['start', true]);
  assert.match(no.why, /without any heartbeat: cancel run \d+/);
  assert.equal(decide(noon, RUNNER, [r], { began: noon - 9 * MIN }).why, 'running, no heartbeat yet');        // it had waited in the queue
  assert.match(decide(noon, RUNNER, [r], { word: 'alive', age: 13 }).why, /silent for 13 minutes/);
  assert.equal(decide(noon, RUNNER, [r], { word: 'alive', age: 12 }).why, 'running');
  assert.match(decide(noon, RUNNER, [r], { word: 'stuck', age: 1, since: noon }).why, /its loop is stuck/);
  assert.equal(decide(noon, RUNNER, [r, run({ status: 'pending' })], { word: 'stuck', age: 1, since: noon }).act, 'none');    // a successor waits already
  const blind = decide(noon, RUNNER, [r], { unread: true });
  assert.deepEqual([blind.act, blind.alert], ['none', true]);
});

test('a heartbeat is taken only from its own run, and what trading/pulse.py writes is understood', () => {
  const py = `from trading.pulse import Pulse
import json
E = dict(GITHUB_REPOSITORY="o/r", GITHUB_SHA="a"*40, GITHUB_RUN_ID="77", GITHUB_TOKEN="t")
t = [1.8e9]
for w in ("${RUNNER.file}", "${CLOSER.file}"):
    p = Pulse(w[:-4], E, None, lambda: t[0]); a = p.status(); t[0] += 301; print(json.dumps([a, p.status()]))`;
  const lines = execFileSync('python3', ['-c', py], { cwd: new URL('../..', import.meta.url), encoding: 'utf8' }).trim().split('\n').map(x => JSON.parse(x));
  [RUNNER, CLOSER].forEach((w, i) => {
    const [ok, stuck] = lines[i].map((s, k) => ({ ...s, created_at: iso(noon - (2 - k) * MIN) }));
    assert.deepEqual(heartbeat(noon, w, { id: 77 }, [ok]), { word: 'alive', age: 2, since: noon - 2 * MIN });
    assert.deepEqual(heartbeat(noon, w, { id: 77 }, [stuck, ok]), { word: 'stuck', age: 1, since: noon - MIN });
    assert.deepEqual(heartbeat(noon, w, { id: 78 }, [ok]), {});
    assert.deepEqual(heartbeat(noon, w, { id: 77 }, [{ ...ok, description: 'alive and well' }]), {});
  });
});

test('three quick deaths slow it down and never end the day', () => {
  const d = n => decide(noon, RUNNER, Array.from({ length: n }, (_, i) => dead(4 + 5 * i)));
  assert.equal(d(2).act, 'start');
  assert.deepEqual([d(3).act, d(3).alert], ['none', true]);
  for (const [n, wait] of [[3, 5], [4, 10], [5, 20], [6, 30], [9, 30]]) {
    const list = Array.from({ length: n }, (_, i) => dead(100 + 5 * i)), last = T(list[0].updated_at);
    assert.equal(decide(last + wait * MIN - 1000, RUNNER, list).act, 'none', String(n));
    assert.equal(decide(last + wait * MIN, RUNNER, list).act, 'start', String(n));
  }
  const good = { ...dead(60), updated_at: iso(noon - 20 * MIN) };
  assert.equal(decide(noon, RUNNER, [dead(4), dead(10), good, dead(90)]).act, 'start');
  assert.equal(decide(at9, RUNNER, [1, 2, 3].map(i => dead(230 + i))).act, 'start');   // early "closed" runs do not count
  const cancelled = m => ({ ...dead(m), conclusion: 'cancelled' });                    // replaced while it waited: it never worked
  assert.equal(decide(noon, RUNNER, [cancelled(1), cancelled(2), cancelled(3)]).act, 'start');
});

test('an unreadable switch or stop: one start per half hour, and the owner is told', () => {
  const go = { act: 'start', why: 'x' };
  assert.equal(gate(noon, go, [], true, 'clear'), go);
  assert.equal(gate(noon, go, [], false, null).act, 'none');
  assert.equal(gate(noon, go, [], null, 'flatten').act, 'none');
  for (const [e, s] of [[null, 'clear'], [true, null], [null, null]]) {
    const d = gate(noon, go, [], e, s);
    assert.deepEqual([d.act, d.alert], ['start', true]);
    assert.match(d.why, /unreadable/);
    assert.equal(gate(noon, go, [dead(29)], e, s).act, 'none');
    assert.equal(gate(noon, go, [dead(31)], e, s).act, 'start');
  }
});

test('after the close a job counts when it succeeded, with three tries', () => {
  const now = T('2026-12-23T22:30:00Z'), w = AFTER[0];
  const r = (m, conclusion, o) => ({ ...dead(m, now), conclusion, ...o });
  assert.equal(decideAfter(now, w, []).act, 'start');
  assert.equal(decideAfter(T('2026-12-23T21:55:00Z'), w, []).act, 'none');
  assert.equal(decideAfter(now, w, [r(30, 'success')]).why, 'succeeded');
  assert.equal(decideAfter(now, w, [r(30, 'failure')]).act, 'start');
  assert.equal(decideAfter(now, w, [r(5, 'failure')]).act, 'none');
  assert.equal(decideAfter(now, w, [r(15, 'failure'), r(30, 'failure')]).act, 'none');
  assert.equal(decideAfter(now, w, [r(25, 'failure'), r(40, 'timed_out')]).act, 'start');
  const out = decideAfter(now, w, [r(5, 'failure'), r(25, 'failure'), r(40, 'failure')]);
  assert.deepEqual([out.act, out.alert], ['none', true]);
  assert.equal(decideAfter(now, w, [r(200, 'success')]).act, 'start');                 // before the close: not this session's
  const open = m => decideAfter(now, w, [r(m, null, { status: 'in_progress' })]);
  assert.deepEqual([open(10).alert, open(50).alert], [false, true]);
  assert.equal(decideAfter(T('2026-12-23T23:55:00Z'), w, [r(-80, 'failure')]).alert, true);   // the day's last look
});

// A GitHub with the workflows' rules. Per group: one running, one pending (a newer one replaces it). The runner's
// workflow starts the closer. Sessions end at their limit or near the close; the others after 2 minutes.
function hub({ start = 0, crash = {}, die = [], hang = {}, silent = [], flaky = () => false, broken = () => false, enabled = true, controls = [], fail = {}, issues = true, telegram = true, quiet = false } = {}) {
  const h = { all: {}, beats: [], now: 0, posts: [], overlap: false, on: { 'paper-trading.yml': new Set(), 'paper-closer.yml': new Set() }, told: [], issues: [], asks: 0, enabled };
  const list = f => (h.all[f] ??= f === RUNNER.file ? [...controls] : []);
  const sessions = { [RUNNER.file]: [340, 5], [CLOSER.file]: [345, 0] };
  h.add = (f, title) => {
    for (const r of list(f)) if (r.status === 'pending') Object.assign(r, { status: 'completed', conclusion: 'cancelled', updated_at: iso(h.now) });
    list(f).unshift(run({ display_title: title, status: 'pending', created_at: iso(h.now), run_started_at: iso(h.now), updated_at: iso(h.now), ready: h.now + start * MIN }));
  };
  h.end = (r, conclusion) => Object.assign(r, { status: 'completed', conclusion, updated_at: iso(h.now) });
  h.step = () => {
    const ny = newYork(h.now), s = session(ny);
    for (const f of [...Object.keys(h.all)]) {
      const [limit, before] = sessions[f] || [2, null];
      for (const r of list(f)) if (r.status === 'in_progress') {
        const hung = r.hung ||= hang[f] === ny.minute;
        if (h.now - r.real >= (hung ? 355 : limit) * MIN || (!hung && before !== null && ny.minute >= s.close - before)) h.end(r, before === null && fail[f]-- > 0 ? 'failure' : 'success');
        else if (crash[f]?.includes(ny.minute) || (die.includes(f) && h.now > r.real)) h.end(r, 'failure');
        else if (before !== null && !silent.includes(f) && (h.now - r.real) % (3 * MIN) === 0)
          h.beats.unshift({ sha: r.head_sha, context: `pulse/${f.replace('.yml', '')}/${r.id}`, description: `${hung ? 'stuck' : 'alive'} ${iso(h.now)}`, created_at: iso(h.now) });
      }
      const live = list(f).filter(r => r.status === 'in_progress');
      if (live.length > 1) h.overlap = true;
      const next = list(f).find(r => r.status === 'pending');
      if (!live.length && next && h.now >= next.ready) {
        if (!sessions[f] || (s && ny.minute >= 500 && ny.minute < s.close)) {
          Object.assign(next, { status: 'in_progress', real: h.now });
          if (f === RUNNER.file) h.add(CLOSER.file, 'Paper closer (independent)');
        } else h.end(next, 'success');
      }
      if (list(f).some(r => r.status === 'in_progress' && !r.hung)) h.on[f]?.add(ny.minute);
    }
  };
  h.fetch = async (url, init = {}) => {
    url = String(url); h.asks++;
    if (url.includes('api.telegram.org')) { if (!telegram) return new Response('no', { status: 500 }); h.told.push(JSON.parse(init.body).text); return Response.json({ ok: true }); }
    if (url.includes('raw.githubusercontent.com')) return h.enabled === null ? new Response('no', { status: 503 }) : Response.json({ enabled: h.enabled });
    const path = url.replace('https://api.github.com/repos/mjeed279/my-ai-chat', '');
    assert.ok(path.startsWith('/'), url);
    assert.ok(!/alpaca/i.test(url + init.body));
    if (flaky(h.now, path, init)) { if (h.asks % 2) throw new TypeError('network'); return new Response('no', { status: 502 }); }
    if (path.startsWith('/contents/')) return h.enabled === null ? new Response('no', { status: 503 }) : Response.json({ enabled: h.enabled });
    if (path.startsWith('/issues')) {
      if (!issues) return new Response('no', { status: 403 });
      if (init.method === 'POST') { h.issues.push([path, JSON.parse(init.body)]); return Response.json({}, { status: 201 }); }
      return Response.json(h.issues.length ? [{ number: 7 }] : []);
    }
    if (path.startsWith('/commits/')) return Response.json(quiet ? [] : h.beats.filter(b => path.includes(b.sha)).slice(0, 50));
    const job = /^\/actions\/runs\/(\d+)\/jobs/.exec(path);
    if (job) {
      const [f, r] = Object.entries(h.all).flatMap(([f, l]) => l.map(r => [f, r])).find(x => x[1].id === +job[1]);
      return Response.json({ jobs: [{ name: f === RUNNER.file ? 'paper' : 'closer', status: 'in_progress', started_at: iso(r.real) }] });
    }
    const [, f, what] = /^\/actions\/workflows\/([\w.-]+)\/(\w+)/.exec(path);
    if (init.method === 'POST') {
      const b = JSON.parse(init.body);
      assert.equal(b.ref, 'main');
      const lost = broken(h.now, f);
      if (lost !== 'never') { h.posts.push([f, newYork(h.now).minute, b.inputs]); h.add(f, b.inputs?.action || f); }
      return lost ? new Response('no', { status: 502 }) : new Response(null, { status: 204 });
    }
    const q = new URL(url).searchParams;
    return Response.json({ workflow_runs: structuredClone(list(f).filter(r => !q.has('event') || r.display_title !== 'scheduled').slice(0, +q.get('per_page'))) });
  };
  h.count = f => h.posts.filter(p => p[0] === f).length;
  return h;
}

const nap = async () => {};
async function day(h, date, { env = {}, scheduled = {}, each = 1, act = {} } = {}) {
  const real = globalThis.fetch, log = console.log;
  globalThis.fetch = h.fetch; console.log = () => {};
  h.ticks = [];
  try {
    for (let m = 12 * 60; m < 24 * 60; m++) {
      h.now = T(`${date}T00:00:00Z`) + m * MIN;
      for (const [f, list] of Object.entries(scheduled)) if (list.includes(m)) h.add(f, f === RUNNER.file ? 'scheduled' : f);
      act[m]?.(h);
      h.step();
      if (m % 5 === 0 && m >= 13 * 60) {
        h.asks = 0;
        const e = { GITHUB_TOKEN: 't', ACTIVE: 'true', TELEGRAM_BOT_TOKEN: 'b', TELEGRAM_CHAT_ID: '1', ...env };
        h.ticks.push(...await Promise.all(Array.from({ length: each }, () => tick(e, h.now, nap))));
        assert.ok(h.asks <= 38, `the free plan allows 50 requests and the price record needs 12, this tick made ${h.asks}`);
      }
    }
  } finally { globalThis.fetch = real; console.log = log; }
  return h;
}
const R = RUNNER.file, C = CLOSER.file;
const gaps = (h, f = R, close = 960) => Array.from({ length: close - 5 - 570 }, (_, i) => 570 + i).filter(m => !h.on[f].has(m));

test('whole days: a runner and a closer from the open to the end, then the three jobs once', async () => {
  for (const [date, close] of [['2026-12-23', 960], ['2027-07-01', 960], ['2027-03-15', 960], ['2026-12-24', 780]]) {
    const h = await day(hub({ start: 2 }), date);
    assert.deepEqual([gaps(h, R, close), gaps(h, C, close)], [[], []], date);
    assert.equal(h.overlap, false);
    assert.equal(h.count(R), close === 960 ? 2 : 1, date);
    assert.ok(h.count(C) <= 1, `${date}: the runner's workflow starts the closer; the watchdog only queues its successor`);
    assert.deepEqual(h.told, [], date);
    for (const w of AFTER) assert.equal(h.count(w.file), 1, `${date} ${w.file}`);
    assert.deepEqual(h.posts.find(p => p[0] === 'paper-fills.yml')[2], { date });
  }
});

test('a holiday starts nothing, before and after the close', async () => {
  const h = await day(hub(), '2026-12-25');
  assert.deepEqual(h.posts, []);
});

test('late scheduled runs, as on 2026-12-22, neither break nor double the session', async () => {
  for (const list of [[847, 907, 1193], [850], [1080, 1081, 1200]]) {
    const h = await day(hub({ start: 1 }), '2026-12-23', { scheduled: { [R]: list, [C]: list } });
    assert.deepEqual([gaps(h), gaps(h, C)], [[], []]);
    assert.equal(h.overlap, false);
  }
});

test('GitHub cancels a waiting successor: it is queued again', async () => {
  const h = await day(hub(), '2026-12-23', { act: { 1150: h => h.all[R].filter(r => r.status === 'pending').forEach(r => h.end(r, 'cancelled')) } });
  assert.deepEqual(gaps(h), []);
  assert.equal(h.count(R), 3);
});

test('a crash of either process is repaired within five minutes and the owner is told', async () => {
  for (const f of [R, C]) {
    const h = await day(hub({ crash: { [f]: [701] } }), '2026-12-23');
    assert.ok(gaps(h).length <= 5 && gaps(h, C).length <= 5, String([gaps(h), gaps(h, C)]));
    assert.equal(h.told.length, 1);
    assert.match(h.told[0], f === R ? /^runner .*nothing is running during the session/m : /^closer .*nothing is running during the session/m);
    assert.equal(h.overlap, false);
  }
});

test('a runner that hangs while GitHub says "in progress" is told and has a successor waiting', async () => {
  const h = await day(hub({ hang: { [R]: 650 } }), '2026-12-23', { act: { 965: h => h.end(h.all[R].find(r => r.hung), 'cancelled') } });   // the owner cancels at 11:05
  assert.match(h.told[0], /runner .*its loop is stuck: cancel run \d+ by hand/);
  assert.ok(gaps(h).every(m => m >= 650 && m <= 666), String(gaps(h)));         // nobody waits for another start
  assert.equal(h.overlap, false);
});

test('no heartbeat at all: one successor waits, an alert every half hour, no loop of starts', async () => {
  const h = await day(hub({ quiet: true }), '2026-12-23');
  assert.ok(h.count(R) <= 3 && h.count(C) <= 3, String([h.count(R), h.count(C)]));
  assert.ok(h.told.length >= 10 && h.told.length <= 30, String(h.told.length));
  assert.match(h.told[0], /without any heartbeat/);
  assert.equal(h.overlap, false);
});

test('a runner that always dies at once: tried all day, ever more slowly, and it recovers', async () => {
  const die = [R], h = await day(hub({ die }), '2026-12-23', { act: { 1080: () => die.pop() } });      // repaired at 13:00
  const before = h.posts.filter(p => p[0] === R && p[1] < 780);
  assert.ok(before.length >= 9 && before.length <= 14, String(before.length));
  assert.match(h.told.join('\n'), /3 runs in a row died at once/);
  assert.ok(gaps(h).every(m => m < 780 + 35), String(gaps(h).at(-1)));
  assert.deepEqual(gaps(h, C), []);            // the closer does not depend on it
});

test('GitHub failing for an hour: alerts, no blind start, recovers', async () => {
  const a = T('2026-12-23T13:55:00Z'), h = await day(hub({ flaky: t => t >= a && t < a + 65 * MIN }), '2026-12-23');
  assert.ok(h.told.length >= 2 && h.told.length <= 3, String(h.told.length));
  assert.match(h.told[0], /GitHub GET/);
  assert.ok(gaps(h).every(m => m <= 606), String(gaps(h)));
});

test('one failed answer is repaired inside the same tick', async () => {
  let n = 0;
  const h = await day(hub({ flaky: () => n++ % 3 === 0 }), '2026-12-23');
  assert.deepEqual(h.told, []);
  assert.ok(h.ticks.every(t => t.steps.every(s => s.act !== 'error')));
  assert.deepEqual(gaps(h), []);
});

test('a start whose answer was lost is not sent twice; one that never arrived is', async () => {
  for (const kind of ['lost', 'never']) {
    let n = 0;
    const h = await day(hub({ broken: (t, f) => (f === R && n++ === 0 ? kind : false) }), '2026-12-23');
    assert.equal(h.count(R), 2, kind);         // the first and its successor
    assert.deepEqual(gaps(h), []);
  }
});

test('two ticks at once: the group keeps one session, and a tick that comes second starts nothing', async () => {
  const h = await day(hub({ start: 1 }), '2026-12-23', { each: 2 });
  assert.deepEqual([h.overlap, gaps(h), gaps(h, C)], [false, [], []]);
  const g = hub(), real = globalThis.fetch, log = console.log;
  let raced = false;
  g.now = at9;
  globalThis.fetch = async (u, i) => {                                        // the other tick starts the run between our look and our dispatch
    if (!raced && String(u).includes('/contents/')) { raced = true; g.add(R, 'run'); }
    return g.fetch(u, i);
  };
  console.log = () => {};
  try {
    const t = await tick({ GITHUB_TOKEN: 't', ACTIVE: 'true' }, g.now, nap);
    assert.deepEqual([g.count(R), t.steps[0].why], [0, 'started meanwhile by somebody else']);
  } finally { globalThis.fetch = real; console.log = log; }
});

test('an emergency stop is never undone, and the closer still watches', async () => {
  const c = (title, created_at, conclusion = 'success') => run({ display_title: title, status: 'completed', conclusion, created_at });
  const f = c('flatten', '2026-12-21T16:00:00Z', 'failure');
  for (const [controls, n] of [[[f], 0], [[c('resume', '2026-12-22T16:00:00Z'), f], 2], [[c('resume', '2026-12-22T16:00:00Z', 'failure'), f], 0], [[f, c('resume', '2026-12-20T16:00:00Z')], 0]]) {
    const h = await day(hub({ controls }), '2026-12-23');
    assert.equal(h.count(R), n);
    assert.deepEqual([gaps(h, C), h.told], [[], []]);
  }
});

test('a flatten during a hung session queues no successor, and the trouble stays told', async () => {
  const flatten = h => h.all[R].unshift(run({ display_title: 'flatten', status: 'completed', conclusion: 'success', created_at: iso(h.now) }));
  const h = await day(hub({ hang: { [R]: 650 } }), '2026-12-23', { act: { 950: flatten } });
  assert.equal(h.count(R), 1);
  assert.match(h.told[0], /its loop is stuck.*no successor: stopped by hand \(flatten\)/);
});

test('disabled: no runner and no alarm although the scheduled ones end at once', async () => {
  const h = await day(hub({ enabled: false, die: [R] }), '2026-12-23', { scheduled: { [R]: [847, 907, 967, 1027] } });
  assert.deepEqual([h.count(R), h.told], [0, []]);
});

test('paper.json unreadable all day: the runner is started and its own guard decides; the owner is told', async () => {
  const h = await day(hub({ enabled: null }), '2026-12-23');
  assert.deepEqual(gaps(h), []);
  assert.match(h.told[0], /paper\.json \(enabled\) is unreadable/);
  const d = await day(hub({ enabled: null, die: [R] }), '2026-12-23');
  assert.ok(d.count(R) <= 15, String(d.count(R)));                           // half an hour apart at least
});

test('the jobs after the close are tried until they succeed, three times at most', async () => {
  const f = 'paper-session.yml';
  const twice = await day(hub({ fail: { [f]: 2 } }), '2026-12-23');
  assert.equal(twice.count(f), 3);
  assert.deepEqual(twice.told, []);
  const never = await day(hub({ fail: { [f]: 99 } }), '2027-07-01');
  assert.equal(never.count(f), 3);
  assert.match(never.told[0], /verdict .*failed 3 times/);
  const done = await day(hub(), '2026-12-23', { scheduled: { [f]: [1297] } });      // GitHub's own schedule worked
  assert.equal(done.count(f), 0);
});

test('without Telegram the alert becomes one public issue, then comments, with no account data', async () => {
  for (const o of [{ env: { TELEGRAM_BOT_TOKEN: '' } }, { telegram: false }]) {
    const h = await day(hub({ quiet: true, telegram: o.telegram ?? true }), '2026-12-23', { env: o.env });
    assert.deepEqual([h.issues[0][0], h.issues[0][1].labels, h.issues[1][0]], ['/issues', ['paper-watchdog'], '/issues/7/comments']);
    for (const [, b] of h.issues) for (const line of b.body.split('\n').slice(1)) assert.match(line, /^(runner|closer|verdict|fills|shadow|calendar) \| الإجراء: \w+( \w+)? \| السبب: [\w ,.:;()'"]+$/);
    assert.ok(h.ticks.every(t => t.told === undefined || t.told === 'issue'));
  }
});

test('no channel left: the tick itself fails, visibly', async () => {
  const real = globalThis.fetch, log = console.log, h = hub({ issues: false });
  h.now = noon; globalThis.fetch = h.fetch; console.log = () => {};
  try {
    await assert.rejects(worker.scheduled({ scheduledTime: noon }, { GITHUB_TOKEN: 't', ACTIVE: 'true' }), /reached nobody/);
    await worker.scheduled({ scheduledTime: noon }, { GITHUB_TOKEN: 't', ACTIVE: 'true', TELEGRAM_BOT_TOKEN: 'b', TELEGRAM_CHAT_ID: '1' });
  } finally { globalThis.fetch = real; console.log = log; }
});

test('without ACTIVE it writes nothing to GitHub; without a token it says so', async () => {
  const h = await day(hub(), '2026-12-23', { env: { ACTIVE: 'false', TELEGRAM_BOT_TOKEN: '' } });
  assert.deepEqual([h.posts, h.issues], [[], []]);
  assert.equal(h.ticks.find(t => t.steps.length).steps[0].act, 'would start');
  const n = await day(hub(), '2026-12-23', { env: { GITHUB_TOKEN: '' } });
  assert.equal(n.posts.length, 0);
  assert.match(n.told[0], /GITHUB_TOKEN is missing/);
});

test('nothing is reachable from outside; no broker, no cancelling, no flatten or resume', async () => {
  assert.equal((await worker.fetch()).status, 404);
  const src = file('cloudflare/paper-watchdog/worker.mjs'), conf = file('cloudflare/paper-watchdog/wrangler.jsonc');
  for (const bad of ['alpaca', 'apca', '/v2/', '/cancel', 'PUT', 'DELETE', 'PATCH']) assert.ok(!src.includes(bad), bad);
  assert.ok(!/action:\s*['"](flatten|resume)/.test(src));
  assert.match(conf, /"workers_dev": false/);
  assert.match(conf, /"preview_urls": false/);
  assert.match(conf, /"traces": \{ "enabled": false \}/);
  assert.match(conf, /"ACTIVE": "false"/);
  assert.match(conf, /13-23 \* \* MON-FRI/);
  assert.ok(!/durable_objects|d1_databases|r2_buckets|queues/.test(conf));
  assert.equal(src.match(/WATCH/g).length, 1);          // the store belongs to prices.mjs, the watch keeps nothing
});

test('the limits, titles, jobs and groups are those of the workflows', () => {
  for (const w of [RUNNER, CLOSER]) {
    const y = file(`.github/workflows/${w.file}`);
    assert.match(y, new RegExp(`--max-minutes ${w.limit}\\b`));
    assert.match(y, new RegExp(`^  ${w.job}:`, 'm'));
    assert.match(y, /cancel-in-progress: false/);
  }
  const y = file(`.github/workflows/${R}`);
  assert.match(y, /run-name: \$\{\{ inputs\.action \|\| 'scheduled' \}\}/);
  assert.match(y, /paper-closer\.yml\/dispatches/);
  for (const w of AFTER) {
    const [, m, hour] = /cron: '(\d+) (\d+) /.exec(file(`.github/workflows/${w.file}`));
    assert.ok(w.from >= +hour * 60 + +m + 20, `${w.file}: GitHub's own schedule comes first`);
  }
});

test('a closer that cannot read the broker is told after five minutes', () => {
  const r = run({ display_title: 'Paper closer (independent)' });
  const d = m => decide(noon, CLOSER, [r], { word: 'blind', age: 1, since: noon - m * MIN });
  assert.equal(d(3).alert, undefined);
  assert.match(d(6).why, /cannot read the broker/);
});

// The former Worker stored these: the same key, form and lifetime, at the same moments.
const PAGE = (s, p, when) => `<div>${s} stock ${s === 'QQQ' ? 'NASDAQ' : 'NYSE'} ETF Market Open ${when} ${p} USD +1.00 % (+${(p - p / 1.01).toFixed(2)}) Overnight</div>`;
async function store(ms, answer, make = snapshot) {
  const kv = new Map(), real = globalThis.fetch, clock = Date.now;
  let asks = 0;
  const env = { WATCH: { get: async k => kv.get(k) ?? null, put: async (k, v, o) => kv.set(k, [v, o]) } };
  globalThis.fetch = async url => { asks++; return answer(String(url)); };
  Date.now = () => ms + 400;
  try { await make(ms, env); await make(ms, env); } finally { globalThis.fetch = real; Date.now = clock; }
  return { kv, asks };
}

test('the price record: every quarter hour of the session, once, and nothing else', async () => {
  const good = u => new Response(PAGE(/-(\w+)\/$/.exec(u)[1].toUpperCase(), 100, 'Dec 28, 2026 11:59:50 AM EST'));
  const noon28 = T('2026-12-28T17:00:00Z'), { kv, asks } = await store(noon28, good);
  assert.deepEqual([[...kv.keys()], asks], [['ny:2026-12-28:1200'], 4]);
  const [text, opts] = kv.get('ny:2026-12-28:1200'), rec = JSON.parse(text);
  assert.equal(opts.expirationTtl, 2592000);
  assert.deepEqual(Object.keys(rec), ['mode', 'source', 'scheduled', 'checked', 'ny', 'quotes']);
  assert.deepEqual(rec.quotes.map(q => [q.symbol, q.price, q.status, q.source]), ['SPY', 'QQQ', 'IWM', 'GLD'].map(s => [s, 100, 'ok', 'ChartExchange']));
  for (const t of ['2026-12-28T17:05:00Z', '2026-12-28T14:15:00Z', '2026-12-25T17:00:00Z', '2026-12-28T21:15:00Z']) assert.equal((await store(T(t), good)).kv.size, 0, t);
  const worst = await store(noon28, () => new Response('no', { status: 503 }));
  assert.equal(worst.asks, 12);                                  // three sources for each: with the watch's 38 this is the plan's 50
  assert.ok(JSON.parse(worst.kv.get('ny:2026-12-28:1200')[0]).quotes.every(q => q.status === 'http-503'));
});

test('the price record never costs the watch its work, whatever fails', async () => {
  const real = globalThis.fetch, log = console.log, h = hub(), said = [];
  h.now = T('2026-12-28T17:00:00Z'); console.log = x => said.push(x);
  globalThis.fetch = async (u, i) => /chartexchange|nasdaq|yahoo/.test(String(u)) ? Promise.reject(new Error('down')) : h.fetch(u, i);
  const env = { GITHUB_TOKEN: 't', ACTIVE: 'true', TELEGRAM_BOT_TOKEN: 'b', TELEGRAM_CHAT_ID: '1' };
  try {
    await worker.scheduled({ scheduledTime: h.now }, { ...env, WATCH: { get: async () => { throw new Error('kv down'); } } });
    assert.ok(h.posts.length);
    assert.match(said.at(-1), /prices: kv down/);
    let kept = 0;
    await assert.rejects(worker.scheduled({ scheduledTime: h.now }, { ACTIVE: 'true', WATCH: { get: async () => null, put: async () => { kept++; } } }), /reached nobody/);
    assert.equal(kept, 1);                                       // and a watch without its key does not stop the record
  } finally { globalThis.fetch = real; console.log = log; }
});

test('a lasting trouble is told within ten minutes and then every half hour, however long the list of heartbeats', async () => {
  for (const word of ['blind', 'stuck']) for (const together of [true, false]) {
    const t0 = T('2026-12-23T15:31:00Z'), real = globalThis.fetch, log = console.log, told = [];
    let now = 0;
    const mk = (id, status) => run({ id, status, created_at: '2026-12-23T14:00:00Z', run_started_at: '2026-12-23T14:00:00Z' });
    const beats = per => {
      const s = [];
      for (let t = now - 30e3; t > T('2026-12-23T14:00:00Z'); t -= MIN) {
        s.push({ context: 'pulse/paper-closer/9101', description: `${t >= t0 ? word : 'alive'} ${iso(t)}`, created_at: iso(t) });
        if (together && Math.floor(t / MIN) % 3 === 0) s.push({ context: 'pulse/paper-trading/9001', description: `alive ${iso(t)}`, created_at: iso(t) });
      }
      return s.slice(0, per);
    };
    globalThis.fetch = async (url, init = {}) => {
      const u = new URL(url), J = x => Response.json(x);
      if (u.host.includes('telegram')) { told.push((now - t0) / MIN); return J({ ok: true }); }
      if (init.method === 'POST') return new Response(null, { status: 204 });
      if (u.pathname.endsWith('/statuses')) return J(beats(+u.searchParams.get('per_page')));
      if (u.pathname.endsWith('/jobs')) return J({ jobs: ['paper', 'closer'].map(name => ({ name, status: 'in_progress', started_at: '2026-12-23T14:00:00Z' })) });
      if (u.pathname.endsWith('paper.json')) return J({ enabled: true });
      return J({ workflow_runs: u.pathname.includes('paper-closer') ? [mk(9102, 'queued'), mk(9101, 'in_progress')] : [mk(9002, 'queued'), mk(9001, 'in_progress')] });
    };
    console.log = () => {};
    try {
      for (let m = 0; m <= 280; m += 5) { now = T('2026-12-23T15:30:00Z') + m * MIN; await tick({ GITHUB_TOKEN: 't', ACTIVE: 'true', TELEGRAM_BOT_TOKEN: 'b', TELEGRAM_CHAT_ID: '1' }, now, nap); }
    } finally { globalThis.fetch = real; console.log = log; }
    assert.ok(told[0] <= 10, `${word}: first told after ${told[0]} minutes`);
    const pauses = told.slice(1).map((m, i) => m - told[i]);
    assert.ok(told.length >= 8 && Math.max(...pauses) <= 55 && Math.min(...pauses) >= 5, `${word}: ${told}`);
  }
});
