import * as C from '/crypto.js';
const $ = s => document.querySelector(s);
const el = (tag, props = {}, ...kids) => { // text only, never HTML strings
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) k.startsWith('on') ? n.addEventListener(k.slice(2), v) : k in n && k !== 'list' ? n[k] = v : n.setAttribute(k, v);
  n.append(...kids.flat().filter(x => x != null && x !== false)); return n;
};
const btn = (t, onclick, cls = '') => el('button', { type: 'button', className: cls, onclick }, t);
let V = null, files = [], jobs = [], lib = { folders: [] }, info = {}, folder = 'all', playing = null, timer, lastActive = Date.now();
const uploads = new Map(), thumbs = new Map();
const pref = { get: (k, d) => { try { return localStorage.getItem('vault.' + k) ?? d; } catch { return d; } }, set: (k, v) => { try { localStorage.setItem('vault.' + k, v); } catch {} } };
const nf = new Intl.NumberFormat('ar', { maximumFractionDigits: 1, numberingSystem: 'latn' });
const size = b => '\u2066' + (b >= 1e9 ? nf.format(b / 1e9) + ' GB' : b >= 1e6 ? nf.format(b / 1e6) + ' MB' : nf.format((b || 0) / 1e3) + ' KB') + '\u2069'; // isolated so units stay after the number in RTL
const clock = s => { s = Math.round(s || 0); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = String(s % 60).padStart(2, '0'); return h ? `${h}:${String(m).padStart(2, '0')}:${x}` : `${m}:${x}`; };
const day = t => new Date(t).toLocaleDateString('ar', { dateStyle: 'medium', numberingSystem: 'latn', calendar: 'gregory' });
let tt; const toast = m => { $('#toast').textContent = m; $('#toast').classList.add('on'); clearTimeout(tt); tt = setTimeout(() => $('#toast').classList.remove('on'), 4500); };
const guard = f => async (...a) => { try { return await f(...a); } catch (e) { if (e.status !== 401) toast(e.message || 'تعذر التنفيذ'); } };

async function api(method, path, data, raw) {
  let r; try {
    r = await fetch('/api/' + path, { method, cache: 'no-store', headers: { 'x-vault': '1', ...(data && !raw ? { 'content-type': 'application/json' } : {}) }, body: raw ? data : data && JSON.stringify(data) });
  } catch { throw new Error('لا يوجد اتصال بالخزنة'); }
  if (raw === 'get') return r;
  const j = await r.json().catch(() => ({}));
  if (!r.ok) { if (r.status === 401 && V) lock(false); throw Object.assign(new Error(j.error || 'خطأ ' + r.status), { status: r.status }); }
  return j;
}

// ---- gate: setup, unlock, recovery ----
const gate = (...kids) => { $('#app').hidden = true; $('#gate').hidden = false; $('#gate').replaceChildren(el('img', { src: '/icon.png', alt: '' }), ...kids); };
const field = (label, props) => [el('label', { htmlFor: props.id }, label), el('input', props)];
const formMsg = () => el('p', { className: 'bad', role: 'alert' });
const submit = (msg, f) => async e => { e.preventDefault(); const b = e.target.querySelector('button'); b.disabled = true; msg.textContent = ''; try { await f(); } catch (x) { msg.textContent = x.message || 'تعذر الفتح'; } b.disabled = false; };
const weak = p => p.length < 12 && 'اختر كلمة مرور من 12 خانة على الأقل، مثل أربع كلمات لا رابط بينها';

async function start() {
  const st = await api('GET', 'state'); V = null;
  if (!st.claimed) return setup();
  const pw = st.methods.find(m => m.kind === 'password'), keys = st.methods.filter(m => m.kind === 'passkey'), msg = formMsg();
  const viaKey = async () => {
    const m0 = keys[0], ids = keys.map(k => ({ type: 'public-key', id: C.unb64(k.params.cred) }));
    const cred = await navigator.credentials.get({ publicKey: { challenge: C.random(32), rpId: location.hostname, allowCredentials: ids, userVerification: 'required', extensions: { prf: { eval: { first: C.unb64(m0.params.salt) } } } } }).catch(() => { throw new Error('أُلغي التحقق أو لم ينجح'); });
    const m = keys.find(k => k.params.cred === C.b64(cred.rawId)), out = cred.getClientExtensionResults().prf?.results?.first;
    if (!m || !out) throw new Error('هذا الجهاز لا يدعم فك التشفير بمفتاح المرور. استخدم كلمة المرور');
    await enter(m.id, await C.prfKeys(out, m.params.salt));
  };
  gate(el('h1', {}, 'الخزنة مقفلة'), el('p', { className: 'dim' }, 'يُفك التشفير على جهازك فقط.'),
    keys.length && window.PublicKeyCredential ? el('div', { className: 'stack' }, btn('فتح بـ Face ID', async e => { e.target.disabled = true; msg.textContent = ''; try { await viaKey(); } catch (x) { msg.textContent = x.message; } e.target.disabled = false; }, 'main')) : null,
    el('form', { onsubmit: submit(msg, async () => enter(pw.id, await C.passwordKeys($('#pw').value, pw.params.salt, pw.params.iter))) },
      field('كلمة مرور الخزنة', { id: 'pw', type: 'password', autocomplete: 'current-password', required: true }), el('button', { className: keys.length ? '' : 'main' }, 'فتح الخزنة'), msg),
    el('div', { className: 'stack' }, btn('نسيت كلمة المرور', () => recover(st))));
}
async function enter(method, k, before) {
  const r = await api('POST', 'unlock', { method, auth: k.auth });
  const master = await C.unwrapMaster(k.kek, r.wrapped); await before?.(master); await opened(master, r);
}
async function opened(master, r) {
  V = { ...await C.openVault(master, r.priv), master, pub: r.pub }; // memory only
  $('#gate').hidden = true; $('#gate').replaceChildren(); $('#app').hidden = false; lastActive = Date.now();
  await refresh(); tab('library');
}
async function secretMethod(kind, secret, master) {
  const salt = C.b64(C.random(16));
  const k = kind === 'password' ? await C.passwordKeys(secret, salt, C.PBKDF2_ITER) : await C.recoveryKeys(secret, salt);
  return { kind, params: kind === 'password' ? { salt, iter: C.PBKDF2_ITER } : { salt }, auth: k.auth, wrapped: await C.wrapMaster(k.kek, master) };
}
function setup() {
  const fromLink = new URLSearchParams(location.hash.slice(1)).get('setup') || ''; if (fromLink) history.replaceState(null, '', '/');
  const msg = formMsg(), rec = C.newRecoveryCode();
  gate(el('h1', {}, 'إعداد الخزنة'), el('p', {}, 'اختر كلمة مرور خاصة بالخزنة. لا تصل كلمة المرور إلى الخادم، ولا يستطيع أحد استرجاعها لك.'),
    el('form', { onsubmit: submit(msg, async () => {
      const p = $('#p1').value; if (weak(p)) throw new Error(weak(p)); if (p !== $('#p2').value) throw new Error('كلمتا المرور غير متطابقتين'); if (!$('#saved').checked) throw new Error('احفظ رمز الاستعادة أولاً');
      const k = await C.newVaultKeys();
      await api('POST', 'claim', { code: $('#code').value.trim(), pub: k.pub, priv: k.priv, methods: [await secretMethod('password', p, k.master), await secretMethod('recovery', rec, k.master)] });
      await opened(k.master, k);
    }) },
    field('رمز الإعداد', { id: 'code', value: fromLink, required: true, dir: 'ltr', autocomplete: 'off' }),
    field('كلمة المرور', { id: 'p1', type: 'password', autocomplete: 'new-password', required: true }), field('أعد كتابتها', { id: 'p2', type: 'password', autocomplete: 'new-password', required: true }),
    el('p', {}, 'رمز الاستعادة: هو الطريق الوحيد إلى ملفاتك إذا نسيت كلمة المرور. احفظه خارج هذا الجهاز.'), el('code', { className: 'key' }, rec),
    el('label', { className: 'check' }, el('input', { id: 'saved', type: 'checkbox' }), 'حفظت رمز الاستعادة في مكان آمن'), el('button', { className: 'main' }, 'إنشاء الخزنة'), msg));
}
function recover(st) {
  const m = st.methods.find(x => x.kind === 'recovery'), msg = formMsg();
  gate(el('h1', {}, 'استعادة الوصول'), el('form', { onsubmit: submit(msg, async () => {
    const p = $('#p1').value; if (weak(p)) throw new Error(weak(p));
    await enter(m.id, await C.recoveryKeys($('#rc').value, m.params.salt), async master => api('POST', 'methods', await secretMethod('password', p, master))); toast('حُفظت كلمة المرور الجديدة');
  }) }, field('رمز الاستعادة', { id: 'rc', dir: 'ltr', required: true, autocomplete: 'off', autocapitalize: 'characters' }), field('كلمة مرور جديدة', { id: 'p1', type: 'password', autocomplete: 'new-password', required: true }),
    el('button', { className: 'main' }, 'استعادة'), msg), el('div', { className: 'stack' }, btn('رجوع', start)));
}
async function lock(tell = true) {
  if (!V) return; V = null; clearTimeout(timer); closePlayer(); files = []; jobs = []; lib = { folders: [] };
  for (const u of thumbs.values()) URL.revokeObjectURL(u); thumbs.clear();
  for (const id of ['#grid', '#jobs', '#settings', '#folders', '#uploads']) $(id).replaceChildren();
  $('#search').value = ''; $('#url').value = ''; $('#pasteMsg').textContent = ''; if ($('#dlg').open) $('#dlg').close();
  navigator.serviceWorker?.controller?.postMessage('lock');
  if (tell) await api('POST', 'lock').catch(() => {});
  await start().catch(e => gate(el('p', {}, e.message), btn('إعادة المحاولة', () => location.reload())));
}

// ---- data ----
async function openFile(row) {
  const old = files.find(f => f.id === row.id);
  if (old && old.sealed === row.meta) return Object.assign(old, { trashed: row.trashed, hasThumb: row.thumb });
  try {
    const raw = await C.unwrapFileKey(V.priv, row.key), key = await C.fileKeyFromRaw(raw), meta = await C.openJSON(key, row.meta, row.id + ':meta');
    return { id: row.id, key, meta, sealed: row.meta, size: row.size, created: row.created, trashed: row.trashed, hasThumb: row.thumb };
  } catch { return { id: row.id, broken: true, meta: { name: 'ملف تعذر فك تشفيره' }, size: row.size, created: row.created, trashed: row.trashed }; }
}
async function refresh() {
  const r = await api('GET', 'list'); if (!V) return;
  files = await Promise.all(r.files.map(openFile)); jobs = r.jobs; info = r;
  if (r.library) lib = await C.openJSON(V.mk, r.library, 'library');
  render(); poll();
}
const saveLib = async () => api('PUT', 'library', { data: await C.sealJSON(V.mk, lib, 'library') });
async function saveMeta(f, patch) { Object.assign(f.meta, patch); f.sealed = await C.sealJSON(f.key, f.meta, f.id + ':meta'); await api('PUT', `files/${f.id}/meta`, { meta: f.sealed }); }
const ACTIVE = ['queued', 'running', 'waiting'];
function poll() {
  clearTimeout(timer); if (!V) return;
  timer = setTimeout(async () => {
    if (!V) return;
    if (document.visibilityState === 'visible') try {
      const before = jobs.filter(j => j.state === 'done').length, r = await api('GET', 'jobs'); if (!V) return;
      jobs = r.jobs; info.online = r.online; info.storage.used = r.used;
      if (jobs.filter(j => j.state === 'done').length > before) return void await refresh();
      renderJobs();
    } catch {}
    poll();
  }, jobs.some(j => ACTIVE.includes(j.state)) ? 2000 : 15000);
}

// ---- library ----
function tab(name) {
  for (const b of document.querySelectorAll('nav button')) b.setAttribute('aria-selected', b.dataset.tab === name);
  for (const s of ['library', 'jobs', 'settings']) $('#' + s).hidden = s !== name;
  render();
}
function render() { if (!V) return; renderFolders(); renderGrid(); renderJobs(); if (!$('#settings').hidden) renderSettings(); }
function renderFolders() {
  const chip = (id, t) => el('button', { type: 'button', 'aria-pressed': folder === id, onclick: () => { folder = id; render(); } }, t), trash = files.filter(f => f.trashed).length;
  $('#folders').replaceChildren(chip('all', 'الكل'), chip('fav', 'المفضلة'), ...lib.folders.map(f => chip(f.id, f.name)), btn('+ مجلد', newFolder), ...(trash ? [chip('trash', `المحذوفات (${trash})`)] : []));
}
const newFolder = guard(async () => { const name = await ask('مجلد جديد', 'اسم المجلد'); if (!name) return; lib.folders.push({ id: C.hex(C.random(6)), name }); await saveLib(); render(); });
function renderGrid() {
  const q = $('#search').value.trim().toLowerCase(), sort = $('#sort').value;
  const show = files.filter(f => (folder === 'trash' ? f.trashed : !f.trashed) && (folder === 'all' || folder === 'trash' || (folder === 'fav' ? f.meta.fav : f.meta.folder === folder)) && (!q || [f.meta.name, f.meta.author, f.meta.platform].join(' ').toLowerCase().includes(q)));
  show.sort({ date: (a, b) => b.created - a.created, name: (a, b) => a.meta.name.localeCompare(b.meta.name, 'ar'), size: (a, b) => b.size - a.size, dur: (a, b) => (b.meta.dur || 0) - (a.meta.dur || 0) }[sort]);
  $('#grid').replaceChildren(...show.map(card)); $('#empty').hidden = !!show.length;
  $('#empty').textContent = q ? 'لا نتائج لهذا البحث.' : folder === 'all' ? 'الخزنة فارغة. الصق رابطاً في الأعلى أو ارفع ملفاً من جهازك.' : 'لا ملفات هنا.';
}
function card(f) {
  const cover = el('button', { className: 'cover', type: 'button', 'aria-label': 'فتح ' + f.meta.name, onclick: guard(() => f.trashed ? menu(f) : view(f)) }, kind(f) === 'video' ? '▶' : { image: 'صورة', audio: 'صوت', pdf: 'PDF' }[kind(f)] || 'ملف');
  if (f.hasThumb) thumb(f).then(u => u && cover.append(el('img', { src: u, alt: '' })));
  if (f.meta.dur) cover.append(el('time', {}, clock(f.meta.dur)));
  if (f.meta.pos && f.meta.dur) { const i = el('i'); i.style.width = Math.min(100, f.meta.pos / f.meta.dur * 100) + '%'; cover.append(i); }
  return el('li', { className: 'file' }, cover, el('div', { className: 'info' }, el('div', {}, el('strong', { dir: 'auto' }, (f.meta.fav ? '★ ' : '') + f.meta.name), el('small', {}, size(f.size) + (f.meta.h ? ` · ${Math.min(f.meta.w, f.meta.h)}p` : ''))), el('button', { type: 'button', 'aria-label': 'خيارات ' + f.meta.name, onclick: () => menu(f) }, '⋯')));
}
async function thumb(f) {
  if (!thumbs.has(f.id)) try { const { data } = await api('GET', `files/${f.id}/thumb`); thumbs.set(f.id, URL.createObjectURL(new Blob([await C.open(f.key, C.unb64(data), f.id + ':thumb')], { type: 'image/jpeg' }))); } catch { return null; }
  return thumbs.get(f.id);
}
const kind = f => { const t = f.meta.type || ''; return t.startsWith('video/') ? 'video' : t.startsWith('audio/') ? 'audio' : /^image\/(jpeg|png|webp|gif|heic)$/.test(t) ? 'image' : t === 'application/pdf' ? 'pdf' : /\.(mp4|mov|m4v|webm|mkv)$/i.test(f.meta.name) ? 'video' : 'file'; };

const dlg = $('#dlg');
const modal = (...kids) => { dlg.replaceChildren(...kids.filter(Boolean)); if (!dlg.open) dlg.showModal(); };
dlg.addEventListener('click', e => { if (e.target === dlg) dlg.close(); });
const ask = (title, label, value = '') => new Promise(ok => {
  modal(el('h2', {}, title), el('form', { className: 'stack', onsubmit: e => { e.preventDefault(); const v = $('#ask').value.trim(); ok(v); dlg.close(); } }, field(label, { id: 'ask', value, maxLength: 150, required: true }), el('button', { className: 'main' }, 'حفظ'), btn('إلغاء', () => dlg.close())));
  dlg.addEventListener('close', () => ok(null), { once: true }); $('#ask').select();
});
const sure = (title, text, yes) => new Promise(ok => { modal(el('h2', {}, title), el('p', {}, text), el('div', { className: 'stack' }, btn(yes, () => { ok(true); dlg.close(); }, 'bad'), btn('إلغاء', () => dlg.close()))); dlg.addEventListener('close', () => ok(false), { once: true }); });
function menu(f) {
  const act = (t, fn, cls) => btn(t, guard(async () => { dlg.close(); await fn(); render(); }), cls), m = f.meta;
  const rows = [['الحجم', size(f.size)], ['المدة', m.dur && clock(m.dur)], ['الجودة', m.h && `${m.w}×${m.h}`], ['الصيغة', m.codec || m.type], ['المصدر', m.platform], ['الحساب', m.author], ['أضيف', day(f.created)]].filter(r => r[1]);
  modal(el('h2', { dir: 'auto' }, m.name), el('dl', {}, rows.flatMap(([a, b]) => [el('dt', {}, a), el('dd', { dir: 'auto' }, b)])), el('div', { className: 'stack' }, ...(f.trashed
    ? [act('استعادة', async () => { await api('POST', `files/${f.id}/restore`); f.trashed = null; }, 'main'), btn('حذف نهائي', guard(async () => { if (!await sure('حذف نهائي؟', `سيُحذف «${m.name}» ولا يمكن استرجاعه.`, 'حذف نهائي')) return; await api('DELETE', 'files/' + f.id); await refresh(); }), 'bad')]
    : [act('فتح', () => view(f), 'main'), act(m.fav ? 'إزالة من المفضلة' : 'إضافة إلى المفضلة', () => saveMeta(f, { fav: !m.fav })), btn('إعادة تسمية', guard(async () => { const n = await ask('إعادة تسمية', 'الاسم', m.name); if (n) { await saveMeta(f, { name: n }); render(); } })),
      btn('نقل إلى مجلد', () => modal(el('h2', {}, 'نقل إلى'), el('div', { className: 'stack' }, act('بلا مجلد', () => saveMeta(f, { folder: null })), ...lib.folders.map(x => act(x.name, () => saveMeta(f, { folder: x.id })))))),
      m.url && act('نسخ رابط المصدر', async () => { await navigator.clipboard.writeText(m.url); toast('نُسخ'); }), act('حفظ نسخة على الجهاز', () => save(f)),
      act('نقل إلى المحذوفات', async () => { await api('POST', `files/${f.id}/trash`); f.trashed = Date.now(); toast('نُقل إلى المحذوفات. يبقى هناك حتى تحذفه بنفسك'); }, 'bad')].filter(Boolean))));
}

// ---- playback through the decrypting service worker ----
const swReady = (async () => {
  if (!navigator.serviceWorker) return false;
  navigator.serviceWorker.addEventListener('message', e => { const f = V && files.find(x => x.id === e.data?.need); e.ports[0]?.postMessage(f && !f.broken ? { id: f.id, key: f.key, size: f.size, type: f.meta.type || (kind(f) === 'video' ? 'video/mp4' : ''), name: f.meta.name } : null); });
  navigator.serviceWorker.startMessages?.();
  await navigator.serviceWorker.register('/sw.js', { updateViaCache: 'none' }); await navigator.serviceWorker.ready;
  if (!navigator.serviceWorker.controller) await new Promise(r => { navigator.serviceWorker.addEventListener('controllerchange', r, { once: true }); setTimeout(r, 4000); });
  return !!navigator.serviceWorker.controller;
})().catch(() => false);
const needSW = async () => { if (!await swReady) throw new Error('المتصفح لا يسمح بالمشغل المشفر هنا. أوقف التصفح الخاص أو حدّث iOS'); };
async function save(f) { await needSW(); location.href = `/v/${f.id}/save`; }
async function view(f) {
  if (f.broken) throw new Error('تعذر فك تشفير هذا الملف'); await needSW();
  const k = kind(f); if (k === 'file') return menu(f); if (k === 'pdf') return void window.open('/v/' + f.id, '_blank', 'noopener');
  const box = $('#player'), src = '/v/' + f.id, top = el('div', { className: 'top' }, el('strong', { dir: 'auto' }, f.meta.name), btn('إغلاق', closePlayer));
  if (k === 'image') { box.replaceChildren(top, el('img', { src, alt: f.meta.name })); box.hidden = false; playing = { f }; return; }
  const v = el('video', { src, controls: true, playsInline: true, preload: 'metadata' }), msg = el('p', { role: 'status' });
  const speed = el('select', { 'aria-label': 'سرعة التشغيل', onchange: () => { v.playbackRate = v.defaultPlaybackRate = +speed.value; } }, [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2].map(x => el('option', { value: x, selected: x === 1 }, x + '×')));
  const jump = s => btn((s > 0 ? '+' : '−') + Math.abs(s), () => { v.currentTime = Math.max(0, Math.min(v.duration || 0, v.currentTime + s)); });
  v.addEventListener('loadedmetadata', () => {
    if (f.meta.pos > 5 && f.meta.pos < v.duration - 10) v.currentTime = f.meta.pos;
    if (!f.meta.dur || !f.meta.h) saveMeta(f, { dur: v.duration, w: v.videoWidth, h: v.videoHeight }).catch(() => {});
  });
  v.addEventListener('playing', () => { msg.textContent = ''; if (!f.hasThumb && k === 'video') setTimeout(() => grab(f, v), 800); });
  v.addEventListener('error', () => { msg.textContent = 'تعذر التشغيل: قد لا يدعم جهازك هذه الصيغة (' + (f.meta.codec || f.meta.type || 'غير معروفة') + ') أو انقطع الاتصال.'; });
  v.addEventListener('pause', () => keep()); let t = 0; v.addEventListener('timeupdate', () => { lastActive = Date.now(); if (Date.now() - t > 20000) { t = Date.now(); keep(); } });
  const keep = () => { if (playing?.v === v && V && v.duration) saveMeta(f, { pos: v.currentTime > v.duration - 10 ? 0 : Math.floor(v.currentTime) }).catch(() => {}); };
  box.replaceChildren(top, v, msg, el('div', { className: 'ctl' }, jump(-30), jump(-10), speed, jump(10), jump(30), btn('ملء الشاشة', () => v.requestFullscreen ? v.requestFullscreen() : v.webkitEnterFullscreen?.())));
  box.hidden = false; playing = { f, v, keep }; v.play().catch(() => {});
}
function closePlayer() { if (!playing) return; const { v, keep } = playing; keep?.(); playing = null; if (v) { v.pause(); v.removeAttribute('src'); v.load(); } $('#player').replaceChildren(); $('#player').hidden = true; if (V) renderGrid(); }
const frame = v => { const c = el('canvas'), s = 480 / Math.max(v.videoWidth, v.videoHeight, 1); c.width = v.videoWidth * s; c.height = v.videoHeight * s; c.getContext('2d').drawImage(v, 0, 0, c.width, c.height); return new Promise(r => c.toBlob(r, 'image/jpeg', .7)); };
async function putThumb(id, key, blob) { if (blob && blob.size < 200000) await api('PUT', `files/${id}/thumb`, { data: C.b64(await C.seal(key, new Uint8Array(await blob.arrayBuffer()), id + ':thumb')) }); }
const grab = async (f, v) => { try { if (f.hasThumb || !v.videoWidth) return; f.hasThumb = 1; await putThumb(f.id, f.key, await frame(v)); } catch { f.hasThumb = 0; } };

// ---- links and jobs ----
const add = guard(async text => {
  const urls = [...new Set(text.match(/https?:\/\/[^\s<>"']+/gi) || [])]; if (!urls.length) return;
  $('#url').value = ''; $('#pasteMsg').textContent = 'جارٍ الإضافة…';
  let r; try { r = await api('POST', 'jobs', { urls, quality: pref.get('quality', 'best') }); } catch (e) { $('#url').value = text; $('#pasteMsg').textContent = e.message; return; }
  const ok = r.results.filter(x => x.id), dup = r.results.filter(x => x.duplicate), bad = r.results.filter(x => x.error), say = [], go = ok.filter(x => x.engine === 'cloud' || info.online), hold = ok.length - go.length;
  if (go.length) say.push(go.length === 1 ? `بدأ التحميل من ${go[0].platform}. يمكنك إغلاق الصفحة` : `بدأ ${go.length} تحميلات. يمكنك إغلاق الصفحة`);
  if (hold) say.push(hold === 1 ? 'حُفظ الرابط ولم يبدأ التحميل: ينتظر ربط المحرك' : `حُفظ ${hold} روابط ولم يبدأ تحميلها: تنتظر ربط المحرك`);
  if (dup.length) say.push('موجود لديك مسبقاً، فلم يُكرر'); for (const b of bad) say.push(b.error);
  $('#pasteMsg').textContent = say.join('. ');
  if (dup.length) $('#pasteMsg').append(' ', btn('حمّله مجدداً', guard(async () => { await api('POST', 'jobs', { urls: dup.map(d => d.url), quality: pref.get('quality', 'best'), force: true }); $('#pasteMsg').textContent = ''; await refresh(); })));
  if (ok.length) { await refresh(); tab('jobs'); }
});
$('#url').addEventListener('paste', () => setTimeout(() => add($('#url').value), 0));
$('#url').addEventListener('input', e => { if (/^insertFromPaste|insertReplacementText/.test(e.inputType || '')) return; clearTimeout($('#url').t); $('#url').t = setTimeout(() => add($('#url').value), 1200); });
$('#url').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); add($('#url').value); } });
$('#paste').addEventListener('submit', e => { e.preventDefault(); add($('#url').value); });
$('#clip').addEventListener('click', async () => { try { const t = await navigator.clipboard.readText(); if (!/https?:\/\//i.test(t)) return toast('لا يوجد رابط في الحافظة'); add(t); } catch { $('#url').focus(); toast('اضغط مطولاً في الخانة ثم اختر لصق'); } });
const STATE = { queued: 'في الانتظار', running: 'يُحمَّل', waiting: 'ينتظر المحرك', paused: 'متوقف مؤقتاً', failed: 'فشل', done: 'اكتمل', cancelled: 'أُلغي' };
const PHASE = { resolve: 'يقرأ الرابط', download: 'يُحمَّل', merge: 'يدمج الصوت والصورة', upload: 'يُشفَّر ويُحفظ', retry: 'انقطع الاتصال، يعيد المحاولة' };
function renderJobs() {
  const live = jobs.filter(j => ![...['done', 'cancelled']].includes(j.state)), past = jobs.filter(j => ['done', 'cancelled'].includes(j.state)), n = jobs.filter(j => ACTIVE.includes(j.state)).length;
  $('#jobCount').textContent = n; $('#jobCount').hidden = !n; if ($('#jobs').hidden) return;
  const act = (j, a, t, cls) => btn(t, guard(async e => { e.target.disabled = true; await api('POST', `jobs/${j.id}/${a}`); await refresh(); }), cls);
  const one = j => {
    const f = files.find(x => x.id === j.id), pct = j.total ? Math.min(100, j.bytes / j.total * 100) : 0, run = j.state === 'running', i = el('i'); i.style.width = pct + '%';
    return el('article', { className: 'panel job' }, el('strong', { dir: 'auto' }, j.title || f?.meta.name || j.url || j.platform), 
      ['done', 'cancelled'].includes(j.state) ? null : el('div', { className: 'bar', role: 'progressbar', 'aria-valuenow': Math.round(pct) }, i),
      el('div', { className: 'stats' }, el('span', { className: j.state === 'failed' ? 'bad' : j.state === 'done' ? 'ok' : '' }, run ? PHASE[j.phase] || STATE.running : STATE[j.state]), el('span', {}, j.platform),
        run && j.total ? el('span', {}, nf.format(pct) + '%') : null, j.bytes ? el('span', {}, j.state === 'done' || !j.total ? size(j.bytes) : `${size(j.bytes)} من ${size(j.total)}`) : null,
        run && j.speed ? el('span', {}, size(j.speed) + '/ث') : null, run && j.speed && j.total ? el('span', {}, 'باقٍ ' + clock((j.total - j.bytes) / j.speed)) : null, j.state === 'done' ? el('span', {}, day(j.updated)) : null),
      j.error ? el('p', { className: 'bad' }, j.error) : null,
      j.state === 'waiting' && !info.online ? el('p', { className: 'dim' }, `روابط ${j.platform} تحتاج محرك Cobalt وyt-dlp، ولا يوجد محرك متصل الآن. الرابط محفوظ ويبدأ فور الاتصال. الربط من الإعدادات.`) : null,
      el('div', { className: 'acts' }, ACTIVE.includes(j.state) ? act(j, 'pause', 'إيقاف مؤقت') : null, ['paused', 'failed'].includes(j.state) ? act(j, 'resume', j.state === 'failed' ? 'إعادة المحاولة' : 'استكمال', 'main') : null,
        ['done', 'cancelled'].includes(j.state) ? act(j, 'forget', 'إزالة من السجل') : act(j, 'cancel', 'إلغاء', 'bad'), f && !f.trashed ? btn('تشغيل', guard(() => view(f)), 'main') : null));
  };
  $('#jobs').replaceChildren(...(live.length ? [el('h2', {}, 'الجارية'), ...live.map(one)] : []), ...(past.length ? [el('h2', {}, 'السجل'), ...past.map(one)] : []), ...(jobs.length ? [] : [el('p', { className: 'empty' }, 'لا تحميلات بعد.')]));
}

// ---- uploads, sealed on the phone before they leave it ----
$('#pick').addEventListener('change', guard(async e => { const list = [...e.target.files]; e.target.value = ''; for (const f of list) await upload(f); await refresh(); }));
const probe = f => new Promise(ok => {
  const u = URL.createObjectURL(f), end = r => { clearTimeout(t); URL.revokeObjectURL(u); ok(r || {}); }, t = setTimeout(end, 8000);
  if (f.type.startsWith('video/')) { const v = el('video', { muted: true, playsInline: true, preload: 'auto', src: u }); v.onloadeddata = () => { v.currentTime = Math.min(1, v.duration / 2); }; v.onseeked = async () => end({ dur: v.duration, w: v.videoWidth, h: v.videoHeight, thumb: await frame(v).catch(() => null) }); v.onerror = () => end(); }
  else if (f.type.startsWith('image/')) { const i = new Image(); i.onload = async () => { i.videoWidth = i.naturalWidth; i.videoHeight = i.naturalHeight; end({ w: i.naturalWidth, h: i.naturalHeight, thumb: await frame(i).catch(() => null) }); }; i.onerror = () => end(); i.src = u; }
  else end();
});
async function upload(f) {
  const id = C.hex(C.random(16)), raw = C.random(32), key = await C.fileKeyFromRaw(raw), { thumb: pic, ...dim } = await probe(f), i = el('i'), label = el('span', {}, '0%');
  let stop = false; const row = el('article', { className: 'panel job' }, el('strong', { dir: 'auto' }, f.name), el('div', { className: 'bar' }, i), el('div', { className: 'stats' }, 'يُشفَّر ويُرفع', label), el('div', { className: 'acts' }, btn('إلغاء', () => { stop = true; }, 'bad')));
  $('#uploads').append(row);
  try {
    await api('POST', 'files', { id, size: f.size, key: await C.wrapFileKey(V.pub, raw), meta: await C.sealJSON(key, { name: f.name, type: f.type, platform: 'رفع', added: Date.now(), ...dim, ...(lib.folders.some(x => x.id === folder) ? { folder } : {}) }, id + ':meta') });
    const total = Math.max(1, Math.ceil(f.size / C.CHUNK)); let next = 0, done = 0;
    const work = async () => { while (next < total && !stop) { const n = next++, data = await C.seal(key, new Uint8Array(await f.slice(n * C.CHUNK, (n + 1) * C.CHUNK).arrayBuffer()), `${id}:${n}`);
      for (let t = 0; ; t++) try { await api('PUT', `files/${id}/chunks/${n}`, data, true); break; } catch (e) { if (t > 5 || stop || (e.status && e.status < 500)) { stop = true; throw e; } await new Promise(r => setTimeout(r, 500 * 2 ** t)); }
      lastActive = Date.now(); label.textContent = Math.round(++done / total * 100) + '%'; i.style.width = done / total * 100 + '%'; } };
    await Promise.all([work(), work(), work()]); if (stop) throw new Error('أُلغي الرفع');
    await api('POST', `files/${id}/finish`); if (pic) await putThumb(id, key, pic).catch(() => {});
  } catch (e) { await api('POST', `files/${id}/abort`).catch(() => {}); throw e; } finally { row.remove(); }
}

// ---- settings ----
function renderSettings() {
  const s = info.storage, i = el('i'); i.style.width = Math.min(100, s.used / s.limit * 100) + '%';
  const select = (k, d, opts) => el('select', { onchange: e => { pref.set(k, e.target.value); } }, opts.map(([v, t]) => el('option', { value: v, selected: pref.get(k, d) === v }, t)));
  $('#settings').replaceChildren(
    el('div', { className: 'panel' }, el('h2', {}, 'مساحة التخزين'), el('div', { className: 'bar' }, i), el('div', { className: 'stats' }, el('span', {}, 'المستخدم ' + size(s.used)), el('span', {}, 'المتبقي ' + size(Math.max(0, s.limit - s.used))), el('span', {}, 'الإجمالي ' + size(s.limit))), el('p', { className: 'dim' }, 'مجانية بالكامل. عند الامتلاء يتوقف التحميل برسالة واضحة، ولا يُحذف شيء ولا تُحتسب رسوم.')),
    el('div', { className: 'panel' }, el('h2', {}, 'التحميل'), el('label', { className: 'set' }, 'الجودة', select('quality', 'best', [['best', 'الأعلى المتاحة'], ['1080', '1080p'], ['720', '720p'], ['480', '480p لتوفير المساحة']]))),
    el('div', { className: 'panel' }, el('h2', {}, 'محرك Cobalt وyt-dlp'), el('p', { className: 'dim' }, 'روابط TikTok والملفات المباشرة (MP4 ونحوها) تُحمَّل داخل السحابة دون أي جهاز. منصات X وInstagram وYouTube وغيرها يحمّلها محرك خاص بك يعمل على جهاز أو خادم لك: يجرّب Cobalt أولاً، ثم ينتقل تلقائياً إلى yt-dlp عند الفشل.'),
      ...(info.runners || []).map(r => el('div', { className: 'set' }, el('span', {}, r.name, el('br'), el('small', { className: Date.now() - r.seen < 3e5 ? 'ok' : 'dim' }, Date.now() - r.seen < 3e5 ? 'متصل · ' + (r.info || '') : r.seen ? 'غير متصل' : 'لم يتصل بعد')), btn('إلغاء الربط', guard(async () => { if (await sure('إلغاء ربط المحرك؟', 'يتوقف المحرك عن استقبال الروابط. ملفاتك لا تتأثر.', 'إلغاء الربط')) { await api('DELETE', 'runners/' + r.id); await refresh(); } })))), btn('ربط محرك', guard(addRunner))),
    el('div', { className: 'panel' }, el('h2', {}, 'الأمان'), el('label', { className: 'set' }, 'القفل التلقائي عند الخمول', select('idle', '5', [['1', 'دقيقة'], ['5', '5 دقائق'], ['15', '15 دقيقة'], ['30', '30 دقيقة']])),
      el('div', { className: 'acts' }, btn('تفعيل Face ID', guard(addPasskey)), btn('تغيير كلمة المرور', guard(changePassword)), btn('رمز استعادة جديد', guard(newRecovery)), btn('قفل كل الأجهزة', guard(async () => { await api('POST', 'lock/all'); await lock(false); }), 'bad'))),
    ...(lib.folders.length ? [el('div', { className: 'panel' }, el('h2', {}, 'المجلدات'), ...lib.folders.map(f => el('div', { className: 'set' }, f.name, el('span', {}, btn('تسمية', guard(async () => { const n = await ask('إعادة تسمية المجلد', 'الاسم', f.name); if (n) { f.name = n; await saveLib(); render(); } })), ' ', btn('حذف', guard(async () => { if (!await sure('حذف المجلد؟', 'تبقى ملفاته في المكتبة بلا مجلد.', 'حذف المجلد')) return; lib.folders = lib.folders.filter(x => x !== f); if (folder === f.id) folder = 'all'; await saveLib(); render(); }), 'bad')))))] : []));
}
async function addPasskey() {
  if (!window.PublicKeyCredential) throw new Error('المتصفح لا يدعم مفاتيح المرور');
  const st = await api('GET', 'state'), have = st.methods.filter(m => m.kind === 'passkey'), saltB = have[0]?.params.salt || C.b64(C.random(32)), prf = { prf: { eval: { first: C.unb64(saltB) } } }; // one salt for all passkeys: get() evaluates it before we know which key answers
  const cred = await navigator.credentials.create({ publicKey: { challenge: C.random(32), rp: { id: location.hostname, name: 'Private Vault' }, user: { id: C.random(16), name: 'Private Vault', displayName: 'Private Vault' }, pubKeyCredParams: [{ type: 'public-key', alg: -7 }, { type: 'public-key', alg: -257 }],
    excludeCredentials: have.map(k => ({ type: 'public-key', id: C.unb64(k.params.cred) })), authenticatorSelection: { residentKey: 'required', userVerification: 'required' }, extensions: prf } }).catch(() => { throw new Error('أُلغي إنشاء مفتاح المرور'); });
  let out = cred.getClientExtensionResults().prf?.results?.first;
  if (!out) out = (await navigator.credentials.get({ publicKey: { challenge: C.random(32), rpId: location.hostname, allowCredentials: [{ type: 'public-key', id: cred.rawId }], userVerification: 'required', extensions: prf } }).catch(() => null))?.getClientExtensionResults().prf?.results?.first;
  if (!out) throw new Error('جهازك لا يدعم التشفير بمفتاح المرور (يلزم iOS 18 أو أحدث). كلمة المرور تبقى تعمل');
  const k = await C.prfKeys(out, saltB);
  await api('POST', 'methods', { kind: 'passkey', params: { cred: C.b64(cred.rawId), salt: saltB }, auth: k.auth, wrapped: await C.wrapMaster(k.kek, V.master) }); toast('فُعّل الفتح بـ Face ID');
}
async function changePassword() {
  const msg = formMsg();
  modal(el('h2', {}, 'تغيير كلمة المرور'), el('form', { className: 'stack', onsubmit: submit(msg, async () => { const p = $('#n1').value; if (weak(p)) throw new Error(weak(p)); if (p !== $('#n2').value) throw new Error('كلمتا المرور غير متطابقتين'); await api('POST', 'methods', await secretMethod('password', p, V.master)); dlg.close(); toast('تغيّرت كلمة المرور وقُفلت الأجهزة الأخرى'); }) },
    field('كلمة المرور الجديدة', { id: 'n1', type: 'password', autocomplete: 'new-password' }), field('أعد كتابتها', { id: 'n2', type: 'password', autocomplete: 'new-password' }), el('button', { className: 'main' }, 'تغيير'), msg));
}
async function newRecovery() { const rec = C.newRecoveryCode(); await api('POST', 'methods', await secretMethod('recovery', rec, V.master)); modal(el('h2', {}, 'رمز الاستعادة الجديد'), el('p', {}, 'الرمز القديم لم يعد يعمل. احفظ هذا الرمز خارج الجهاز، فلن يظهر مرة أخرى.'), el('code', { className: 'key' }, rec), el('div', { className: 'stack' }, btn('حفظته', () => dlg.close(), 'main'))); }
async function addRunner() {
  const name = await ask('ربط المحرك', 'اسم الجهاز', 'خادمي'); if (!name) return; const r = await api('POST', 'runners', { name }); await refresh();
  const cmd = `git clone --depth 1 https://github.com/mjeed279/my-ai-chat && cd my-ai-chat/vault/runner && printf 'VAULT_URL=${location.origin}\\nVAULT_TOKEN=${r.token}\\n' > .env && chmod 600 .env && docker compose up -d --build`;
  modal(el('h2', {}, 'شغّل هذا الأمر على الجهاز'), el('p', {}, 'يحتاج الجهاز Docker وgit فقط، ويشغّل Cobalt وyt-dlp وFFmpeg معاً. الرمز يظهر مرة واحدة، ويسمح بإضافة ملفات مشفرة ولا يسمح بقراءة الخزنة.'), el('pre', {}, cmd), el('div', { className: 'stack' }, btn('نسخ الأمر', async () => { await navigator.clipboard.writeText(cmd); toast('نُسخ'); }, 'main'), btn('إغلاق', () => dlg.close())));
}

// ---- wiring ----
for (const b of document.querySelectorAll('nav button')) b.addEventListener('click', () => tab(b.dataset.tab));
$('#lock').addEventListener('click', () => lock()); $('#search').addEventListener('input', renderGrid); $('#sort').addEventListener('change', renderGrid);
for (const e of ['pointerdown', 'keydown']) addEventListener(e, () => { lastActive = Date.now(); }, { passive: true });
const idleCheck = () => { if (V && Date.now() - lastActive > Number(pref.get('idle', '5')) * 60e3) lock(); };
setInterval(idleCheck, 5000);
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') { idleCheck(); if (V) refresh().catch(() => {}); } else playing?.keep?.(); });
start().catch(e => gate(el('h1', {}, 'تعذر الاتصال'), el('p', {}, e.message), btn('إعادة المحاولة', () => location.reload(), 'main')));
