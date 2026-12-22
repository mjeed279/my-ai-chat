// Real platforms -> real Cobalt/yt-dlp containers -> real local vault -> decrypt -> ffprobe. For CI (needs Docker).
import { execFileSync } from 'node:child_process';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { boot, Client, sleep } from './harness.mjs';
const cwd = new URL('../../vault/runner', import.meta.url).pathname, dir = mkdtempSync(path.join(tmpdir(), 'live-'));
const srv = await boot({}, { host: '0.0.0.0', port: 8791 }), me = await new Client('http://127.0.0.1:8791').claim(), { token } = await me.api('POST', 'runners', { name: 'ci' });
writeFileSync(dir + '/o.yml', 'services: { runner: { extra_hosts: ["vaulthost:host-gateway"] } }\n');
const env = { ...process.env, VAULT_URL: 'http://vaulthost:8791', VAULT_TOKEN: token, JOBS: '3' }, dc = (...a) => execFileSync('docker', ['compose', '-f', 'compose.yml', '-f', dir + '/o.yml', ...a], { cwd, env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'inherit'] });
dc('up', '-d', '--build', '--quiet-pull');
const links = ['https://twitter.com/X/status/1697304622749086011', 'https://www.tiktok.com/@fatfatmillycat/video/7195741644585454894', 'https://www.instagram.com/reel/DFQe23tOWKz/', 'https://web.facebook.com/reel/730293269054758', 'https://www.dailymotion.com/video/x8t1eho', 'https://vimeo.com/967252742', 'https://streamable.com/p9cln4', 'https://www.youtube.com/watch?v=vPwaXytZcgI', 'https://www.reddit.com/r/TikTokCringe/comments/wup1fg/id_be_escaping_at_the_first_chance_i_got/'];
const added = await me.add(...links); let good = 0;
for (const { id, platform } of added) {
  const j = await me.wait(id, ['done', 'failed'], 600000).catch(e => ({ state: 'timeout', error: e.message }));
  if (j.state !== 'done') { console.log(`FAIL | ${platform} | ${j.error}`); continue; }
  const f = await me.file(id), p = `${dir}/${id}`; writeFileSync(p, await me.read(f)); execFileSync('ffmpeg', ['-v', 'error', '-i', p, '-f', 'null', '-']);
  const s = JSON.parse(execFileSync('ffprobe', ['-v', 'error', '-show_streams', '-of', 'json', p])).streams.map(x => x.codec_name).join('+'); good++;
  console.log(`PASS | ${platform} | ${f.meta.engine} | ${f.meta.w}x${f.meta.h} | ${Math.round(f.meta.dur)}s | ${(f.size / 1e6).toFixed(1)} MB | ${s} | sealed, stored, decrypted, fully decoded`);
}
console.log(dc('logs', '--no-log-prefix', 'runner')); dc('down', '-v'); await sleep(200); process.exit(good >= 3 ? 0 : 1);
