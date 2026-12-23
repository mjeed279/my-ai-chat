// The site opens and shows saved chats with no connection; sending waits; nothing but our own files is stored.
const {chromium}=require('playwright'),assert=require('node:assert/strict'),fs=require('fs'),http=require('http'),path=require('path');
const types={html:'text/html',js:'text/javascript',css:'text/css',svg:'image/svg+xml',png:'image/png',webmanifest:'application/json'};
const server=http.createServer((q,s)=>{
 let f=decodeURIComponent(new URL(q.url,'http://x').pathname).replace(/^\/my-ai-chat\//,'')||'index.html';
 if(f.includes('..')||!fs.existsSync(f)||fs.statSync(f).isDirectory()){s.writeHead(404);return s.end()}
 s.writeHead(200,{'Content-Type':types[f.split('.').pop()]||'text/plain'});s.end(fs.readFileSync(f));
});
(async()=>{
 await new Promise(r=>server.listen(0,'127.0.0.1',r));
 const url='http://127.0.0.1:'+server.address().port+'/my-ai-chat/',browser=await chromium.launch({args:['--no-sandbox']});
 try{
  const c=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true}),p=await c.newPage();
  const errors=[];p.on('pageerror',e=>errors.push(e.message));p.setDefaultTimeout(8000);
  let api=0,offline=false;
  await c.route(/workers\.dev/,r=>{if(offline)return r.abort('internetdisconnected');api++;return r.fulfill({json:{configured:true,authenticated:false},headers:{'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'*'}})});
  await p.goto(url+'?secret=1#trust='+'a'.repeat(64));
  await p.evaluate(()=>navigator.serviceWorker.ready);
  await p.waitForFunction(()=>navigator.serviceWorker.controller);
  await p.evaluate(()=>{localStorage.setItem('myai_unlid_chats_v1',JSON.stringify([{id:'a',title:'محفوظة',messages:[{role:'user',content:'سؤال قديم'},{role:'assistant',content:'جواب قديم'}]}]));localStorage.setItem('myai_unlid_active_v1','a')});
  const keys=await p.evaluate(async()=>{const o=[];for(const k of await caches.keys())for(const r of await (await caches.open(k)).keys())o.push(r.url);return o});
  assert(keys.length>=9&&keys.every(k=>k.startsWith(url)&&!/secret|trust|\/api\//.test(k)),keys.join('\n'));
  offline=true;await c.setOffline(true);const before=api;
  await p.goto(url);
  await p.waitForSelector('#offlineNote:visible');
  assert((await p.locator('#messages').innerText()).includes('جواب قديم'));
  await p.fill('#prompt','رسالة تنتظر');await p.click('#send');
  assert.equal(await p.inputValue('#prompt'),'رسالة تنتظر');assert((await p.locator('#status').innerText()).includes('بدون إنترنت'));
  assert.equal(await p.locator('.msg.user').count(),1);
  await p.goto(url+'trading-pro.html');assert((await p.locator('h1').innerText()).includes('مختبر التداول'));
  await p.goto(url);await p.waitForSelector('#offlineNote:visible');await p.waitForTimeout(1500);offline=false;await c.setOffline(false);
  await p.waitForSelector('#offlineNote',{state:'hidden'});await p.waitForSelector('#accessDialog[open]');
  assert(api>before);assert.deepEqual(errors,[]);
  // Settings: five tabs, tools one tap deeper, memory beside personal, no sideways scroll.
  await p.click('#closeAccess');await p.click('#settings');
  assert.equal(await p.locator('.settings-tabs button').count(),5);
  for(const t of ['general','models','personal','monitor','tools']){
   await p.click('.settings-tabs [data-tab='+t+']');assert(await p.locator('#panel-'+t).isVisible());
   assert(await p.evaluate(()=>{const d=document.querySelector('#settingsDialog');return d.scrollWidth<=d.clientWidth+1}),'overflow '+t);
   if(t==='personal')assert(await p.locator('#memoryUnlock').isVisible());
   if(process.env.SHOTS)await p.screenshot({path:path.join(process.env.SHOTS,t+'.png')});
  }
  for(const t of ['agents','live','colab']){await p.click('.settings-tabs [data-tab=tools]');await p.click('#panel-tools [data-tab='+t+']');assert(await p.locator('#panel-'+t).isVisible());assert(await p.locator('.settings-tabs [data-tab=tools].active').count())}
  await p.click('.settings-tabs [data-tab=tools]');await p.click('#wtOpen');await p.click('#wtBack');assert(await p.locator('#panel-tools').isVisible());
  console.log('PASS offline open, saved chats, waiting draft, own files only, reconnect, settings layout');
 }finally{await browser.close();server.close()}
})().catch(e=>{console.error(e);process.exit(1)});
