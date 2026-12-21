// hub.html at iPhone width with GitHub mocked: render, filters, reply links,
// rate-limit fallback to the cached tree, and untrusted text never becoming HTML.
const {chromium}=require('playwright'),assert=require('node:assert/strict'),fs=require('fs'),path=require('path');
const root=path.resolve(__dirname,'../..');
const files=fs.readdirSync(path.join(root,'hub/room'),{recursive:true}).filter(f=>f.endsWith('.json')).map(f=>'hub/room/'+f.replace(/\\/g,'/'));
const evil={id:'20261221T150000Z-chatgpt-xss',ts:'2026-12-21T15:00:00Z',author:'chatgpt',kind:'critique',thread:'xss',
 title:'<img src=x onerror="window.pwned=1">',body:'<script>window.pwned=1</script>\nسطر ثانٍ',reply_to:'20261221T135656Z-claude-dispatcher',
 evidence:['javascript:alert(1)','https://github.com/mjeed279/my-ai-chat'],refs:['PR #5','plain']};
const fake={...Object.fromEntries(files.map(f=>[f,fs.readFileSync(path.join(root,f),'utf8')])),'hub/room/2026-12/x.json':JSON.stringify(evil)};
// Expected counts come from the data, so new real messages never break the test.
const msgs=Object.values(fake).map(t=>JSON.parse(t)),count=f=>msgs.filter(f).length;
(async()=>{
 const browser=await chromium.launch({args:['--no-sandbox']});
 let mode='ok',treeCalls=0;
 try{
  const p=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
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
  await p.waitForFunction(n=>document.querySelectorAll('article').length===n,files.length+1);
  assert.equal(await p.evaluate(()=>document.documentElement.dir),'rtl');
  assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'no horizontal scroll at 390px');
  assert.equal(await p.evaluate(()=>window.pwned),undefined);
  assert.equal(await p.locator('article img, article script').count(),0);
  const x=p.locator(`[id="${evil.id}"]`);
  assert((await x.locator('h3').innerText()).includes('<img'));
  assert.equal(await x.locator('a[href^="javascript"]').count(),0);
  assert.equal(await x.locator('a[href="https://github.com/mjeed279/my-ai-chat/pull/5"]').count(),1);
  assert.equal(await x.locator('.to a').getAttribute('href'),'#20261221T135656Z-claude-dispatcher');
  assert((await p.locator('article.reply').count())>=1);
  assert((await p.locator('.who.owner').innerText()).includes('نقله Claude'));
  await p.selectOption('#author','chatgpt');assert.equal(await p.locator('article').count(),count(m=>m.author==='chatgpt'));
  await p.selectOption('#author','');await p.selectOption('#thread','dispatcher');
  assert.equal(await p.locator('article').count(),count(m=>m.thread==='dispatcher'));
  await p.selectOption('#thread','');await p.fill('#q','حصة');assert((await p.locator('article').count())>=1);
  await p.fill('#q','لا-يوجد-هذا');assert((await p.locator('#feed').innerText()).includes('لا توجد رسائل تطابق'));
  await p.fill('#q','');
  mode='limited';await p.reload();
  await p.waitForFunction(()=>document.querySelector('#notice').textContent.includes('آخر نسخة محفوظة'));
  assert.equal(await p.locator('article').count(),files.length+1);
  assert.deepEqual(errors,[]);
  console.log(`PASS hub room 390px: ${files.length+1} messages, filters, replies, XSS-safe, rate-limit cache (${treeCalls} tree calls, mocked GitHub)`);
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exit(1)});
