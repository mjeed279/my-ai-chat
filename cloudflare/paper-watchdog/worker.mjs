// The paper bot's watchdog. GitHub's own schedule starts nothing for hours at times (2026-12-22:
// six hours late), and "in progress" on GitHub does not prove that a job still works. This Worker
// presses "Run workflow" and nothing else: it holds no broker key, decides nothing from prices, sends no
// orders, cancels no run and never sends flatten or resume.
//
// Every 5 minutes on trading days (New York time; holidays and half days are known):
//   9:00 to 10 min before the close   paper-trading.yml, 9:00 to 5 min before it paper-closer.yml:
//     nothing running or queued       -> start it (the runner's workflow starts the closer itself)
//     it ends before the close        -> queue its successor 40 minutes ahead
//     running without a heartbeat     -> alert, and queue a successor that takes over when it ends
//     three quick deaths in a row     -> alert, and try again after 5, 10, 20, then every 30 minutes
//   from 22:00 UTC, after GitHub's own schedule had its chance: paper-session.yml, paper-fills.yml
//     and shadow.yml until each has SUCCEEDED for the day, three tries at most.
// The runner is not started after a flatten without a later successful resume, or with
// "enabled": false. The closer is: it can only close, and its own schedule does the same.
//
// Heartbeat (trading/pulse.py): the job writes a commit status on its own commit every 3 minutes:
//   context "pulse/<workflow>/<run id>", description "<alive|stuck|blind> <time its loop last turned>".
// Free to read, no broker key, no account data. GitHub's own time of the status counts, not the job's.
//
// Two sessions cannot trade together, whatever happens here: each workflow's concurrency group runs
// one at a time and order ids are deterministic (trading/paper.py). Without paid storage two
// overlapping ticks have no lock: each looks again right before it dispatches, and what still slips
// through waits in the group and continues or ends at once.
//
// Secrets: GITHUB_TOKEN (fine-grained, this repository only: Actions read and write, Issues read and
// write for the second alert channel). Optional: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.
// Variable: ACTIVE = "true" to act; anything else only logs the decision and writes nothing to GitHub.

import { snapshot } from './prices.mjs';

const OWNER = 'mjeed279', REPO = `${OWNER}/my-ai-chat`, API = `https://api.github.com/repos/${REPO}`;
const MIN = 6e4, OPEN = 570, START = 540;     // minutes after midnight, New York
// limit: --max-minutes of the workflow; until: minutes before the close from which a start is no use
export const RUNNER = { name: 'runner', file: 'paper-trading.yml', job: 'paper', limit: 340, until: 10, inputs: { action: 'run' }, titles: ['run', 'scheduled'] };
export const CLOSER = { name: 'closer', file: 'paper-closer.yml', job: 'closer', limit: 345, until: 5 };
// from: UTC minute, 20 minutes or more after the workflow's own first schedule
export const AFTER = [{ name: 'verdict', file: 'paper-session.yml', from: 1320 }, { name: 'fills', file: 'paper-fills.yml', from: 1330, dated: true },
  { name: 'shadow', file: 'shadow.yml', from: 1360 }];
const LAST = 1435;                            // 23:55 UTC, the day's last tick
const AHEAD = 40;                             // queue the successor this long before the limit
const GRACE = 10, SILENT = 12;                // minutes: until the first heartbeat; four missed ones
const QUICK = 10, MAX_QUICK = 3, BACKOFF = [5, 10, 20, 30];
const TRIES = 3, RETRY = [10, 20], LONG = 45; // after the close; LONG: none of these jobs may take that long
const BLIND = 30;                             // enabled or the stop unreadable: one start per 30 minutes
const WAITING = ['queued', 'pending', 'waiting', 'requested'];
const LABEL = 'paper-watchdog';

// nyse.com/trade/hours-calendars, read 2026-12-23
const CLOSED = new Set(['2026-12-25', '2027-01-01', '2027-01-18', '2027-02-15', '2027-03-26', '2027-05-31', '2027-06-18', '2027-07-05',
  '2027-09-06', '2027-11-25', '2027-12-24', '2028-01-17', '2028-02-21', '2028-04-14', '2028-05-29', '2028-06-19', '2028-07-04',
  '2028-09-04', '2028-11-23', '2028-12-25']);
const HALF = new Set(['2026-12-24', '2027-11-26', '2028-07-03', '2028-11-24']);
export const CALENDAR_END = '2028-12-31';

const clock = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York', hourCycle: 'h23', year: 'numeric', month: '2-digit',
  day: '2-digit', hour: '2-digit', minute: '2-digit', weekday: 'short' });

export function newYork(ms) {
  const p = Object.fromEntries(clock.formatToParts(ms).map(x => [x.type, x.value]));
  return { day: `${p.year}-${p.month}-${p.day}`, minute: +p.hour * 60 + +p.minute, weekday: p.weekday };
}

// {start, close} in minutes, or null: closed that day, or after the calendar's end, where nobody knows
export function session(ny) {
  if (ny.weekday === 'Sat' || ny.weekday === 'Sun' || CLOSED.has(ny.day) || ny.day > CALENDAR_END) return null;
  return { start: START, close: HALF.has(ny.day) ? 780 : 960 };
}

// Once a day from 30 days before the end, and on every weekday after it
export function calendarNote(ny) {
  const left = Math.round((Date.parse(CALENDAR_END) - Date.parse(ny.day)) / 864e5);
  if (left > 30 || ny.minute < START || ny.minute >= START + 5 || ny.weekday === 'Sat' || ny.weekday === 'Sun') return null;
  return left < 0 ? 'the holiday list has ended: nothing is started until it is extended' : `the holiday list ends in ${left} days: extend it in worker.mjs`;
}

const at = s => Date.parse(s), newest = (a, b) => at(b.created_at) - at(a.created_at);
// The runs that do the workflow's work: on main, and not flatten, resume or broker-check
const own = (w, runs) => runs.filter(r => r.head_branch === 'main' && (!w.titles || w.titles.includes(r.display_title))).sort(newest);

// beat: {began, word, age} of the active run, or {unread: true}. `since`: when the trouble began (alerts repeat from there).
export function decide(now, w, runs, beat = {}) {
  const ny = newYork(now), s = session(ny);
  if (!s) return { act: 'none', why: 'market closed today' };
  if (ny.minute < s.start || ny.minute >= s.close - w.until) return { act: 'none', why: 'outside the window' };
  const mine = own(w, runs), late = ny.minute >= OPEN + 5;
  const active = mine.find(r => r.status === 'in_progress'), waiting = mine.find(r => WAITING.includes(r.status));
  if (active) {
    const began = beat.began ?? at(active.run_started_at), age = (now - began) / MIN;
    const is = d => ({ ...d, active: true, began });
    if (beat.unread) return is({ act: 'none', why: 'running, but its heartbeat cannot be read', alert: true });
    const sick = !beat.word ? age > GRACE && ['in progress on GitHub without any heartbeat', began + GRACE * MIN]
      : beat.age > SILENT ? [`silent for ${Math.round(beat.age)} minutes`, now - (beat.age - SILENT) * MIN]
      : beat.word === 'stuck' ? ['its loop is stuck', beat.whole ? null : beat.since]
      : beat.word === 'blind' && now - beat.since > 5 * MIN && ['it cannot read the broker', beat.whole ? null : beat.since + 5 * MIN];
    const then = beat.word === 'blind' ? `is Alpaca down? Then nothing here helps; if not, cancel run ${active.id} by hand` : `cancel run ${active.id} by hand, the queued one takes over`;
    if (sick) return is({ act: waiting ? 'none' : 'start', why: `${sick[0]}: ${then}`, alert: true, since: sick[1] });
    if (!waiting && age >= w.limit - AHEAD && w.limit - age < s.close - ny.minute) return is({ act: 'start', why: 'successor for the hand-over' });
    return is({ act: 'none', why: beat.word ? 'running' : 'running, no heartbeat yet' });
  }
  if (waiting) {
    const due = at(waiting.created_at) + 5 * MIN;
    return { act: 'none', why: 'queued, not started yet', alert: late && now >= due, since: due };
  }
  const windowStart = now - (ny.minute - s.start + 1) * MIN;       // yesterday's and the early "closed" runs do not count
  const done = mine.filter(r => r.status === 'completed' && r.conclusion !== 'cancelled' && at(r.created_at) >= windowStart);
  const good = done.findIndex(r => at(r.updated_at) - at(r.run_started_at) >= QUICK * MIN), dead = good < 0 ? done.length : good;
  if (dead >= MAX_QUICK) {
    const since = at(done[0].updated_at), wait = BACKOFF[Math.min(dead - MAX_QUICK, BACKOFF.length - 1)];
    const why = `${dead} runs in a row died at once`;
    return now - since < wait * MIN ? { act: 'none', why: `${why}: next try ${wait} minutes after the last`, alert: true, since } : { act: 'start', why: `${why}: trying again`, alert: true };
  }
  return { act: 'start', why: late ? 'nothing is running during the session' : 'start before the open', alert: late };
}

// After the close: a run counts when it succeeded, not because it exists.
export function decideAfter(now, w, runs) {
  const ny = newYork(now), s = session(ny), utc = Math.floor(now / MIN) % 1440;
  if (!s || utc < w.from || ny.minute < s.close) return { act: 'none', why: 'not yet' };
  const mine = own(w, runs).filter(r => at(r.created_at) >= now - (ny.minute - s.close + 1) * MIN), end = utc >= LAST;
  if (mine.some(r => r.conclusion === 'success')) return { act: 'none', why: 'succeeded' };
  const open = mine.find(r => r.status !== 'completed'), failed = mine.filter(r => r.status === 'completed');
  if (open) {
    const due = at(open.created_at) + LONG * MIN;
    return { act: 'none', why: 'not finished yet', alert: end || now >= due, since: end ? now : due };
  }
  if (!failed.length) return { act: 'start', why: 'not run since the close', alert: end };
  const last = Math.max(...failed.map(r => at(r.updated_at))), why = `failed ${failed.length} times since the close`;
  if (failed.length >= TRIES) return { act: 'none', why: `${why}: no more tries today`, alert: true, since: end ? now : last };
  return now - last < RETRY[failed.length - 1] * MIN ? { act: 'none', why, alert: end, since: now } : { act: 'start', why: `${why}: trying again`, alert: end };
}

// The runner may start? enabled: true, false or null (unreadable); stop: 'flatten', 'clear' or null.
// Unreadable is not "no": the runner reads both again itself, before every entry, and enters nothing
// while it cannot (github_control in paper.py), but only a running one manages an open position. So it
// is started, once per half hour at most, and the owner is told.
export function gate(now, d, runs, enabled, stop) {
  if (enabled === false) return { act: 'none', why: 'disabled in paper.json' };
  if (stop === 'flatten') return { act: 'none', why: 'stopped by hand (flatten)' };
  if (enabled !== null && stop !== null) return d;
  const what = enabled === null ? 'paper.json (enabled) is unreadable' : 'the runs with flatten and resume are unreadable';
  if (d.act !== 'start') return { ...d, why: `${d.why}; ${what}`, alert: true };
  const blind = own(RUNNER, runs).some(r => now - at(r.created_at) < BLIND * MIN);
  return { act: blind ? 'none' : 'start', why: `${d.why}; ${what}${blind ? `: one start per ${BLIND} minutes` : ', the runner enters nothing until it can read it'}`, alert: true };
}

// The newest valid heartbeat of this run among the statuses of its commit (GitHub lists the newest first)
export function heartbeat(now, w, run, statuses) {
  const context = `pulse/${w.file.replace('.yml', '')}/${run.id}`, mine = [];
  for (const s of statuses) {
    const m = s.context === context && /^(alive|stuck|blind) \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.exec(s.description);
    if (m) mine.push({ word: m[1], at: at(s.created_at) });
  }
  if (!mine.length) return {};
  const n = mine.findIndex(b => b.word !== mine[0].word);          // where the present word began
  // ``whole``: the page ends before the present word began. Its last entry moves on with every tick, so no repeat may be counted from it.
  return { word: mine[0].word, age: (now - mine[0].at) / MIN, since: mine[n < 0 ? mine.length - 1 : n - 1].at, ...(n < 0 && statuses.length >= PAGE && { whole: true }) };
}

const PAGE = 100;                                                  // statuses read: over an hour of both jobs on one commit
const sleep = ms => new Promise(done => setTimeout(done, ms));
const plain = e => String(e?.message || e).slice(0, 160);

// Reads are tried three times; a refusal (4xx but 429) at once. The free plan allows 50 requests per tick,
// and the price record (prices.mjs) needs up to 12 of them.
function client(env, wait) {
  let left = 35;
  const once = async (path, init = {}) => {
    if (!env.GITHUB_TOKEN) throw new Error('GITHUB_TOKEN is missing');
    if (left-- <= 0) throw new Error('GitHub: too many requests in one tick');
    const what = `GitHub ${init.method || 'GET'}`;
    let r;
    try {
      r = await fetch(`${API}${path}`, { ...init, signal: AbortSignal.timeout(10000), headers: { authorization: `Bearer ${env.GITHUB_TOKEN}`,
        accept: init.accept || 'application/vnd.github+json', 'x-github-api-version': '2022-11-28', 'user-agent': 'myai-paper-watchdog',
        ...(init.body ? { 'content-type': 'application/json' } : {}) } });
      if (r.ok) return r.status === 204 ? null : await r.json();
    } catch (e) { throw Object.assign(new Error(`${what}: ${e?.name === 'TimeoutError' ? 'timeout' : 'no answer'}`), { again: true }); }
    throw Object.assign(new Error(`${what} -> ${r.status}`), { again: r.status >= 500 || r.status === 429 });
  };
  const get = async (path, init) => {
    for (let i = 1; ; i++) try { return await once(path, init); } catch (e) { if (!e.again || i === 3) throw e; await wait(i * 1500); }
  };
  const runs = async (w, query) => {
    const d = await get(`/actions/workflows/${w.file}/runs?${query}`);
    if (!Array.isArray(d?.workflow_runs)) throw new Error('GitHub: unexpected answer');
    return d.workflow_runs;
  };
  // Looks right before each attempt: another tick, the schedule, or an attempt whose answer was lost may have started one.
  const start = async (w, seen, inputs) => {
    for (let i = 1; ; i++) {
      if (own(w, await runs(w, 'per_page=10')).some(r => !seen.has(r.id))) return i > 1;
      try { await once(`/actions/workflows/${w.file}/dispatches`, { method: 'POST', body: JSON.stringify({ ref: 'main', ...(inputs ? { inputs } : {}) }) }); return true; }
      catch (e) { if (!e.again || i === 3) throw e; await wait(i * 3000); }
    }
  };
  return { once, get, runs, start };
}

async function readBeat(gh, now, w, run, cache) {
  try {
    const sha = run.head_sha;
    cache[sha] ??= gh.get(`/commits/${sha}/statuses?per_page=${PAGE}`);
    const [statuses, jobs] = await Promise.all([cache[sha], gh.get(`/actions/runs/${run.id}/jobs?per_page=10`)]);
    // run_started_at is the hour a run was queued: only its job knows when the work began
    const began = at(jobs.jobs.find(j => j.name === w.job && j.status !== 'queued')?.started_at);
    return { ...heartbeat(now, w, run, statuses), began: Number.isNaN(began) ? null : began };
  } catch { return { unread: true }; }
}

async function enabledOnMain(gh) {
  const say = c => (c && typeof c === 'object' && !Array.isArray(c) ? Boolean(c.enabled) : null);      // no value = off, as in paper.py
  try { return say(await gh.get('/contents/trading/paper.json?ref=main', { accept: 'application/vnd.github.raw+json' })); } catch { /* the second way */ }
  try {
    const r = await fetch(`https://raw.githubusercontent.com/${REPO}/main/trading/paper.json`, { signal: AbortSignal.timeout(10000) });
    return r.ok ? say(await r.json()) : null;
  } catch { return null; }
}

// As in paper.py: a flatten counts from the moment it exists, a resume only when it succeeded. Two pages
// are about 50 days of starts (the free plan's CPU allows no more); an older flatten still blocks inside the runner.
async function lastStop(gh) {
  try {
    for (let page = 1; page <= 2; page++) {
      const runs = await gh.runs(RUNNER, `event=workflow_dispatch&per_page=100&page=${page}`);
      const r = runs.sort(newest).find(x => x.display_title === 'flatten' || (x.display_title === 'resume' && x.conclusion === 'success'));
      if (r) return r.display_title === 'flatten' ? 'flatten' : 'clear';
      if (runs.length < 100) break;
    }
    return 'clear';
  } catch { return null; }
}

async function telegram(env, text) {
  if (!env.TELEGRAM_BOT_TOKEN || !env.TELEGRAM_CHAT_ID) return false;
  try {
    const r = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`, { method: 'POST', signal: AbortSignal.timeout(10000),
      headers: { 'content-type': 'application/json' }, body: JSON.stringify({ chat_id: env.TELEGRAM_CHAT_ID, text }) });
    return r.ok;
  } catch { return false; }                    // never log the error: its text can hold the address with the token
}

// The second channel: one open issue with our label, a comment per alert. Only a collaborator can set
// a label, so a stranger's issue is never taken for ours. Public: workflow states and reasons only.
async function issue(gh, text) {
  try {
    const open = await gh.get(`/issues?state=open&labels=${LABEL}&creator=${OWNER}&per_page=1`);
    if (open.length) await gh.once(`/issues/${open[0].number}/comments`, { method: 'POST', body: JSON.stringify({ body: text }) });
    else await gh.once('/issues', { method: 'POST', body: JSON.stringify({ title: 'Paper watchdog: attention needed', labels: [LABEL], body: text }) });
    return true;
  } catch { return false; }
}

// One tick. Returns {day, minute, steps, told}. `told`: the channel, false when an alert reached nobody.
export async function tick(env, now, wait = sleep) {
  const ny = newYork(now), s = session(ny), utc = Math.floor(now / MIN) % 1440, active = env.ACTIVE === 'true';
  const gh = client(env, wait), steps = [], cache = {};
  const step = async (w, judge) => {
    let d;
    try {
      const runs = await gh.runs(w, 'per_page=20');
      d = await judge(runs);
      if (d.act === 'start' && !active) d = { ...d, act: 'would start' };
      if (d.act === 'start' && !await gh.start(w, new Set(runs.map(r => r.id)), w.dated ? { date: ny.day } : w.inputs)) d = { act: 'none', why: 'started meanwhile by somebody else' };
    } catch (e) { d = { act: 'error', why: plain(e), alert: true }; }
    steps.push({ name: w.name, ...d });
    return d;
  };
  const watch = async (w, runs) => {
    const run = own(w, runs).find(r => r.status === 'in_progress');
    return decide(now, w, runs, run ? await readBeat(gh, now, w, run, cache) : {});
  };

  if (s && ny.minute >= s.start && ny.minute < s.close - CLOSER.until) {
    let fresh = false;                         // the runner's workflow has just started, and with it the closer
    if (ny.minute < s.close - RUNNER.until) await step(RUNNER, async runs => {
      let d = await watch(RUNNER, runs);
      if (d.act === 'start' || (d.alert && !d.active)) {
        const enabled = await enabledOnMain(gh), g = gate(now, d, runs, enabled, enabled === false ? 'clear' : await lastStop(gh));
        d = d.active && g.act !== 'start' ? { ...d, act: 'none', why: `${d.why}; no successor: ${g.why}` } : g;      // still running: its trouble stays told
      }
      fresh = d.active ? now - d.began < 4 * MIN : d.act === 'start';
      return d;
    });
    if (steps[0]?.act === 'error') fresh = false;
    await step(CLOSER, async runs => {
      const d = await watch(CLOSER, runs);
      return d.act === 'start' && fresh ? { act: 'none', why: "started by the runner's workflow" } : d;
    });
  }
  for (const w of AFTER) if (s && ny.minute >= s.close && utc >= w.from) await step(w, async runs => decideAfter(now, w, runs));
  const note = calendarNote(ny);
  if (note) steps.push({ name: 'calendar', act: 'none', why: note, alert: true, since: now });

  // An action with an alert is told at once; a lasting trouble when it begins and every half hour.
  const due = steps.filter(d => d.alert && (d.act === 'start' || (d.since == null ? ny.minute : Math.max(0, now - d.since) / MIN) % 30 < 5));
  const out = { day: ny.day, minute: ny.minute, active, steps: steps.map(({ name, act, why, alert }) => ({ name, act, why, ...(alert ? { alert } : {}) })) };
  if (due.length) {
    const text = [`بوت التداول الورقي ${ny.day}`, ...due.map(d => `${d.name} | الإجراء: ${d.act} | السبب: ${d.why}`)].join('\n');
    out.told = await telegram(env, text) ? 'telegram' : active && env.GITHUB_TOKEN && await issue(gh, text) ? 'issue' : false;
  }
  if (steps.length) console.log(JSON.stringify(out));
  return out;
}

export default {
  // Throwing is the last channel: Cloudflare then lists this run as failed under Cron Events.
  async scheduled(event, env) {
    let told, failed;
    try { told = (await tick(env, event.scheduledTime)).told; } catch (e) { failed = e; }
    if (env.WATCH) try { await snapshot(event.scheduledTime, env); } catch (e) { console.log(`prices: ${plain(e)}`); }   // last: it may never cost the watch its time
    if (failed) throw failed;
    if (told === false) throw new Error('an alert reached nobody: see the log above');
  },
  async fetch() { return new Response('Not found', { status: 404 }); },   // nothing is reachable from outside
};
