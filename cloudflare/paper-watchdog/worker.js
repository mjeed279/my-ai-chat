// Starts the paper session when GitHub's own schedule does not (2026-12-22: first scheduled
// run six hours late). It presses "Run workflow" and nothing else: it holds no broker key,
// reads no prices and sends no orders.
//
// Every 5 minutes, on trading days from 30 minutes before the open to 10 minutes before the close:
//   nothing running or queued            -> start a run
//   the running one ends before the close -> queue its successor 40 minutes ahead
//   flatten without a later resume, or "enabled": false -> leave it stopped
//   three runs in a row that die at once  -> stop trying, tell the owner
// Two runs cannot trade together: the workflow's concurrency group allows one at a time, and
// order ids are deterministic (trading/paper.py).
//
// Secrets: GITHUB_TOKEN (fine-grained, this repository only, Actions: read and write).
// Optional: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID for alerts.
// Variable: ACTIVE = "true" to really start runs; anything else only logs the decision.

const REPO = 'mjeed279/my-ai-chat', WORKFLOW = 'paper-trading.yml';
const OPEN = 570, EARLY = 30, LATE = 10;      // minutes after midnight, New York
const RUN_LIMIT = 340, QUEUE_AT = 300;        // --max-minutes of the workflow; when to queue the next one
const QUICK = 10, MAX_QUICK = 3;              // a run shorter than this died at once
const WAITING = ['queued', 'pending', 'waiting', 'requested'];

// nyse.com/trade/hours-calendars, read 2026-12-23
const CLOSED = new Set(['2026-12-25', '2027-01-01', '2027-01-18', '2027-02-15', '2027-03-26', '2027-05-31', '2027-06-18', '2027-07-05',
  '2027-09-06', '2027-11-25', '2027-12-24', '2028-01-17', '2028-02-21', '2028-04-14', '2028-05-29', '2028-06-19', '2028-07-04',
  '2028-09-04', '2028-11-23', '2028-12-25']);
const HALF = new Set(['2026-12-24', '2027-11-26', '2028-07-03', '2028-11-24']);
const CALENDAR_END = '2028-12-31';

const clock = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York', hourCycle: 'h23', year: 'numeric', month: '2-digit',
  day: '2-digit', hour: '2-digit', minute: '2-digit', weekday: 'short' });

export function newYork(ms) {
  const p = Object.fromEntries(clock.formatToParts(ms).map(x => [x.type, x.value]));
  return { day: `${p.year}-${p.month}-${p.day}`, minute: +p.hour * 60 + +p.minute, weekday: p.weekday };
}

// {start, end, close} in minutes, or null when the market is closed that day
export function session(ny) {
  if (ny.weekday === 'Sat' || ny.weekday === 'Sun' || CLOSED.has(ny.day)) return null;
  const close = HALF.has(ny.day) ? 780 : 960;
  return { start: OPEN - EARLY, end: close - LATE, close };
}

const control = r => r.display_title === 'flatten' || r.display_title === 'resume';

// Pure decision. runs: newest page of the workflow; manual: its hand-started runs; enabled: trading/paper.json
export function decide(now, runs, manual, enabled) {
  const ny = newYork(now), s = session(ny);
  if (!s) return { act: 'none', why: 'market closed today' };
  if (ny.minute < s.start || ny.minute >= s.end) return { act: 'none', why: 'outside the window' };
  if (enabled === false) return { act: 'none', why: 'disabled in paper.json' };
  const last = manual.filter(control).sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))[0];
  if (last && last.display_title === 'flatten') return { act: 'none', why: 'stopped by hand (flatten)' };

  const mine = runs.filter(r => r.head_branch === 'main' && !control(r));
  const active = mine.filter(r => r.status === 'in_progress'), waiting = mine.filter(r => WAITING.includes(r.status));
  const late = ny.minute >= OPEN + 5;
  if (active.length) {
    const began = Math.max(...active.map(r => Date.parse(r.run_started_at)));
    const age = (now - began) / 6e4, toClose = s.close - ny.minute;
    if (!waiting.length && age >= QUEUE_AT && RUN_LIMIT - age < toClose) return { act: 'start', why: 'successor for the hand-over' };
    return { act: 'none', why: 'running' };
  }
  if (waiting.length) return { act: 'none', why: 'queued, not started yet', alert: late };

  const windowStart = now - (ny.minute - s.start) * 6e4 - 6e4;
  const done = mine.filter(r => r.status === 'completed' && r.conclusion !== 'cancelled' && Date.parse(r.created_at) >= windowStart)
    .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at));
  const quick = done.findIndex(r => Date.parse(r.updated_at) - Date.parse(r.run_started_at) >= QUICK * 6e4);
  if ((quick < 0 ? done.length : quick) >= MAX_QUICK) return { act: 'none', why: `${MAX_QUICK} runs in a row died at once`, alert: true };
  return { act: 'start', why: late ? 'nothing is running during the session' : 'start before the open', alert: late };
}

async function github(env, path, init = {}) {
  const r = await fetch(`https://api.github.com/repos/${REPO}/actions/workflows/${WORKFLOW}${path}`, {
    ...init, signal: AbortSignal.timeout(15000),
    headers: { authorization: `Bearer ${env.GITHUB_TOKEN}`, accept: 'application/vnd.github+json', 'x-github-api-version': '2022-11-28',
      'user-agent': 'myai-paper-watchdog', ...(init.body ? { 'content-type': 'application/json' } : {}) } });
  if (!r.ok) throw new Error(`GitHub ${init.method || 'GET'} -> ${r.status}`);
  return r;
}

async function runsOf(env, query) {
  const d = await (await github(env, `/runs?${query}`)).json();
  if (!Array.isArray(d.workflow_runs)) throw new Error('GitHub: unexpected answer');
  return d.workflow_runs;
}

// The runner refuses by itself when disabled, so an unreadable file does not stop the start.
async function enabledOnMain() {
  try {
    const r = await fetch(`https://raw.githubusercontent.com/${REPO}/main/trading/paper.json`, { signal: AbortSignal.timeout(10000) });
    return r.ok ? (await r.json()).enabled === true : null;
  } catch { return null; }
}

async function tell(env, text) {
  if (!env.TELEGRAM_BOT_TOKEN || !env.TELEGRAM_CHAT_ID) return false;
  try {
    const r = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`, { method: 'POST', signal: AbortSignal.timeout(10000),
      headers: { 'content-type': 'application/json' }, body: JSON.stringify({ chat_id: env.TELEGRAM_CHAT_ID, text }) });
    return r.ok;
  } catch { return false; }                    // never log the error: its text can hold the address with the token
}

export async function tick(env, now) {
  const ny = newYork(now), s = session(ny);
  if (!s || ny.minute < s.start || ny.minute >= s.end) return { act: 'none', why: 'outside a session' };
  let d;
  try {
    if (!env.GITHUB_TOKEN) throw new Error('GITHUB_TOKEN is missing');
    const [runs, manual, enabled] = await Promise.all([runsOf(env, 'per_page=50'), runsOf(env, 'event=workflow_dispatch&per_page=50'), enabledOnMain()]);
    d = decide(now, runs, manual, enabled);
    if (d.act === 'start' && env.ACTIVE !== 'true') d = { ...d, act: 'would start' };
    if (d.act === 'start') await github(env, '/dispatches', { method: 'POST', body: JSON.stringify({ ref: 'main', inputs: { action: 'run' } }) });
  } catch (e) {
    d = { act: 'error', why: String(e.message || e).slice(0, 160), alert: true };
  }
  if (ny.day > CALENDAR_END) d = { ...d, why: `${d.why}; the holiday list has ended`, alert: true };
  // Every restart during the session is told; a lasting problem at most once every half hour.
  if (d.alert && (d.act === 'start' || ny.minute % 30 < 5)) d.told = await tell(env, `بوت التداول الورقي ${ny.day}\nالإجراء: ${d.act}\nالسبب: ${d.why}`);
  console.log(JSON.stringify({ day: ny.day, minute: ny.minute, ...d }));
  return d;
}

export default {
  async scheduled(event, env, ctx) { ctx.waitUntil(tick(env, event.scheduledTime)); },
  async fetch() { return new Response('Not found', { status: 404 }); },   // nothing is reachable from outside
};
