// Opens the site without a connection. Only this site's own pages and files are stored:
// requests to the API, GitHub or any other host never pass through here, and no answer or key is cached.
const VERSION="fbf0bf8b01",ASSETS=["./app.css?v=8ed1a0cf9b","./site-inspector.js?v=39108a9eb1","./app.js?v=fc0459498b"];
const PAGES=["./","./trading-pro.html","./hub.html","./motion-studio.html","./manifest.webmanifest","./icon.svg","./apple-touch-icon.png"];
const CACHE="myai-shell-"+VERSION;
const root=new URL("./",self.location),known=new Set(PAGES.map(p=>new URL(p,root).pathname));
addEventListener("install",e=>e.waitUntil((async()=>{
  const cache=await caches.open(CACHE);
  await cache.addAll([...PAGES,...ASSETS].map(u=>new Request(new URL(u,root),{cache:"reload"})));
  await skipWaiting();
})()));
addEventListener("activate",e=>e.waitUntil((async()=>{
  for(const k of await caches.keys())if(k.startsWith("myai-shell-")&&k!==CACHE)await caches.delete(k);
  await clients.claim();
})()));
// Pages come from the network first, so an update is never hidden. The key drops the query and fragment,
// which can carry a one-time sign-in link.
async function page(request,key){
  const cache=await caches.open(CACHE),saved=await cache.match(key);
  const live=fetch(request).then(async r=>{if(r.ok&&!r.redirected)await cache.put(key,r.clone());return r});
  if(!saved)return live;
  const wait=new Promise(done=>setTimeout(done,5000,saved));
  return Promise.race([live.catch(()=>saved),wait]);
}
// Files named by a content hash never change, so the stored copy is always right.
async function asset(request){
  const cache=await caches.open(CACHE),saved=await cache.match(request);
  if(saved)return saved;
  const r=await fetch(request);
  if(r.ok)await cache.put(request,r.clone());
  return r;
}
addEventListener("fetch",e=>{
  const u=new URL(e.request.url);
  if(e.request.method!=="GET"||u.origin!==root.origin||!u.pathname.startsWith(root.pathname))return;
  if(/^\?v=\w{10}$/.test(u.search)&&/\/(?:app\.(?:js|css)|site-inspector\.js)$/.test(u.pathname))return e.respondWith(asset(e.request));
  const path=u.pathname.replace(/\/index\.html$/,"/");
  if(known.has(path))e.respondWith(page(e.request,root.origin+path));
});
