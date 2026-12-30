// Link rules for the cloud engine. Direct media files are downloaded inside Cloudflare. So are public X videos: X refuses
// requests from Workers, so the page reads the post through FxTwitter or VXTwitter and sends the public MP4 link with the job.
// Every other platform goes to the runner (Cobalt, then yt-dlp), because neither can run in a Worker.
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
  if (x) return { engine: 'runner', platform: 'X', key: 'x:' + x[1] };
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
