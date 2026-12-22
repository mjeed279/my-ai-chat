// Temporary Worker that drives a TEST vault deployment (my-ai-vault-test) from inside Cloudflare: real downloads,
// real storage, real decryption. Deleted after the run. It is never bound to the owner's vault.
import { DurableObject } from 'cloudflare:workers';
import * as C from '../../vault/public/crypto.js';
const LONG = 'https://archive.org/download/Intolerance/Intolerance_512kb.mp4';
export class Probe extends DurableObject {
  async call(method, p, body, headers = {}) {
    const s = await this.ctx.storage.get('s');
    const r = await this.env.V.fetch('https://vault.test/api/' + p, { method, headers: { 'x-vault': '1', ...(s ? { cookie: s.cookie } : {}), ...headers }, body: body && JSON.stringify(body) });
    return r;
  }
  async json(...a) { const r = await this.call(...a), j = await r.json(); if (!r.ok) throw new Error(r.status + ' ' + j.error); return j; }
  async run(search) {
    const q = new URLSearchParams(search), st = this.ctx.storage, a = q.get('do');
    if (a === 'claim') {
      const k = await C.newVaultKeys(), code = C.newRecoveryCode(), salt = C.b64(C.random(16)), x = await C.recoveryKeys(code, salt), m = kind => ({ kind, params: { salt, iter: 1 }, auth: x.auth, wrapped: null });
      const wrapped = await C.wrapMaster(x.kek, k.master), r = await this.call('POST', 'claim', { code: this.env.SETUP, pub: k.pub, priv: k.priv, methods: [{ ...m('password'), wrapped }, { ...m('recovery'), wrapped }] });
      if (!r.ok) return { status: r.status, ...(await r.json()) };
      await st.put('s', { cookie: r.headers.get('set-cookie').split(';')[0], master: C.b64(k.master), priv: k.priv }); return { claimed: true };
    }
    if (a === 'add') return this.json('POST', 'jobs', { urls: q.getAll('url').map(u => u === 'long' ? LONG : u), quality: q.get('quality') || 'best' });
    if (a === 'control') return this.json('POST', `jobs/${q.get('id')}/${q.get('to')}`);
    if (a === 'jobs') { const { jobs, used } = await this.json('GET', 'jobs'); return { used, at: Date.now(), jobs: jobs.map(({ url, ...j }) => ({ ...j, urlKept: !!url })) }; }
    if (a === 'probe') { // no session, forged session, cross-site, private links
      const s = await st.get('s'); await st.delete('s'); const f = (await this.json('GET', 'state')), out = { state: Object.keys(f) }, id = q.get('id') || 'a'.repeat(32);
      for (const p of ['list', 'jobs', `files/${id}/chunks/0`, `files/${id}/thumb`]) out['anonymous ' + p.replace(id, 'ID')] = (await this.call('GET', p)).status;
      out.forged = (await this.call('GET', 'list', null, { cookie: '__Host-vault=' + 'a'.repeat(64) })).status; await st.put('s', s);
      out.crossOrigin = (await this.call('GET', 'list', null, { origin: 'https://evil.example' })).status; out.noHeader = (await this.call('GET', 'list', null, { 'x-vault': '' })).status; out.runnerFake = (await this.call('POST', 'runner/claim', {}, { authorization: 'Bearer nope' })).status;
      out.ssrf = (await this.json('POST', 'jobs', { urls: ['http://127.0.0.1/a.mp4', 'http://169.254.169.254/a.mp4', 'http://[::1]/a.mp4', 'http://2130706433/a.mp4', 'http://a.internal/a.mp4'] })).results.map(r => r.error || 'ACCEPTED');
      const page = await this.env.V.fetch('https://vault.test/'); out.headers = Object.fromEntries(['x-robots-tag', 'cache-control', 'content-security-policy', 'x-frame-options', 'referrer-policy'].map(h => [h, page.headers.get(h)])); return out;
    }
    if (a === 'verify') { // authenticate-decrypt chunks [from, to), compare samples with the source, read the MP4 clock
      const s = await st.get('s'), v = await C.openVault(C.unb64(s.master), s.priv), id = q.get('id'), row = (await this.json('GET', 'list')).files.find(f => f.id === id); if (!row) return { missing: true };
      const key = await C.fileKeyFromRaw(await C.unwrapFileKey(v.priv, row.key)), meta = await C.openJSON(key, row.meta, id + ':meta'), n = Math.ceil(row.size / C.CHUNK), t = Date.now(), out = { size: row.size, chunks: n, meta: { ...meta, url: undefined }, thumb: !!row.thumb };
      const get = async i => { const r = await this.call('GET', `files/${id}/chunks/${i}`); const c = new Uint8Array(await r.arrayBuffer()); return { c, d: await C.open(key, c, `${id}:${i}`) }; };
      const clock = d => { for (let i = 0; i < d.length - 32; i++) if (d[i] === 109 && d[i + 1] === 118 && d[i + 2] === 104 && d[i + 3] === 100) { const w = new DataView(d.buffer, d.byteOffset + i + 4), l = w.getUint8(0) === 1; return l ? Number(w.getBigUint64(24)) / w.getUint32(20) : w.getUint32(16) / w.getUint32(12); } };
      const from = Number(q.get('from') || 0), to = Math.min(n, Number(q.get('to') || n)); let bytes = 0;
      for (let i = from; i < to; i += 6) for (const { d } of await Promise.all([...Array(Math.min(6, to - i))].map((_, k) => get(i + k)))) { bytes += d.length; if (!out.seconds) out.seconds = clock(d); }
      out.decrypted = { from, to, bytes, ms: Date.now() - t };
      const src = q.get('src') === 'long' ? LONG : q.get('src');
      if (src) { out.same = []; for (const i of [0, Math.floor(n / 3), Math.floor(n / 2), n - 1]) { const r = await fetch(src, { headers: { range: `bytes=${i * C.CHUNK}-${Math.min(row.size, (i + 1) * C.CHUNK) - 1}` } }), a = new Uint8Array(await r.arrayBuffer()), { c, d } = await get(i); out.same.push(a.length === d.length && await C.sha256(a) === await C.sha256(d) && await C.sha256(c.subarray(12, c.length - 16)) !== await C.sha256(d)); } }
      return out;
    }
    if (a === 'purge') { const { files } = await this.json('GET', 'list'); for (const f of files) { await this.call('POST', `files/${f.id}/trash`); await this.call('DELETE', 'files/' + f.id); } return { purged: files.length, used: (await this.json('GET', 'jobs')).used }; }
    return { actions: ['claim', 'add', 'control', 'jobs', 'probe', 'verify', 'purge'] };
  }
}
export default { async fetch(req, env) {
  const u = new URL(req.url); if (u.pathname !== '/' + env.KEY) return new Response(null, { status: 404 });
  try { return Response.json(await env.P.get(env.P.idFromName('p')).run(u.search), { headers: { 'cache-control': 'no-store' } }); } catch (e) { return Response.json({ error: String(e.message) }, { status: 500 }); }
} };
