// Streams a sealed file to <video>: fetches 1 MiB encrypted chunks on demand, decrypts in memory,
// answers byte ranges. Nothing is written to Cache Storage, IndexedDB or disk by this code.
const CHUNK = 1048576, enc = new TextEncoder(), info = new Map(), hot = new Map();
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('message', e => { if (e.data === 'lock') { info.clear(); hot.clear(); e.ports[0]?.postMessage(1); } });

async function fileInfo(id) { // Safari may restart this worker at any time, so keys are re-asked from the open page
  if (info.has(id)) return info.get(id);
  const pages = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
  const got = await Promise.any(pages.map(c => new Promise((ok, no) => {
    const ch = new MessageChannel(); ch.port1.onmessage = m => m.data ? ok(m.data) : no(); setTimeout(no, 5000);
    c.postMessage({ need: id }, [ch.port2]);
  }))).catch(() => null);
  if (got) info.set(id, got);
  return got;
}
function chunk(f, i) {
  const k = f.id + ':' + i;
  if (!hot.has(k)) {
    hot.set(k, load(f, i).catch(e => { hot.delete(k); throw e; }));
    while (hot.size > 6) hot.delete(hot.keys().next().value);
  }
  return hot.get(k);
}
async function load(f, i) {
  for (let t = 0; ; t++) {
    try {
      const r = await fetch(`/api/files/${f.id}/chunks/${i}`, { headers: { 'x-vault': '1' }, cache: 'no-store' });
      if (r.status === 401) { info.clear(); hot.clear(); throw Object.assign(new Error('locked'), { stop: 1 }); }
      if (!r.ok) throw new Error('http ' + r.status);
      const d = new Uint8Array(await r.arrayBuffer());
      return new Uint8Array(await crypto.subtle.decrypt({ name: 'AES-GCM', iv: d.subarray(0, 12), additionalData: enc.encode(`${f.id}:${i}`) }, f.key, d.subarray(12)));
    } catch (e) { if (e.stop || t > 3) throw e; await new Promise(r => setTimeout(r, 400 * 2 ** t)); }
  }
}
const INLINE = /^(video|audio)\/[\w.+-]+$|^image\/(jpeg|png|webp|gif|heic)$|^application\/pdf$/; // never render HTML or SVG on this origin
async function serve(req, id, save) {
  const f = await fileInfo(id); if (!f) return new Response('locked', { status: 403 });
  const h = { 'accept-ranges': 'bytes', 'cache-control': 'no-store', 'x-content-type-options': 'nosniff', 'content-security-policy': "sandbox; default-src 'none'; img-src 'self'; media-src 'self'",
    'content-type': INLINE.test(f.type) ? f.type : 'application/octet-stream' };
  if (save || !INLINE.test(f.type)) delete h['content-security-policy'], h['content-disposition'] = `attachment; filename*=UTF-8''${encodeURIComponent(f.name)}`;
  const m = /^bytes=(\d*)-(\d*)$/.exec(req.headers.get('range') || '');
  let a = 0, b = f.size - 1;
  if (m && (m[1] || m[2])) { if (m[1]) { a = +m[1]; if (m[2]) b = Math.min(b, +m[2]); } else a = Math.max(0, f.size - +m[2]); }
  if (a > b || a >= f.size) return new Response(null, { status: 416, headers: { 'content-range': `bytes */${f.size}` } });
  const bounded = !save && req.method==='GET' && m && m[1] && new URL(req.url).searchParams.get('slice')==='1';
  if (bounded) b = Math.min(b, (Math.floor(a/CHUNK)+1)*CHUNK-1);
  let i = Math.floor(a / CHUNK), pos = a;
  const body = req.method==='HEAD' ? null : (bounded || b-a<65536) && Math.floor(b/CHUNK)===i ? (await chunk(f,i)).slice(a-i*CHUNK,b+1-i*CHUNK) : new ReadableStream({
    async pull(c) {
      try {
        const d = await chunk(f, i), s = i * CHUNK, part = d.slice(pos - s, Math.min(d.length, b + 1 - s));
        c.enqueue(part); pos += part.length; i++;
        if (pos > b) c.close(); else if (i * CHUNK < f.size) chunk(f, i).catch(() => {}); // one chunk of read-ahead
      } catch (e) { c.error(e); }
    },
  }, { highWaterMark: 0 });
  h['content-length'] = String(b - a + 1);
  if (m) h['content-range'] = `bytes ${a}-${b}/${f.size}`;
  return new Response(req.method==='HEAD' ? null : body, { status: m ? 206 : 200, headers: h });
}
self.addEventListener('fetch', e => {
  const m = /^\/v\/([0-9a-f]{32})(\/save)?$/.exec(new URL(e.request.url).pathname);
  if (m) e.respondWith(serve(e.request, m[1], !!m[2]));
});
