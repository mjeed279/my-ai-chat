// trading-pro.html with synthetic state files only (review items T1 and T2).
// T1: a full state file: ledger, events with prior_forecasts, monitor, several sessions,
//     switching account and session, and hostile strings staying text.
// T2: read race: a slower earlier read never replaces a newer file, and Clear wins over it.
const {chromium}=require('playwright'),assert=require('node:assert/strict'),fs=require('fs'),path=require('path');
const root=path.resolve(__dirname,'..');
const roles=['المدير','المحلل الفني','محلل الأخبار','المحلل الاقتصادي','مراقب السيولة','المحلل الإحصائي','مدير المخاطر','المدقق','الباحث','محلل التنفيذ','مسؤول التعلم','المراجع المستقل'];
const evil='<img src=x onerror="window.pwned=1">';
function state(asof,bump=0){
 const tot=d=>Array.from({length:16},(_,i)=>i===15?10000:10000+i*d+bump);
 const dates=['2026-01-02','2026-01-05',asof];
 const desk=dates.map((date,j)=>({date,totals:tot(j+1),roles:Object.fromEntries(roles.map(k=>[k,`${k} ${date}`+(j===2&&k==='المدقق'?evil:'')])),
  pred:{ridge:[.51,.52,.53,.54],forest:[.6,.4,.5,.55]},
  ...(j===2?{monitor:{ridge:.55,forest:.6},observation_months_complete:false}:{}),
  events:j===0?[]:[{book:1,symbol:'SPY',reason:'دخول '+j,rule:'قاعدة '+evil,context:{prior_close:100+j,ma5:101.25,ma20:99.5,volatility:.18},
   net:j===2?null:12.5,review:'مراجعة '+j,prior_forecasts:j===1?{ridge:.57}:{}},
   {book:3,symbol:'QQQ',reason:'خروج',rule:'قاعدة ب',context:{prior_close:400,ma5:401,ma20:390,volatility:.25},net:-3.2,review:'مراجعة ب',prior_forecasts:{}}]}));
 return {asof,totals:tot(3),fit_until:'2025-12-31',rows:[[],[],[]],desk,
  ledger:[['2026-01-05',1,'SPY',10,500.5,0.25],['2026-01-06',1,'SPY',-10,505,0.5],['2026-01-05',3,'QQQ',4,400,0.125]]};
}
(async()=>{
 const browser=await chromium.launch({args:['--no-sandbox']});
 try{
  const p=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
  const errors=[];p.on('pageerror',e=>errors.push(e.message));p.setDefaultTimeout(4000);
  // T2 needs a slow read: files named slow-*.json resolve their text() after 600 ms.
  await p.addInitScript(()=>{const t=File.prototype.text;File.prototype.text=function(){const r=t.call(this);
   return this.name.startsWith('slow')?r.then(x=>new Promise(ok=>setTimeout(()=>ok(x),600))):r}});
  await p.route('**/*',r=>{const u=r.request().url();
   if(u.includes('/trading-pro.html'))return r.fulfill({contentType:'text/html',body:fs.readFileSync(path.join(root,'trading-pro.html'))});
   return r.abort()});
  await p.goto('https://mjeed279.github.io/my-ai-chat/trading-pro.html');
  const put=(name,obj)=>p.setInputFiles('#file',{name,mimeType:'application/json',buffer:Buffer.from(typeof obj==='string'?obj:JSON.stringify(obj))});
  const panel=()=>p.locator('#personal > div').first();
  // ---- T1
  await put('state.json',state('2026-01-06'));
  await p.waitForSelector('#personal select');
  assert((await p.innerText('#personal b')).includes('3 جلسة'));
  assert.equal(await p.inputValue('#personal select >> nth=0'),'1');
  let txt=await panel().innerText();
  assert(txt.includes('الأوامر 2')&&txt.includes('تكلفة التنفيذ 0.75'),'book 1: two orders, fees summed');
  assert.equal(await panel().locator('table').first().locator('tr').count(),3,'header + 2 trades');
  assert.equal(await panel().locator('details').count(),2,'book 1 events from two sessions');
  await panel().locator('details').nth(1).locator('summary').click();
  assert((await panel().locator('details').nth(1).innerText()).includes('57.0%'),'prior_forecasts table');
  await panel().locator('details').first().locator('summary').click();
  assert((await panel().locator('details').first().innerText()).includes('مركز مفتوح يوم التنفيذ'),'open position has no net');
  await p.selectOption('#personal select >> nth=0','3');
  txt=await panel().innerText();
  assert(txt.includes('الأوامر 1')&&txt.includes('0.13'),'switching account changes the ledger view');
  assert.equal(await panel().locator('details').count(),2,'book 3 events');
  await p.selectOption('#personal select >> nth=0','5');
  assert.equal(await panel().locator('details').count(),0,'account with no events');
  assert((await panel().innerText()).includes('الأوامر 0'));
  const rev=p.locator('#personal > div').last();
  assert((await rev.innerText()).includes('دقة آخر 20 تقييمًا'),'monitor shown on the last session');
  await p.selectOption('#personal select >> nth=1','0');
  assert(!(await rev.innerText()).includes('دقة آخر 20'),'earlier session has no monitor');
  await rev.locator('details').first().locator('summary').click();
  assert((await rev.innerText()).includes('المدير 2026-01-02'));
  await p.selectOption('#personal select >> nth=1','2');
  await rev.locator('details').nth(7).locator('summary').click();
  assert((await rev.locator('details').nth(7).innerText()).includes('<img'),'hostile role text stays text');
  assert.equal(await p.locator('#personal img').count(),0);
  assert.equal(await p.evaluate(()=>window.pwned),undefined);
  assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'no horizontal scroll at 390px');
  // invalid states are refused and clear the panel
  for(const bad of [{...state('2026-01-06'),asof:'2026-02-01'},{...state('2026-01-06'),totals:Array(16).fill(1)},'not json']){
   await put('bad.json',bad);
   await p.waitForFunction(()=>document.querySelector('#notice').textContent.includes('تعذرت'));
   assert.equal(await p.locator('#personal select').count(),0);
   await put('state.json',state('2026-01-06'));await p.waitForSelector('#personal select');
  }
  // ---- T2: newer file wins over a slower earlier read
  await put('slow-a.json',state('2026-01-07',1));
  await put('fast-b.json',state('2026-01-08',2));
  await p.waitForFunction(()=>document.querySelector('#personal b')?.textContent.includes('2026-01-08'));
  await p.waitForTimeout(900);
  assert((await p.innerText('#personal b')).includes('2026-01-08'),'slow earlier read did not overwrite');
  // a slow bad file read, superseded, must not wipe the good result
  await put('slow-bad.json','not json');
  await put('fast-c.json',state('2026-01-09'));
  await p.waitForTimeout(900);
  assert((await p.innerText('#personal b')).includes('2026-01-09'));
  assert(!(await p.innerText('#notice')).includes('تعذرت'),'stale failure did not replace the notice');
  // Clear during a slow read wins
  await put('slow-d.json',state('2026-01-10'));
  await p.click('#clear');
  await p.waitForTimeout(900);
  assert.equal(await p.locator('#personal select').count(),0,'clear wins over a pending read');
  assert.equal(await p.innerText('#notice'),'');
  assert.deepEqual(errors,[]);
  console.log('PASS trading-pro 390px: T1 full state (ledger, events, prior_forecasts, monitor, account/session switching, hostile text, invalid states) and T2 read race (newer file, stale failure, clear), synthetic files only');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exit(1)});
