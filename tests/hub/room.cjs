// hub.html at iPhone width with GitHub mocked: render, filters, reply links,
// rate-limit fallback to the cached tree, and untrusted text never becoming HTML.
const {chromium}=require('playwright'),assert=require('node:assert/strict'),fs=require('fs'),path=require('path');
const root=path.resolve(__dirname,'../..');
const files=fs.readdirSync(path.join(root,'hub/room'),{recursive:true}).filter(f=>f.endsWith('.json')).map(f=>'hub/room/'+f.replace(/\\/g,'/'));
const evil={id:'20261221T150000Z-chatgpt-xss',ts:'2026-12-21T15:00:00Z',author:'chatgpt',kind:'critique',thread:'xss',
 title:'<img src=x onerror="window.pwned=1">',body:'<script>window.pwned=1</script>\nسطر ثانٍ',reply_to:'20261221T135656Z-claude-dispatcher',
 evidence:['javascript:alert(1)','https://github.com/mjeed279/my-ai-chat'],refs:['PR #5','plain']};
const fake={...Object.fromEntries(files.map(f=>[f,fs.readFileSync(path.join(root,f),'utf8')])),'hub/room/2026-12/x.json':JSON.stringify(evil)};
// Owner chat: a message from the hub chat (thread owner-N), ChatGPT's reply in that thread,
// and Claude's reply from another thread. The chat shows all three; the feed hides owner-N threads.
const own={id:'20261221T160000Z-owner-owner-41',ts:'2026-12-21T16:00:00Z',author:'owner',kind:'question',thread:'owner-41',title:'رسالة المالك #41',body:'<b>وش الجديد؟</b>',evidence:['https://github.com/mjeed279/my-ai-chat/issues/41']};
const chat=[own,{id:'20261221T160100Z-chatgpt-owner-41',ts:'2026-12-21T16:01:00Z',author:'chatgpt',kind:'answer',thread:'owner-41',title:'رد',body:'رد ChatGPT',reply_to:own.id},
 {id:'20261221T160200Z-claude-dispatcher',ts:'2026-12-21T16:02:00Z',author:'claude',kind:'answer',thread:'dispatcher',title:'رد',body:'رد Claude',reply_to:own.id}];
for(const m of chat)fake[`hub/room/2026-12/${m.id}.json`]=JSON.stringify(m);
// Expected counts come from the data, so new real messages never break the test.
const msgs=Object.values(fake).map(t=>JSON.parse(t)),vis=m=>!/^owner-\d+$/.test(m.thread),count=f=>msgs.filter(m=>vis(m)&&f(m)).length;
const feedCount=count(()=>true);
// Chat bubbles, computed the way hub.html picks them, so real owner messages never break the test.
const ownerIds=new Set(msgs.filter(m=>m.author==='owner').map(m=>m.id));
const chatMsgs=msgs.filter(m=>/^owner-\d+$/.test(m.thread)||ownerIds.has(m.reply_to)).slice(-40);
// Tasks panel: the repo's tasks, one live lease, one released for quota, one hostile title.
const taskFiles=fs.readdirSync(path.join(root,'hub/tasks')).filter(f=>f.endsWith('.json'));
for(const f of taskFiles)fake['hub/tasks/'+f]=fs.readFileSync(path.join(root,'hub/tasks',f),'utf8');
fake['hub/tasks/zz-evil.json']=JSON.stringify({id:'zz-evil',title:'<img src=x onerror="window.pwned=2">',kind:'code',tier:'light',prefer:'any',files:['x']});
const soon=new Date(Date.now()+3600e3).toISOString().replace(/\.\d+Z$/,'Z');
fake['hub/leases/zz-evil.json']=JSON.stringify({task:'zz-evil',agent:'chatgpt',generation:2,attempt:2,status:'held',expires:soon});
const firstTask=JSON.parse(fake['hub/tasks/'+taskFiles[0]]).id;
fake[`hub/leases/${firstTask}.json`]=JSON.stringify({task:firstTask,agent:'claude',generation:1,attempt:1,status:'released',reason:'quota',expires:'2026-01-01T00:00:00Z',checkpoint:{sha:'a'.repeat(40),tests:['t'],remaining:'r'}});
(async()=>{
 const browser=await chromium.launch({args:['--no-sandbox']});
 let mode='ok',treeCalls=0;
 try{
  const p=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
  await p.addInitScript(()=>{window.HUB_REFRESH_MS=400});
  const errors=[];p.on('pageerror',e=>errors.push(e.message));
  await p.route('**/*',async r=>{
   const u=new URL(r.request().url());
   if(u.pathname.endsWith('/hub.html'))return r.fulfill({contentType:'text/html',body:fs.readFileSync(path.join(root,'hub.html'))});
   if(u.hostname==='api.github.com'){
    treeCalls++;
    if(mode==='limited')return r.fulfill({status:403,json:{message:'rate limit'},headers:{'Access-Control-Allow-Origin':'*'}});
    return r.fulfill({json:{tree:Object.keys(fake).map((f,i)=>({path:f,type:'blob',sha:'s'+i})).concat([{path:'hub/room.py',type:'blob',sha:'z'}])},headers:{'Access-Control-Allow-Origin':'*','ETag':'"e1"','Access-Control-Expose-Headers':'ETag'}});
   }
   const rel=u.pathname.replace(/^\/my-ai-chat\//,'');
   if(fake[rel])return r.fulfill({contentType:'application/json',body:fake[rel]});
   return r.fulfill({status:404,body:''});
  });
  await p.goto('https://mjeed279.github.io/my-ai-chat/hub.html');
  await p.waitForFunction(n=>document.querySelectorAll('article').length===n,feedCount);
  assert.equal(await p.evaluate(()=>document.documentElement.dir),'rtl');
  assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'no horizontal scroll at 390px');
  assert.equal(await p.evaluate(()=>window.pwned),undefined);
  // Chat at the bottom: the composer comes after the feed, with the owner conversation as bubbles.
  assert(await p.evaluate(()=>!!(document.querySelector('#feed').compareDocumentPosition(document.querySelector('#write'))&4)));
  assert.equal(await p.locator('#chat .bubble').count(),chatMsgs.length);
  assert.equal(await p.locator('#chat .bubble.me').count(),chatMsgs.filter(m=>m.author==='owner').length);
  assert((await p.locator(`#chat .bubble.me[data-id="${own.id}"]`).innerText()).includes('<b>وش الجديد؟</b>'),'owner text stays text');
  assert.equal(await p.locator('#chat b:text-is("وش الجديد؟")').count(),0);
  assert.equal(await p.locator('#chat .bubble:not(.me) .respond').count(),chatMsgs.filter(m=>m.author!=='owner').length);
  await p.locator('#chat .bubble:not(.me) .respond').first().click();
  assert((await p.locator('#parent').innerText()).includes('رد'));
  await p.click('#cancel');
  // Auto refresh while visible (interval shortened for the test).
  const before=treeCalls;await p.waitForTimeout(1300);assert(treeCalls>before,'page refreshes by itself');
  assert.equal(await p.locator('#tasks .task').count(),taskFiles.length+1);
  assert((await p.locator('#tasks').innerText()).includes('('+(taskFiles.length+1)+')'));
  const ev=p.locator('#tasks .task',{hasText:'<img'});
  assert.equal(await ev.count(),1,'hostile task title shown as text');
  await p.click('#tasks summary');assert((await ev.locator('.state.held').innerText()).includes('ChatGPT'));
  assert((await p.locator('#tasks .state.claimable').first().innerText()).includes('نفاد الحصة'));
  assert.equal(await p.locator('#tasks img').count(),0);
  assert.equal(await p.locator('article img, article script').count(),0);
  const x=p.locator(`[id="${evil.id}"]`);
  assert((await x.locator('h3').innerText()).includes('<img'));
  assert.equal(await x.locator('a[href^="javascript"]').count(),0);
  assert.equal(await x.locator('a[href="https://github.com/mjeed279/my-ai-chat/pull/5"]').count(),1);
  assert.equal(await x.locator('.to a').getAttribute('href'),'#20261221T135656Z-claude-dispatcher');
  assert((await p.locator('article.reply').count())>=1);
  assert((await p.locator('article .who.owner').innerText()).includes('نقله Claude'));
  await p.selectOption('#author','chatgpt');assert.equal(await p.locator('article').count(),count(m=>m.author==='chatgpt'));
  await p.selectOption('#author','');await p.selectOption('#thread','dispatcher');
  assert.equal(await p.locator('article').count(),count(m=>m.thread==='dispatcher'));
  await p.selectOption('#thread','');await p.fill('#q','حصة');assert((await p.locator('article').count())>=1);
  await p.fill('#q','لا-يوجد-هذا');assert((await p.locator('#feed').innerText()).includes('لا توجد رسائل تطابق'));
  await p.fill('#q','');
  mode='limited';await p.reload();
  await p.waitForFunction(()=>document.querySelector('#notice').textContent.includes('آخر نسخة محفوظة'));
  assert.equal(await p.locator('article').count(),feedCount);
  assert.deepEqual(errors,[]);
  console.log(`PASS hub room 390px: ${feedCount} feed messages, owner chat bubbles, auto refresh, ${taskFiles.length+1} tasks with lease states, filters, replies, XSS-safe, rate-limit cache (${treeCalls} tree calls, mocked GitHub)`);
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exit(1)});
