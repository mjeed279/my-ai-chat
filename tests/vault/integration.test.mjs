import test, { before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { boot, source, Client, C, bytesAt, sleep, PASSWORD } from './harness.mjs';
let srv, src, me;
before(async () => { srv = await boot(); src = await source(); });
after(async () => { src.close(); await srv.mf.dispose(); });
const code = async p => { try { await p; return 200; } catch (e) { return e.status ?? e; } };

test('setup needs the code and happens once', async () => {
  assert.equal(await code(new Client(srv.url).claim('wrong')), 403);
  me = await new Client(srv.url).claim(); assert.equal(await code(new Client(srv.url).claim()), 409);
});
test('no session, forged session, cross-site or header-less request: nothing', async () => {
  const x = new Client(srv.url);
  for (const [m, p] of [['GET', 'list'], ['GET', 'jobs'], ['POST', 'jobs'], ['POST', 'runners'], ['PUT', 'library'], ['GET', `files/${'a'.repeat(32)}/chunks/0`], ['DELETE', `files/${'a'.repeat(32)}`]]) assert.equal((await x.raw(m, p, m === 'GET' ? undefined : {})).status, 401, p);
  x.cookie = '__Host-vault=' + 'a'.repeat(64); assert.equal((await x.raw('GET', 'list')).status, 401);
  assert.equal((await me.raw('GET', 'list', undefined, { origin: 'https://evil.example' })).status, 403);
  assert.equal((await me.raw('GET', 'list', undefined, { 'x-vault': '' })).status, 403);
  const page = await fetch(srv.url); assert.match(page.headers.get('x-robots-tag'), /noindex/); assert.match(page.headers.get('content-security-policy'), /default-src 'none'/); assert.equal(page.headers.get('access-control-allow-origin'), null);
  assert.match(await (await fetch(srv.url + '/robots.txt')).text(), /Disallow: \//);
  const st = JSON.stringify(await x.api('GET', 'state')); assert.doesNotMatch(st, /wrapped|auth"|priv/);
});
test('direct link: downloaded, sealed, readable only with the key, link erased from the server', async () => {
  const size = 5 * C.CHUNK + 777, [{ id }] = await me.add(`${src.url}/secret-name.mp4?size=${size}`), j = await me.wait(id);
  assert.equal(j.state, 'done', j.error); assert.equal(j.url, ''); assert.equal(j.title, null);
  const f = await me.file(id); assert.equal(f.meta.name, 'secret-name.mp4'); assert.ok((await me.read(f)).equals(bytesAt(0, size)));
  const cipher = Buffer.from(await (await me.raw('GET', `files/${id}/chunks/0`)).arrayBuffer()); assert.equal(cipher.indexOf(bytesAt(0, 32)), -1);
  assert.doesNotMatch(JSON.stringify(await me.api('GET', 'list')), /secret-name/);
});
test('source drops every connection: resumes from the last byte, file identical', async () => {
  const size = 6 * C.CHUNK + 5, [{ id }] = await me.add(`${src.url}/drop.mp4?size=${size}&drop=${2.5 * C.CHUNK}`), j = await me.wait(id);
  assert.equal(j.state, 'done', j.error); assert.ok((await me.read(await me.file(id))).equals(bytesAt(0, size)));
  assert.ok(src.log.filter(l => l.url.startsWith('/drop') && !l.range.startsWith('bytes=0-')).length >= 2);
});
test('pause, resume, cancel; progress carries speed and total', async () => {
  const size = 8 * C.CHUNK, [{ id }] = await me.add(`${src.url}/slow.mp4?size=${size}&slow=40`);
  for (;;) { const j = await me.job(id); if (j.speed > 0) { assert.equal(j.total, size); break; } await sleep(200); }
  await me.api('POST', `jobs/${id}/pause`); await sleep(3000); const a = (await me.job(id)).bytes; await sleep(1500); assert.equal((await me.job(id)).bytes, a);
  await me.api('POST', `jobs/${id}/resume`); assert.equal((await me.wait(id)).state, 'done'); assert.ok((await me.read(await me.file(id))).equals(bytesAt(0, size)));
  const used = (await me.api('GET', 'jobs')).used, [b] = await me.add(`${src.url}/c.mp4?size=${size}&slow=40`); await sleep(1500); await me.api('POST', `jobs/${b.id}/cancel`); await sleep(3000);
  assert.equal((await me.job(b.id)).state, 'cancelled'); assert.equal((await me.api('GET', 'jobs')).used, used);
});
test('six links at once all finish correctly', async () => {
  const size = 3 * C.CHUNK + 9, r = await me.add(...[1, 2, 3, 4, 5, 6].map(n => `${src.url}/p${n}.mp4?size=${size}`));
  for (const { id } of r) { const j = await me.wait(id); assert.equal(j.state, 'done', j.error); assert.ok((await me.read(await me.file(id))).equals(bytesAt(0, size))); }
});
test('duplicates are refused unless forced', async () => {
  const u = `${src.url}/dup.mp4?size=1000`, [a] = await me.add(u); await me.wait(a.id); const [b] = await me.add(u); assert.equal(b.duplicate, a.id);
  const f = (await me.api('POST', 'jobs', { urls: [u], quality: 'best', force: true })).results[0]; assert.ok(f.id); await me.wait(f.id);
});
test('failures say why: web page, 404, redirect to an internal address, blocked link', async () => {
  for (const [q, re] of [['?type=text/html', /صفحة ويب/], ['?to=http://169.254.169.254/x.mp4', /داخلي/], ['?to=http://localhost/x.mp4', /داخلي/]]) { const [{ id }] = await me.add(src.url + '/e.mp4' + q), j = await me.wait(id); assert.equal(j.state, 'failed'); assert.match(j.error, re); }
  const [{ id }] = await me.add(src.url + '/gone.mp4?status=404'); assert.match((await me.wait(id)).error, /404/);
  assert.match((await me.add('http://10.0.0.1/a.mp4'))[0].error, /داخلي/);
});
test('other platforms wait for the yt-dlp runner; a runner can write but never read', async () => {
  const [{ id }] = await me.add('https://www.youtube.com/watch?v=aqz-KE-bpKQ'); assert.equal((await me.job(id)).state, 'waiting');
  const { token } = await me.api('POST', 'runners', { name: 't' }), run = (p, b, m = 'POST') => fetch(`${srv.url}/api/runner/${p}`, { method: m, headers: { authorization: 'Bearer ' + token }, body: b instanceof Uint8Array ? b : JSON.stringify(b) });
  assert.equal((await fetch(srv.url + '/api/runner/claim', { method: 'POST', headers: { authorization: 'Bearer x' }, body: '{}' })).status, 401);
  const { job, pub } = await (await run('claim', { info: 'x' })).json(); assert.equal(job.id, id);
  const raw = C.random(32), k = await C.fileKeyFromRaw(raw), data = bytesAt(0, C.CHUNK + 10);
  assert.equal((await (await run(id + '/begin', { size: data.length })).json()).control, 'running');
  for (const i of [0, 1]) assert.equal((await run(`${id}/${i}`, await C.seal(k, data.subarray(i * C.CHUNK, (i + 1) * C.CHUNK), `${id}:${i}`), 'PUT')).status, 200);
  assert.equal((await run(id + '/2', new Uint8Array(38), 'PUT')).status, 404); assert.equal((await run(id + '/1', new Uint8Array(5), 'PUT')).status, 400);
  assert.equal((await run(id + '/complete', { size: data.length, key: await C.wrapFileKey(pub, raw), meta: await C.sealJSON(k, { name: 'y', type: 'video/mp4' }, id + ':meta') })).status, 200);
  assert.ok((await me.read(await me.file(id))).equals(data));
  for (const p of ['list', 'jobs', `files/${id}/chunks/0`]) assert.equal((await fetch(`${srv.url}/api/${p}`, { headers: { 'x-vault': '1', authorization: 'Bearer ' + token } })).status, 401);
  assert.equal((await run(id + '/0', new Uint8Array(C.CHUNK + 28), 'PUT')).status, 409); // cannot overwrite a finished file
});
test('trash keeps the file; only an explicit second delete frees space', async () => {
  const [{ id }] = await me.add(`${src.url}/t.mp4?size=2000000`); await me.wait(id); const used = async () => (await me.api('GET', 'jobs')).used, u = await used();
  assert.equal(await code(me.api('DELETE', 'files/' + id)), 409); await me.api('POST', `files/${id}/trash`); assert.equal(await used(), u); await me.api('POST', `files/${id}/restore`); await me.read(await me.file(id));
  await me.api('POST', `files/${id}/trash`); await me.api('DELETE', 'files/' + id); assert.ok(await used() < u - 1.9e6); assert.equal((await me.raw('GET', `files/${id}/chunks/0`)).status, 404);
});
test('incomplete upload cannot be published', async () => {
  const id = C.hex(C.random(16)), raw = C.random(32), k = await C.fileKeyFromRaw(raw); await me.api('POST', 'files', { id, size: 2 * C.CHUNK, key: await C.wrapFileKey(me.pub, raw), meta: await C.sealJSON(k, { name: 'n' }, id + ':meta') });
  await me.api('PUT', `files/${id}/chunks/0`, await C.seal(k, bytesAt(0, C.CHUNK), id + ':0')); assert.equal(await code(me.api('POST', `files/${id}/finish`)), 409); assert.equal((await me.raw('GET', `files/${id}/chunks/0`)).status, 404); await me.api('POST', `files/${id}/abort`);
});
test('lock ends the session; password change signs out others; recovery works; guessing is throttled', async () => {
  const b = await new Client(srv.url).unlock(); await me.api('POST', 'methods', await Client.method('password', 'another local password', me.master)); assert.equal((await b.raw('GET', 'list')).status, 401);
  const st = await b.api('GET', 'state'), r = st.methods.find(m => m.kind === 'recovery'), k = await C.recoveryKeys(me.recovery, r.params.salt), o = await b.api('POST', 'unlock', { method: r.id, auth: k.auth }); assert.deepEqual(await C.unwrapMaster(k.kek, o.wrapped), me.master);
  await b.api('POST', 'lock'); assert.equal((await b.raw('GET', 'list')).status, 401);
  const got = []; for (let i = 0; i < 8; i++) got.push(await code(new Client(srv.url).unlock(PASSWORD))); assert.deepEqual([got[0], got[7]], [401, 429]);
  await me.api('GET', 'list');
});
test('quota stops a download before the free limit, deletes nothing', async () => {
  const s = await boot({ QUOTA_BYTES: String(4 * C.CHUNK) }), c = await new Client(s.url).claim();
  const [a] = await c.add(`${src.url}/q1.mp4?size=${2 * C.CHUNK}`); assert.equal((await c.wait(a.id)).state, 'done');
  for (const q of ['', '&nolen=1&norange=1&slow=150']) { const [b] = await c.add(`${src.url}/q2${q.length}.mp4?size=${6 * C.CHUNK}${q}`), j = await c.wait(b.id); assert.equal(j.state, 'failed'); assert.match(j.error, /المساحة/); }
  await c.read(await c.file(a.id)); await s.mf.dispose();
});
test('950 MB file crosses into a second storage shard and stays identical', { timeout: 300000 }, async () => {
  const size = 950e6, [{ id }] = await me.add(`${src.url}/big.mp4?size=${size}`), j = await me.wait(id, undefined, 280000); assert.equal(j.state, 'done', j.error);
  const f = await me.file(id), a = createHash('sha256'), b = createHash('sha256'); for (let i = 0; i < Math.ceil(size / C.CHUNK); i++) { const d = await me.chunk(f, i); a.update(d); b.update(bytesAt(i * C.CHUNK, d.length)); }
  assert.equal(a.digest('hex'), b.digest('hex'));
});
