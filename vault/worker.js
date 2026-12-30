// MY AI Private Vault. Standalone Worker: no AI binding, no trading binding, no shared database.
// VaultDO keeps accounts, jobs and sealed metadata. StoreDO shards keep encrypted chunks and run
// cloud downloads from alarms, so a download continues when the phone is locked or Safari is closed.
import { DurableObject } from 'cloudflare:workers';
import { CHUNK, OVERHEAD, random, b64, hex, sha256, fileKeyFromRaw, seal, sealJSON, wrapFileKey, unb64 } from './public/crypto.js';
import { Permanent, checkUrl, classify, safeFetch } from './engine.js';
import HTML from './public/index.html?text';
import CSS from './public/style.css?text';
import APP from './public/app.js?text';
import CRYPTO from './public/crypto.js?text';
import SW from './public/sw.js?text';
import MANIFEST from './public/manifest.webmanifest?text';
import ICON from './public/icon.png';

const PER_SHARD = 800;               // 800 MiB per Durable Object (Free plan object limit is 1 GB)
const GB = 1e9, MAX_CLOUD = 4, IDLE = 30 * 60e3, ABSOLUTE = 12 * 3600e3, RUNNER_LEASE = 5 * 60e3;
const now = () => Date.now();
const token = () => hex(random(32));
class Http extends Error { constructor(status, msg, extra) { super(msg); this.status = status; this.extra = extra; } }
const fail = (s, m, x) => { throw new Http(s, m, x); };
const isId = s => /^[0-9a-f]{32}$/.test(s || '');
const str = (s, max) => typeof s === 'string' && s.length > 0 && s.length <= max ? s : fail(400, 'بيانات غير صالحة');
const X_MEDIA = 'https://video.twimg.com', isXMedia = u => u.origin === X_MEDIA && /[.]mp4$/i.test(u.pathname) && u.href.length <= 4000;
const refuse = m => { throw Object.assign(new Permanent(m), { final: true }); };
const chunksOf = size => Math.max(1, Math.ceil(size / CHUNK));

export class VaultDO extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.q = (s, ...a) => ctx.storage.sql.exec(s, ...a).toArray();
    this.q(`CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)`);
    this.q(`CREATE TABLE IF NOT EXISTS methods(id TEXT PRIMARY KEY, kind TEXT, params TEXT, auth TEXT, wrapped TEXT, created INT)`);
    this.q(`CREATE TABLE IF NOT EXISTS sessions(h TEXT PRIMARY KEY, created INT, seen INT)`);
    this.q(`CREATE TABLE IF NOT EXISTS runners(id TEXT PRIMARY KEY, h TEXT, name TEXT, seen INT, info TEXT)`);
    this.q(`CREATE TABLE IF NOT EXISTS tries(k TEXT PRIMARY KEY, n INT, until INT)`);
    this.q(`CREATE TABLE IF NOT EXISTS files(id TEXT PRIMARY KEY, state TEXT, size INT, key TEXT, meta TEXT, thumb TEXT, dk TEXT, created INT, trashed INT)`);
    this.q(`CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, url TEXT, engine TEXT, platform TEXT, quality TEXT, state TEXT, phase TEXT, bytes INT, total INT,
      speed INT, shard INT, error TEXT, title TEXT, dk TEXT, item INT, created INT, updated INT, runner TEXT)`);
  }
  get(k) { return this.q('SELECT v FROM kv WHERE k=?', k)[0]?.v; }
  set(k, v) { this.q('INSERT OR REPLACE INTO kv VALUES(?,?)', k, v); }
  store(id, n) { return this.env.STORE.get(this.env.STORE.idFromName(id + ':' + n)); }
  limit() { return Math.min(Number(this.env.QUOTA_BYTES) || 4.5 * GB, 4.8 * GB); } // hard ceiling below the 5 GB free allowance
  used() { return this.q('SELECT CAST(COALESCE(SUM(size+?*(size/?+1)),0) AS INTEGER) s FROM files', OVERHEAD, CHUNK)[0].s; }

  // RPC entry: errors cross the boundary as data so messages and statuses survive.
  async call(name, ...a) {
    try { return (await this[name](...a)) ?? {}; }
    catch (e) { if (e instanceof Http) return { error: e.message, status: e.status, extra: e.extra }; if (e instanceof Permanent) return { error: e.message, status: 400 }; throw e; }
  }

  // ---- owner access ----
  state() {
    return { claimed: !!this.get('pub'), methods: this.q('SELECT id,kind,params FROM methods').map(m => ({ id: m.id, kind: m.kind, params: JSON.parse(m.params) })) };
  }
  throttle(k, max, wait) {
    const t = this.q('SELECT * FROM tries WHERE k=?', k)[0];
    if (t && t.until > now()) {
      if (t.n >= max) fail(429, 'محاولات كثيرة. حاول بعد ' + Math.ceil((t.until - now()) / 60e3) + ' دقيقة');
      this.q('UPDATE tries SET n=n+1 WHERE k=?', k);
    } else this.q('INSERT OR REPLACE INTO tries VALUES(?,1,?)', k, now() + wait);
  }
  async addMethodRow(m) {
    if (!['password', 'recovery', 'passkey'].includes(m?.kind)) fail(400, 'طريقة غير معروفة');
    const params = JSON.stringify(m.params || {}); if (params.length > 2000) fail(400, 'بيانات غير صالحة');
    if (m.kind !== 'passkey') this.q('DELETE FROM methods WHERE kind=?', m.kind);
    else if (this.q("SELECT id FROM methods WHERE kind='passkey'").length >= 10) fail(400, 'عدد مفاتيح المرور كبير');
    const id = hex(random(16));
    this.q('INSERT INTO methods VALUES(?,?,?,?,?,?)', id, m.kind, params, await sha256(str(m.auth, 100)), str(m.wrapped, 200), now());
    return id;
  }
  async claim(b, ip) {
    this.throttle('claim:' + ip, 10, 15 * 60e3);
    const given = await sha256(str(b.code, 200));
    if (this.get('pub')) fail(409, 'الخزنة مُعدّة مسبقاً');
    if (!this.env.SETUP_HASH || given !== this.env.SETUP_HASH) fail(403, 'رمز الإعداد غير صحيح');
    const kinds = (b.methods || []).map(m => m.kind).sort().join();
    if (kinds !== 'password,recovery') fail(400, 'يلزم كلمة مرور ورمز استعادة');
    str(b.pub, 100); str(b.priv, 500);
    for (const m of b.methods) await this.addMethodRow(m);
    this.set('dksalt', token()); this.set('priv', b.priv); this.set('pub', b.pub);
    return this.newSession();
  }
  async unlock(b, ip) {
    this.throttle('ip:' + ip, 6, 15 * 60e3);
    this.throttle('all', 1000, 60 * 60e3); // high, so strangers cannot lock the owner out
    const given = await sha256(str(b.auth, 100));
    const m = this.q('SELECT * FROM methods WHERE id=?', String(b.method))[0];
    if (!m || m.auth !== given) fail(401, 'بيانات الفتح غير صحيحة');
    this.q('DELETE FROM tries WHERE k IN (?,?)', 'ip:' + ip, 'all');
    return { ...await this.newSession(), wrapped: m.wrapped, ...this.keys() };
  }
  keys() { return { pub: this.get('pub'), priv: this.get('priv'), library: this.get('library') || null }; }
  async newSession() {
    this.q('DELETE FROM sessions WHERE seen<? OR created<?', now() - IDLE, now() - ABSOLUTE);
    const t = token(); this.q('INSERT INTO sessions VALUES(?,?,?)', await sha256(t), now(), now());
    return { session: t };
  }
  async auth(t) {
    const h = t && await sha256(t), s = h && this.q('SELECT * FROM sessions WHERE h=?', h)[0];
    if (!s || s.seen < now() - IDLE || s.created < now() - ABSOLUTE) fail(401, 'الخزنة مقفلة');
    if (now() - s.seen > 60e3) this.q('UPDATE sessions SET seen=? WHERE h=?', now(), h);
    return h;
  }
  async owner(t, name, ...a) { const h = await this.auth(t); return this['o_' + name](...a, h); }
  o_lock(h) { this.q('DELETE FROM sessions WHERE h=?', h); }
  o_lockAll() { this.q('DELETE FROM sessions'); }
  async o_method(b, h) {
    const id = await this.addMethodRow(b);
    if (b.kind !== 'passkey') this.q('DELETE FROM sessions WHERE h<>?', h); // changed secret signs out other devices
    return { id };
  }
  o_unmethod(id) { this.q("DELETE FROM methods WHERE id=? AND kind='passkey'", id); }
  o_library(b) { this.set('library', str(b.data, 200000)); }

  o_list() {
    const runners = this.q('SELECT id,name,seen,info FROM runners');
    return {
      files: this.q("SELECT id,size,key,meta,thumb IS NOT NULL AS thumb,created,trashed FROM files WHERE state='ready' ORDER BY created DESC"),
      jobs: this.o_jobs().jobs, library: this.get('library') || null, runners,
      storage: { limit: this.limit(), used: this.used(), backend: 'Cloudflare Durable Objects' },
    };
  }
  o_jobs() {
    this.requeueStale();
    return { jobs: this.q('SELECT id,url,engine,platform,quality,state,phase,bytes,total,speed,error,title,created,updated FROM jobs ORDER BY created DESC LIMIT 300'),
      online: this.q('SELECT 1 FROM runners WHERE seen>?', now() - RUNNER_LEASE).length > 0, used: this.used() };
  }
  o_thumb(id) { return { data: this.q('SELECT thumb FROM files WHERE id=?', id)[0]?.thumb || null }; }
  o_meta(id, b) { this.q('UPDATE files SET meta=? WHERE id=?', str(b.meta, 20000), id); }
  o_setThumb(id, b) { this.q('UPDATE files SET thumb=? WHERE id=?', str(b.data, 400000), id); }
  o_trash(id, on) { this.q('UPDATE files SET trashed=? WHERE id=?', on ? now() : null, id); }
  async o_purge(id) { // permanent: only ever called by the owner pressing delete inside the trash
    const f = this.q('SELECT * FROM files WHERE id=? AND trashed IS NOT NULL', id)[0] || fail(409, 'انقل الملف إلى المحذوفات أولاً');
    await this.wipe(id, f.size); this.q('DELETE FROM files WHERE id=?', id); this.q('DELETE FROM jobs WHERE id=?', id);
  }
  async wipe(id, size) { for (let n = 0; n <= Math.floor((chunksOf(size || 0) - 1) / PER_SHARD); n++) await this.store(id, n).wipe(); }

  // ---- uploads from the phone ----
  reserve(id, size, key, meta) {
    if (!Number.isSafeInteger(size) || size < 0) fail(400, 'حجم غير صالح');
    const cost = size + OVERHEAD * (size / CHUNK + 1), free = this.limit() - this.used();
    if (cost > free) fail(507, `المساحة لا تكفي: الملف ${(size / 1e6).toFixed(0)}MB والمتبقي ${(Math.max(0, free) / 1e6).toFixed(0)}MB. لم يُحذف شيء ولم تُحتسب أي رسوم`);
    this.q("INSERT INTO files VALUES(?,'partial',?,?,?,NULL,NULL,?,NULL)", id, size, key || '', meta || '', now());
  }
  o_create(b) { if (!isId(b.id) || this.q('SELECT 1 FROM files WHERE id=?', b.id).length) fail(400, 'معرّف غير صالح'); this.reserve(b.id, b.size, str(b.key, 300), str(b.meta, 20000)); }
  chunkSlot(id, i, state) {
    const f = this.q('SELECT size,state FROM files WHERE id=?', id)[0];
    if (!f || (state && f.state !== state) || !(i >= 0 && i < chunksOf(f.size))) fail(404, 'غير موجود');
    return { shard: Math.floor(i / PER_SHARD), len: Math.min(CHUNK, f.size - i * CHUNK) + OVERHEAD };
  }
  o_readSlot(id, i) { return this.chunkSlot(id, i, 'ready'); }
  o_writeSlot(id, i) { return this.chunkSlot(id, i, 'partial'); }
  async verify(id) {
    const f = this.q("SELECT size FROM files WHERE id=? AND state='partial'", id)[0] || fail(404, 'غير موجود');
    const total = chunksOf(f.size); let have = 0;
    for (let n = 0; n * PER_SHARD < total; n++) have += await this.store(id, n).count();
    if (have !== total) fail(409, `الملف ناقص: ${have} من ${total} جزءاً`);
  }
  async o_finish(id) { await this.verify(id); this.q("UPDATE files SET state='ready' WHERE id=?", id); }
  async o_abort(id) { const f = this.q("SELECT size FROM files WHERE id=? AND state='partial'", id)[0]; if (f && !this.q('SELECT 1 FROM jobs WHERE id=?', id).length) { await this.wipe(id, f.size); this.q('DELETE FROM files WHERE id=?', id); } }

  // ---- download jobs ----
  job(id) { return this.q('SELECT * FROM jobs WHERE id=?', id)[0]; }
  setJob(id, o) { const k = Object.keys(o); this.q(`UPDATE jobs SET ${k.map(x => x + '=?').join()},updated=? WHERE id=?`, ...k.map(x => o[x] ?? null), now(), id); }
  async addJob(url, quality, force, item = 0, xDirect) {
    let u = checkUrl(url, this.env.ALLOW_LOCAL === '1');
    if (!['best', '1080', '720', '480'].includes(quality)) quality = 'best';
    const c = classify(u);
    if (c.key.startsWith('x:')) { // X refuses Workers, so the page looks the post up and sends its public MP4 link
      if (!xDirect) refuse('حدّث الخزنة وأعد لصق رابط X');
      const media = checkUrl(xDirect);
      if (!isXMedia(media)) refuse('رابط فيديو X غير صالح');
      item = Number(u.pathname.match(/[/]video[/]([1-4])(?:[/]|$)/)?.[1] || 1) - 1;
      media.hash = c.key.slice(2); // the post number travels with the link, for the file name
      u = media; c.engine = 'cloud';
    }
    const dk = (await sha256(this.get('dksalt') + c.key)) + ':' + item;
    if (!force) {
      const f = this.q("SELECT id,trashed FROM files WHERE dk=? AND state='ready'", dk)[0];
      if (f) return { url, duplicate: f.id, trashed: !!f.trashed };
      const j = this.q("SELECT id,state,engine,bytes FROM jobs WHERE dk=? AND state IN ('queued','running','paused','waiting')", dk)[0];
      if (j && c.platform === 'X' && j.engine === 'runner' && j.state === 'waiting' && !j.bytes) { // an older request that waited for the runner
        this.setJob(j.id, { url: u.href, engine: 'cloud', state: 'queued', quality, runner: null, error: null });
        await this.pump(); return { id: j.id, platform: 'X', engine: 'cloud' };
      }
      if (j) return { url, duplicate: j.id, active: true };
    }
    const id = hex(random(16));
    this.q('INSERT INTO jobs VALUES(?,?,?,?,?,?,NULL,0,NULL,0,0,NULL,NULL,?,?,?,?,NULL)', id, u.href, c.engine, c.platform, quality, c.engine === 'cloud' ? 'queued' : 'waiting', dk, item, now(), now());
    await this.pump();
    return { id, platform: c.platform, engine: c.engine };
  }
  async o_add(b) {
    if (!Array.isArray(b.urls) || !b.urls.length || b.urls.length > 50) fail(400, 'أرسل من رابط إلى 50 رابطاً');
    const out = [];
    for (const url of b.urls) try { out.push(await this.addJob(String(url).slice(0, 4000), b.quality, b.force === true, 0, b.xMedia?.[url])); }
      catch (e) { if (!(e instanceof Permanent)) throw e; out.push({ url, error: e.message }); }
    return { results: out };
  }
  async pump() {
    const busy = this.q("SELECT COUNT(*) c FROM jobs WHERE engine='cloud' AND state='running'")[0].c;
    for (const j of this.q("SELECT * FROM jobs WHERE engine='cloud' AND state='queued' ORDER BY created LIMIT ?", Math.max(0, MAX_CLOUD - busy))) {
      this.setJob(j.id, { state: 'running', phase: 'resolve', error: null });
      await this.store(j.id, j.shard).start({ id: j.id, n: j.shard, url: j.url, quality: j.quality, item: j.item, pub: this.get('pub') });
    }
  }
  async o_resolveX(id, b) { // moves an old waiting X request to the cloud engine
    const j = this.job(id) || fail(404, 'الطلب غير موجود');
    if (j.state !== 'waiting' || j.engine !== 'runner' || j.platform !== 'X' || j.bytes || j.shard) return { started: false };
    if (!b || classify(checkUrl(j.url)).key !== 'x:' + b.id || !/^\d{5,25}$/.test(b.id)) fail(400, 'رقم المنشور لا يطابق الطلب');
    const media = checkUrl(b.media);
    if (!isXMedia(media)) fail(400, 'ملف الفيديو غير صالح');
    if (this.q('SELECT 1 FROM files WHERE id=?', id).length) fail(409, 'لهذا الطلب ملف محفوظ. أعد لصق الرابط لتحميل نسخة أخرى.');
    media.hash = b.id;
    this.setJob(id, { engine: 'cloud', url: media.href, state: 'queued', error: null, runner: null, phase: null, total: null, speed: 0 });
    await this.pump(); return { started: true };
  }
  async o_control(id, action) {
    const j = this.job(id) || fail(404, 'غير موجود'), live = ['queued', 'running', 'waiting'];
    if (action === 'pause' && live.includes(j.state)) this.setJob(id, { state: 'paused', speed: 0 });
    else if (action === 'resume' && ['paused', 'failed'].includes(j.state)) {
      this.setJob(id, { state: j.engine === 'cloud' ? 'queued' : 'waiting', error: null, runner: null }); await this.pump();
    } else if (action === 'cancel' && j.state !== 'done') {
      this.setJob(id, { state: 'cancelled', url: '', title: null, speed: 0 });
      await this.wipe(id, Math.max(j.total || 0, j.shard * PER_SHARD * CHUNK + 1)); this.q("DELETE FROM files WHERE id=? AND state='partial'", id); await this.pump();
    } else if (action === 'forget' && ['done', 'cancelled'].includes(j.state)) this.q('DELETE FROM jobs WHERE id=?', id);
    else fail(409, 'لا يمكن تنفيذ ذلك في حالة التحميل الحالية');
  }
  // Called by StoreDO and by the runner. The answer tells the worker to go on or stop.
  report(id, p) {
    const j = this.job(id); if (!j) return { control: 'cancelled' };
    if (j.state !== 'running') return { control: j.state };
    const o = {}; if (p.phase) o.error = p.error ? String(p.error).slice(0, 500) : null; // a retry shows why
    for (const k of ['phase', 'bytes', 'total', 'speed', 'shard', 'title']) if (p[k] !== undefined) o[k] = p[k];
    if (p.total && !this.q('SELECT 1 FROM files WHERE id=?', id).length && !p.estimate) this.reserve(id, p.total);
    if (!p.total && j.engine === 'cloud' && p.bytes > this.limit() - this.used()) fail(507, 'امتلأت المساحة المجانية أثناء التحميل، فتوقف قبل تجاوز الحد');
    this.setJob(id, o); return { control: 'running' };
  }
  async complete(id, r) {
    const j = this.job(id); if (!j || j.state !== 'running') return { control: j?.state || 'cancelled' };
    if (!this.q('SELECT 1 FROM files WHERE id=?', id).length) this.reserve(id, r.size);
    this.q('UPDATE files SET size=?,key=?,meta=?,thumb=?,dk=? WHERE id=?', r.size, str(r.key, 300), str(r.meta, 20000), r.thumb || null, j.dk, id);
    await this.verify(id);
    this.q("UPDATE files SET state='ready' WHERE id=?", id);
    this.setJob(id, { state: 'done', phase: null, bytes: r.size, total: r.size, speed: 0, url: '', title: null, error: null }); // link and title now live only in sealed metadata
    for (let k = 1; k < Math.min(Number(r.items) || 1, 10); k++) if (j.item === 0) await this.addJob(j.url, j.quality, false, k);
    await this.pump();
  }
  async failed(id, msg, fallback) {
    const j = this.job(id), error = String(msg).slice(0, 500);
    if (j?.state === 'running') {
      if (fallback && j.platform !== 'X' && j.engine === 'cloud' && this.q('SELECT 1 FROM runners WHERE seen>0').length) { // next engine: Cobalt, then yt-dlp
        await this.wipe(id, Math.max(j.total || 0, j.shard * PER_SHARD * CHUNK + 1)); this.q("DELETE FROM files WHERE id=? AND state='partial'", id);
        this.setJob(id, { engine: 'runner', state: 'waiting', phase: null, bytes: 0, total: null, shard: 0, speed: 0, error: 'المحرك السحابي: ' + error });
      } else this.setJob(id, { state: 'failed', error, speed: 0 });
    }
    await this.pump();
  }

  // ---- yt-dlp runner (write-only: it can add sealed files, never list or read them) ----
  async o_runner(b) {
    const id = hex(random(8)), t = token();
    this.q('INSERT INTO runners VALUES(?,?,?,0,NULL)', id, await sha256(t), String(b.name || 'runner').slice(0, 40)); return { id, token: t };
  }
  o_unrunner(id) { this.q('DELETE FROM runners WHERE id=?', id); }
  requeueStale() { this.q("UPDATE jobs SET state='waiting',runner=NULL,speed=0 WHERE engine='runner' AND state='running' AND updated<?", now() - RUNNER_LEASE); }
  async runner(t, name, ...a) {
    const r = t && this.q('SELECT * FROM runners WHERE h=?', await sha256(t))[0]; if (!r) fail(401, 'runner token rejected');
    if (now() - r.seen > 30e3) this.q('UPDATE runners SET seen=? WHERE id=?', now(), r.id);
    return this['r_' + name](r, ...a);
  }
  r_claim(r, b) {
    this.requeueStale(); if (b?.info) this.q('UPDATE runners SET info=? WHERE id=?', String(b.info).slice(0, 200), r.id);
    const j = this.q("SELECT * FROM jobs WHERE engine='runner' AND state='waiting' ORDER BY created LIMIT 1")[0]; if (!j) return { job: null };
    this.setJob(j.id, { state: 'running', phase: 'resolve', runner: r.id, error: null });
    return { job: { id: j.id, url: j.url, quality: j.quality, item: j.item }, pub: this.get('pub'), chunk: CHUNK, free: this.limit() - this.used() };
  }
  mine(r, id) { const j = this.job(id); return j && j.runner === r.id ? j : null; }
  r_progress(r, id, b) { return this.mine(r, id) ? this.report(id, { ...b, estimate: true }) : { control: 'cancelled' }; }
  async r_begin(r, id, b) { // plaintext size is known: reserve space, drop leftovers of an earlier attempt
    if (this.mine(r, id)?.state !== 'running') return { control: this.mine(r, id)?.state || 'cancelled' };
    const old = this.q('SELECT size FROM files WHERE id=?', id)[0]; if (old) { await this.wipe(id, old.size); this.q("DELETE FROM files WHERE id=? AND state='partial'", id); }
    this.reserve(id, b.size); this.setJob(id, { phase: 'upload', bytes: 0, total: b.size }); return { control: 'running' };
  }
  r_writeSlot(r, id, i) { const j = this.mine(r, id); if (j?.state !== 'running') fail(409, j?.state || 'cancelled'); return this.chunkSlot(id, i, 'partial'); }
  r_complete(r, id, b) { if (!this.mine(r, id)) fail(409, 'cancelled'); return this.complete(id, b); }
  async r_fail(r, id, b) { if (this.mine(r, id)) await this.failed(id, b.error || 'خطأ غير معروف'); }
}

const human = e => e instanceof Permanent ? e.message : /timed? ?out|abort/i.test(e.message) ? 'انتهت مهلة الاتصال بالمصدر' : 'انقطع الاتصال بالمصدر: ' + String(e.message).slice(0, 160);
export class StoreDO extends DurableObject {
  constructor(ctx, env) { super(ctx, env); this.sql = ctx.storage.sql; this.sql.exec('CREATE TABLE IF NOT EXISTS chunks(i INTEGER PRIMARY KEY, d BLOB)'); }
  vault() { return this.env.VAULT.get(this.env.VAULT.idFromName('owner')); }
  count() { return this.sql.exec('SELECT COUNT(*) c FROM chunks').one().c; }
  async wipe() { this.gen = (this.gen || 0) + 1; await this.ctx.storage.deleteAlarm(); await this.ctx.storage.deleteAll(); this.sql.exec('CREATE TABLE IF NOT EXISTS chunks(i INTEGER PRIMARY KEY, d BLOB)'); }
  async fetch(req) {
    const u = new URL(req.url), i = Number(u.searchParams.get('i')), len = Number(u.searchParams.get('len'));
    if (req.method === 'PUT') {
      const d = await req.arrayBuffer(); if (d.byteLength !== len) return Response.json({ error: 'حجم الجزء غير صحيح' }, { status: 400 });
      this.sql.exec('INSERT OR REPLACE INTO chunks VALUES(?,?)', i, d); return Response.json({ ok: true });
    }
    const r = this.sql.exec('SELECT d FROM chunks WHERE i=?', i).toArray()[0];
    return r ? new Response(r.d, { headers: { 'content-type': 'application/octet-stream' } }) : new Response(null, { status: 404 });
  }

  async start(cfg) {
    const old = await this.ctx.storage.get('job');
    await this.ctx.storage.put('job', { ...(old || cfg), url: cfg.url, tries: 0 });
    await this.ctx.storage.setAlarm(now());
  }
  async alarm() {
    const job = await this.ctx.storage.get('job'); if (!job) return;
    const gen = this.gen, before = this.count();
    try { await this.download(job, gen); }
    catch (e) {
      if (this.gen !== gen) return; // cancelled while running
      if (this.count() > before) job.tries = 0;
      if (e instanceof Permanent || ++job.tries > 7) { job.src = null; await this.ctx.storage.put('job', job); return void await this.vault().failed(job.id, human(e), !e.final); }
      if (e.relink) job.src = null;
      await this.ctx.storage.put('job', job);
      await this.vault().report(job.id, { phase: 'retry', speed: 0, error: human(e) });
      await this.ctx.storage.setAlarm(now() + Math.min(120e3, 1500 * 2 ** job.tries));
    }
  }
  async tell(p) { // progress to the vault; returns false when the owner paused or cancelled
    const r = await this.vault().call('report', this.job.id, p);
    if (r.error) throw Object.assign(new Permanent(r.error), { final: true }); // quota: another engine would not help
    return r.control === 'running';
  }
  async download(job, gen) {
    this.job = job; const local = this.env.ALLOW_LOCAL === '1', id = job.id;
    if (!job.raw) { const raw = random(32); job.raw = b64(raw); job.key = await wrapFileKey(job.pub, raw); }
    if (!job.src) {
      const c = classify(checkUrl(job.url, local));
      job.src = { url: job.url, meta: { name: decodeURIComponent(new URL(job.url).pathname.split('/').pop() || 'ملف').slice(0, 120) } };
      job.src.meta.url = job.url; job.src.meta.platform = c.platform;
      const direct = checkUrl(job.url, local), post = new URL(job.url).hash.slice(1);
      if (direct.origin === X_MEDIA && /^[0-9]{5,25}$/.test(post)) {
        job.src.url = direct.href;
        job.src.meta = { url: 'https://x.com/i/status/' + post, platform: 'X', name: 'X-' + post + (job.item ? '-' + (job.item + 1) : '') + '.mp4' };
      }
    }
    await this.ctx.storage.put('job', job);
    if (!await this.tell({ title: job.src.meta.name, shard: job.n })) return;

    const key = await fileKeyFromRaw(unb64(job.raw)), base = job.n * PER_SHARD, end = base + PER_SHARD;
    let next = base + this.count();
    if (next >= end) return this.handOff(job, { bytes: next * CHUNK });
    const from = next * CHUNK;
    const ac = new AbortController(); let idle; const alive = () => { clearTimeout(idle); idle = setTimeout(() => ac.abort(new Error('timeout')), 30e3); };
    alive();
    let reader;
    try {
      const res = await safeFetch(job.src.url, { signal: ac.signal, headers: { range: `bytes=${from}-`, ...(from && job.etag ? { 'if-range': job.etag } : {}) } }, local);
      if ([401, 403, 404, 410].includes(res.status)) {
        await res.body?.cancel(); job.denied = (job.denied || 0) + 1; if (job.denied > 2) throw new Permanent(`المصدر رفض التحميل (${res.status}): الملف محذوف أو خاص أو يتطلب تسجيل دخول`);
        throw Object.assign(new Error('المصدر ردّ ' + res.status), { relink: true });
      }
      let total = null, pos = from;
      if (res.status === 206) { const m = /bytes (\d+)-\d+\/(\d+)/.exec(res.headers.get('content-range') || ''); if (!m || +m[1] !== from) throw new Permanent('المصدر أعاد نطاقاً خاطئاً'); total = +m[2]; }
      else if (res.status === 200) {
        if (from) { // source changed or cannot resume: start this file over
          await res.body?.cancel(); if (job.n) throw new Permanent('المصدر لا يدعم استكمال الملفات الكبيرة');
          this.sql.exec('DELETE FROM chunks'); job.etag = null; job.restarts = (job.restarts || 0) + 1;
          if (job.restarts > 3) throw new Permanent('المصدر لا يدعم الاستكمال وانقطع عدة مرات'); throw new Error('إعادة البدء من أول الملف');
        }
        total = Number(res.headers.get('content-length')) || null;
      } else { await res.body?.cancel(); throw new Error('المصدر ردّ بالحالة ' + res.status); }
      const type = (res.headers.get('content-type') || '').split(';')[0].toLowerCase();
      if (/html|json|xml|^text\//.test(type)) { await res.body?.cancel(); throw new Permanent('الرابط صفحة ويب وليس ملف وسائط مباشراً'); }
      if (job.total && total && job.total !== total) throw new Permanent('تغيّر الملف في المصدر أثناء التحميل');
      job.total = total; job.src.meta.type ||= type; const et = res.headers.get('etag'); if (et && !et.startsWith('W/')) job.etag = et;
      await this.ctx.storage.put('job', job);
      if (!await this.tell({ phase: 'download', bytes: from, ...(total ? { total } : {}) })) { ac.abort(); return; }

      reader = res.body.getReader();
      let buf = new Uint8Array(CHUNK), n = 0, last = now(), lastPos = pos, done = false; const t0 = now();
      const flush = async () => {
        const d = await seal(key, buf.subarray(0, n), `${id}:${next}`);
        if (this.gen !== gen) throw new Error('cancelled');
        this.sql.exec('INSERT OR REPLACE INTO chunks VALUES(?,?)', next, d.buffer); next++; n = 0;
      };
      outer: for (;;) {
        const r = await reader.read(); alive();
        if (r.done) { done = true; break; }
        let v = r.value;
        while (v.length) {
          const k = Math.min(CHUNK - n, v.length); buf.set(v.subarray(0, k), n); n += k; pos += k; v = v.subarray(k);
          if (n === CHUNK) { await flush(); if (next === end && (v.length || total === null || pos < total)) break outer; }
        }
        if (job.src.meta.platform === 'X' && total && pos < total && next - (from / CHUNK) >= 24) { // continue in a fresh alarm every 24 MiB
          reader.cancel().catch(() => {});
          if (await this.tell({ bytes: next * CHUNK })) await this.ctx.storage.setAlarm(now());
          return;
        }
        const dt = now() - last;
        if (dt > (now() - t0 < 60e3 ? 500 : 2000)) { // quick reports at first, so short videos show a percentage too
          if (!await this.tell({ bytes: pos, speed: Math.round((pos - lastPos) * 1000 / dt) })) { reader.cancel().catch(() => {}); return; }
          last = now(); lastPos = pos;
          if (last - t0 > 12 * 60e3 && (!total || pos < total)) { reader.cancel().catch(() => {}); return void await this.ctx.storage.setAlarm(now()); } // stay under the 15-minute alarm limit
        }
      }
      if (!done) { // this shard is full: the next Durable Object continues from the same byte
        reader.cancel().catch(() => {});
        return void await this.handOff(job, { bytes: pos });
      }
      if (total !== null && pos !== total) throw new Error(`وصل ${pos} من ${total} بايت`);
      if (n || next === 0) await flush();
      if (!pos) throw new Permanent('الملف فارغ');
      const meta = await sealJSON(key, { ...job.src.meta, size: pos, added: now() }, id + ':meta');
      const c = await this.vault().call('complete', id, { size: pos, key: job.key, meta });
      if (c.error) throw new Permanent(c.error);
      await this.ctx.storage.delete('job'); // the raw file key leaves the server here
    } finally { clearTimeout(idle); }
  }
  async handOff(job, p) {
    if (!await this.tell(p)) return;
    await this.env.STORE.get(this.env.STORE.idFromName(job.id + ':' + (job.n + 1))).start({ ...job, n: job.n + 1 });
    await this.vault().report(job.id, { shard: job.n + 1 });
    await this.ctx.storage.delete('job');
  }
}

// ---- HTTP front ----
const SECURE = {
  'cache-control': 'no-store', 'x-robots-tag': 'noindex, nofollow, noarchive, nosnippet', 'referrer-policy': 'no-referrer', 'x-content-type-options': 'nosniff',
  'x-frame-options': 'DENY', 'strict-transport-security': 'max-age=31536000', 'cross-origin-opener-policy': 'same-origin', 'cross-origin-resource-policy': 'same-origin',
  'permissions-policy': 'camera=(), microphone=(), geolocation=(), publickey-credentials-get=(self), publickey-credentials-create=(self)',
  'content-security-policy': "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; media-src 'self' blob: https://video.twimg.com; connect-src 'self' https://api.fxtwitter.com https://api.vxtwitter.com; worker-src 'self'; manifest-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'",
};
const FILES = { '/': [HTML, 'text/html; charset=utf-8'], '/style.css': [CSS, 'text/css; charset=utf-8'], '/app.js': [APP, 'text/javascript; charset=utf-8'],
  '/crypto.js': [CRYPTO, 'text/javascript; charset=utf-8'], '/sw.js': [SW, 'text/javascript; charset=utf-8'], '/manifest.webmanifest': [MANIFEST, 'application/manifest+json'],
  '/icon.png': [ICON, 'image/png'], '/robots.txt': ['User-agent: *\nDisallow: /\n', 'text/plain'] };
const out = (r, status = 200, headers = {}) => Response.json(r, { status, headers: { ...SECURE, ...headers } });
const reply = r => r.error ? out({ error: r.error, ...r.extra }, r.status || 500) : out(r);
const COOKIE = '__Host-vault';

export default {
  async fetch(req, env) {
    try { return await route(req, env); }
    catch (e) { if (e instanceof Http) return out({ error: e.message }, e.status); console.error(e.name); return out({ error: 'خطأ داخلي مؤقت، أعد المحاولة' }, 500); } // never log request data
  },
};
async function route(req, env) {
  const u = new URL(req.url), p = u.pathname, m = req.method;
  if (!p.startsWith('/api/')) {
    const f = FILES[p]; if (!f || (m !== 'GET' && m !== 'HEAD')) return new Response('Not found', { status: 404, headers: SECURE });
    return new Response(f[0], { headers: { ...SECURE, 'content-type': f[1] } });
  }
  const vault = env.VAULT.get(env.VAULT.idFromName('owner')), call = (...a) => vault.call(...a);
  const ip = req.headers.get('cf-connecting-ip') || 'local';
  const body = async () => { if (Number(req.headers.get('content-length')) > 1e6) fail(413, 'الطلب كبير'); try { const b = await req.json(); return b && typeof b === 'object' ? b : fail(400, 'طلب غير صالح'); } catch (e) { if (e instanceof Http) throw e; fail(400, 'طلب غير صالح'); } };
  const move = async (slot, id, i) => {
    if (slot.error) return reply(slot);
    const s = env.STORE.get(env.STORE.idFromName(id + ':' + slot.shard)), url = `https://store/?i=${i}&len=${slot.len}`;
    const r = m === 'PUT' ? await s.fetch(url, { method: 'PUT', body: req.body }) : await s.fetch(url);
    return new Response(r.body, { status: r.status, headers: { ...SECURE, 'content-type': r.headers.get('content-type') || 'text/plain' } });
  };
  const seg = p.split('/').slice(2); // after /api/
  if (seg[0] === 'runner') {
    const t = (req.headers.get('authorization') || '').replace(/^Bearer /, ''), r = async (...a) => reply(await call('runner', t, ...a));
    if (m === 'POST' && seg[1] === 'claim') return r('claim', await body());
    if (!isId(seg[1])) fail(404, 'Not found');
    if (m === 'PUT' && /^\d{1,6}$/.test(seg[2])) return move(await call('runner', t, 'writeSlot', seg[1], +seg[2]), seg[1], +seg[2]);
    if (m === 'POST' && ['progress', 'begin', 'complete', 'fail'].includes(seg[2])) return r(seg[2], seg[1], await body());
    fail(404, 'Not found');
  }
  // Browser API: same-origin only, custom header blocks cross-site requests.
  if (req.headers.get('x-vault') !== '1' || (req.headers.get('origin') && req.headers.get('origin') !== u.origin) || !['same-origin', null].includes(req.headers.get('sec-fetch-site'))) fail(403, 'طلب مرفوض');
  const cookie = (v, age) => ({ 'set-cookie': `${COOKIE}=${v}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=${age}` });
  if (seg[0] === 'state' && m === 'GET') return reply(await call('state'));
  if ((seg[0] === 'claim' || seg[0] === 'unlock') && m === 'POST') {
    const r = await call(seg[0], await body(), ip); if (r.error) return reply(r);
    const { session, ...rest } = r; return out(rest, 200, cookie(session, 43200));
  }
  const sess = (req.headers.get('cookie') || '').match(new RegExp(COOKIE + '=([0-9a-f]{64})'))?.[1] || '';
  const o = async (...a) => reply(await call('owner', sess, ...a)), [a, id, sub, n] = seg;
  const R = m + ' ' + a;
  if (R === 'POST lock') { const r = await o(id === 'all' ? 'lockAll' : 'lock'); r.headers.append('set-cookie', cookie('', 0)['set-cookie']); return r; }
  if (R === 'GET list') return o('list');
  if (R === 'GET jobs') return o('jobs');
  if (R === 'POST jobs' && !id) return o('add', await body());
  if (R === 'POST jobs' && isId(id) && sub === 'resolve-x') return o('resolveX', id, await body());
  if (R === 'POST jobs' && isId(id)) return o('control', id, sub);
  if (R === 'PUT library') return o('library', await body());
  if (R === 'POST methods') return o('method', await body());
  if (R === 'DELETE methods' && isId(id)) return o('unmethod', id);
  if (R === 'POST runners') return o('runner', await body());
  if (R === 'DELETE runners' && id) return o('unrunner', id);
  if (a === 'files') {
    if (m === 'POST' && !id) return o('create', await body());
    if (!isId(id)) fail(404, 'غير موجود');
    if (sub === 'chunks' && /^\d{1,6}$/.test(n) && (m === 'GET' || m === 'PUT')) return move(await call('owner', sess, m === 'GET' ? 'readSlot' : 'writeSlot', id, +n), id, +n);
    if (m === 'GET' && sub === 'thumb') return o('thumb', id);
    if (m === 'PUT' && sub === 'thumb') return o('setThumb', id, await body());
    if (m === 'PUT' && sub === 'meta') return o('meta', id, await body());
    if (m === 'POST' && ['finish', 'abort'].includes(sub)) return o(sub, id);
    if (m === 'POST' && ['trash', 'restore'].includes(sub)) return o('trash', id, sub === 'trash');
    if (m === 'DELETE' && !sub) return o('purge', id);
  }
  fail(404, 'غير موجود');
}
