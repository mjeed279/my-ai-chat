var ie=(()=>{for(var s=new Uint8Array(128),e=0;e<64;e++)s[e<26?e+65:e<52?e+71:e<62?e-4:e*4-205]=e;return t=>{for(var a=t.length,r=new Uint8Array((a-(t[a-1]=="=")-(t[a-2]=="="))*3/4|0),i=0,l=0;i<a;){var E=s[t.charCodeAt(i++)],d=s[t.charCodeAt(i++)],m=s[t.charCodeAt(i++)],u=s[t.charCodeAt(i++)];r[l++]=E<<2|d>>4,r[l++]=d<<4|m>>2,r[l++]=m<<6|u}return r}})();import{DurableObject as Ce}from"cloudflare:workers";var V=new TextEncoder,Xe=new TextDecoder,C=crypto.subtle,k=1048576,X=28,N=s=>crypto.getRandomValues(new Uint8Array(s));function K(s){let e=new Uint8Array(s),t="";for(let a=0;a<e.length;a+=32768)t+=String.fromCharCode(...e.subarray(a,a+32768));return btoa(t)}var Y=s=>Uint8Array.from(atob(s),e=>e.charCodeAt(0)),$=s=>[...new Uint8Array(s)].map(e=>e.toString(16).padStart(2,"0")).join(""),L=async s=>$(await C.digest("SHA-256",typeof s=="string"?V.encode(s):s)),ne=(s,e=["encrypt","decrypt"])=>C.importKey("raw",s,"AES-GCM",!1,e),oe=s=>ne(s);async function F(s,e,t){let a=N(12),r=new Uint8Array(await C.encrypt({name:"AES-GCM",iv:a,additionalData:V.encode(t)},s,e)),i=new Uint8Array(12+r.length);return i.set(a),i.set(r,12),i}var le=async(s,e,t)=>K(await F(s,V.encode(JSON.stringify(e)),t));async function Ne(s,e,t){let a=await C.importKey("raw",s,"HKDF",!1,["deriveBits"]);return new Uint8Array(await C.deriveBits({name:"HKDF",hash:"SHA-256",salt:e,info:V.encode(t)},a,256))}var ce={name:"ECDH",namedCurve:"P-256"};async function Oe(s,e,t){let a=await C.importKey("raw",e,ce,!1,[]),r=new Uint8Array(await C.deriveBits({name:"ECDH",public:a},s,256));return ne(await Ne(r,t,"vault-file-key-v1"))}async function de(s,e){let t=await C.generateKey(ce,!0,["deriveBits"]),a=new Uint8Array(await C.exportKey("raw",t.publicKey)),r=await F(await Oe(t.privateKey,Y(s),a),e,"file-key"),i=new Uint8Array(65+r.length);return i.set(a),i.set(r,65),K(i)}var g=class extends Error{},D=s=>{throw Object.assign(new g(s),{final:!0})},q=s=>{throw new g(s)},Me=/(^|\.)(localhost|local|internal|intranet|lan|home|corp|arpa|onion|test|invalid|example|workers\.dev|nip\.io|sslip\.io|localtest\.me|lvh\.me)$/i;function W(s,e=!1){let t;try{t=new URL(String(s).trim())}catch{D("الرابط غير صالح")}if(e&&t.hostname==="127.0.0.1")return t;t.protocol!=="https:"&&t.protocol!=="http:"&&D("يُقبل فقط روابط http وhttps"),(t.username||t.password)&&D("الرابط يحتوي بيانات دخول، فرُفض"),t.port&&t.port!=="80"&&t.port!=="443"&&D("منفذ الرابط غير مسموح");let a=t.hostname.replace(/\.$/,"");return(a.startsWith("[")||/^[\d.]+$/.test(a)||!a.includes(".")||Me.test(a))&&D("عنوان الرابط داخلي أو غير مسموح"),t.hash="",t}var $e=/^(www\.|mobile\.|m\.)?(twitter|x|fxtwitter|vxtwitter|fixupx)\.com$/i,Ue=/\.(mp4|m4v|mov|webm|mkv|mp3|m4a|jpe?g|png|webp|gif|heic|pdf)$/i,je=[[/(^|\.)(twitter|x)\.com$|^t\.co$/i,"X"],[/(^|\.)tiktok\.com$/i,"TikTok"],[/(^|\.)instagram\.com$/i,"Instagram"],[/(^|\.)(youtube\.com|youtu\.be|youtube-nocookie\.com)$/i,"YouTube"],[/(^|\.)(facebook\.com|fb\.watch)$/i,"Facebook"],[/(^|\.)(reddit\.com|redd\.it)$/i,"Reddit"],[/(^|\.)(dailymotion\.com|dai\.ly)$/i,"Dailymotion"],[/(^|\.)vimeo\.com$/i,"Vimeo"],[/(^|\.)twitch\.tv$/i,"Twitch"],[/(^|\.)(snapchat\.com)$/i,"Snapchat"],[/(^|\.)archive\.org$/i,"Internet Archive"]];function Z(s){let e=$e.test(s.hostname)&&s.pathname.match(/\/status(?:es)?\/(\d{5,25})/);if(e)return{engine:"runner",platform:"X",key:"x:"+e[1]};if(/(^|\.)tiktok\.com$/i.test(s.hostname)){let r=s.pathname.match(/\/video\/(\d{10,25})/);return{engine:"cloud",platform:"TikTok",key:r?"tiktok:"+r[1]:s.origin+s.pathname}}let t=new URL(s);for(let r of[...t.searchParams.keys()])/^(utm_|fbclid|igsh|si$|feature$|s$|t$)/.test(r)&&t.searchParams.delete(r);let a=je.find(([r])=>r.test(s.hostname))?.[1]||s.hostname.replace(/^www\./,"");return{engine:Ue.test(s.pathname)?"cloud":"runner",platform:a,key:t.href}}var Pe="Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1";async function J(s,e={},t=!1){let a=W(s,t);for(let r=0;r<6;r++){let i=await fetch(a.href,{...e,redirect:"manual",headers:{"user-agent":Pe,...e.headers}}),l=i.status>=300&&i.status<400&&i.headers.get("location");if(!l)return i;await i.body?.cancel(),a=W(new URL(l,a).href,t)}q("تحويلات الرابط كثيرة جداً")}var pe="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36";async function ue(s,e,t=0,a=J){let r=await a(s,{headers:{"user-agent":pe,"accept-language":"en"}});if(r.status===404&&q("المقطع محذوف أو غير موجود في TikTok"),!r.ok)throw new Error("TikTok ردّ بالحالة "+r.status);let i=r.headers.getSetCookie().map(y=>y.split(";")[0]).join("; "),l=(await r.text()).match(/<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>([^]*?)<\/script>/);if(!l)throw new Error("TikTok أعاد صفحة بلا بيانات المقطع");let E=JSON.parse(l[1]).__DEFAULT_SCOPE__?.["webapp.video-detail"],d=E?.itemInfo?.itemStruct,m=d?.video;d||q(E?.statusCode?"المقطع خاص أو محذوف أو مقيّد في TikTok":"الرابط ليس مقطع TikTok"),d.imagePost&&q("المنشور صور وليس مقطع فيديو");let u=y=>Math.min(y.w,y.h),T=(m?.bitrateInfo||[]).map(y=>({url:y.PlayAddr?.UrlList?.[0],w:y.PlayAddr?.Width||0,h:y.PlayAddr?.Height||0,rate:y.Bitrate||0,codec:y.CodecType}));m?.playAddr&&T.push({url:m.playAddr,w:m.width||0,h:m.height||0,rate:0,codec:m.codecType});let S=T.filter(y=>y.url).sort((y,b)=>u(b)-u(y)||b.rate-y.rate),w=e==="best"?1/0:Number(e),f=S.filter(y=>u(y)<=w*1.1);S.length||q("لا توجد نسخة قابلة للتحميل من هذا المقطع");let n=f.length?f:S.slice(-1),h=n[Math.min(t,n.length-1)];return{url:h.url,headers:{"user-agent":pe,referer:"https://www.tiktok.com/",cookie:i},thumb:m.cover,meta:{name:(d.desc||"").replace(/\s+/g," ").trim().slice(0,120)||"مقطع من TikTok",author:d.author?.uniqueId,type:"video/mp4",w:h.w,h:h.h,dur:m.duration||0,codec:h.codec,engine:"cloud"}}}var he=`<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="robots" content="noindex,nofollow,noarchive">
<meta name="color-scheme" content="light dark">
<meta name="theme-color" content="#f3f1ec" media="(prefers-color-scheme:light)">
<meta name="theme-color" content="#12161a" media="(prefers-color-scheme:dark)">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<meta name="apple-mobile-web-app-title" content="الخزنة">
<title>Private Vault</title>
<link rel="manifest" href="/manifest.webmanifest">
<link rel="apple-touch-icon" href="/icon.png">
<link rel="icon" href="/icon.png">
<link rel="stylesheet" href="/style.css">
<script type="module" src="/app.js"><\/script>
</head>
<body>
<noscript>تحتاج الخزنة إلى JavaScript لفك التشفير على جهازك.</noscript>
<main id="gate" hidden></main>
<div id="app" hidden>
  <header>
    <h1>Private Vault</h1>
    <button id="lock">قفل</button>
  </header>
  <form id="paste" autocomplete="off">
    <label for="url">الصق رابط المقطع ويبدأ التحميل فوراً</label>
    <div class="row"><textarea id="url" rows="1" dir="ltr" inputmode="url" autocapitalize="off" spellcheck="false" placeholder="https://"></textarea><button type="button" id="clip" class="main">لصق</button></div>
    <p id="pasteMsg" role="status"></p>
  </form>
  <nav role="tablist">
    <button role="tab" data-tab="library" aria-selected="true">المكتبة</button>
    <button role="tab" data-tab="jobs" aria-selected="false">التحميلات <b id="jobCount" hidden></b></button>
    <button role="tab" data-tab="settings" aria-selected="false">الإعدادات</button>
  </nav>
  <section id="library">
    <div class="tools">
      <input id="search" type="search" placeholder="ابحث في ملفاتك" aria-label="بحث">
      <select id="sort" aria-label="الترتيب"><option value="date">الأحدث</option><option value="name">الاسم</option><option value="size">الحجم</option><option value="dur">المدة</option></select>
      <label class="btn main" for="pick">رفع</label><input id="pick" type="file" multiple class="sr">
    </div>
    <div id="folders" class="chips"></div>
    <div id="uploads"></div>
    <ul id="grid"></ul>
    <p id="empty" class="empty" hidden></p>
  </section>
  <section id="jobs" hidden></section>
  <section id="settings" hidden></section>
</div>
<div id="player" hidden></div>
<dialog id="dlg"></dialog>
<div id="toast" role="status" aria-live="polite"></div>
</body>
</html>
`;var fe=`:root{--bg:#f3f1ec;--card:#fffefb;--ink:#1d2429;--dim:#66707a;--line:#dcd8ce;--brass:#8a6414;--brass-ink:#fff;--bad:#b3372b;--ok:#2c7350;--soft:#e9e5da;color-scheme:light dark}
@media (prefers-color-scheme:dark){:root{--bg:#12161a;--card:#1a2026;--ink:#e9ebe8;--dim:#98a3ab;--line:#2b343c;--brass:#dcb35c;--brass-ink:#1b1508;--bad:#f08a7c;--ok:#7fcfa4;--soft:#232b32}}
*{box-sizing:border-box}[hidden]{display:none!important}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 -apple-system,"SF Arabic","Segoe UI",Tahoma,sans-serif;min-height:100dvh;-webkit-tap-highlight-color:transparent}
button,input,select,textarea,.btn{font:inherit;color:inherit;border:1px solid var(--line);background:var(--card);border-radius:10px;min-height:44px;padding:8px 14px}
input,select,textarea{font-size:16px;min-width:0}
button,.btn{cursor:pointer;white-space:nowrap;display:inline-flex;align-items:center;justify-content:center}
button:disabled{opacity:.5}
.main{background:var(--brass);color:var(--brass-ink);border-color:var(--brass);font-weight:600}
.bad{color:var(--bad)}.ok{color:var(--ok)}.dim{color:var(--dim);font-size:14px}
:focus-visible{outline:2px solid var(--brass);outline-offset:2px}
.sr{position:absolute;opacity:0;width:1px;height:1px;min-height:0;padding:0;border:0}
#app{max-width:1080px;margin:auto;padding:max(12px,env(safe-area-inset-top)) 16px calc(32px + env(safe-area-inset-bottom))}
header{display:flex;justify-content:space-between;align-items:center;margin-bottom:12px}
h1{font-size:20px;margin:0;letter-spacing:0}h2{font-size:17px;margin:0 0 6px}
#paste{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px}
#paste label{display:block;font-weight:600;margin-bottom:8px}
.row{display:flex;gap:8px;align-items:stretch}.row>textarea,.row>input{flex:1}
textarea{resize:none;background:var(--bg)}#url{height:48px;white-space:nowrap;overflow:hidden}
#pasteMsg{margin:8px 0 0;font-size:14px;color:var(--dim)}#pasteMsg:empty{display:none}
nav{display:flex;gap:4px;margin:16px 0 12px;border-bottom:1px solid var(--line)}
nav button{flex:1;border:0;background:none;border-radius:0;color:var(--dim);border-bottom:3px solid transparent;padding:8px 4px}
nav [aria-selected=true]{color:var(--ink);font-weight:600;border-color:var(--brass)}
nav b{background:var(--brass);color:var(--brass-ink);border-radius:9px;font-size:12px;padding:0 6px;margin-inline-start:6px}
.tools{display:flex;gap:8px}.tools input[type=search]{flex:1}.tools select{max-width:104px;padding-inline:8px}
.chips{display:flex;gap:6px;overflow-x:auto;padding:10px 0;scrollbar-width:none}
.chips button{min-height:36px;padding:4px 12px;border-radius:18px;font-size:14px}
.chips [aria-pressed=true]{background:var(--ink);color:var(--bg);border-color:var(--ink)}
#grid{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(auto-fill,minmax(158px,1fr));gap:12px}
.file{background:var(--card);border:1px solid var(--line);border-radius:14px;overflow:hidden;display:flex;flex-direction:column}
.cover{position:relative;aspect-ratio:16/10;border:0;border-radius:0;padding:0;width:100%;background:var(--soft);overflow:hidden;color:var(--dim)}
.cover img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
.cover time{position:absolute;bottom:6px;left:6px;background:#000b;color:#fff;border-radius:5px;font-size:12px;line-height:1.5;padding:0 6px;direction:ltr}
.cover i{position:absolute;bottom:0;right:0;height:3px;background:var(--brass)}
.info{padding:8px 10px 6px;display:flex;gap:4px;align-items:flex-start;flex:1}
.info div{flex:1;min-width:0}.info strong{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;font-size:14px;line-height:1.45;font-weight:600;overflow-wrap:anywhere}
.info small{color:var(--dim);font-size:12px}.info button{border:0;background:none;min-width:40px;padding:0;margin:-6px 0 0 -8px;font-size:20px}
.empty{text-align:center;color:var(--dim);padding:40px 16px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;margin-bottom:12px}
.panel p{margin:4px 0 10px}
.job strong{display:block;overflow-wrap:anywhere;font-size:15px}
.bar{height:6px;border-radius:3px;background:var(--soft);overflow:hidden;margin:10px 0 6px}.bar i{display:block;height:100%;background:var(--brass)}
.stats{display:flex;flex-wrap:wrap;gap:2px 14px;font-size:13px;color:var(--dim);font-variant-numeric:tabular-nums}
.acts{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}
.set{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:6px 0}
#gate{max-width:400px;margin:auto;padding:max(12vh,48px) 20px 40px}
#gate form,#gate .stack{display:flex;flex-direction:column;gap:10px;margin-top:16px}
#gate img{width:64px;height:64px;border-radius:15px;display:block;margin-bottom:14px}
code.key{display:block;direction:ltr;text-align:center;font:600 17px/2 ui-monospace,Menlo,monospace;background:var(--soft);border-radius:10px;padding:10px;user-select:all;-webkit-user-select:all;overflow-wrap:anywhere}
.check{display:flex;gap:10px;align-items:flex-start}.check input{width:22px;height:22px;min-height:0;flex:none;margin-top:2px;accent-color:var(--brass)}
dialog{border:1px solid var(--line);border-radius:18px;background:var(--card);color:var(--ink);width:min(440px,calc(100vw - 24px));padding:18px;max-height:86dvh;overflow:auto}
dialog::backdrop{background:#0009}
dialog .stack{display:flex;flex-direction:column;gap:8px;margin-top:12px}
dl{display:grid;grid-template-columns:auto 1fr;gap:4px 14px;margin:10px 0;font-size:14px}dt{color:var(--dim)}dd{margin:0;overflow-wrap:anywhere}
pre{direction:ltr;text-align:left;white-space:pre-wrap;overflow-wrap:anywhere;background:var(--soft);border-radius:10px;padding:10px;font-size:13px;user-select:all;-webkit-user-select:all}
#player{position:fixed;inset:0;background:#000;color:#fff;z-index:5;display:flex;flex-direction:column;padding:env(safe-area-inset-top) env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left)}
#player .top,#player .ctl{display:flex;gap:8px;align-items:center;padding:8px 12px}
#player .top strong{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:15px}
#player button,#player select{background:#1f2428;border-color:#3a4147;color:#fff}
#player video,#player img{flex:1;min-height:0;width:100%;object-fit:contain;background:#000}
#player .ctl{justify-content:center;flex-wrap:wrap;direction:ltr}
#toast{position:fixed;inset-inline:16px;bottom:calc(20px + env(safe-area-inset-bottom));margin:auto;width:fit-content;max-width:min(480px,calc(100% - 32px));background:var(--ink);color:var(--bg);border-radius:12px;padding:10px 16px;z-index:9;opacity:0;pointer-events:none;transition:opacity .2s}
#toast.on{opacity:1}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
`;var me=`import * as C from '/crypto.js';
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
const size = b => '\\u2066' + (b >= 1e9 ? nf.format(b / 1e9) + ' GB' : b >= 1e6 ? nf.format(b / 1e6) + ' MB' : nf.format((b || 0) / 1e3) + ' KB') + '\\u2069'; // isolated so units stay after the number in RTL
const clock = s => { s = Math.round(s || 0); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = String(s % 60).padStart(2, '0'); return h ? \`\${h}:\${String(m).padStart(2, '0')}:\${x}\` : \`\${m}:\${x}\`; };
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
async function saveMeta(f, patch) { Object.assign(f.meta, patch); f.sealed = await C.sealJSON(f.key, f.meta, f.id + ':meta'); await api('PUT', \`files/\${f.id}/meta\`, { meta: f.sealed }); }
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
  $('#folders').replaceChildren(chip('all', 'الكل'), chip('fav', 'المفضلة'), ...lib.folders.map(f => chip(f.id, f.name)), btn('+ مجلد', newFolder), ...(trash ? [chip('trash', \`المحذوفات (\${trash})\`)] : []));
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
  return el('li', { className: 'file' }, cover, el('div', { className: 'info' }, el('div', {}, el('strong', { dir: 'auto' }, (f.meta.fav ? '★ ' : '') + f.meta.name), el('small', {}, size(f.size) + (f.meta.h ? \` · \${Math.min(f.meta.w, f.meta.h)}p\` : ''))), el('button', { type: 'button', 'aria-label': 'خيارات ' + f.meta.name, onclick: () => menu(f) }, '⋯')));
}
async function thumb(f) {
  if (!thumbs.has(f.id)) try { const { data } = await api('GET', \`files/\${f.id}/thumb\`); thumbs.set(f.id, URL.createObjectURL(new Blob([await C.open(f.key, C.unb64(data), f.id + ':thumb')], { type: 'image/jpeg' }))); } catch { return null; }
  return thumbs.get(f.id);
}
const kind = f => { const t = f.meta.type || ''; return t.startsWith('video/') ? 'video' : t.startsWith('audio/') ? 'audio' : /^image\\/(jpeg|png|webp|gif|heic)$/.test(t) ? 'image' : t === 'application/pdf' ? 'pdf' : /\\.(mp4|mov|m4v|webm|mkv)$/i.test(f.meta.name) ? 'video' : 'file'; };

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
  const rows = [['الحجم', size(f.size)], ['المدة', m.dur && clock(m.dur)], ['الجودة', m.h && \`\${m.w}×\${m.h}\`], ['الصيغة', m.codec || m.type], ['المصدر', m.platform], ['الحساب', m.author], ['أضيف', day(f.created)]].filter(r => r[1]);
  modal(el('h2', { dir: 'auto' }, m.name), el('dl', {}, rows.flatMap(([a, b]) => [el('dt', {}, a), el('dd', { dir: 'auto' }, b)])), el('div', { className: 'stack' }, ...(f.trashed
    ? [act('استعادة', async () => { await api('POST', \`files/\${f.id}/restore\`); f.trashed = null; }, 'main'), btn('حذف نهائي', guard(async () => { if (!await sure('حذف نهائي؟', \`سيُحذف «\${m.name}» ولا يمكن استرجاعه.\`, 'حذف نهائي')) return; await api('DELETE', 'files/' + f.id); await refresh(); }), 'bad')]
    : [act('فتح', () => view(f), 'main'), act(m.fav ? 'إزالة من المفضلة' : 'إضافة إلى المفضلة', () => saveMeta(f, { fav: !m.fav })), btn('إعادة تسمية', guard(async () => { const n = await ask('إعادة تسمية', 'الاسم', m.name); if (n) { await saveMeta(f, { name: n }); render(); } })),
      btn('نقل إلى مجلد', () => modal(el('h2', {}, 'نقل إلى'), el('div', { className: 'stack' }, act('بلا مجلد', () => saveMeta(f, { folder: null })), ...lib.folders.map(x => act(x.name, () => saveMeta(f, { folder: x.id })))))),
      m.url && act('نسخ رابط المصدر', async () => { await navigator.clipboard.writeText(m.url); toast('نُسخ'); }), act('حفظ نسخة على الجهاز', () => save(f)),
      act('نقل إلى المحذوفات', async () => { await api('POST', \`files/\${f.id}/trash\`); f.trashed = Date.now(); toast('نُقل إلى المحذوفات. يبقى هناك حتى تحذفه بنفسك'); }, 'bad')].filter(Boolean))));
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
async function save(f) { await needSW(); location.href = \`/v/\${f.id}/save\`; }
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
async function putThumb(id, key, blob) { if (blob && blob.size < 200000) await api('PUT', \`files/\${id}/thumb\`, { data: C.b64(await C.seal(key, new Uint8Array(await blob.arrayBuffer()), id + ':thumb')) }); }
const grab = async (f, v) => { try { if (f.hasThumb || !v.videoWidth) return; f.hasThumb = 1; await putThumb(f.id, f.key, await frame(v)); } catch { f.hasThumb = 0; } };

// ---- links and jobs ----
const add = guard(async text => {
  const urls = [...new Set(text.match(/https?:\\/\\/[^\\s<>"']+/gi) || [])]; if (!urls.length) return;
  $('#url').value = ''; $('#pasteMsg').textContent = 'جارٍ الإضافة…';
  let r; try { r = await api('POST', 'jobs', { urls, quality: pref.get('quality', 'best') }); } catch (e) { $('#url').value = text; $('#pasteMsg').textContent = e.message; return; }
  const ok = r.results.filter(x => x.id), dup = r.results.filter(x => x.duplicate), bad = r.results.filter(x => x.error), say = [], go = ok.filter(x => x.engine === 'cloud' || info.online), hold = ok.length - go.length;
  if (go.length) say.push(go.length === 1 ? \`بدأ التحميل من \${go[0].platform}. يمكنك إغلاق الصفحة\` : \`بدأ \${go.length} تحميلات. يمكنك إغلاق الصفحة\`);
  if (hold) say.push(hold === 1 ? 'حُفظ الرابط ولم يبدأ التحميل: ينتظر ربط المحرك' : \`حُفظ \${hold} روابط ولم يبدأ تحميلها: تنتظر ربط المحرك\`);
  if (dup.length) say.push('موجود لديك مسبقاً، فلم يُكرر'); for (const b of bad) say.push(b.error);
  $('#pasteMsg').textContent = say.join('. ');
  if (dup.length) $('#pasteMsg').append(' ', btn('حمّله مجدداً', guard(async () => { await api('POST', 'jobs', { urls: dup.map(d => d.url), quality: pref.get('quality', 'best'), force: true }); $('#pasteMsg').textContent = ''; await refresh(); })));
  if (ok.length) { await refresh(); tab('jobs'); }
});
$('#url').addEventListener('paste', () => setTimeout(() => add($('#url').value), 0));
$('#url').addEventListener('input', e => { if (/^insertFromPaste|insertReplacementText/.test(e.inputType || '')) return; clearTimeout($('#url').t); $('#url').t = setTimeout(() => add($('#url').value), 1200); });
$('#url').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); add($('#url').value); } });
$('#paste').addEventListener('submit', e => { e.preventDefault(); add($('#url').value); });
$('#clip').addEventListener('click', async () => { try { const t = await navigator.clipboard.readText(); if (!/https?:\\/\\//i.test(t)) return toast('لا يوجد رابط في الحافظة'); add(t); } catch { $('#url').focus(); toast('اضغط مطولاً في الخانة ثم اختر لصق'); } });
const STATE = { queued: 'في الانتظار', running: 'يُحمَّل', waiting: 'ينتظر المحرك', paused: 'متوقف مؤقتاً', failed: 'فشل', done: 'اكتمل', cancelled: 'أُلغي' };
const PHASE = { resolve: 'يقرأ الرابط', download: 'يُحمَّل', merge: 'يدمج الصوت والصورة', upload: 'يُشفَّر ويُحفظ', retry: 'انقطع الاتصال، يعيد المحاولة' };
function renderJobs() {
  const live = jobs.filter(j => ![...['done', 'cancelled']].includes(j.state)), past = jobs.filter(j => ['done', 'cancelled'].includes(j.state)), n = jobs.filter(j => ACTIVE.includes(j.state)).length;
  $('#jobCount').textContent = n; $('#jobCount').hidden = !n; if ($('#jobs').hidden) return;
  const act = (j, a, t, cls) => btn(t, guard(async e => { e.target.disabled = true; await api('POST', \`jobs/\${j.id}/\${a}\`); await refresh(); }), cls);
  const one = j => {
    const f = files.find(x => x.id === j.id), pct = j.total ? Math.min(100, j.bytes / j.total * 100) : 0, run = j.state === 'running', i = el('i'); i.style.width = pct + '%';
    return el('article', { className: 'panel job' }, el('strong', { dir: 'auto' }, j.title || f?.meta.name || j.url || j.platform), 
      ['done', 'cancelled'].includes(j.state) ? null : el('div', { className: 'bar', role: 'progressbar', 'aria-valuenow': Math.round(pct) }, i),
      el('div', { className: 'stats' }, el('span', { className: j.state === 'failed' ? 'bad' : j.state === 'done' ? 'ok' : '' }, run ? PHASE[j.phase] || STATE.running : STATE[j.state]), el('span', {}, j.platform),
        run && j.total ? el('span', {}, nf.format(pct) + '%') : null, j.bytes ? el('span', {}, j.state === 'done' || !j.total ? size(j.bytes) : \`\${size(j.bytes)} من \${size(j.total)}\`) : null,
        run && j.speed ? el('span', {}, size(j.speed) + '/ث') : null, run && j.speed && j.total ? el('span', {}, 'باقٍ ' + clock((j.total - j.bytes) / j.speed)) : null, j.state === 'done' ? el('span', {}, day(j.updated)) : null),
      j.error ? el('p', { className: 'bad' }, j.error) : null,
      j.state === 'waiting' && !info.online ? el('p', { className: 'dim' }, \`روابط \${j.platform} تحتاج محرك Cobalt وyt-dlp، ولا يوجد محرك متصل الآن. الرابط محفوظ ويبدأ فور الاتصال. الربط من الإعدادات.\`) : null,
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
    const work = async () => { while (next < total && !stop) { const n = next++, data = await C.seal(key, new Uint8Array(await f.slice(n * C.CHUNK, (n + 1) * C.CHUNK).arrayBuffer()), \`\${id}:\${n}\`);
      for (let t = 0; ; t++) try { await api('PUT', \`files/\${id}/chunks/\${n}\`, data, true); break; } catch (e) { if (t > 5 || stop || (e.status && e.status < 500)) { stop = true; throw e; } await new Promise(r => setTimeout(r, 500 * 2 ** t)); }
      lastActive = Date.now(); label.textContent = Math.round(++done / total * 100) + '%'; i.style.width = done / total * 100 + '%'; } };
    await Promise.all([work(), work(), work()]); if (stop) throw new Error('أُلغي الرفع');
    await api('POST', \`files/\${id}/finish\`); if (pic) await putThumb(id, key, pic).catch(() => {});
  } catch (e) { await api('POST', \`files/\${id}/abort\`).catch(() => {}); throw e; } finally { row.remove(); }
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
  const cmd = \`git clone --depth 1 https://github.com/mjeed279/my-ai-chat && cd my-ai-chat/vault/runner && printf 'VAULT_URL=\${location.origin}\\\\nVAULT_TOKEN=\${r.token}\\\\n' > .env && chmod 600 .env && docker compose up -d --build\`;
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
`;var we=`// End-to-end crypto shared by the page, the Worker and the tests (WebCrypto only).
// The vault has one ECDH P-256 key pair. Anyone holding the PUBLIC key (the cloud engine, the
// runner) can seal a new file; only the owner's browser can open it, because the private key is
// stored encrypted under a master key that the password, recovery code or passkey unwraps.
const enc = new TextEncoder(), dec = new TextDecoder(), S = crypto.subtle;
export const CHUNK = 1048576;
export const OVERHEAD = 28; // 12-byte random IV + 16-byte GCM tag
export const random = n => crypto.getRandomValues(new Uint8Array(n));
export function b64(buf) {
  const u = new Uint8Array(buf); let s = '';
  for (let i = 0; i < u.length; i += 32768) s += String.fromCharCode(...u.subarray(i, i + 32768));
  return btoa(s);
}
export const unb64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
export const hex = buf => [...new Uint8Array(buf)].map(x => x.toString(16).padStart(2, '0')).join('');
export const sha256 = async d => hex(await S.digest('SHA-256', typeof d === 'string' ? enc.encode(d) : d));

const aesKey = (raw, use = ['encrypt', 'decrypt']) => S.importKey('raw', raw, 'AES-GCM', false, use);
export const fileKeyFromRaw = raw => aesKey(raw);
export async function seal(key, data, aad) {
  const iv = random(12);
  const ct = new Uint8Array(await S.encrypt({ name: 'AES-GCM', iv, additionalData: enc.encode(aad) }, key, data));
  const out = new Uint8Array(12 + ct.length); out.set(iv); out.set(ct, 12);
  return out;
}
export async function open(key, data, aad) {
  const u = new Uint8Array(data);
  return new Uint8Array(await S.decrypt({ name: 'AES-GCM', iv: u.subarray(0, 12), additionalData: enc.encode(aad) }, key, u.subarray(12)));
}
export const sealJSON = async (key, obj, aad) => b64(await seal(key, enc.encode(JSON.stringify(obj)), aad));
export const openJSON = async (key, s, aad) => JSON.parse(dec.decode(await open(key, unb64(s), aad)));

async function hkdf(ikm, salt, info) {
  const k = await S.importKey('raw', ikm, 'HKDF', false, ['deriveBits']);
  return new Uint8Array(await S.deriveBits({ name: 'HKDF', hash: 'SHA-256', salt, info: enc.encode(info) }, k, 256));
}
const EC = { name: 'ECDH', namedCurve: 'P-256' };
async function wrapKeyFor(privateKey, peerRaw, ephRaw) {
  const peer = await S.importKey('raw', peerRaw, EC, false, []);
  const shared = new Uint8Array(await S.deriveBits({ name: 'ECDH', public: peer }, privateKey, 256));
  return aesKey(await hkdf(shared, ephRaw, 'vault-file-key-v1'));
}
// Sealed file key: ephemeral public key (65) || iv (12) || ciphertext+tag (48)
export async function wrapFileKey(pubB64, raw) {
  const eph = await S.generateKey(EC, true, ['deriveBits']);
  const ephRaw = new Uint8Array(await S.exportKey('raw', eph.publicKey));
  const box = await seal(await wrapKeyFor(eph.privateKey, unb64(pubB64), ephRaw), raw, 'file-key');
  const out = new Uint8Array(65 + box.length); out.set(ephRaw); out.set(box, 65);
  return b64(out);
}
export async function unwrapFileKey(privateKey, wrapped) {
  const u = unb64(wrapped), ephRaw = u.slice(0, 65);
  return open(await wrapKeyFor(privateKey, ephRaw, ephRaw), u.subarray(65), 'file-key');
}

// ---- owner side: master key, unlock methods, private key ----
export const PBKDF2_ITER = 600000;
async function secretToKeys(secret, salt) { // two independent keys: one proves identity, one decrypts
  return { auth: b64(await hkdf(secret, salt, 'vault-auth-v1')), kek: await aesKey(await hkdf(secret, salt, 'vault-kek-v1')) };
}
export async function passwordKeys(password, saltB64, iter) {
  const salt = unb64(saltB64);
  const k = await S.importKey('raw', enc.encode(password.normalize('NFKC')), 'PBKDF2', false, ['deriveBits']);
  return secretToKeys(new Uint8Array(await S.deriveBits({ name: 'PBKDF2', hash: 'SHA-256', salt, iterations: iter }, k, 256)), salt);
}
const A32 = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';
export const newRecoveryCode = () => [...random(32)].map(x => A32[x & 31]).join('').match(/.{4}/g).join('-'); // 160 bits
export const recoveryKeys = (code, saltB64) =>
  secretToKeys(enc.encode(code.toUpperCase().replace(/[^A-Z0-9]/g, '')), unb64(saltB64));
export const prfKeys = (prfOutput, saltB64) => secretToKeys(new Uint8Array(prfOutput), unb64(saltB64));

export async function newVaultKeys() {
  const master = random(32), pair = await S.generateKey(EC, true, ['deriveBits']);
  const mk = await aesKey(master);
  return {
    master, pub: b64(await S.exportKey('raw', pair.publicKey)),
    priv: b64(await seal(mk, new Uint8Array(await S.exportKey('pkcs8', pair.privateKey)), 'private-key')),
  };
}
export const wrapMaster = async (kek, master) => b64(await seal(kek, master, 'master-key'));
export const unwrapMaster = (kek, s) => open(kek, unb64(s), 'master-key');
export async function openVault(master, privB64) {
  const mk = await aesKey(master);
  return { mk, priv: await S.importKey('pkcs8', await open(mk, unb64(privB64), 'private-key'), EC, false, ['deriveBits']) };
}
`;var ye=`// Streams a sealed file to <video>: fetches 1 MiB encrypted chunks on demand, decrypts in memory,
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
      const r = await fetch(\`/api/files/\${f.id}/chunks/\${i}\`, { headers: { 'x-vault': '1' }, cache: 'no-store' });
      if (r.status === 401) { info.clear(); hot.clear(); throw Object.assign(new Error('locked'), { stop: 1 }); }
      if (!r.ok) throw new Error('http ' + r.status);
      const d = new Uint8Array(await r.arrayBuffer());
      return new Uint8Array(await crypto.subtle.decrypt({ name: 'AES-GCM', iv: d.subarray(0, 12), additionalData: enc.encode(\`\${f.id}:\${i}\`) }, f.key, d.subarray(12)));
    } catch (e) { if (e.stop || t > 3) throw e; await new Promise(r => setTimeout(r, 400 * 2 ** t)); }
  }
}
const INLINE = /^(video|audio)\\/[\\w.+-]+$|^image\\/(jpeg|png|webp|gif|heic)$|^application\\/pdf$/; // never render HTML or SVG on this origin
async function serve(req, id, save) {
  const f = await fileInfo(id); if (!f) return new Response('locked', { status: 403 });
  const h = { 'accept-ranges': 'bytes', 'cache-control': 'no-store', 'x-content-type-options': 'nosniff', 'content-security-policy': "sandbox; default-src 'none'; img-src 'self'; media-src 'self'",
    'content-type': INLINE.test(f.type) ? f.type : 'application/octet-stream' };
  if (save || !INLINE.test(f.type)) delete h['content-security-policy'], h['content-disposition'] = \`attachment; filename*=UTF-8''\${encodeURIComponent(f.name)}\`;
  const m = /^bytes=(\\d*)-(\\d*)$/.exec(req.headers.get('range') || '');
  let a = 0, b = f.size - 1;
  if (m && (m[1] || m[2])) { if (m[1]) { a = +m[1]; if (m[2]) b = Math.min(b, +m[2]); } else a = Math.max(0, f.size - +m[2]); }
  if (a > b || a >= f.size) return new Response(null, { status: 416, headers: { 'content-range': \`bytes */\${f.size}\` } });
  let i = Math.floor(a / CHUNK), pos = a;
  const body = new ReadableStream({
    async pull(c) {
      try {
        const d = await chunk(f, i), s = i * CHUNK, part = d.slice(pos - s, Math.min(d.length, b + 1 - s));
        c.enqueue(part); pos += part.length; i++;
        if (pos > b) c.close(); else if (i * CHUNK < f.size) chunk(f, i).catch(() => {}); // one chunk of read-ahead
      } catch (e) { c.error(e); }
    },
  }, { highWaterMark: 0 });
  h['content-length'] = String(b - a + 1);
  if (m) h['content-range'] = \`bytes \${a}-\${b}/\${f.size}\`;
  return new Response(body, { status: m ? 206 : 200, headers: h });
}
self.addEventListener('fetch', e => {
  const m = /^\\/v\\/([0-9a-f]{32})(\\/save)?$/.exec(new URL(e.request.url).pathname);
  if (m) e.respondWith(serve(e.request, m[1], !!m[2]));
});
`;var ge=`{"id":"/","name":"Private Vault","short_name":"الخزنة","lang":"ar","dir":"rtl","start_url":"/","scope":"/","display":"standalone","background_color":"#12161a","theme_color":"#12161a","icons":[{"src":"/icon.png","sizes":"512x512","type":"image/png","purpose":"any"}]}
`;var be=ie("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");var O=800,ve=1e9,ze=4,ke=30*6e4,Ee=12*36e5,Q=5*6e4,p=()=>Date.now(),ee=()=>$(N(32)),U=class extends Error{constructor(e,t,a){super(t),this.status=e,this.extra=a}},c=(s,e,t)=>{throw new U(s,e,t)},z=s=>/^[0-9a-f]{32}$/.test(s||""),x=(s,e)=>typeof s=="string"&&s.length>0&&s.length<=e?s:c(400,"بيانات غير صالحة"),te=s=>Math.max(1,Math.ceil(s/k)),xe=class extends Ce{constructor(e,t){super(e,t),this.q=(a,...r)=>e.storage.sql.exec(a,...r).toArray(),this.q("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)"),this.q("CREATE TABLE IF NOT EXISTS methods(id TEXT PRIMARY KEY, kind TEXT, params TEXT, auth TEXT, wrapped TEXT, created INT)"),this.q("CREATE TABLE IF NOT EXISTS sessions(h TEXT PRIMARY KEY, created INT, seen INT)"),this.q("CREATE TABLE IF NOT EXISTS runners(id TEXT PRIMARY KEY, h TEXT, name TEXT, seen INT, info TEXT)"),this.q("CREATE TABLE IF NOT EXISTS tries(k TEXT PRIMARY KEY, n INT, until INT)"),this.q("CREATE TABLE IF NOT EXISTS files(id TEXT PRIMARY KEY, state TEXT, size INT, key TEXT, meta TEXT, thumb TEXT, dk TEXT, created INT, trashed INT)"),this.q(`CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, url TEXT, engine TEXT, platform TEXT, quality TEXT, state TEXT, phase TEXT, bytes INT, total INT,
      speed INT, shard INT, error TEXT, title TEXT, dk TEXT, item INT, created INT, updated INT, runner TEXT)`)}get(e){return this.q("SELECT v FROM kv WHERE k=?",e)[0]?.v}set(e,t){this.q("INSERT OR REPLACE INTO kv VALUES(?,?)",e,t)}store(e,t){return this.env.STORE.get(this.env.STORE.idFromName(e+":"+t))}limit(){return Math.min(Number(this.env.QUOTA_BYTES)||4.5*ve,4.8*ve)}used(){return this.q("SELECT CAST(COALESCE(SUM(size+?*(size/?+1)),0) AS INTEGER) s FROM files",X,k)[0].s}async call(e,...t){try{return await this[e](...t)??{}}catch(a){if(a instanceof U)return{error:a.message,status:a.status,extra:a.extra};if(a instanceof g)return{error:a.message,status:400};throw a}}state(){return{claimed:!!this.get("pub"),methods:this.q("SELECT id,kind,params FROM methods").map(e=>({id:e.id,kind:e.kind,params:JSON.parse(e.params)}))}}throttle(e,t,a){let r=this.q("SELECT * FROM tries WHERE k=?",e)[0];r&&r.until>p()?(r.n>=t&&c(429,"محاولات كثيرة. حاول بعد "+Math.ceil((r.until-p())/6e4)+" دقيقة"),this.q("UPDATE tries SET n=n+1 WHERE k=?",e)):this.q("INSERT OR REPLACE INTO tries VALUES(?,1,?)",e,p()+a)}async addMethodRow(e){["password","recovery","passkey"].includes(e?.kind)||c(400,"طريقة غير معروفة");let t=JSON.stringify(e.params||{});t.length>2e3&&c(400,"بيانات غير صالحة"),e.kind!=="passkey"?this.q("DELETE FROM methods WHERE kind=?",e.kind):this.q("SELECT id FROM methods WHERE kind='passkey'").length>=10&&c(400,"عدد مفاتيح المرور كبير");let a=$(N(16));return this.q("INSERT INTO methods VALUES(?,?,?,?,?,?)",a,e.kind,t,await L(x(e.auth,100)),x(e.wrapped,200),p()),a}async claim(e,t){this.throttle("claim:"+t,10,15*6e4);let a=await L(x(e.code,200));this.get("pub")&&c(409,"الخزنة مُعدّة مسبقاً"),(!this.env.SETUP_HASH||a!==this.env.SETUP_HASH)&&c(403,"رمز الإعداد غير صحيح"),(e.methods||[]).map(i=>i.kind).sort().join()!=="password,recovery"&&c(400,"يلزم كلمة مرور ورمز استعادة"),x(e.pub,100),x(e.priv,500);for(let i of e.methods)await this.addMethodRow(i);return this.set("dksalt",ee()),this.set("priv",e.priv),this.set("pub",e.pub),this.newSession()}async unlock(e,t){this.throttle("ip:"+t,6,15*6e4),this.throttle("all",1e3,60*6e4);let a=await L(x(e.auth,100)),r=this.q("SELECT * FROM methods WHERE id=?",String(e.method))[0];return(!r||r.auth!==a)&&c(401,"بيانات الفتح غير صحيحة"),this.q("DELETE FROM tries WHERE k IN (?,?)","ip:"+t,"all"),{...await this.newSession(),wrapped:r.wrapped,...this.keys()}}keys(){return{pub:this.get("pub"),priv:this.get("priv"),library:this.get("library")||null}}async newSession(){this.q("DELETE FROM sessions WHERE seen<? OR created<?",p()-ke,p()-Ee);let e=ee();return this.q("INSERT INTO sessions VALUES(?,?,?)",await L(e),p(),p()),{session:e}}async auth(e){let t=e&&await L(e),a=t&&this.q("SELECT * FROM sessions WHERE h=?",t)[0];return(!a||a.seen<p()-ke||a.created<p()-Ee)&&c(401,"الخزنة مقفلة"),p()-a.seen>6e4&&this.q("UPDATE sessions SET seen=? WHERE h=?",p(),t),t}async owner(e,t,...a){let r=await this.auth(e);return this["o_"+t](...a,r)}o_lock(e){this.q("DELETE FROM sessions WHERE h=?",e)}o_lockAll(){this.q("DELETE FROM sessions")}async o_method(e,t){let a=await this.addMethodRow(e);return e.kind!=="passkey"&&this.q("DELETE FROM sessions WHERE h<>?",t),{id:a}}o_unmethod(e){this.q("DELETE FROM methods WHERE id=? AND kind='passkey'",e)}o_library(e){this.set("library",x(e.data,2e5))}o_list(){let e=this.q("SELECT id,name,seen,info FROM runners");return{files:this.q("SELECT id,size,key,meta,thumb IS NOT NULL AS thumb,created,trashed FROM files WHERE state='ready' ORDER BY created DESC"),jobs:this.o_jobs().jobs,library:this.get("library")||null,runners:e,online:e.some(t=>t.seen>p()-Q),storage:{limit:this.limit(),used:this.used(),backend:"Cloudflare Durable Objects"}}}o_jobs(){return this.requeueStale(),{jobs:this.q("SELECT id,url,engine,platform,quality,state,phase,bytes,total,speed,error,title,created,updated FROM jobs ORDER BY created DESC LIMIT 300"),online:this.q("SELECT 1 FROM runners WHERE seen>?",p()-Q).length>0,used:this.used()}}o_thumb(e){return{data:this.q("SELECT thumb FROM files WHERE id=?",e)[0]?.thumb||null}}o_meta(e,t){this.q("UPDATE files SET meta=? WHERE id=?",x(t.meta,2e4),e)}o_setThumb(e,t){this.q("UPDATE files SET thumb=? WHERE id=?",x(t.data,4e5),e)}o_trash(e,t){this.q("UPDATE files SET trashed=? WHERE id=?",t?p():null,e)}async o_purge(e){let t=this.q("SELECT * FROM files WHERE id=? AND trashed IS NOT NULL",e)[0]||c(409,"انقل الملف إلى المحذوفات أولاً");await this.wipe(e,t.size),this.q("DELETE FROM files WHERE id=?",e),this.q("DELETE FROM jobs WHERE id=?",e)}async wipe(e,t){for(let a=0;a<=Math.floor((te(t||0)-1)/O);a++)await this.store(e,a).wipe()}reserve(e,t,a,r){(!Number.isSafeInteger(t)||t<0)&&c(400,"حجم غير صالح");let i=t+X*(t/k+1),l=this.limit()-this.used();i>l&&c(507,`المساحة لا تكفي: الملف ${(t/1e6).toFixed(0)}MB والمتبقي ${(Math.max(0,l)/1e6).toFixed(0)}MB. لم يُحذف شيء ولم تُحتسب أي رسوم`),this.q("INSERT INTO files VALUES(?,'partial',?,?,?,NULL,NULL,?,NULL)",e,t,a||"",r||"",p())}o_create(e){(!z(e.id)||this.q("SELECT 1 FROM files WHERE id=?",e.id).length)&&c(400,"معرّف غير صالح"),this.reserve(e.id,e.size,x(e.key,300),x(e.meta,2e4))}chunkSlot(e,t,a){let r=this.q("SELECT size,state FROM files WHERE id=?",e)[0];return(!r||a&&r.state!==a||!(t>=0&&t<te(r.size)))&&c(404,"غير موجود"),{shard:Math.floor(t/O),len:Math.min(k,r.size-t*k)+X}}o_readSlot(e,t){return this.chunkSlot(e,t,"ready")}o_writeSlot(e,t){return this.chunkSlot(e,t,"partial")}async verify(e){let t=this.q("SELECT size FROM files WHERE id=? AND state='partial'",e)[0]||c(404,"غير موجود"),a=te(t.size),r=0;for(let i=0;i*O<a;i++)r+=await this.store(e,i).count();r!==a&&c(409,`الملف ناقص: ${r} من ${a} جزءاً`)}async o_finish(e){await this.verify(e),this.q("UPDATE files SET state='ready' WHERE id=?",e)}async o_abort(e){let t=this.q("SELECT size FROM files WHERE id=? AND state='partial'",e)[0];t&&!this.q("SELECT 1 FROM jobs WHERE id=?",e).length&&(await this.wipe(e,t.size),this.q("DELETE FROM files WHERE id=?",e))}job(e){return this.q("SELECT * FROM jobs WHERE id=?",e)[0]}setJob(e,t){let a=Object.keys(t);this.q(`UPDATE jobs SET ${a.map(r=>r+"=?").join()},updated=? WHERE id=?`,...a.map(r=>t[r]??null),p(),e)}async addJob(e,t,a,r=0){let i=W(e,this.env.ALLOW_LOCAL==="1");["best","1080","720","480"].includes(t)||(t="best");let l=Z(i),E=await L(this.get("dksalt")+l.key)+":"+r;if(!a){let m=this.q("SELECT id,trashed FROM files WHERE dk=? AND state='ready'",E)[0];if(m)return{url:e,duplicate:m.id,trashed:!!m.trashed};let u=this.q("SELECT id FROM jobs WHERE dk=? AND state IN ('queued','running','paused','waiting')",E)[0];if(u)return{url:e,duplicate:u.id,active:!0}}let d=$(N(16));return this.q("INSERT INTO jobs VALUES(?,?,?,?,?,?,NULL,0,NULL,0,0,NULL,NULL,?,?,?,?,NULL)",d,i.href,l.engine,l.platform,t,l.engine==="cloud"?"queued":"waiting",E,r,p(),p()),await this.pump(),{id:d,platform:l.platform,engine:l.engine}}async o_add(e){(!Array.isArray(e.urls)||!e.urls.length||e.urls.length>50)&&c(400,"أرسل من رابط إلى 50 رابطاً");let t=[];for(let a of e.urls)try{t.push(await this.addJob(String(a).slice(0,4e3),e.quality,e.force===!0))}catch(r){if(!(r instanceof g))throw r;t.push({url:a,error:r.message})}return{results:t}}async pump(){let e=this.q("SELECT COUNT(*) c FROM jobs WHERE engine='cloud' AND state='running'")[0].c;for(let t of this.q("SELECT * FROM jobs WHERE engine='cloud' AND state='queued' ORDER BY created LIMIT ?",Math.max(0,ze-e)))this.setJob(t.id,{state:"running",phase:"resolve",error:null}),await this.store(t.id,t.shard).start({id:t.id,n:t.shard,url:t.url,quality:t.quality,item:t.item,pub:this.get("pub")})}async o_control(e,t){let a=this.job(e)||c(404,"غير موجود");t==="pause"&&["queued","running","waiting"].includes(a.state)?this.setJob(e,{state:"paused",speed:0}):t==="resume"&&["paused","failed"].includes(a.state)?(this.setJob(e,{state:a.engine==="cloud"?"queued":"waiting",error:null,runner:null}),await this.pump()):t==="cancel"&&a.state!=="done"?(this.setJob(e,{state:"cancelled",url:"",title:null,speed:0}),await this.wipe(e,Math.max(a.total||0,a.shard*O*k+1)),this.q("DELETE FROM files WHERE id=? AND state='partial'",e),await this.pump()):t==="forget"&&["done","cancelled"].includes(a.state)?this.q("DELETE FROM jobs WHERE id=?",e):c(409,"لا يمكن تنفيذ ذلك في حالة التحميل الحالية")}report(e,t){let a=this.job(e);if(!a)return{control:"cancelled"};if(a.state!=="running")return{control:a.state};let r={};t.phase&&(r.error=t.error?String(t.error).slice(0,500):null);for(let i of["phase","bytes","total","speed","shard","title"])t[i]!==void 0&&(r[i]=t[i]);return t.total&&!this.q("SELECT 1 FROM files WHERE id=?",e).length&&!t.estimate&&this.reserve(e,t.total),!t.total&&a.engine==="cloud"&&t.bytes>this.limit()-this.used()&&c(507,"امتلأت المساحة المجانية أثناء التحميل، فتوقف قبل تجاوز الحد"),this.setJob(e,r),{control:"running"}}async complete(e,t){let a=this.job(e);if(!a||a.state!=="running")return{control:a?.state||"cancelled"};this.q("SELECT 1 FROM files WHERE id=?",e).length||this.reserve(e,t.size),this.q("UPDATE files SET size=?,key=?,meta=?,thumb=?,dk=? WHERE id=?",t.size,x(t.key,300),x(t.meta,2e4),t.thumb||null,a.dk,e),await this.verify(e),this.q("UPDATE files SET state='ready' WHERE id=?",e),this.setJob(e,{state:"done",phase:null,bytes:t.size,total:t.size,speed:0,url:"",title:null,error:null});for(let r=1;r<Math.min(Number(t.items)||1,10);r++)a.item===0&&await this.addJob(a.url,a.quality,!1,r);await this.pump()}async failed(e,t,a){let r=this.job(e),i=String(t).slice(0,500);r?.state==="running"&&(a&&r.engine==="cloud"&&this.q("SELECT 1 FROM runners WHERE seen>0").length?(await this.wipe(e,Math.max(r.total||0,r.shard*O*k+1)),this.q("DELETE FROM files WHERE id=? AND state='partial'",e),this.setJob(e,{engine:"runner",state:"waiting",phase:null,bytes:0,total:null,shard:0,speed:0,error:"المحرك السحابي: "+i})):this.setJob(e,{state:"failed",error:i,speed:0})),await this.pump()}async o_runner(e){let t=$(N(8)),a=ee();return this.q("INSERT INTO runners VALUES(?,?,?,0,NULL)",t,await L(a),String(e.name||"runner").slice(0,40)),{id:t,token:a}}o_unrunner(e){this.q("DELETE FROM runners WHERE id=?",e)}requeueStale(){this.q("UPDATE jobs SET state='waiting',runner=NULL,speed=0 WHERE engine='runner' AND state='running' AND updated<?",p()-Q)}async runner(e,t,...a){let r=e&&this.q("SELECT * FROM runners WHERE h=?",await L(e))[0];return r||c(401,"runner token rejected"),p()-r.seen>3e4&&this.q("UPDATE runners SET seen=? WHERE id=?",p(),r.id),this["r_"+t](r,...a)}r_claim(e,t){this.requeueStale(),t?.info&&this.q("UPDATE runners SET info=? WHERE id=?",String(t.info).slice(0,200),e.id);let a=this.q("SELECT * FROM jobs WHERE engine='runner' AND state='waiting' ORDER BY created LIMIT 1")[0];return a?(this.setJob(a.id,{state:"running",phase:"resolve",runner:e.id,error:null}),{job:{id:a.id,url:a.url,quality:a.quality,item:a.item},pub:this.get("pub"),chunk:k,free:this.limit()-this.used()}):{job:null}}mine(e,t){let a=this.job(t);return a&&a.runner===e.id?a:null}r_progress(e,t,a){return this.mine(e,t)?this.report(t,{...a,estimate:!0}):{control:"cancelled"}}async r_begin(e,t,a){if(this.mine(e,t)?.state!=="running")return{control:this.mine(e,t)?.state||"cancelled"};let r=this.q("SELECT size FROM files WHERE id=?",t)[0];return r&&(await this.wipe(t,r.size),this.q("DELETE FROM files WHERE id=? AND state='partial'",t)),this.reserve(t,a.size),this.setJob(t,{phase:"upload",bytes:0,total:a.size}),{control:"running"}}r_writeSlot(e,t,a){let r=this.mine(e,t);return r?.state!=="running"&&c(409,r?.state||"cancelled"),this.chunkSlot(t,a,"partial")}r_complete(e,t,a){return this.mine(e,t)||c(409,"cancelled"),this.complete(t,a)}async r_fail(e,t,a){this.mine(e,t)&&await this.failed(t,a.error||"خطأ غير معروف")}},Te=s=>s instanceof g?s.message:/timed? ?out|abort/i.test(s.message)?"انتهت مهلة الاتصال بالمصدر":"انقطع الاتصال بالمصدر: "+String(s.message).slice(0,160),Se=class extends Ce{constructor(e,t){super(e,t),this.sql=e.storage.sql,this.sql.exec("CREATE TABLE IF NOT EXISTS chunks(i INTEGER PRIMARY KEY, d BLOB)")}vault(){return this.env.VAULT.get(this.env.VAULT.idFromName("owner"))}count(){return this.sql.exec("SELECT COUNT(*) c FROM chunks").one().c}async wipe(){this.gen=(this.gen||0)+1,await this.ctx.storage.deleteAlarm(),await this.ctx.storage.deleteAll(),this.sql.exec("CREATE TABLE IF NOT EXISTS chunks(i INTEGER PRIMARY KEY, d BLOB)")}async fetch(e){let t=new URL(e.url),a=Number(t.searchParams.get("i")),r=Number(t.searchParams.get("len"));if(e.method==="PUT"){let l=await e.arrayBuffer();return l.byteLength!==r?Response.json({error:"حجم الجزء غير صحيح"},{status:400}):(this.sql.exec("INSERT OR REPLACE INTO chunks VALUES(?,?)",a,l),Response.json({ok:!0}))}let i=this.sql.exec("SELECT d FROM chunks WHERE i=?",a).toArray()[0];return i?new Response(i.d,{headers:{"content-type":"application/octet-stream"}}):new Response(null,{status:404})}async start(e){let t=await this.ctx.storage.get("job");await this.ctx.storage.put("job",{...t||e,url:e.url,tries:0}),await this.ctx.storage.setAlarm(p())}async alarm(){let e=await this.ctx.storage.get("job");if(!e)return;let t=this.gen,a=this.count();try{await this.download(e,t)}catch(r){if(this.gen!==t)return;if(this.count()>a&&(e.tries=0),r instanceof g||++e.tries>7)return e.src=null,await this.ctx.storage.put("job",e),void await this.vault().failed(e.id,Te(r),!r.final);r.relink&&(e.src=null),await this.ctx.storage.put("job",e),await this.vault().report(e.id,{phase:"retry",speed:0,error:Te(r)}),await this.ctx.storage.setAlarm(p()+Math.min(12e4,1500*2**e.tries))}}async tell(e){let t=await this.vault().call("report",this.job.id,e);if(t.error)throw Object.assign(new g(t.error),{final:!0});return t.control==="running"}async download(e,t){this.job=e;let a=this.env.ALLOW_LOCAL==="1",r=e.id;if(!e.raw){let f=N(32);e.raw=K(f),e.key=await de(e.pub,f)}if(!e.src){let f=Z(W(e.url,a));e.src=f.platform==="TikTok"?await ue(e.url,e.quality,e.denied):{url:e.url,meta:{name:decodeURIComponent(new URL(e.url).pathname.split("/").pop()||"ملف").slice(0,120)}},e.src.meta.url=e.url,e.src.meta.platform=f.platform}if(await this.ctx.storage.put("job",e),!await this.tell({title:e.src.meta.name,shard:e.n}))return;let i=await oe(Y(e.raw)),l=e.n*O,E=l+O,d=l+this.count();if(d>=E)return this.handOff(e,{bytes:d*k});let m=d*k,u=new AbortController,T,S=()=>{clearTimeout(T),T=setTimeout(()=>u.abort(new Error("timeout")),3e4)};S();let w;try{let f=await J(e.src.url,{signal:u.signal,headers:{...e.src.headers,range:`bytes=${m}-`,...m&&e.etag?{"if-range":e.etag}:{}}},a);if([401,403,404,410].includes(f.status))throw await f.body?.cancel(),e.denied=(e.denied||0)+1,e.denied>2?new g(`المصدر رفض التحميل (${f.status}): الملف محذوف أو خاص أو يتطلب تسجيل دخول`):Object.assign(new Error("المصدر ردّ "+f.status),{relink:!0});let n=null,h=m;if(f.status===206){let A=/bytes (\d+)-\d+\/(\d+)/.exec(f.headers.get("content-range")||"");if(!A||+A[1]!==m)throw new g("المصدر أعاد نطاقاً خاطئاً");n=+A[2]}else if(f.status===200){if(m)throw await f.body?.cancel(),e.n?new g("المصدر لا يدعم استكمال الملفات الكبيرة"):(this.sql.exec("DELETE FROM chunks"),e.etag=null,e.restarts=(e.restarts||0)+1,e.restarts>3?new g("المصدر لا يدعم الاستكمال وانقطع عدة مرات"):new Error("إعادة البدء من أول الملف"));n=Number(f.headers.get("content-length"))||null}else throw await f.body?.cancel(),new Error("المصدر ردّ بالحالة "+f.status);let y=(f.headers.get("content-type")||"").split(";")[0].toLowerCase();if(/html|json|xml|^text\//.test(y))throw await f.body?.cancel(),new g("الرابط صفحة ويب وليس ملف وسائط مباشراً");if(e.total&&n&&e.total!==n)throw new g("تغيّر الملف في المصدر أثناء التحميل");e.total=n,e.src.meta.type||=y;let b=f.headers.get("etag");if(b&&!b.startsWith("W/")&&(e.etag=b),await this.ctx.storage.put("job",e),!await this.tell({phase:"download",bytes:m,...n?{total:n}:{}})){u.abort();return}w=f.body.getReader();let o=new Uint8Array(k),v=0,R=p(),j=h,P=!1,I=p(),ae=async()=>{let A=await F(i,o.subarray(0,v),`${r}:${d}`);if(this.gen!==t)throw new Error("cancelled");this.sql.exec("INSERT OR REPLACE INTO chunks VALUES(?,?)",d,A.buffer),d++,v=0};e:for(;;){let A=await w.read();if(S(),A.done){P=!0;break}let M=A.value;for(;M.length;){let _=Math.min(k-v,M.length);if(o.set(M.subarray(0,_),v),v+=_,h+=_,M=M.subarray(_),v===k&&(await ae(),d===E&&(M.length||n===null||h<n)))break e}let se=p()-R;if(se>2e3){if(!await this.tell({bytes:h,speed:Math.round((h-j)*1e3/se)})){w.cancel().catch(()=>{});return}if(R=p(),j=h,R-I>12*6e4)return w.cancel().catch(()=>{}),void await this.ctx.storage.setAlarm(p())}}if(!P)return w.cancel().catch(()=>{}),void await this.handOff(e,{bytes:h});if(n!==null&&h!==n)throw new Error(`وصل ${h} من ${n} بايت`);if((v||d===0)&&await ae(),!h)throw new g("الملف فارغ");let Le=await le(i,{...e.src.meta,size:h,added:p()},r+":meta"),Ae=await this.thumb(i,r,e.src.thumb),re=await this.vault().call("complete",r,{size:h,key:e.key,meta:Le,thumb:Ae});if(re.error)throw new g(re.error);await this.ctx.storage.delete("job")}finally{clearTimeout(T)}}async thumb(e,t,a){if(!a)return null;try{let r=await J(a),i=r.ok&&/^image\//.test(r.headers.get("content-type"))&&new Uint8Array(await r.arrayBuffer());return i&&i.length<25e4?K(await F(e,i,t+":thumb")):null}catch{return null}}async handOff(e,t){await this.tell(t)&&(await this.env.STORE.get(this.env.STORE.idFromName(e.id+":"+(e.n+1))).start({...e,n:e.n+1}),await this.vault().report(e.id,{shard:e.n+1}),await this.ctx.storage.delete("job"))}},G={"cache-control":"no-store","x-robots-tag":"noindex, nofollow, noarchive, nosnippet","referrer-policy":"no-referrer","x-content-type-options":"nosniff","x-frame-options":"DENY","strict-transport-security":"max-age=31536000","cross-origin-opener-policy":"same-origin","cross-origin-resource-policy":"same-origin","permissions-policy":"camera=(), microphone=(), geolocation=(), publickey-credentials-get=(self), publickey-credentials-create=(self)","content-security-policy":"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; media-src 'self' blob:; connect-src 'self'; worker-src 'self'; manifest-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'"},He={"/":[he,"text/html; charset=utf-8"],"/style.css":[fe,"text/css; charset=utf-8"],"/app.js":[me,"text/javascript; charset=utf-8"],"/crypto.js":[we,"text/javascript; charset=utf-8"],"/sw.js":[ye,"text/javascript; charset=utf-8"],"/manifest.webmanifest":[ge,"application/manifest+json"],"/icon.png":[be,"image/png"],"/robots.txt":[`User-agent: *
Disallow: /
`,"text/plain"]},H=(s,e=200,t={})=>Response.json(s,{status:e,headers:{...G,...t}}),B=s=>s.error?H({error:s.error,...s.extra},s.status||500):H(s),Re="__Host-vault",mt={async fetch(s,e){try{return await _e(s,e)}catch(t){return t instanceof U?H({error:t.message},t.status):(console.error(t.name),H({error:"خطأ داخلي مؤقت، أعد المحاولة"},500))}}};async function _e(s,e){let t=new URL(s.url),a=t.pathname,r=s.method;if(!a.startsWith("/api/")){let o=He[a];return!o||r!=="GET"&&r!=="HEAD"?new Response("Not found",{status:404,headers:G}):new Response(o[0],{headers:{...G,"content-type":o[1]}})}let i=e.VAULT.get(e.VAULT.idFromName("owner")),l=(...o)=>i.call(...o),E=s.headers.get("cf-connecting-ip")||"local",d=async()=>{Number(s.headers.get("content-length"))>1e6&&c(413,"الطلب كبير");try{let o=await s.json();return o&&typeof o=="object"?o:c(400,"طلب غير صالح")}catch(o){if(o instanceof U)throw o;c(400,"طلب غير صالح")}},m=async(o,v,R)=>{if(o.error)return B(o);let j=e.STORE.get(e.STORE.idFromName(v+":"+o.shard)),P=`https://store/?i=${R}&len=${o.len}`,I=r==="PUT"?await j.fetch(P,{method:"PUT",body:s.body}):await j.fetch(P);return new Response(I.body,{status:I.status,headers:{...G,"content-type":I.headers.get("content-type")||"text/plain"}})},u=a.split("/").slice(2);if(u[0]==="runner"){let o=(s.headers.get("authorization")||"").replace(/^Bearer /,""),v=async(...R)=>B(await l("runner",o,...R));if(r==="POST"&&u[1]==="claim")return v("claim",await d());if(z(u[1])||c(404,"Not found"),r==="PUT"&&/^\d{1,6}$/.test(u[2]))return m(await l("runner",o,"writeSlot",u[1],+u[2]),u[1],+u[2]);if(r==="POST"&&["progress","begin","complete","fail"].includes(u[2]))return v(u[2],u[1],await d());c(404,"Not found")}(s.headers.get("x-vault")!=="1"||s.headers.get("origin")&&s.headers.get("origin")!==t.origin||!["same-origin",null].includes(s.headers.get("sec-fetch-site")))&&c(403,"طلب مرفوض");let T=(o,v)=>({"set-cookie":`${Re}=${o}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=${v}`});if(u[0]==="state"&&r==="GET")return B(await l("state"));if((u[0]==="claim"||u[0]==="unlock")&&r==="POST"){let o=await l(u[0],await d(),E);if(o.error)return B(o);let{session:v,...R}=o;return H(R,200,T(v,43200))}let S=(s.headers.get("cookie")||"").match(new RegExp(Re+"=([0-9a-f]{64})"))?.[1]||"",w=async(...o)=>B(await l("owner",S,...o)),[f,n,h,y]=u,b=r+" "+f;if(b==="POST lock"){let o=await w(n==="all"?"lockAll":"lock");return o.headers.append("set-cookie",T("",0)["set-cookie"]),o}if(b==="GET list")return w("list");if(b==="GET jobs")return w("jobs");if(b==="POST jobs"&&!n)return w("add",await d());if(b==="POST jobs"&&z(n))return w("control",n,h);if(b==="PUT library")return w("library",await d());if(b==="POST methods")return w("method",await d());if(b==="DELETE methods"&&z(n))return w("unmethod",n);if(b==="POST runners")return w("runner",await d());if(b==="DELETE runners"&&n)return w("unrunner",n);if(f==="files"){if(r==="POST"&&!n)return w("create",await d());if(z(n)||c(404,"غير موجود"),h==="chunks"&&/^\d{1,6}$/.test(y)&&(r==="GET"||r==="PUT"))return m(await l("owner",S,r==="GET"?"readSlot":"writeSlot",n,+y),n,+y);if(r==="GET"&&h==="thumb")return w("thumb",n);if(r==="PUT"&&h==="thumb")return w("setThumb",n,await d());if(r==="PUT"&&h==="meta")return w("meta",n,await d());if(r==="POST"&&["finish","abort"].includes(h))return w(h,n);if(r==="POST"&&["trash","restore"].includes(h))return w("trash",n,h==="trash");if(r==="DELETE"&&!h)return w("purge",n)}c(404,"غير موجود")}export{Se as StoreDO,xe as VaultDO,mt as default};
