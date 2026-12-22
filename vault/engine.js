// Cloud engine: turns a link into a direct media URL without yt-dlp (which cannot run in a Worker).
export class Permanent extends Error {}
const bad = m => { throw Object.assign(new Permanent(m), { final: true }); }; // refused by policy: no engine may retry it
const miss = m => { throw new Permanent(m); }; // this engine cannot; another one may
const BLOCKED_HOST = /(^|\.)(localhost|local|internal|intranet|lan|home|corp|arpa|onion|test|invalid|example|workers\.dev|nip\.io|sslip\.io|localtest\.me|lvh\.me)$/i;

// SSRF guard, applied to the pasted link and to every redirect hop.
export function checkUrl(raw, allowLocal = false) {
  let u; try { u = new URL(String(raw).trim()); } catch { bad('الرابط غير صالح'); }
  if (allowLocal && u.hostname === '127.0.0.1') return u; // set only in local tests, never in a deployment
  if (u.protocol !== 'https:' && u.protocol !== 'http:') bad('يُقبل فقط روابط http وhttps');
  if (u.username || u.password) bad('الرابط يحتوي بيانات دخول، فرُفض');
  if (u.port && u.port !== '80' && u.port !== '443') bad('منفذ الرابط غير مسموح');
  const h = u.hostname.replace(/\.$/, '');
  // The URL parser normalises every IPv4 spelling (hex, octal, integer) to dotted form.
  if (h.startsWith('[') || /^[\d.]+$/.test(h) || !h.includes('.') || BLOCKED_HOST.test(h)) bad('عنوان الرابط داخلي أو غير مسموح');
  u.hash = '';
  return u;
}

const X_HOST = /^(www\.|mobile\.|m\.)?(twitter|x|fxtwitter|vxtwitter|fixupx)\.com$/i;
export const MEDIA_EXT = /\.(mp4|m4v|mov|webm|mkv|mp3|m4a|jpe?g|png|webp|gif|heic|pdf)$/i;
const PLATFORMS = [[/(^|\.)(twitter|x)\.com$|^t\.co$/i, 'X'], [/(^|\.)tiktok\.com$/i, 'TikTok'], [/(^|\.)instagram\.com$/i, 'Instagram'],
  [/(^|\.)(youtube\.com|youtu\.be|youtube-nocookie\.com)$/i, 'YouTube'], [/(^|\.)(facebook\.com|fb\.watch)$/i, 'Facebook'],
  [/(^|\.)(reddit\.com|redd\.it)$/i, 'Reddit'], [/(^|\.)(dailymotion\.com|dai\.ly)$/i, 'Dailymotion'], [/(^|\.)vimeo\.com$/i, 'Vimeo'],
  [/(^|\.)twitch\.tv$/i, 'Twitch'], [/(^|\.)(snapchat\.com)$/i, 'Snapchat'], [/(^|\.)archive\.org$/i, 'Internet Archive']];

export function classify(u) {
  const x = X_HOST.test(u.hostname) && u.pathname.match(/\/status(?:es)?\/(\d{5,25})/);
  if (x) return { engine: 'cloud', platform: 'X', tweet: x[1], key: 'x:' + x[1] };
  const p = new URL(u); for (const k of [...p.searchParams.keys()]) if (/^(utm_|fbclid|igsh|si$|feature$|s$|t$)/.test(k)) p.searchParams.delete(k);
  const platform = PLATFORMS.find(([r]) => r.test(u.hostname))?.[1] || u.hostname.replace(/^www\./, '');
  return { engine: MEDIA_EXT.test(u.pathname) ? 'cloud' : 'runner', platform, key: p.href };
}

const UA = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1';
export async function safeFetch(url, init = {}, allowLocal = false) {
  let u = checkUrl(url, allowLocal);
  for (let hop = 0; hop < 6; hop++) {
    const r = await fetch(u.href, { ...init, redirect: 'manual', headers: { 'user-agent': UA, ...init.headers } });
    const to = r.status >= 300 && r.status < 400 && r.headers.get('location');
    if (!to) return r;
    await r.body?.cancel();
    u = checkUrl(new URL(to, u).href, allowLocal);
  }
  miss('تحويلات الرابط كثيرة جداً');
}

const fits = (h, q) => q === 'best' || !h || h <= Number(q);
// X's public embed endpoint: works for public posts only, no login and no protection bypass.
export async function resolveTweet(id, quality, get = safeFetch) {
  const token = ((Number(id) / 1e15) * Math.PI).toString(36).replace(/(0+|\.)/g, '');
  const r = await get(`https://cdn.syndication.twimg.com/tweet-result?id=${id}&lang=en&token=${token}`);
  if (r.status === 404) miss('المنشور محذوف أو خاص أو غير موجود');
  if (!r.ok) throw new Error('منصة X ردّت بالحالة ' + r.status);
  let t; try { t = JSON.parse(await r.text()); } catch { throw new Error('رد غير مفهوم من X'); }
  if (t.__typename === 'TweetTombstone') miss('المنشور محجوب عن غير المسجلين (خاص أو مقيّد بالعمر)');
  const media = [...(t.mediaDetails || []), ...(t.quoted_tweet?.mediaDetails || [])].filter(m => m.video_info);
  if (!media.length) miss('لا يوجد مقطع فيديو في هذا المنشور');
  const text = (t.text || '').replace(/https?:\/\/\S+/g, '').replace(/\s+/g, ' ').trim();
  const name = text.slice(0, 90) || 'مقطع من ' + (t.user?.name || 'X');
  return media.map((m, i) => {
    const v = m.video_info.variants.filter(v => v.content_type === 'video/mp4').map(v => {
      const d = v.url.match(/\/(\d+)x(\d+)\//); return { ...v, w: d ? +d[1] : 0, h: d ? +d[2] : 0 };
    }).sort((a, b) => (b.bitrate || 0) - (a.bitrate || 0));
    if (!v.length) miss('المقطع بث مباشر أو بلا نسخة MP4');
    const pick = v.find(x => fits(Math.min(x.w, x.h), quality)) || v[v.length - 1];
    return { url: pick.url, thumb: m.media_url_https, meta: {
      name: media.length > 1 ? `${name} (${i + 1})` : name, author: t.user?.screen_name, type: 'video/mp4',
      w: pick.w, h: pick.h, dur: (m.video_info.duration_millis || 0) / 1000 } };
  });
}
