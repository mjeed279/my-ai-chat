// Paid DeepSeek sends without a dialog, web replies have no source list, and the model picker explains a closed login.
const {chromium}=require('playwright'),assert=require('node:assert/strict'),fs=require('fs');
(async()=>{
 const browser=await chromium.launch({args:['--no-sandbox']});
 try{
  const id='deepseek-v4.1-flash-1214-uncensored',sent=[];let login=true,fail=false,content='';
  const p=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  let dialogs=0;p.on('dialog',d=>{dialogs++;d.dismiss()});p.setDefaultTimeout(5000);
  await p.route('**/*',async r=>{
   const u=r.request().url(),h={'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'*'};
   const file=/\/(app\.js|app\.css|site-inspector\.js)\?v=/.exec(u)?.[1];if(file)return r.fulfill({contentType:file.endsWith('css')?'text/css':'text/javascript',body:fs.readFileSync(file)});
   if(u.endsWith('/my-ai-chat/'))return r.fulfill({contentType:'text/html',body:fs.readFileSync('index.html')});
   if(u.endsWith('/api/access/status'))return r.fulfill({json:{configured:true,authenticated:login},headers:h});
   if(u.endsWith('/api/models'))return r.fulfill({json:{models:[{id,provider:'ou',label:'x'}]},headers:h});
   if(u.endsWith('/api/chat')&&r.request().method()==='POST'){
    sent.push(r.request().postDataJSON());
    if(fail){fail=false;return r.fulfill({status:502,json:{error:'x'},headers:h})}
    return r.fulfill({json:{choices:[{message:{content}}]},headers:h});
   }
   return r.fulfill({status:200,json:{},headers:h});
  });
  await p.goto('https://mjeed279.github.io/my-ai-chat/');
  await p.waitForSelector('#textModelSelect:enabled',{state:'attached'});
  await p.evaluate(id=>{const s=document.querySelector('#textModelSelect');s.value=id;s.dispatchEvent(new Event('change'))},id);
  const last=p.locator('.msg.assistant').last();
  async function ask(q,a,want){
   content=a;const n=await p.locator('.msg.assistant').count();
   await p.fill('#prompt',q);await p.click('#send');
   await p.waitForFunction(n=>document.querySelectorAll('.msg.assistant').length>n,n);
   const t=await last.innerText();for(const [s,yes] of want)assert.equal(t.includes(s),yes,JSON.stringify([s,yes,t]));
  }
  const block='\n\nمصادر الويب التي تم جلبها:\n[1] https://a.example/x\n[2] https://b.example/y';
  await ask('مرحبا','أهلًا [1]',[['أهلًا [1]',true]]);
  await ask('ابحث عن الطقس','الجو صحو [1][2].\n\n```js\nx[1]\n```'+block,[['a.example',false],['الجو صحو.',true],['x[1]',true],['مصادر',false]]);
  await ask('ابحث عن الذهب','ارتفع【3†L1】.\n\n**المصادر:**\n- [أ](https://a.example)\n- https://b.example',[['example',false],['المصادر',false],['ارتفع.',true]]);
  await ask('ابحث عن الخبر واعطني المصادر','الخبر [1].'+block,[['a.example',true]]);
  // Markdown becomes elements; model text never becomes HTML and only https links work.
  await ask('نسق','## عنوان\n- **أول** `x`\n- [رابط](https://a.example/p) و[سيئ](javascript:alert(1))\n\n| أ | ب |\n|---|---|\n| ١ | <img src=x onerror=window.pwned=1> |\n\n2 * 3 * 4',[['**',false],['##',false],['<img',true],['2 * 3 * 4',true]]);
  assert.deepEqual(await last.evaluate(e=>[e.querySelectorAll('h3').length,e.querySelectorAll('ul>li').length,e.querySelectorAll('td').length,e.querySelectorAll('img').length,[...e.querySelectorAll('a')].map(a=>a.href),getComputedStyle(e.querySelector('ul')).direction,getComputedStyle(e.querySelector('table')).direction]),[1,2,2,0,['https://a.example/p'],'rtl','rtl']);
  assert.equal(await p.evaluate(()=>window.pwned),undefined);
  for(const w of [320,390,768]){await p.setViewportSize({width:w,height:800});assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth&&[...document.querySelectorAll('.composer-row button')].every(b=>b.hidden||b.getBoundingClientRect().left>=0)),'fits at '+w)}
  fail=true;await p.fill('#prompt','جرب');await p.click('#send');await p.waitForSelector('#retryRequest:visible');
  content='تم';await p.click('#retryRequest');await p.waitForFunction(()=>[...document.querySelectorAll('.msg.assistant')].at(-1).innerText.includes('تم'));
  assert.equal(dialogs,0);assert(sent.length===7&&sent.every(b=>b.model===id&&b.confirmPaid===true));
  login=false;await p.reload();await p.waitForSelector('#accessDialog[open]');
  assert((await p.locator('#textModelSelect').innerText()).includes('سجّل دخولك'));
  console.log('PASS paid sends without dialogs, hidden sources, retry, login hint (all replies mocked)');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exit(1)});
