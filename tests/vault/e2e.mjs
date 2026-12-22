// The real page in a real browser at iPhone size: node e2e.mjs [chromium|webkit]
import { createRequire } from 'node:module';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { boot, source, SETUP } from './harness.mjs';
const pw = createRequire(new URL('../../vault/', import.meta.url))('playwright'), kind = process.argv[2] || 'chromium', cr = kind === 'chromium', shots = process.env.SHOTS;
const dir = mkdtempSync(path.join(tmpdir(), 'vault-e2e-')), PW = 'browser test password only';
const vid = (n, d) => { execFileSync('ffmpeg', ['-v', 'error', '-f', 'lavfi', '-i', `testsrc2=s=854x480:r=25:d=${d}`, '-f', 'lavfi', '-i', `sine=330:d=${d}`, ...(cr ? ['-c:v', 'libvpx', '-b:v', '3M', '-deadline', 'realtime', '-cpu-used', '8', '-c:a', 'libopus'] : ['-c:v', 'libx264', '-b:v', '3M', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-movflags', '+faststart']), path.join(dir, n)]); return readFileSync(path.join(dir, n)); };
const ext = cr ? 'webm' : 'mp4', src = await source({ ['/clip.' + ext]: vid('clip.' + ext, 60), ['/second.' + ext]: vid('second.' + ext, 5) });
const srv = await boot({}, cr ? {} : { https: true }), url = srv.url.replace('127.0.0.1', 'localhost');
const b = await pw[kind].launch({ executablePath: process.env.CHROME || undefined, args: cr ? ['--autoplay-policy=no-user-gesture-required'] : [] });
const ctx = await b.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: cr, hasTouch: true, locale: 'ar', ignoreHTTPSErrors: !cr, colorScheme: 'dark' }), p = await ctx.newPage(), errs = [];
p.on('pageerror', e => errs.push(e.message)); p.on('console', m => m.type() === 'error' && !/status of (401|403|404|409)/.test(m.text()) && errs.push(m.text())); p.setDefaultTimeout(30000);
const ok = m => console.log('ok  ' + m), shot = async n => shots && (mkdirSync(shots, { recursive: true }), await p.screenshot({ path: `${shots}/${n}.png` })), B = n => p.getByRole('button', { name: n, exact: true });
let cdp; if (cr) { cdp = await ctx.newCDPSession(p); await cdp.send('WebAuthn.enable'); await cdp.send('WebAuthn.addVirtualAuthenticator', { options: { protocol: 'ctap2', ctap2Version: 'ctap2_1', transport: 'internal', hasResidentKey: true, hasUserVerification: true, isUserVerified: true, hasPrf: true, automaticPresenceSimulation: true } }); }
try {
  await p.goto(url + '/#setup=' + SETUP); await p.fill('#p1', PW); await p.fill('#p2', PW); assert.ok(!p.url().includes('setup')); const rec = await p.textContent('code.key'); await shot('1-setup'); await p.check('#saved'); await B('إنشاء الخزنة').click(); await p.waitForSelector('#app:not([hidden])'); ok('setup');
  const paste = t => p.evaluate(t => { const u = document.querySelector('#url'); u.focus(); u.value = t; u.dispatchEvent(new ClipboardEvent('paste')); }, t);
  await paste(`${src.url}/clip.${ext} ${src.url}/second.${ext}`); await p.waitForFunction(() => [...document.querySelectorAll('.job .ok')].length === 2); await shot('2-jobs'); ok('paste starts two downloads with no button');
  await p.getByRole('tab', { name: 'المكتبة' }).click(); await p.waitForSelector('.file'); assert.equal(await p.locator('.file').count(), 2);
  await p.getByRole('button', { name: `فتح clip.${ext}` }).click(); const v = p.locator('video');
  await p.waitForFunction(() => document.querySelector('video')?.currentTime > 1); ok('encrypted video plays');
  await v.evaluate(x => { x.currentTime = 48; }); await p.waitForFunction(() => { const x = document.querySelector('video'); return x.currentTime > 48.5 && !x.seeking; }); ok('seek to 48s plays on');
  await B('−10').click(); await p.waitForFunction(() => { const t = document.querySelector('video').currentTime; return t > 37 && t < 46; });
  await p.getByLabel('سرعة التشغيل').selectOption('1.5'); assert.equal(await v.evaluate(x => x.playbackRate), 1.5); await p.waitForTimeout(1500); await shot('3-player'); await B('إغلاق').click(); ok('skip, speed');
  await p.waitForSelector('.cover i'); await p.waitForSelector('.cover time'); await p.waitForTimeout(500);
  await p.getByRole('button', { name: `فتح clip.${ext}` }).click(); await p.waitForFunction(() => document.querySelector('video')?.currentTime > 35); await B('إغلاق').click(); ok('resumes at the last position');
  const left = await p.evaluate(async () => ({ caches: (await caches.keys()).length, dbs: indexedDB.databases ? (await indexedDB.databases()).length : 0, ls: JSON.stringify(localStorage) })); assert.equal(left.caches + left.dbs, 0); assert.ok(left.ls.length < 200); ok('no video in Cache Storage or IndexedDB');
  writeFileSync(dir + '/note.txt', 'secret note '.repeat(200000)); await p.setInputFiles('#pick', [dir + '/note.txt', dir + '/second.' + ext]); await p.waitForFunction(() => document.querySelectorAll('.file').length === 4); await p.waitForSelector('.cover img'); ok('uploads from the phone');
  const menu = n => p.getByRole('button', { name: 'خيارات ' + n }).first().click();
  await menu('note.txt'); await B('إعادة تسمية').click(); await p.fill('#ask', 'ملاحظة خاصة'); await B('حفظ').click(); await p.getByText('ملاحظة خاصة').waitFor();
  await B('+ مجلد').click(); await p.fill('#ask', 'عائلة'); await B('حفظ').click(); await p.locator('#folders').getByText('عائلة').waitFor();
  await menu('ملاحظة خاصة'); await shot('4-menu'); await B('نقل إلى مجلد').click(); await p.locator('dialog').getByRole('button', { name: 'عائلة' }).click(); await p.locator('#folders').getByText('عائلة').click(); await p.waitForFunction(() => document.querySelectorAll('.file').length === 1);
  await menu('ملاحظة خاصة'); await B('إضافة إلى المفضلة').click(); await p.locator('#folders').getByText('المفضلة').click(); await p.waitForFunction(() => document.querySelectorAll('.file').length === 1); await p.locator('#folders').getByText('الكل').click();
  await p.fill('#search', 'خاصة'); await p.waitForFunction(() => document.querySelectorAll('.file').length === 1); await p.fill('#search', ''); ok('rename, folder, favourite, search');
  if (cr) { const d = p.waitForEvent('download'); await menu('ملاحظة خاصة'); await B('حفظ نسخة على الجهاز').click(); assert.equal(readFileSync(await (await d).path(), 'utf8').length, 2400000); ok('save a copy decrypts correctly'); }
  await menu('ملاحظة خاصة'); await B('نقل إلى المحذوفات').click(); await p.locator('#folders').getByText(/المحذوفات/).click(); await menu('ملاحظة خاصة'); await B('استعادة').click(); await p.locator('#folders').getByText('الكل').click(); await p.waitForFunction(() => document.querySelectorAll('.file').length === 4); await shot('5-library'); ok('trash and restore');
  await paste(`${src.url}/clip.${ext}`); await p.getByText('موجود لديك مسبقاً').waitFor(); ok('duplicate refused');
  await p.getByRole('tab', { name: 'الإعدادات' }).click(); await p.getByText('مساحة التخزين').waitFor(); await shot('6-settings');
  if (cr) { await B('تفعيل Face ID').click(); await p.getByText('فُعّل الفتح بـ Face ID').waitFor(); await B('قفل').click(); await B('فتح بـ Face ID').click(); await p.waitForSelector('#app:not([hidden])'); await p.waitForSelector('.file'); ok('passkey (PRF) unlocks and decrypts'); }
  await B('قفل').click(); await p.waitForSelector('#pw'); await shot('7-locked'); assert.equal(await p.locator('.file').count(), 0); assert.equal(await p.evaluate(() => fetch('/api/list', { headers: { 'x-vault': '1' } }).then(r => r.status)), 401);
  assert.notEqual(await p.evaluate(id => fetch('/v/' + id).then(r => r.status, () => 0), 'a'.repeat(32)), 200); await p.fill('#pw', 'wrong password here'); await B('فتح الخزنة').click(); await p.getByText('بيانات الفتح غير صحيحة').waitFor(); ok('lock wipes the page; wrong password refused');
  await B('نسيت كلمة المرور').click(); await p.fill('#rc', rec.toLowerCase()); await p.fill('#p1', 'a brand new password'); await B('استعادة').click(); await p.waitForSelector('.file'); await B('قفل').click(); await p.fill('#pw', 'a brand new password'); await B('فتح الخزنة').click(); await p.waitForSelector('.file'); ok('recovery code resets the password');
  await p.getByRole('tab', { name: 'الإعدادات' }).click(); await p.getByLabel('القفل التلقائي عند الخمول').selectOption('1'); await p.evaluate(() => { const n = Date.now; Date.now = () => n() + 61e3; }); await p.waitForSelector('#pw'); ok('auto-lock when idle');
  assert.ok(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth)); assert.deepEqual(errs, []); console.log('PASS ' + kind);
} catch (e) { await shot('fail'); console.error('FAIL', e.message, errs); process.exitCode = 1; }
await b.close(); src.close(); await srv.mf.dispose(); process.exit();
