// Paper-trading watchdog: a Cloudflare Worker on a Cron Trigger (free plan), independent of
// GitHub's own scheduler, which missed every paper-trading start from 13:07 to 19:07 UTC on
// 2026-12-22.
//
// Every 5 minutes on weekdays it reads the workflow runs of this repository and, in New York
// time:
//   09:25-15:50  no paper-trading run queued or running -> dispatch paper-trading.yml (action run)
//   from 16:50   no paper-fills run since 16:00 today   -> dispatch paper-fills.yml
//   from 17:30   no shadow run since 16:00 today        -> dispatch shadow.yml
// It never trades, never holds a broker key and never sends flatten or resume. The runner
// itself is the lock: GitHub's concurrency group keeps one session at a time; a second start
// waits and continues it, and deterministic client order ids make a repeated order a no-op.
//
// Throttles, so that a closed market, a disabled config or a failing job cannot loop:
//   - at most one dispatch of a workflow per 30 minutes;
//   - after 3 paper-trading runs today that ended within 5 minutes, no more starts today
//     (holiday, enabled: false, or a fault that a restart will not fix).
//
// Secret (Worker settings, never in the repository): GITHUB_TOKEN, a fine-grained token for
// this one repository with Actions: read and write and nothing else. Variable: REPO.
// GET /status returns what the next tick would do (the heartbeat), without dispatching.

export const WORKFLOWS = { paper: "paper-trading.yml", fills: "paper-fills.yml", shadow: "shadow.yml" };
const ACTIVE = new Set(["queued", "in_progress", "waiting", "requested", "pending"]);
const MIN = 60_000;

export function nyClock(now) {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York", hourCycle: "h23", weekday: "short",
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  }).formatToParts(now).map((x) => [x.type, x.value]));
  return { date: `${p.year}-${p.month}-${p.day}`, weekday: p.weekday, minutes: Number(p.hour) * 60 + Number(p.minute) };
}

function nyDate(iso) {
  return nyClock(new Date(iso)).date;
}

const at = (h, m) => h * 60 + m;

// runs: { paper: [...], fills: [...], shadow: [...] }, newest first, GitHub's run objects.
export function decide(now, runs) {
  const ny = nyClock(now);
  const out = { ny: `${ny.date} ${String(Math.floor(ny.minutes / 60)).padStart(2, "0")}:${String(ny.minutes % 60).padStart(2, "0")}`, dispatch: [], notes: [] };
  if (["Sat", "Sun"].includes(ny.weekday)) {
    out.notes.push("weekend");
    return out;
  }
  const today = (r) => nyDate(r.created_at) === ny.date;
  const recent = (list) => list.some((r) => now - new Date(r.created_at) < 30 * MIN);
  const paper = (runs.paper || []).filter((r) => (r.display_title || "") !== "broker-check"
    && !["flatten", "resume"].includes(r.display_title || ""));

  if (ny.minutes >= at(9, 25) && ny.minutes <= at(15, 50)) {
    const active = paper.find((r) => ACTIVE.has(r.status));
    const short = paper.filter((r) => today(r) && r.status === "completed"
      && new Date(r.updated_at) - new Date(r.run_started_at || r.created_at) < 5 * MIN);
    if (active) out.notes.push(`paper run ${active.id} ${active.status}`);
    else if (short.length >= 3) out.notes.push("3 short paper runs today: no more starts (closed, disabled or a fault)");
    else if (recent(paper)) out.notes.push("paper run started within 30 minutes: waiting");
    else out.dispatch.push({ workflow: WORKFLOWS.paper, inputs: { action: "run" }, why: "no paper run active in session hours" });
  }
  const afterClose = (list, from, wf, inputs) => {
    if (ny.minutes < from) return;
    const done = (list || []).some((r) => today(r) && nyClock(new Date(r.created_at)).minutes >= at(16, 0));
    if (done) return;
    if (recent(list || [])) out.notes.push(`${wf} started within 30 minutes: waiting`);
    else out.dispatch.push({ workflow: wf, inputs, why: `no ${wf} run after today's close` });
  };
  afterClose(runs.fills, at(16, 50), WORKFLOWS.fills, { date: ny.date });
  afterClose(runs.shadow, at(17, 30), WORKFLOWS.shadow, {});
  return out;
}

async function gh(env, method, path, body) {
  const r = await fetch(`https://api.github.com/repos/${env.REPO}${path}`, {
    method,
    headers: {
      authorization: `Bearer ${env.GITHUB_TOKEN}`, accept: "application/vnd.github+json",
      "x-github-api-version": "2022-11-28", "user-agent": "paper-watchdog",
      ...(body ? { "content-type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!r.ok && r.status !== 204) throw new Error(`GitHub ${method} ${path}: ${r.status}`);
  return r.status === 204 ? null : r.json();
}

export async function readRuns(env, call = gh) {
  const out = {};
  for (const [k, wf] of Object.entries(WORKFLOWS)) {
    const d = await call(env, "GET", `/actions/workflows/${wf}/runs?per_page=30`);
    out[k] = d.workflow_runs || [];
  }
  return out;
}

export async function tick(env, now = new Date(), call = gh, dry = false) {
  if (!env.GITHUB_TOKEN || !env.REPO) return { error: "GITHUB_TOKEN or REPO not set: watchdog idle" };
  const d = decide(now, await readRuns(env, call));
  if (!dry) {
    for (const x of d.dispatch) {
      await call(env, "POST", `/actions/workflows/${x.workflow}/dispatches`, { ref: "main", inputs: x.inputs });
    }
  }
  return { ...d, dry };
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(tick(env, new Date(event.scheduledTime)).then((r) => console.log(JSON.stringify(r)),
      (e) => console.log(JSON.stringify({ error: String(e) }))));
  },
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname !== "/status") return new Response("not found", { status: 404 });
    try {
      return Response.json(await tick(env, new Date(), gh, true));
    } catch (e) {
      return Response.json({ error: String(e) }, { status: 502 });
    }
  },
};
