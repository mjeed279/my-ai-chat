// The real runner (real yt-dlp and FFmpeg) against a real local vault. Cobalt's answers are simulated here;
// tests/vault/live.py runs the real Cobalt image against real platforms.
import test, { before, after } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { mkdtempSync, readFileSync, writeFileSync, readdirSync } from 'node:fs';
import { execFileSync, spawn } from 'node:child_process';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { boot, source, Client, C, sleep } from './harness.mjs';
const dir = mkdtempSync(path.join(tmpdir(), 'vault-')), ff = (...a) => execFileSync('ffmpeg', ['-v', 'error', '-y', ...a], { cwd: dir });
let srv, src, cob, me, proc, log = '';
const calls = [];
before(async () => {
  ff('-f', 'lavfi', '-i', 'testsrc2=s=640x360:r=25:d=20', '-f', 'lavfi', '-i', 'sine=440:d=20', '-c:v', 'libx264', '-b:v', '2M', '-pix_fmt', 'yuv420p', '-c:a', 'aac', 'full.mp4'); ff('-i', 'full.mp4', '-an', '-c', 'copy', 'v.mp4'); ff('-i', 'full.mp4', '-vn', '-c', 'copy', 'a.m4a'); ff('-i', 'full.mp4', '-frames:v', '1', 'cover.jpg');
  const f = n => readFileSync(path.join(dir, n)); src = await source({ '/watch/yt': f('full.mp4'), '/watch/garbage': f('full.mp4'), '/watch/cover': f('full.mp4'), '/watch/slow': f('full.mp4') });
  cob = http.createServer(async (q, r) => {
    if (q.method === 'GET') return r.end(q.url === '/tunnel/v' ? f('v.mp4') : q.url === '/tunnel/a' ? f('a.m4a') : q.url === '/tunnel/c' ? f('cover.jpg') : 'not a video');
    let b = ''; for await (const d of q) b += d; const a = JSON.parse(b), self = `http://127.0.0.1:${cob.address().port}`; calls.push(a); r.setHeader('content-type', 'application/json');
    const kind = new URL(a.url).pathname.split('/').pop();
    if (kind === 'merge') return r.end(JSON.stringify({ status: 'local-processing', type: 'merge', tunnel: [self + '/tunnel/v', self + '/tunnel/a'], output: { type: 'video/mp4', filename: 'clip.mp4', metadata: { title: 'عنوان من Cobalt', artist: 'me' } } }));
    if (kind === 'garbage') return r.end(JSON.stringify({ status: 'tunnel', url: self + '/tunnel/x', filename: 'x.mp4' }));
    if (kind === 'three') return r.end(JSON.stringify({ status: 'picker', picker: [{ type: 'photo', url: self + '/tunnel/c' }, ...[1, 2, 3].map(() => ({ type: 'video', url: self + '/tunnel/v' }))] }));
    if (kind === 'cover') return r.end(JSON.stringify({ status: 'tunnel', url: self + '/tunnel/c', filename: 'c.mp4' }));
    r.statusCode = 400; r.end(JSON.stringify({ status: 'error', error: { code: 'error.api.fetch.fail' } }));
  }); await new Promise(k => cob.listen(0, '127.0.0.1', k));
  srv = await boot(); me = await new Client(srv.url).claim(); const { token } = await me.api('POST', 'runners', { name: 'test' });
  const env = { PATH: process.env.PATH, HOME: process.env.HOME, VAULT_URL: srv.url, VAULT_TOKEN: token, COBALT_URL: `http://127.0.0.1:${cob.address().port}`, WORK_DIR: dir + '/work', PROXY_PORT: '33128', AUTO_UPDATE: '0' };
  proc = spawn('python3', [new URL('./runner_local.py', import.meta.url).pathname], { env }); for (const s of [proc.stdout, proc.stderr]) s.on('data', d => log += d);
  await sleep(1500);
});
after(async () => { proc?.kill(); cob?.close(); cob?.closeAllConnections(); src?.close(); await srv?.mf.dispose(); });
const decoded = async f => { const p = path.join(dir, f.id + '.mp4'); writeFileSync(p, await me.read(f)); const s = JSON.parse(execFileSync('ffprobe', ['-v', 'error', '-show_streams', '-of', 'json', p])).streams.map(x => x.codec_type).sort(); ff('-i', p, '-f', 'null', '-'); return s; };
const get = async p => { const [r] = await me.add(src.url + p); assert.ok(r.id, r.error); const j = await me.wait(r.id, ['done', 'failed'], 60000); return { j, f: j.state === 'done' && await me.file(r.id) }; };

test('Cobalt first: separate video and audio merged by FFmpeg, sealed, decodes fully', async () => {
  const { j, f } = await get('/watch/merge'); assert.equal(j.state, 'done', j.error + log); assert.equal(f.meta.engine, 'Cobalt'); assert.equal(f.meta.name, 'عنوان من Cobalt');
  assert.deepEqual([f.meta.w, f.meta.h, Math.round(f.meta.dur), f.meta.codec], [640, 360, 20, 'h264 + aac']); assert.deepEqual(await decoded(f), ['audio', 'video']); assert.ok(f.thumb); assert.equal(calls[0].videoQuality, 'max');
});
test('Cobalt refuses: yt-dlp takes over automatically', async () => { const { j, f } = await get('/watch/yt'); assert.equal(j.state, 'done', j.error + log); assert.equal(f.meta.engine, 'yt-dlp'); assert.deepEqual(await decoded(f), ['audio', 'video']); });
test('Cobalt returns a broken file: detected, yt-dlp takes over', async () => { const { j, f } = await get('/watch/garbage'); assert.equal(j.state, 'done', j.error + log); assert.equal(f.meta.engine, 'yt-dlp'); });
test('Cobalt returns only the cover picture: yt-dlp takes over', async () => { const { j, f } = await get('/watch/cover'); assert.equal(j.state, 'done', j.error + log); assert.equal(f.meta.engine, 'yt-dlp'); });
test('a post with three videos becomes three files', async () => { const { j } = await get('/watch/three'); assert.equal(j.state, 'done', j.error + log); for (let i = 0; i < 100; i++) { const n = (await me.api('GET', 'jobs')).jobs.filter(x => x.dk !== 0 && x.state === 'done').length; if (n >= 7) return; await sleep(200); } assert.fail('missing videos ' + log); });
test('both fail: the reason names both engines', async () => { const { j } = await get('/watch/gone?status=404'); assert.equal(j.state, 'failed'); assert.match(j.error, /محذوف.*Cobalt: .*yt-dlp: /s); });
test('cloud engine fails: the job moves to the runner by itself', async () => { const [{ id, engine }] = await me.add(src.url + '/gone.mp4?status=403'); assert.equal(engine, 'cloud'); const j = await me.wait(id); assert.equal(j.engine, 'runner'); assert.match(j.error, /Cobalt: .*yt-dlp: /s); });
test('pause and resume in the middle of yt-dlp; plaintext never stays on the runner', async () => {
  const [{ id }] = await me.add(src.url + '/watch/slow?slow=120'); for (let i = 0; !((await me.job(id)).bytes > 0) && i < 200; i++) await sleep(150);
  await me.api('POST', `jobs/${id}/pause`); await sleep(4000); assert.equal((await me.job(id)).state, 'paused'); assert.ok(readdirSync(`${dir}/work/${id}`).some(x => x.endsWith('.part')));
  await me.api('POST', `jobs/${id}/resume`); const j = await me.wait(id); assert.equal(j.state, 'done', j.error + log); assert.ok(src.log.some(l => l.url.startsWith('/watch/slow') && /bytes=[1-9]/.test(l.range || ''))); await decoded(await me.file(id));
  await sleep(500); assert.deepEqual(readdirSync(dir + '/work'), []); assert.doesNotMatch(log, /watch|عنوان|127\.0\.0\.1|gone/);
});
