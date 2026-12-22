// Real workerd (Miniflare) + a local media source. Test credentials only; never deployed.
import { createRequire } from 'node:module';
import http from 'node:http';
import { execFileSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import * as C from '../../vault/public/crypto.js';
export { C };
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../vault');
const require = createRequire(root + '/');
const { Miniflare } = require('miniflare');
export const sleep = ms => new Promise(r => setTimeout(r, ms));
export const SETUP = 'local-test-setup-code', PASSWORD = 'local test password only';
let built = false;
export async function boot(bindings = {}, extra = {}) {
  if (!built) { execFileSync('node', ['build.mjs'], { cwd: root }); built = true; }
  const mf = new Miniflare({ modules: true, scriptPath: root + '/dist/worker.js', compatibilityDate: '2026-08-01', host: '127.0.0.1', port: 0,
    durableObjects: { VAULT: { className: 'VaultDO', useSQLite: true }, STORE: { className: 'StoreDO', useSQLite: true } },
    bindings: { SETUP_HASH: await C.sha256(SETUP), ALLOW_LOCAL: '1', ...bindings }, ...extra });
  return { mf, url: (await mf.ready).origin };
}
export class Client { // the same protocol the page speaks
  constructor(url) { this.url = url; }
  async raw(method, p, body, headers = {}) {
    const bin = body instanceof Uint8Array;
    const go = () => fetch(this.url + '/api/' + p, { method, headers: { 'x-vault': '1', ...(this.cookie ? { cookie: this.cookie } : {}), ...headers }, body: body === undefined ? undefined : bin ? body : JSON.stringify(body) });
    return go().catch(e => { if (method !== 'GET') throw e; return go(); }); // a busy local runtime closes idle keep-alive sockets
  }
  async api(...a) { const r = await this.raw(...a); const c = r.headers.get('set-cookie'); if (c) this.cookie = c.split(';')[0]; const j = await r.json(); if (!r.ok) throw Object.assign(new Error(j.error), { status: r.status }); return j; }
  static async method(kind, secret, master) {
    const salt = C.b64(C.random(16)), k = kind === 'password' ? await C.passwordKeys(secret, salt, C.PBKDF2_ITER) : await C.recoveryKeys(secret, salt);
    return { kind, params: { salt, iter: C.PBKDF2_ITER }, auth: k.auth, wrapped: await C.wrapMaster(k.kek, master) };
  }
  async claim(code = SETUP, password = PASSWORD) {
    const k = await C.newVaultKeys(); this.recovery = C.newRecoveryCode();
    await this.api('POST', 'claim', { code, pub: k.pub, priv: k.priv, methods: [await Client.method('password', password, k.master), await Client.method('recovery', this.recovery, k.master)] });
    this.pub = k.pub; this.master = k.master; this.keys = await C.openVault(k.master, k.priv); return this;
  }
  async unlock(password = PASSWORD) {
    const { methods } = await this.api('GET', 'state'), m = methods.find(x => x.kind === 'password'), k = await C.passwordKeys(password, m.params.salt, m.params.iter);
    const r = await this.api('POST', 'unlock', { method: m.id, auth: k.auth }); this.master = await C.unwrapMaster(k.kek, r.wrapped); this.pub = r.pub; this.keys = await C.openVault(this.master, r.priv); return this;
  }
  async add(...urls) { return (await this.api('POST', 'jobs', { urls, quality: 'best' })).results; }
  async job(id) { return (await this.api('GET', 'jobs')).jobs.find(j => j.id === id); }
  async wait(id, states = ['done', 'failed'], ms = 60000) { const end = Date.now() + ms; for (;;) { const j = await this.job(id); if (states.includes(j?.state)) return j; if (Date.now() > end) throw new Error('timeout in ' + JSON.stringify(j)); await sleep(150); } }
  async file(id) {
    const row = (await this.api('GET', 'list')).files.find(f => f.id === id), key = await C.fileKeyFromRaw(await C.unwrapFileKey(this.keys.priv, row.key));
    return { ...row, k: key, meta: await C.openJSON(key, row.meta, id + ':meta') };
  }
  async chunk(f, i) { const r = await this.raw('GET', `files/${f.id}/chunks/${i}`); if (!r.ok) throw new Error('chunk ' + r.status); return C.open(f.k, await r.arrayBuffer(), `${f.id}:${i}`); }
  async read(f) { const out = []; for (let i = 0; i < Math.max(1, Math.ceil(f.size / C.CHUNK)); i++) out.push(await this.chunk(f, i)); return Buffer.concat(out); }
}
// Deterministic bytes at any offset, so a huge file needs no disk or memory.
const PAT = Buffer.alloc(65536 + 251); for (let i = 0; i < PAT.length; i++) PAT[i] = (i * 31 + (i >> 8) * 17) & 255;
export const bytesAt = (off, n) => { const o = Buffer.alloc(n); for (let i = 0; i < n;) { const p = (off + i) % 65521, k = Math.min(n - i, 65521 - p); PAT.copy(o, i, p, p + k); i += k; } return o; };
// ?size= &drop=N bytes per connection &slow=ms per 64 KiB &norange=1 &status= &type= &to= (redirect)
export async function source(files = {}) {
  const log = [];
  const s = http.createServer(async (q, r) => {
    const u = new URL(q.url, 'http://x'), o = Object.fromEntries(u.searchParams), body = files[u.pathname]; log.push({ url: q.url, range: q.headers.range });
    if (o.to) return r.writeHead(302, { location: o.to }).end();
    if (o.status) return r.writeHead(+o.status).end();
    if (o.type === 'text/html') return r.writeHead(200, { 'content-type': 'text/html' }).end('<html>');
    const size = body ? body.length : +o.size, m = !o.norange && /bytes=(\d+)-/.exec(q.headers.range || ''), a = m ? +m[1] : 0;
    r.writeHead(m ? 206 : 200, { 'content-type': o.type || 'video/mp4', ...(o.nolen ? {} : { 'content-length': size - a }), ...(m ? { 'content-range': `bytes ${a}-${size - 1}/${size}` } : {}), etag: '"v1"' });
    let sent = 0; r.on('error', () => {});
    for (let p = a; p < size && !r.destroyed;) {
      if (o.drop && sent >= +o.drop) return r.destroy();
      const n = Math.min(o.slow ? 65536 : 1048576, size - p), d = body ? body.subarray(p, p + n) : bytesAt(p, n);
      if (!r.write(d)) await new Promise(k => { r.once('drain', k); r.once('close', k); }); p += n; sent += n; if (o.slow) await sleep(+o.slow);
    }
    r.end();
  });
  await new Promise(k => s.listen(0, '127.0.0.1', k));
  return { log, url: `http://127.0.0.1:${s.address().port}`, close: () => { s.closeAllConnections(); s.close(); } };
}
