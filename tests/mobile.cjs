const {chromium}=require('playwright'),assert=require('node:assert/strict'),fs=require('fs');
(async()=>{
 const {call}=await import('./mock.mjs');
 const browser=await chromium.launch({args:['--no-sandbox']});
 try{
 const p=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true,serviceWorkers:'block'});
 p.on('pageerror',e=>console.error('pageerror',e.message));p.on('console',m=>{if(m.type()==='error')console.log(m.text().slice(0,120))});
 p.on('dialog',d=>d.accept());p.setDefaultTimeout(3300);
 await p.route('**/*',async r=>{
 const url=r.request().url();
 const file=/\/(app\.js|app\.css|site-inspector\.js)\?v=/.exec(url)?.[1];if(file)return r.fulfill({contentType:file.endsWith('css')?'text/css':'text/javascript',body:fs.readFileSync(file)});
 if(url.includes('/trading-pro.html'))return r.fulfill({contentType:'text/html',body:fs.readFileSync('trading-pro.html')});
 if(url.includes('/motion-studio.html'))return r.fulfill({contentType:'text/html',body:fs.readFileSync('motion-studio.html')});
 if(url.includes('cdn.jsdelivr.net'))return r.abort();
 if(url.endsWith('/my-ai-chat/'))return r.fulfill({contentType:'text/html',body:fs.readFileSync('index.html')});
 const [status,json]=url.endsWith('/api/agents')&&r.request().method()==='POST'?await call(r.request().postDataJSON()):[200,{authenticated:true,configured:true,models:[]}];
 return r.fulfill({status,json,headers:{'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'*'}});
 });
 await p.goto('https://mjeed279.github.io/my-ai-chat/');
 await p.click('#sidebarToggle');await p.click('#lvSide');
 await p.waitForSelector('#panel-live:visible');
 await p.click('#lvAsk');
 assert((await p.locator('#lvAnswer').textContent()).includes('اكتب هدفك'));
 await p.click('#closeSettings');
 await p.click('#sidebarToggle');await p.click('#launchArtSide');
 const f=p.frameLocator('#studioMotion iframe');
 await f.locator('#label').fill('اختبار');
 await f.locator('#gif').click();await f.locator('#output').waitFor({state:'visible',timeout:9000});
 assert.equal(await f.locator('#output').getAttribute('download'),'MY-AI.gif');
 await f.locator('#png').click();await f.locator('a[download="MY-AI.png"]').waitFor();
 await p.click('#artClose');await p.click('#settings');await p.check('#motionPref');await p.click('#closeSettings');
 assert(await p.locator('html.still').count());
 async function open(){await p.click('#settings');await p.click('[data-tab=tools]');await p.click('[data-tab=agents]');await p.waitForSelector('#teamStart:enabled')}
 await open();await p.fill('#teamText','تجربة');await p.check('#teamTest');await p.uncheck('#teamAuto');await p.click('#teamStart');await p.waitForSelector('#teamNext:visible');
 await p.reload();await open();await p.selectOption('#teamHistory',{index:1});await p.check('#teamAuto');await p.click('#teamNext');await p.waitForSelector('#teamResults textarea');
 await p.fill('#teamResults textarea','console.log(42)');await p.getByText('تشغيل اختبار JavaScript',{exact:true}).click();
 await p.waitForFunction(()=>document.querySelector('#teamResults').innerText.includes('42'),null,{timeout:4000});
 console.log(await p.locator('#teamStatus').innerText(),await p.locator('#teamResults pre').last().textContent());
 assert(await p.evaluate(()=>document.querySelector('#settingsDialog').scrollWidth<=document.querySelector('#settingsDialog').clientWidth+1));
 await p.click('#teamDelete');await p.waitForSelector('#teamDelete',{state:'hidden'});await p.selectOption('#teamMode','trade');
 await p.fill('#teamText','دقق التقرير');
 await p.click('#teamStart');
 await p.waitForFunction(()=>document.querySelector('#teamStatus').textContent.includes('اختر تقرير'));
 await p.setInputFiles('#teamFile',{name:'paper.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify({
   auditor:[],hunter:[{status:'MISSING_REEVALUATION'}],execution:[{status:'FILLED',total_cost:5.5,order_id:'omit_me'}],drift:[],failures:[]
 }))});
 await p.waitForFunction(()=>document.querySelector('#teamPreview').textContent.includes('5.5'));
 await p.check('#teamGate');await p.click('#teamStart');await p.waitForSelector('#teamNext:visible');
 const result=await p.innerText('#teamResults');
 assert(result.includes('5.5')&&!result.includes('omit_me'));
 assert.equal(await p.locator('#teamTrack .done').count(),1);
 assert(await p.evaluate(()=>document.querySelector('#settingsDialog').scrollWidth<=document.querySelector('#settingsDialog').clientWidth+1));
 await p.reload();await open();assert(await p.isChecked('#teamGate'));
 assert.equal(await p.getAttribute('#openTradingPro','href'),'./trading-pro.html');
 await p.evaluate(()=>document.querySelector('#teamCouncil').closest('details').open=true);
 await p.fill('#teamBrief','بيانات محاكاة لاختبار توزيع الأدوار.');
 await p.uncheck('#teamGate');
 await p.click('#teamCouncil');
 await p.waitForFunction(()=>document.querySelectorAll('#teamReport details').length===12,null,{timeout:15000});
 assert((await p.innerText('#teamReport')).includes('المدير'));
 await p.goto('https://mjeed279.github.io/my-ai-chat/trading-pro.html');
 assert.equal(await p.locator('#ranks tr').count(),501);
 assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
 await p.setInputFiles('#file',{name:'bad.json',mimeType:'application/json',buffer:Buffer.from('{}')});
 await p.waitForFunction(()=>document.querySelector('#notice').textContent.includes('تعذرت'));
 const labels=['المدير','المحلل الفني','محلل الأخبار','المحلل الاقتصادي','مراقب السيولة','المحلل الإحصائي','مدير المخاطر','المدقق','الباحث','محلل التنفيذ','مسؤول التعلم','المراجع المستقل'];
 const totals=Array(16).fill(10000),asof='2026-01-01',roles=Object.fromEntries(labels.map(k=>[k,'test']));
 const demo={asof,totals,fit_until:asof,ledger:[],rows:[[]],desk:[{date:asof,totals,roles,pred:{}}]};
 await p.setInputFiles('#file',{name:'state.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(demo))});
 await p.waitForSelector('#personal select');
 assert.equal(await p.locator('#personal details').count(),13);
 await p.click('#clear');assert.equal(await p.locator('#personal select').count(),0);
 console.log('UI passed')
 }finally{await browser.close()}
})().then(()=>require('./weights.cjs'))
