import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import * as C from '../../vault/public/crypto.js';
import { checkUrl, classify, resolveTweet } from '../../vault/engine.js';
const file = p => readFileSync(new URL('../../vault/' + p, import.meta.url), 'utf8');

test('SSRF: internal, encoded, credentialed and odd-port links are refused', () => {
  for (const u of ['http://127.0.0.1/a.mp4', 'http://localhost/a', 'http://2130706433/', 'http://0x7f.1/', 'http://0177.0.0.1/', 'http://10.0.0.1/', 'http://169.254.169.254/latest/meta-data', 'http://[::1]/', 'http://[::ffff:127.0.0.1]/',
    'http://8.8.8.8/', 'http://a.internal/', 'http://printer.local/', 'http://router/', 'http://127.0.0.1.nip.io/', 'http://localtest.me/', 'https://my-ai-vault.x.workers.dev/', 'https://user:pw@example.org/', 'https://example.org:8080/', 'ftp://example.org/', 'file:///etc/passwd', 'javascript:alert(1)', 'data:text/html,x', 'http://localhost./', 'junk'])
    assert.throws(() => checkUrl(u), undefined, u);
  for (const u of ['https://x.com/a/status/1234567', 'https://www.youtube.com/watch?v=a', 'http://archive.org/a.mp4']) checkUrl(u);
});
test('platform detection and engine choice', () => {
  const c = u => classify(new URL(u));
  assert.deepEqual([c('https://x.com/a/status/1234567890?s=20').key, c('https://mobile.twitter.com/b/status/1234567890/video/1').key], ['x:1234567890', 'x:1234567890']);
  for (const [u, p] of [['https://vm.tiktok.com/x/', 'TikTok'], ['https://www.instagram.com/reel/a/', 'Instagram'], ['https://youtu.be/a', 'YouTube'], ['https://fb.watch/a', 'Facebook'], ['https://www.reddit.com/r/a/comments/b', 'Reddit'], ['https://dai.ly/a', 'Dailymotion']])
    assert.deepEqual([c(u).platform, c(u).engine], [p, 'runner']);
  assert.equal(c('https://archive.org/download/a/a.mp4').engine, 'cloud');
  assert.equal(c('https://evilx.com/a/status/1234567890').engine, 'runner');
});
const tweet = o => async () => new Response(JSON.stringify(o));
const variants = [[320, 568], [720, 1280], [2160, 3840]].map(([w, h], i) => ({ content_type: 'video/mp4', bitrate: (i + 1) * 1e6, url: `https://video.twimg.com/a/vid/${w}x${h}/x.mp4` }));
test('X: highest MP4, quality cap, several videos, private posts', async () => {
  const m = { media_url_https: 'https://pbs.twimg.com/a.jpg', video_info: { duration_millis: 7200000, variants: [{ content_type: 'application/x-mpegURL', url: 'https://video.twimg.com/a.m3u8' }, ...variants] } };
  const get = tweet({ text: 'hi https://t.co/x', user: { name: 'A', screen_name: 'a' }, mediaDetails: [m, m] });
  const best = await resolveTweet('123', 'best', get); assert.equal(best.length, 2); assert.equal(best[0].meta.w, 2160); assert.equal(best[0].meta.dur, 7200);
  assert.equal((await resolveTweet('123', '720', get))[0].meta.w, 720);
  await assert.rejects(resolveTweet('123', 'best', tweet({ __typename: 'TweetTombstone' })));
  await assert.rejects(resolveTweet('123', 'best', tweet({ text: 'x' })), /لا يوجد/);
});
test('crypto: only the private key opens a file; tampering, reordering and wrong secrets fail', async () => {
  const v = await C.newVaultKeys(), w = await C.newVaultKeys(), mine = await C.openVault(v.master, v.priv), other = await C.openVault(w.master, w.priv);
  const raw = C.random(32), wrapped = await C.wrapFileKey(v.pub, raw);
  assert.deepEqual(await C.unwrapFileKey(mine.priv, wrapped), raw);
  await assert.rejects(C.unwrapFileKey(other.priv, wrapped)); await assert.rejects(C.openVault(w.master, v.priv));
  const k = await C.fileKeyFromRaw(raw), box = await C.seal(k, new Uint8Array([1, 2, 3]), 'f:0');
  assert.deepEqual([...await C.open(k, box, 'f:0')], [1, 2, 3]); await assert.rejects(C.open(k, box, 'f:1'));
  const bad = box.slice(); bad[14] ^= 1; await assert.rejects(C.open(k, bad, 'f:0'));
  assert.notEqual(C.b64(box), C.b64(await C.seal(k, new Uint8Array([1, 2, 3]), 'f:0')));
  const code = C.newRecoveryCode(), salt = C.b64(C.random(16)), a = await C.recoveryKeys(code, salt), b = await C.recoveryKeys(code.toLowerCase().replaceAll('-', ' '), salt);
  assert.equal(a.auth, b.auth); assert.deepEqual(await C.unwrapMaster(b.kek, await C.wrapMaster(a.kek, v.master)), v.master);
});
test('isolation: no AI, trading or shared-database reach in the vault code or config', () => {
  const src = ['worker.js', 'engine.js', 'public/app.js', 'public/sw.js', 'runner/runner.py'].map(file).join('\n');
  assert.doesNotMatch(src, /openai|anthropic|groq|gemini|workers-?ai|env\.AI\b|alpaca|MY_AI_MEMORY|my-ai-secure|my-ai-team/i);
  const cfg = JSON.parse(file('wrangler.json')); assert.deepEqual(Object.keys(cfg).sort(), ['compatibility_date', 'durable_objects', 'main', 'migrations', 'name', 'no_bundle', 'observability', 'rules', 'workers_dev']);
  assert.deepEqual(cfg.durable_objects.bindings.map(b => b.name), ['VAULT', 'STORE']); assert.doesNotMatch(file('wrangler.json'), /ALLOW_LOCAL|SETUP/);
});
