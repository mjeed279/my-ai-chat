// Run from repo root. No requests leave Chromium.
const {chromium}=require('playwright'), assert=require('node:assert/strict'),fs=require('fs');
(async()=>{
 const browser=await chromium.launch({args:['--no-sandbox']});
 try{
  const p=await browser.newPage({viewport:{width:375,height:812},isMobile:true,hasTouch:true});
  const root='https://mjeed279.github.io/my-ai-chat/',id='20260101T110000Z-claude-room';
  const msg={id,author:'claude',ts:'2026-01-01T11:00:00Z',thread:'room',kind:'idea',title:'عنوان',body:'نص'};
  const row={user:{id:206410576},number:34,title:'[Hub] رسالة للغرفة',body:'<img src=x>'};
  await p.addInitScript(()=>window.open=u=>window.opened=u);
  await p.route('**/*',r=>{
   const path=new URL(r.request().url()).pathname;
   if(path.endsWith('hub.html'))return r.fulfill({contentType:'text/html',body:fs.readFileSync('hub.html')});
   const json=path.endsWith('/issues')?[row,{...row,user:{id:5},body:'other'}]:path.endsWith('/main')?
    {tree:[{type:'blob',path:'hub/room/2026-01/'+id+'.json',sha:'abc'}]}:msg;
   return r.fulfill({json,headers:{'Access-Control-Allow-Origin':'*'}});
  });
  await p.goto(root+'hub.html');
  await p.waitForSelector('#inbox a',{timeout:5000});
  assert.equal(await p.locator('#inbox a').count(),1);
  assert.equal(await p.locator('#inbox img').count(),0);
  assert(await p.locator('#prepare').isDisabled());
  await p.fill('#draft','1234567890');
  await p.click('#prepare');
  assert.equal(await p.evaluate(()=>window.opened),undefined);
  await p.click('.respond');
  const body='هلا & #؟\nأحتاج مراجعة';
  await p.fill('#draft',body);
  await p.click('#prepare');
  const u=new URL(await p.evaluate(()=>window.opened));
  assert.equal(u.origin+u.pathname,'https://github.com/mjeed279/my-ai-chat/issues/new');
  assert.equal(u.searchParams.get('body'),body+'\n\n<!-- reply:'+id+' -->');
  assert.equal(u.searchParams.get('title'),row.title);
  await p.click('#cancel');await p.click('#prepare');
  assert.equal(new URL(await p.evaluate(()=>window.opened)).searchParams.get('body'),body);
  assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  console.log('PASS composer mobile, verified queue, encoded reply, cancel, secret guard');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
